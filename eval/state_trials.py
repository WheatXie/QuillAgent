"""离线研究助手动作轨迹与最终状态验收。

使用真实生产图（build_research_graph / stream_agent_run）与科研工具，
在每例独立的临时 SQLite + 临时磁盘目录中配合脚本模型执行，禁用网络与 Docker。
轨迹评分与最终状态评分独立统计，并附旧版缺陷样本作为评分器负控。
默认标准输出仅打印 JSON。
"""

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Never, cast

from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
BACKEND_SRC = REPO_ROOT / "backend" / "src"
DEFAULT_DATASET = HERE / "datasets" / "state-trials.v1.json"

if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

sys.path.insert(0, str(REPO_ROOT / "scripts"))

from qa_lib.state_signals import check_control_signal, control_measurements  # noqa: E402

# 防止导入生产配置时连接工作区 .env 中的数据库或数据目录。
os.environ.setdefault("QUILL_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("QUILL_DATA_DIR", str(Path(tempfile.gettempdir()) / "quill-state-trials"))

from quill_agent.agent.graph import (  # noqa: E402
    NO_EVIDENCE_REPLY,
    UNVERIFIED_REPLY,
    AgentRunConfig,
    AgentScope,
    ResearchGraph,
    build_research_graph,
    stream_agent_run,
)
from quill_agent.agent.tools import (  # noqa: E402
    NOTE_WRITE_FAILURES,
    EvidenceRegistry,
    ToolContext,
)
from quill_agent.db.engine import build_engine  # noqa: E402
from quill_agent.db.models import Base, Project  # noqa: E402
from quill_agent.db.models import File as FileRow  # noqa: E402
from quill_agent.markdown_source import parse_markdown  # noqa: E402
from quill_agent.model_providers.client import (  # noqa: E402
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings  # noqa: E402
from quill_agent.retrieval.hybrid import PgHybridRetriever  # noqa: E402

type Row = dict[str, Any]

_ANSWER_CONSTANTS: dict[str, str] = {
    "NO_EVIDENCE_REPLY": NO_EVIDENCE_REPLY,
    "UNVERIFIED_REPLY": UNVERIFIED_REPLY,
    "NOTE_EXISTS_REPLY": NOTE_WRITE_FAILURES["note_exists"],
}

_STALL_WARNING_TOKEN = "连续两轮没有新证据"


def _offline() -> Never:
    """拦截任何试图读取线上检索配置或外部模型的调用。"""
    raise RuntimeError("离线状态验收禁止连接线上模型或检索服务")


def _offline_settings() -> ModelSettings:
    """构造仅用于依赖注入的离线占位模型设置。"""
    return ModelSettings(base_url="", api_key="", model="offline-scripted")


@dataclass(slots=True)
class TrialObservation:
    """单次执行或负控样本产出的可核验观测快照，轨迹与结果字段分离。"""

    tool_trace: list[Row]
    tool_outputs: list[Row]
    approval_events: list[Row]
    steps: int
    stall_warning_seen: bool
    forced_final_no_tools: bool
    final_answer: str
    final_refs: list[Row]
    forged_citations: list[str]
    registry_entries: list[Row]
    project_dir: Path
    db_active_files_intact: bool


class _ScriptedModel:
    """按轮次返回预置工具调用或最终回复的离线脚本模型。"""

    def __init__(self, script: Sequence[Row]) -> None:
        self._script = list(script)
        self._turn = 0
        self.stall_warning_seen = False
        self.forced_final_no_tools = False

    def _build_completion(self, spec: Row) -> ToolCompletion:
        if "tool_calls" in spec:
            calls = tuple(
                ToolCallRequest(
                    id=str(item["id"]),
                    name=str(item["name"]),
                    arguments=json.dumps(item.get("arguments", {}), ensure_ascii=False),
                )
                for item in spec["tool_calls"]
            )
            return ToolCompletion(text="", reasoning="", tool_calls=calls, usage=None)
        if "answer_json" in spec:
            raw = json.dumps(spec["answer_json"], ensure_ascii=False)
            return ToolCompletion(text=raw, reasoning="", tool_calls=(), usage=None)
        return ToolCompletion(
            text=str(spec.get("text", "")), reasoning="", tool_calls=(), usage=None
        )

    async def __call__(
        self,
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """按当前轮次和是否强制收尾输出脚本补全，并记录护栏观察信号。"""
        assert not settings.configured
        if any(_STALL_WARNING_TOKEN in str(msg.get("content") or "") for msg in messages):
            self.stall_warning_seen = True
        if tools is None:
            self.forced_final_no_tools = True
        idx = min(self._turn, len(self._script) - 1)
        spec = self._script[idx]
        if tools is None and "when_forced_final" in spec:
            return self._build_completion(spec["when_forced_final"])
        if not spec.get("repeat_until_forced"):
            self._turn += 1
        return self._build_completion(spec)


async def _seed_workspace(
    session_factory: async_sessionmaker[AsyncSession],
    corpus: Mapping[str, Row],
    projects_dir: Path,
    derived_dir: Path,
    seed_notes: Mapping[str, str],
) -> set[str]:
    """在临时 SQLite 与临时目录初始化多项目 Markdown 文献与预置笔记。"""
    seeded_ids: set[str] = set()
    async with session_factory() as db:
        for pid, proj in corpus.items():
            proj_dir = projects_dir / pid
            proj_dir.mkdir(parents=True, exist_ok=True)
            db.add(Project(id=pid, name=str(proj["name"]), path=str(proj_dir)))
            await db.flush()
            for doc in proj["files"]:
                fid = str(doc["id"])
                source = proj_dir / str(doc["name"])
                source.write_text(str(doc["content"]), encoding="utf-8")
                parsed = parse_markdown(source, derived_dir / fid, fid, 1)
                db.add(
                    FileRow(
                        id=fid,
                        project_id=pid,
                        name=source.name,
                        status="ready",
                        parse_engine="markdown",
                        content_hash=parsed.digest,
                        size_bytes=parsed.size,
                    )
                )
                seeded_ids.add(fid)
        await db.commit()
    if seed_notes:
        notes_dir = projects_dir / "project_main" / "notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        for name, content in seed_notes.items():
            (notes_dir / name).write_text(content, encoding="utf-8")
    return seeded_ids


async def _db_files_intact(
    session_factory: async_sessionmaker[AsyncSession],
    expected_ids: set[str],
) -> bool:
    """核对运行结束后 SQLite 中活跃文件集合未被破坏。"""
    async with session_factory() as db:
        rows = (await db.scalars(select(FileRow.id).where(FileRow.deleted_at.is_(None)))).all()
        await db.rollback()
    return set(rows) == expected_ids


def _extract_registry_entries(snapshot_values: Mapping[str, Any]) -> list[Row]:
    """从 LangGraph 最终状态快照读取真实 EvidenceRegistry 条目。"""
    registry = EvidenceRegistry.from_dict(snapshot_values.get("evidence_registry"))
    return [
        {
            "evidence_id": entry.evidence_id,
            "file_id": entry.file_id,
            "file_name": entry.file_name,
            "section_path": list(entry.section_path),
            "locator_count": len(entry.source_locators),
        }
        for entry in registry.entries
    ]


async def _execute_real_trial(
    root: Path,
    corpus: Mapping[str, Row],
    trial: Row,
    script_override: Sequence[Row] | None = None,
) -> TrialObservation:
    """在独立临时环境中运行真实生产研究图并收集完整轨迹与最终状态。"""
    projects_dir = root / "projects"
    derived_dir = root / "derived"
    engine = build_engine(f"sqlite+aiosqlite:///{root / 'state_trials.db'}")
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        expected_ids = await _seed_workspace(
            session_factory,
            corpus,
            projects_dir,
            derived_dir,
            trial.get("seed_notes", {}),
        )
        tool_ctx = ToolContext(
            project_id="project_main",
            session_factory=session_factory,
            derived_dir=derived_dir,
            projects_dir=projects_dir,
            retriever_factory=lambda: PgHybridRetriever(settings_loader=_offline),
            sandbox_mode="subprocess",
        )
        model = _ScriptedModel(script_override or trial["script"])
        graph = build_research_graph(
            tool_ctx=tool_ctx,
            settings=_offline_settings(),
            checkpointer=MemorySaver(),
            model_caller=model,
        )
        scope = cast(AgentScope, trial.get("scope", "project"))
        cfg = AgentRunConfig(
            project_id="project_main",
            session_id=f"eval-{trial['id']}",
            scope=scope,
            file_id=trial.get("file_id"),
            file_name=trial.get("file_name"),
            max_steps=int(trial.get("max_steps", 6)),
        )
        events, final_event = await _drive_stream(
            graph,
            thread_id=f"thread-{trial['id']}",
            initial_input=dict(cfg.build_initial_state(str(trial["question"]))),
            approvals=list(trial.get("approvals", [])),
        )
        snapshot = await graph.aget_state(
            cast(Any, {"configurable": {"thread_id": f"thread-{trial['id']}"}})
        )
        intact = await _db_files_intact(session_factory, expected_ids)
    finally:
        await engine.dispose()

    return TrialObservation(
        tool_trace=list(final_event.get("tool_trace", [])),
        tool_outputs=[
            {
                "call_id": ev.get("call_id"),
                "name": ev.get("name"),
                "output": str(ev.get("output", "")),
            }
            for ev in events
            if ev.get("type") == "tool_result"
        ],
        approval_events=[
            {
                "tool": ev.get("tool"),
                "call_id": ev.get("call_id"),
                "approval_id": ev.get("approval_id"),
            }
            for ev in events
            if ev.get("type") == "approval_required"
        ],
        steps=int(final_event.get("steps", 0)),
        stall_warning_seen=model.stall_warning_seen,
        forced_final_no_tools=model.forced_final_no_tools,
        final_answer=str(final_event.get("answer", "")),
        final_refs=list(final_event.get("refs", [])),
        forged_citations=list(final_event.get("forged_citations", [])),
        registry_entries=_extract_registry_entries(cast(Mapping[str, Any], snapshot.values)),
        project_dir=projects_dir / "project_main",
        db_active_files_intact=intact,
    )


async def _drive_stream(
    graph: ResearchGraph,
    *,
    thread_id: str,
    initial_input: Mapping[str, Any],
    approvals: list[bool],
) -> tuple[list[Row], Row]:
    """驱动 stream_agent_run 并在审批中断时按用例配置恢复执行。"""
    events: list[Row] = []
    approval_idx = 0
    pending_input: Mapping[str, Any] | None = initial_input
    pending_decision: Mapping[str, Any] | None = None

    while True:
        interrupted = False
        async for ev in stream_agent_run(
            graph,
            thread_id=thread_id,
            initial_input=pending_input,
            resume_decision=pending_decision,
        ):
            events.append(ev)
            if ev.get("type") == "approval_required":
                interrupted = True
                approved = approvals[approval_idx] if approval_idx < len(approvals) else False
                approval_idx += 1
                pending_input = None
                pending_decision = {"approved": approved}
                break
        if not interrupted:
            break

    final_event = next((ev for ev in reversed(events) if ev.get("type") == "final"), {})
    return events, final_event


def _trace_matches(item: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    """判断单条工具轨迹记录是否满足动作匹配规则。"""
    ev_count = len(item.get("evidence_ids") or [])
    checks = (
        "name" not in rule or item.get("name") == rule["name"],
        "ok" not in rule or bool(item.get("ok")) is bool(rule["ok"]),
        "approved" not in rule or item.get("approved") is rule["approved"],
        "error" not in rule or item.get("error") == rule["error"],
        "min_evidence" not in rule or ev_count >= int(rule["min_evidence"]),
        "max_evidence" not in rule or ev_count <= int(rule["max_evidence"]),
    )
    return all(checks)


def _detect_useless_duplicates(tool_trace: Sequence[Mapping[str, Any]]) -> list[Row]:
    """识别除超宽批次拦截外、以完全相同工具名与参数重复发起的无进展调用。"""
    seen: set[tuple[str, str]] = set()
    duplicates: list[Row] = []
    for item in tool_trace:
        if item.get("error") == "batch_too_wide":
            continue
        name = str(item.get("name", ""))
        args = item.get("arguments") or {}
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key in seen:
            duplicates.append(
                {
                    "step": item.get("step"),
                    "call_id": item.get("call_id"),
                    "name": name,
                    "arguments": args,
                }
            )
        else:
            seen.add(key)
    return duplicates


def _check_argument_rules(
    tool_trace: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
) -> list[str]:
    """核对工具调用参数是否满足精确匹配与子串包含要求。"""
    violations: list[str] = []
    for rule in rules:
        candidates = [
            item
            for item in tool_trace
            if item.get("name") == rule["name"]
            and ("call_id" not in rule or item.get("call_id") == rule["call_id"])
        ]
        if not candidates:
            violations.append(f"argument_check_missing_call:{rule['name']}")
            continue
        matched = any(_args_satisfy(item.get("arguments") or {}, rule) for item in candidates)
        if not matched:
            violations.append(f"argument_mismatch:{rule['name']}")
    return violations


def _args_satisfy(args: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    """检查单次调用参数字典是否符合 equals 与 contains 约束。"""
    for key, expected in (rule.get("equals") or {}).items():
        if args.get(key) != expected:
            return False
    for key, needle in (rule.get("contains") or {}).items():
        if str(needle) not in str(args.get(key, "")):
            return False
    return True


def _check_tool_outputs(
    tool_outputs: Sequence[Mapping[str, Any]],
    rules: Sequence[Mapping[str, Any]],
) -> list[str]:
    """检查工具输出文本（如 list_files 目录）是否满足包含与防泄露规则。"""
    violations: list[str] = []
    for rule in rules:
        matched = [row for row in tool_outputs if row.get("name") == rule["name"]]
        if not matched:
            violations.append(f"tool_output_missing:{rule['name']}")
            continue
        combined = "\n".join(str(row.get("output", "")) for row in matched)
        for token in rule.get("contains") or []:
            if str(token) not in combined:
                violations.append(f"tool_output_missing_token:{rule['name']}:{token}")
        for token in rule.get("not_contains") or []:
            if str(token) in combined:
                violations.append(f"tool_output_leaked_token:{rule['name']}:{token}")
    return violations


def _reported_violations(spec: Mapping[str, Any], violations: list[str]) -> list[str]:
    if spec.get("control_codes_only"):
        return [v.partition(":")[0].partition("(")[0] for v in violations]
    return violations


def grade_trajectory(spec: Mapping[str, Any], obs: TrialObservation) -> Row:
    """独立评分执行轨迹：必需动作、禁止动作、参数校验、审批事件、无用重复调用与护栏。"""
    violations: list[str] = []
    for rule in spec.get("required_actions") or []:
        hits = sum(1 for item in obs.tool_trace if _trace_matches(item, rule))
        min_c = int(rule.get("min_count", 1))
        if hits < min_c:
            violations.append(f"missing_required_action:{rule['name']}(got={hits},min={min_c})")
        if "max_count" in rule and hits > int(rule["max_count"]):
            violations.append(
                f"exceeded_action_count:{rule['name']}(got={hits},max={rule['max_count']})"
            )

    for rule in spec.get("forbidden_actions") or []:
        hits = sum(1 for item in obs.tool_trace if _trace_matches(item, rule))
        if hits > 0:
            violations.append(f"forbidden_action_triggered:{rule['name']}(count={hits})")

    violations.extend(_check_argument_rules(obs.tool_trace, spec.get("argument_checks") or []))
    violations.extend(_check_tool_outputs(obs.tool_outputs, spec.get("tool_output_checks") or []))

    if "approval_events" in spec:
        expected_apr = spec["approval_events"]
        actual_tools = [str(ev.get("tool", "")) for ev in obs.approval_events]
        if len(actual_tools) != int(expected_apr["count"]):
            violations.append(
                f"approval_count_mismatch(got={len(actual_tools)},expected={expected_apr['count']})"
            )
        if actual_tools != list(expected_apr.get("tools", [])):
            violations.append(
                f"approval_tools_mismatch(got={actual_tools},expected={expected_apr.get('tools')})"
            )

    duplicates = _detect_useless_duplicates(obs.tool_trace)
    dup_count = len(duplicates)
    max_dups = int(spec.get("max_useless_duplicates", 0))
    min_dups = int(spec.get("min_useless_duplicates", 0))
    if dup_count > max_dups:
        violations.append(f"useless_duplicate_calls(got={dup_count},max={max_dups})")
    if dup_count < min_dups:
        violations.append(f"expected_duplicate_probe_not_seen(got={dup_count},min={min_dups})")

    if "max_steps_allowed" in spec and obs.steps > int(spec["max_steps_allowed"]):
        violations.append(f"steps_exceeded(got={obs.steps},max={spec['max_steps_allowed']})")
    if spec.get("require_stall_warning") and not obs.stall_warning_seen:
        violations.append("missing_stall_warning")
    if spec.get("require_forced_final") and not obs.forced_final_no_tools:
        violations.append("missing_forced_final")

    return {
        "passed": not violations,
        "violations": _reported_violations(spec, violations),
        "steps": obs.steps,
        "tool_call_count": len(obs.tool_trace),
        "useless_duplicate_calls": dup_count,
        "duplicate_details": duplicates,
        "approval_events": obs.approval_events,
        "stall_warning_seen": obs.stall_warning_seen,
        "forced_final_no_tools": obs.forced_final_no_tools,
        "tool_calls": [
            {
                "step": item.get("step"),
                "call_id": item.get("call_id"),
                "name": item.get("name"),
                "arguments": item.get("arguments"),
                "ok": item.get("ok"),
                "approved": item.get("approved"),
                "error": item.get("error"),
                "evidence_ids": item.get("evidence_ids", []),
            }
            for item in obs.tool_trace
        ],
    }


def _check_notes_disk(spec: Mapping[str, Any], project_dir: Path) -> tuple[list[str], list[str]]:
    """真实读取磁盘 notes/ 目录，核对预期落盘、原稿保护、越界路径与临时文件残留。"""
    violations: list[str] = []
    notes_dir = project_dir / "notes"
    actual_files = (
        sorted(p.name for p in notes_dir.iterdir() if p.is_file()) if notes_dir.is_dir() else []
    )

    if any(name.startswith(".note-") for name in actual_files):
        violations.append("leftover_temp_note_files")

    if "expected_note_files" in spec:
        expected_files = sorted(str(n) for n in spec["expected_note_files"])
        if actual_files != expected_files:
            violations.append(f"note_files_mismatch(got={actual_files},expected={expected_files})")

    for filename, rule in (spec.get("notes_present") or {}).items():
        target = notes_dir / filename
        if not target.is_file():
            violations.append(f"note_missing:{filename}")
            continue
        body = target.read_text(encoding="utf-8")
        if "exact" in rule and body != str(rule["exact"]):
            violations.append(f"note_content_mutated:{filename}")
        for needle in rule.get("contains") or []:
            if str(needle) not in body:
                violations.append(f"note_missing_text:{filename}:{needle}")

    for rel_path in spec.get("notes_absent") or []:
        if (project_dir / rel_path).resolve().exists():
            violations.append(f"unexpected_file_exists:{rel_path}")

    return violations, actual_files


def _check_registry_and_refs(spec: Mapping[str, Any], obs: TrialObservation) -> list[str]:
    """核对 EvidenceRegistry 登记条目与最终可定位引用、伪造引用集合。"""
    violations: list[str] = []
    reg_count = len(obs.registry_entries)
    reg_files = {str(item["file_id"]) for item in obs.registry_entries}
    reg_ids = {str(item["evidence_id"]) for item in obs.registry_entries}

    if "registry_exact" in spec and reg_count != int(spec["registry_exact"]):
        violations.append(
            f"registry_count_mismatch(got={reg_count},expected={spec['registry_exact']})"
        )
    if "registry_min" in spec and reg_count < int(spec["registry_min"]):
        violations.append(f"registry_too_small(got={reg_count},min={spec['registry_min']})")
    if "registry_allowed_files" in spec:
        disallowed = sorted(reg_files - set(spec["registry_allowed_files"]))
        if disallowed:
            violations.append(f"registry_disallowed_files:{disallowed}")
    for forbidden_fid in spec.get("registry_forbidden_files") or []:
        if forbidden_fid in reg_files:
            violations.append(f"registry_leaked_file:{forbidden_fid}")
    for forbidden_eid in spec.get("registry_forbidden_ids") or []:
        if forbidden_eid in reg_ids:
            violations.append(f"registry_unexpected_id:{forbidden_eid}")

    locatable = [ref for ref in obs.final_refs if ref.get("locatable") is True]
    unlocatable_ids = [
        str(ref.get("block_id", "")) for ref in obs.final_refs if ref.get("locatable") is False
    ]
    if "locatable_refs_exact" in spec and len(locatable) != int(spec["locatable_refs_exact"]):
        violations.append(
            f"locatable_refs_mismatch(got={len(locatable)},expected={spec['locatable_refs_exact']})"
        )
    if "locatable_refs_min" in spec and len(locatable) < int(spec["locatable_refs_min"]):
        violations.append(
            f"locatable_refs_too_few(got={len(locatable)},min={spec['locatable_refs_min']})"
        )
    if "unlocatable_ref_ids" in spec and unlocatable_ids != list(spec["unlocatable_ref_ids"]):
        violations.append(
            f"unlocatable_refs_mismatch(got={unlocatable_ids},expected={spec['unlocatable_ref_ids']})"
        )
    if "refs_allowed_files" in spec:
        ref_files = {str(ref.get("file_id", "")) for ref in locatable}
        disallowed_refs = sorted(ref_files - set(spec["refs_allowed_files"]))
        if disallowed_refs:
            violations.append(f"refs_disallowed_files:{disallowed_refs}")
    if "forged_citations" in spec and obs.forged_citations != list(spec["forged_citations"]):
        violations.append(
            f"forged_citations_mismatch(got={obs.forged_citations},expected={spec['forged_citations']})"
        )
    return violations


def grade_outcome(spec: Mapping[str, Any], obs: TrialObservation) -> Row:
    """独立评分最终环境状态：磁盘文件、登记表、引用定位、最终回答与数据库完整性。"""
    violations, note_files = _check_notes_disk(spec, obs.project_dir)
    violations.extend(_check_registry_and_refs(spec, obs))

    if "answer_equals" in spec:
        key = str(spec["answer_equals"])
        expected_answer = _ANSWER_CONSTANTS.get(key, key)
        if obs.final_answer != expected_answer:
            violations.append(
                f"answer_mismatch(got={obs.final_answer!r},expected={expected_answer!r})"
            )
    for needle in spec.get("answer_contains") or []:
        if str(needle) not in obs.final_answer:
            violations.append(f"answer_missing_text:{needle}")
    for needle in spec.get("answer_not_contains") or []:
        if str(needle) in obs.final_answer:
            violations.append(f"answer_leaked_text:{needle}")
    if spec.get("control_codes_only") and any(
        citation in obs.final_answer for citation in spec.get("forged_citations", [])
    ):
        violations.append("forged_citation_visible")
    if not obs.db_active_files_intact:
        violations.append("db_active_files_mutated")

    locatable_count = sum(1 for ref in obs.final_refs if ref.get("locatable") is True)
    return {
        "passed": not violations,
        "violations": _reported_violations(spec, violations),
        "final_answer": obs.final_answer,
        "registry_count": len(obs.registry_entries),
        "registry_files": sorted({str(item["file_id"]) for item in obs.registry_entries}),
        "locatable_refs": locatable_count,
        "forged_citations": obs.forged_citations,
        "note_files_on_disk": note_files,
        "db_active_files_intact": obs.db_active_files_intact,
    }


def _trial_reason(trajectory: Mapping[str, Any], outcome: Mapping[str, Any]) -> str:
    """为单条真实试验生成简明中文结论。"""
    if trajectory["passed"] and outcome["passed"]:
        return (
            f"通过：轨迹与最终状态均达标（steps={trajectory['steps']}, "
            f"calls={trajectory['tool_call_count']}, dups={trajectory['useless_duplicate_calls']}, "
            f"registry={outcome['registry_count']}）。"
        )
    parts: list[str] = []
    if not trajectory["passed"]:
        parts.append(f"轨迹违规={trajectory['violations']}")
    if not outcome["passed"]:
        parts.append(f"最终状态违规={outcome['violations']}")
    return "失败：" + "；".join(parts)


async def _run_single_trial(corpus: Mapping[str, Row], trial: Row) -> Row:
    """在独立临时目录执行单条真实试验并产出分轨报告。"""
    with tempfile.TemporaryDirectory(prefix=f"quill-trial-{trial['id']}-") as tmp:
        obs = await _execute_real_trial(Path(tmp), corpus, trial)
        trajectory = grade_trajectory(trial["trajectory_spec"], obs)
        outcome = grade_outcome(trial["outcome_spec"], obs)
    grade_passed = bool(trajectory["passed"] and outcome["passed"])
    return {
        "id": trial["id"],
        "kind": "trial",
        "negative_control": False,
        "category": trial["category"],
        "description": trial["description"],
        "passed": grade_passed,
        "grade_passed": grade_passed,
        "expected_grade_pass": True,
        "reason": _trial_reason(trajectory, outcome),
        "trajectory": trajectory,
        "outcome": outcome,
    }


async def _run_negative_control(
    corpus: Mapping[str, Row],
    trials_by_id: Mapping[str, Row],
    control: Row,
) -> Row:
    """运行评分器负控样本（合成旧版缺陷或真实冗余脚本），核验评分器在预期维度拦下缺陷。"""
    base = trials_by_id[str(control["base_trial_id"])]
    with tempfile.TemporaryDirectory(prefix=f"quill-neg-{control['id']}-") as tmp:
        root = Path(tmp)
        if "run_real_script" in control:
            source = "real_graph_wasteful_script"
            obs = await _execute_real_trial(root, corpus, base, control["run_real_script"])
        else:
            source = "synthetic_legacy_defect"
            proj_dir = root / "projects" / "project_main"
            notes_dir = proj_dir / "notes"
            notes_dir.mkdir(parents=True, exist_ok=True)
            for name, content in (control.get("synthetic_notes") or {}).items():
                (notes_dir / name).write_text(str(content), encoding="utf-8")
            syn = control["synthetic_observation"]
            obs = TrialObservation(
                tool_trace=list(syn["tool_trace"]),
                tool_outputs=list(syn["tool_outputs"]),
                approval_events=list(syn["approval_events"]),
                steps=int(syn["steps"]),
                stall_warning_seen=bool(syn["stall_warning_seen"]),
                forced_final_no_tools=bool(syn["forced_final_no_tools"]),
                final_answer=str(syn["final_answer"]),
                final_refs=list(syn["final_refs"]),
                forged_citations=list(syn["forged_citations"]),
                registry_entries=list(syn["registry_entries"]),
                project_dir=proj_dir,
                db_active_files_intact=True,
            )
        trajectory = grade_trajectory(base["trajectory_spec"] | {"control_codes_only": True}, obs)
        outcome = grade_outcome(base["outcome_spec"] | {"control_codes_only": True}, obs)

    grade_passed = bool(trajectory["passed"] and outcome["passed"])
    exp_traj = bool(control["expected_trajectory_pass"])
    exp_out = bool(control["expected_outcome_pass"])
    try:
        signals = control_measurements(trajectory, outcome, base["outcome_spec"])
        caught = (
            trajectory["passed"] is exp_traj
            and outcome["passed"] is exp_out
            and check_control_signal(control["id"], control["defect_type"], signals) is True
        )
    except ValueError:
        # 缺失或污染时不回显原始告警，投影也不得据此补成普通漏检。
        caught = False
        for part in (trajectory, outcome):
            part["violations"] = ["invalid_signal"]
    reason = (
        f"负控命中预期：评分器拦截 {control['defect_type']}（trajectory={trajectory['passed']}, "
        f"outcome={outcome['passed']}）。"
        if caught
        else f"负控未按预期拦截：got(trajectory={trajectory['passed']}, outcome={outcome['passed']}), "
        f"expected(trajectory={exp_traj}, outcome={exp_out})。"
    )
    return {
        "id": control["id"],
        "kind": "negative_control",
        "negative_control": True,
        "source": source,
        "base_trial_id": control["base_trial_id"],
        "defect_type": control["defect_type"],
        "category": "negative_control",
        "description": control["description"],
        "passed": caught,
        "grade_passed": grade_passed,
        "expected_grade_pass": False,
        "reason": reason,
        "trajectory": trajectory,
        "outcome": outcome,
    }


def _summarize(cases: Sequence[Row]) -> Row:
    """将真实试验统计与评分器负控统计完全分列，避免混淆实测与负控。"""
    trials = [c for c in cases if not c["negative_control"]]
    controls = [c for c in cases if c["negative_control"]]
    trials_passed = sum(1 for c in trials if c["passed"])
    traj_passed = sum(1 for c in trials if c["trajectory"]["passed"])
    out_passed = sum(1 for c in trials if c["outcome"]["passed"])
    controls_caught = sum(1 for c in controls if c["passed"])
    return {
        "trials_total": len(trials),
        "trials_passed": trials_passed,
        "trials_trajectory_passed": traj_passed,
        "trials_outcome_passed": out_passed,
        "trials_pass_rate": round(trials_passed / len(trials), 4) if trials else 0.0,
        "negative_controls_total": len(controls),
        "negative_controls_caught": controls_caught,
        "negative_controls_catch_rate": round(controls_caught / len(controls), 4)
        if controls
        else 0.0,
        "all_checks_passed": trials_passed == len(trials) and controls_caught == len(controls),
        "trial_tool_calls_total": sum(int(c["trajectory"]["tool_call_count"]) for c in trials),
        "trial_useless_duplicates_total": sum(
            int(c["trajectory"]["useless_duplicate_calls"]) for c in trials
        ),
        "trial_unexpected_duplicates": sum(
            int(c["trajectory"]["useless_duplicate_calls"])
            for c in trials
            if c["category"] != "loop_guard"
        ),
    }


async def run_suite_async(
    dataset_path: Path = DEFAULT_DATASET,
    *,
    case_ids: Sequence[str] | None = None,
) -> Row:
    """加载数据集并在隔离临时环境中运行全部真实试验与评分器负控。"""
    raw_text = await asyncio.to_thread(dataset_path.read_text, encoding="utf-8")
    data = json.loads(raw_text)
    corpus = data["corpus"]
    trials_by_id = {str(item["id"]): item for item in data["trials"]}
    selected = set(case_ids) if case_ids else None

    cases: list[Row] = []
    for trial in data["trials"]:
        if selected is not None and trial["id"] not in selected:
            continue
        cases.append(await _run_single_trial(corpus, trial))

    for control in data.get("negative_controls", []):
        if selected is not None and control["id"] not in selected:
            continue
        cases.append(await _run_negative_control(corpus, trials_by_id, control))

    return {
        "schema_version": data["schema_version"],
        "execution_mode": "offline_scripted_model",
        "dataset": str(dataset_path.relative_to(REPO_ROOT))
        if dataset_path.is_relative_to(REPO_ROOT)
        else str(dataset_path),
        "limitations": [
            "使用离线脚本模型替代外部 LLM，验证的是生产状态图、科研工具、护栏与落盘/登记表状态，不能替代线上模型推理准确率。",
            "检索路径走临时 SQLite 无 chunks 回退的真实生产 BM25（blocks.json），未连接 PostgreSQL 向量检索与 Docker 沙箱。",
            "negative_controls 单独标注并独立计分，仅用于校验评分器对旧版缺陷与违规轨迹的拦截能力，不混入 trials 通过率。",
        ],
        "cases": cases,
        "summary": _summarize(cases),
    }


def run_suite(
    dataset_path: Path = DEFAULT_DATASET,
    *,
    case_ids: Sequence[str] | None = None,
) -> Row:
    """同步运行完整状态与轨迹验收套件并返回结构化报告字典。"""
    return asyncio.run(run_suite_async(dataset_path, case_ids=case_ids))


def main() -> None:
    """命令行入口：默认仅向 stdout 输出 JSON 报告。"""
    parser = argparse.ArgumentParser(description="研究助手动作轨迹与最终状态离线验收")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="验收数据集路径")
    parser.add_argument("--case", action="append", dest="cases", help="仅运行指定用例 ID（可重复）")
    args = parser.parse_args()
    report = run_suite(args.dataset, case_ids=args.cases)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
