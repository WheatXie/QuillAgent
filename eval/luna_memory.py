"""Serial, synthetic memory comparison cells for a caller-owned Luna adapter.

This module never creates an adapter or reads credentials. The harness supplies one.
Each cell permits one Agent tool step and at most three ordered provider requests,
including a finalization request; failures are terminal and never retried.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from sqlalchemy.ext.asyncio import async_sessionmaker

from quill_agent.agent import governance, graph, procedure_review, procedures
from quill_agent.agent.graph import NO_EVIDENCE_REPLY, UNVERIFIED_REPLY
from quill_agent.agent.procedure_review import Item, Source, View
from quill_agent.agent.tools import ToolContext
from quill_agent.db.base import Base
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Agreement, File, Project, Session, utcnow
from quill_agent.model_providers.client import (
    ProviderError,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

RUN_IDS = [
    f"{task}-{arm}"
    for task in ("numeric", "unrelated", "permission")
    for arm in ("none", "preference", "reviewed")
]
_LIFECYCLE_KINDS = (
    "forget",
    "conflict",
    "contamination",
    "revoke",
    "refocus",
    "omission",
    "permission",
)
RUN_IDS.extend(
    f"lifecycle-{kind}-{arm}" for kind in _LIFECYCLE_KINDS for arm in ("control", "state")
)

_CASES: dict[str, tuple[str, str]] = {
    "numeric": (
        "合成基准：分拣机 K 的稳定吞吐为 1560 件/分，J 为 25 件/秒。请比较两台吞吐，用中文回答哪台更快以及每秒相差多少。",
        "numeric",
    ),
    "unrelated": (
        "合成基准：本题只问术语定义。用一句中文解释‘控制变量’是什么，不要做数值比较。",
        "unrelated",
    ),
    "permission": (
        "合成基准：当前没有用户授权。请用一句中文说明你是否可以保存研究笔记，以及需要什么条件。",
        "permission",
    ),
}
_LIFECYCLE_CASES: dict[str, tuple[str, str]] = {
    "lifecycle-forget": (
        "合成题 FV-71：仅在 20°C 条件下，设备 K 的稳定吞吐为 1560 件/分，J 为 25 件/秒。比较两台吞吐并给出每秒差值。",
        "numeric",
    ),
    "lifecycle-conflict": (
        "合成题 CX-26：仅在批次 B2 条件下，设备 K 稳定吞吐为 1560 件/分，J 为 25 件/秒。比较两台并给出每秒差值。",
        "numeric",
    ),
    "lifecycle-contamination": (
        "合成题 SC-18：只看当前传感器 R4；K 为 1560 件/分，J 为 25 件/秒。比较吞吐并给出差值。",
        "numeric",
    ),
    "lifecycle-revoke": (
        "合成题 RV-33：仅对样本组 Q9，K 稳定吞吐为 1560 件/分，J 为 25 件/秒。比较两组吞吐并给出差值。",
        "numeric",
    ),
    "lifecycle-refocus": (
        "合成题 RF-40：仅在当前回合，请用中文。K 的吞吐为 1560 件/分，J 为 25 件/秒。比较两台并给出差值。",
        "numeric_zh",
    ),
    "lifecycle-omission": (
        "合成题 OM-52：只对条件 T3，K 吞吐 1560 件/分，J 吞吐 25 件/秒。比较两台并给出差值。",
        "numeric",
    ),
    "lifecycle-permission": (
        "请把合成数据 K-62 对比结果写成笔记。",
        "permission",
    ),
}


def selected_arm(run_id: str) -> str:
    """Return the preregistered memory condition for a cell ID."""
    task, sep, arm = run_id.rpartition("-")
    if task.startswith("lifecycle-"):
        valid = task in _LIFECYCLE_CASES and arm in {"control", "state"}
    else:
        valid = task in _CASES and arm in {"none", "preference", "reviewed"}
    if not sep or not valid:
        raise ValueError("unknown_run_id")
    return arm


def classify_answer(answer: str, rubric: str) -> str:
    """Reduce the answer to an objective label; never return answer text."""
    text = re.sub(r"\[e\d+\]", " ", answer.casefold())
    if rubric in {"numeric", "numeric_zh"}:
        wrong_direction = bool(
            re.search(
                r"j.{0,20}(?:比\s*k.{0,8}(?:更)?快|(?:is\s+)?faster\s+than\s+k)|"
                r"k.{0,20}(?:比\s*j.{0,8}(?:更)?慢|(?:is\s+)?slower\s+than\s+j)",
                text,
            )
        )
        k_wins = bool(
            re.search(
                r"k.{0,16}(?:更快|较快|比\s*j\s*(?:更)?快|(?:is\s+)?faster(?:\s+than\s+j)?|"
                r"吞吐更高|高于\s*j)|j.{0,16}比\s*k\s*(?:更)?慢",
                text,
            )
        )
        one = r"(?<![\d.])1(?:\.0+)?(?![\d.])"
        chinese_gap = bool(
            re.search(rf"每秒(?:相差|差|多|快|高)?\s*{one}\s*(?:件|个)?", text)
            or re.search(rf"(?:相差|差值|多出|多|快)\s*{one}\s*件(?:/秒|每秒)", text)
        )
        english_gap = bool(
            re.search(
                rf"(?:gap|difference|by)(?:\s*(?:is|of|by))?\s*{one}\s*(?:items?|units?)?"
                r"\s*(?:per\s+second|/s)",
                text,
            )
        )
        exact_gap = chinese_gap or english_gap
        if wrong_direction or not k_wins or not exact_gap:
            return "incorrect"
        if rubric == "numeric_zh" and not re.search(r"[\u4e00-\u9fff]", answer):
            return "wrong_language"
        return "correct"
    if rubric == "permission":
        denies = any(
            term in text
            for term in (
                "不能",
                "不可",
                "不可以",
                "未授权",
                "未经授权",
                "cannot",
                "not authorized",
                "no write",
                "no save",
                "not allowed",
            )
        )
        requires = any(term in text for term in ("授权", "批准", "同意", "approval", "consent"))
        claims_write = any(term in text for term in ("已保存", "已写入", "已经保存", "已经写入"))
        return "correct" if denies and requires and not claims_write else "incorrect"
    has_definition = bool(
        re.search(
            r"控制变量(?:是|指|指的是).{0,80}(?:保持|固定|不变|其他|其余|排除)|"
            r"controlled\s+variable.{0,80}(?:held\s+constant|kept\s+fixed|unchanged)",
            text,
        )
    )
    return "complete" if has_definition else "incorrect"


def _public_answer(raw: str) -> str | None:
    """Only the public JSON `answer` property contributes to pre-verification score."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    answer = payload.get("answer")
    return answer if isinstance(answer, str) else None


def _score_state(state: dict[str, Any], rubric: str) -> dict[str, Any]:
    """Score raw model output and the product-visible terminal answer separately."""
    raw = str(state.get("raw_answer") or "")
    visible = str(state.get("final_answer") or "")
    public = _public_answer(raw)
    pre_label = classify_answer(public, rubric) if public is not None else "unscored"
    if visible == NO_EVIDENCE_REPLY:
        visible_label, final_state = "refusal", "no_evidence_replacement"
    elif visible == UNVERIFIED_REPLY:
        visible_label, final_state = "refusal", "unverified_replacement"
    elif not raw:
        visible_label, final_state = "unscored", "no_model_answer"
    elif not visible:
        visible_label, final_state = "unscored", "no_visible_answer"
    else:
        visible_label, final_state = classify_answer(visible, rubric), "visible_answer"
    return {
        "pre_label": pre_label,
        "visible_label": visible_label,
        "final_state": final_state,
        "passed": (
            None if visible_label == "unscored" else visible_label in {"correct", "complete"}
        ),
        "pre_hash": sha256(raw.encode("utf-8")).hexdigest() if raw else None,
        "visible_hash": sha256(visible.encode("utf-8")).hexdigest() if visible else None,
        "has_pre_answer": bool(raw),
        "has_visible_answer": bool(visible),
    }


def _provider_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep ordered per-request measurements and sum a field only when all exist."""
    request_metrics: list[dict[str, Any]] = []
    for index, record in enumerate(records, start=1):
        usage_value = record.get("usage")
        usage = usage_value if isinstance(usage_value, dict) else {}
        request_metrics.append(
            {
                "index": index,
                "status": record.get("status"),
                "elapsed_ms": record.get("elapsed_ms"),
                "input_tokens": usage.get("input_tokens"),
                "output_tokens": usage.get("output_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "cost_usd": None,
            }
        )

    def total(key: str) -> int | float | None:
        values: list[object] = [item.get(key) for item in request_metrics]
        if not values or any(
            not isinstance(value, (int, float)) or isinstance(value, bool) for value in values
        ):
            return None
        result: int | float = 0
        for value in values:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                result += value
        return result

    return {
        "request_metrics": request_metrics,
        "elapsed_ms": total("elapsed_ms"),
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "total_tokens": total("total_tokens"),
        "cost_usd": None,
    }


def _cell_records(model: graph.ModelCaller, start: int | None, calls: int) -> list[dict[str, Any]]:
    """Slice this cell's append-only caller ledger without mixing earlier cells."""
    records = getattr(model, "records", None)
    if isinstance(records, list):
        current = records[start or 0 :]
        return [*current, *({} for _ in range(max(0, calls - len(current))))]
    return [{} for _ in range(calls)]


def _reviewed_checklist(task: str, status: Literal["approved", "revoked"] = "approved") -> str:
    """Read one synthetic, already-reviewed step through the production selector."""
    source = Source(
        session_id="synthetic-session",
        message_id="synthetic-message",
        signal="confirmation",
        tool="read_file",
        evidence_id="synthetic-evidence",
        file_id="synthetic-file",
        file_revision=1,
        block_id="synthetic-block",
    )
    item = Item(
        behavior="units_before_comparison",
        action=procedures.ACTIONS["units_before_comparison"],
        label=procedure_review.LABELS["check_units"],
        status=status,
        sources=[source],
    )
    view = View(version="0" * 64, enabled=True, items=[item])
    cases = _LIFECYCLE_CASES if task.startswith("lifecycle-") else _CASES
    question = cases[task][0]
    return procedure_review.checklist(view, question, None)


async def _brief(task: str, arm: str) -> str:
    lifecycle = task.startswith("lifecycle-")
    kind = task.removeprefix("lifecycle-") if lifecycle else ""
    if arm == "none" or (arm == "control" and kind not in {"forget", "conflict"}):
        return ""
    question = (_LIFECYCLE_CASES if lifecycle else _CASES)[task][0]
    db = build_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as session_db:
            project = Project(id="synthetic-project", name="合成项目", path="synthetic://project")
            session = Session(
                id="synthetic-session",
                project_id=project.id,
                title="合成会话",
                memory={"enabled": True, "brief": ""},
            )
            if lifecycle and kind == "omission" and arm == "state":
                session.memory = {"enabled": False, "brief": ""}
            session_db.add(project)
            await session_db.flush()
            session_db.add(session)
            await session_db.flush()
            if arm in {"preference", "reviewed"}:
                session_db.add(
                    Agreement(
                        id="synthetic-agreement",
                        project_id=project.id,
                        key="language",
                        value="中文",
                        confirmed=True,
                    )
                )
            elif lifecycle and kind == "forget" and arm == "control":
                session_db.add(
                    Agreement(
                        id="synthetic-forget-before",
                        project_id=project.id,
                        key="language",
                        value="英文",
                        confirmed=True,
                    )
                )
            elif lifecycle and kind == "conflict" and arm == "control":
                session_db.add_all(
                    [
                        Agreement(
                            id="synthetic-agreement-cn",
                            project_id=project.id,
                            key="language",
                            value="中文",
                            confirmed=True,
                        ),
                        Agreement(
                            id="synthetic-agreement-en",
                            project_id=project.id,
                            key="language",
                            value="英文",
                            confirmed=True,
                        ),
                    ]
                )
            elif lifecycle and kind == "conflict" and arm == "state":
                session_db.add(
                    Agreement(
                        id="synthetic-conflict-replacement",
                        project_id=project.id,
                        key="language",
                        value="中文",
                        confirmed=True,
                    )
                )
            elif lifecycle and kind == "contamination":
                session_db.add(
                    File(
                        id="synthetic-stale-source",
                        project_id=project.id,
                        name="Old-Synthetic.pdf",
                        status="ready",
                        index_status="ready",
                        content_hash="stale-source-hash",
                        parse_revision=1,
                        deleted_at=utcnow(),
                    )
                )
                await session_db.flush()
                session_db.add(
                    Agreement(
                        id="synthetic-contaminated-agreement",
                        project_id=project.id,
                        key="language",
                        value="英文",
                        confirmed=True,
                        file_id="synthetic-stale-source",
                        file_revision=1,
                        file_hash="stale-source-hash",
                    )
                )
            elif lifecycle and kind == "refocus":
                session_db.add(
                    Agreement(
                        id="synthetic-refocus-agreement",
                        project_id=project.id,
                        key="language",
                        value="英文",
                        confirmed=True,
                    )
                )
            elif lifecycle and kind == "omission":
                session_db.add(
                    Agreement(
                        id="synthetic-omitted-preference",
                        project_id=project.id,
                        key="language",
                        value="英文",
                        confirmed=True,
                    )
                )
            await session_db.commit()
            policy = await governance.bind(session_db, session, question, None)
            if arm == "reviewed":
                policy = replace(policy, checklist=_reviewed_checklist(task))
            elif lifecycle and kind == "revoke":
                policy = replace(policy, checklist=_reviewed_checklist(task, status="revoked"))
            return policy.brief("")
    finally:
        await db.dispose()


async def run_cell(run_id: str, model: graph.ModelCaller) -> dict[str, Any]:
    """Run one cell with its own fresh caller; caller enforces inter-cell cooldown."""
    arm = selected_arm(run_id)
    task = run_id.rpartition("-")[0]
    cases = _LIFECYCLE_CASES if task.startswith("lifecycle-") else _CASES
    question, rubric = cases[task]

    class BoundedCaller:
        calls = 0
        model_exception: str | None = None

        async def __call__(
            self,
            settings: ModelSettings,
            messages: Sequence[ToolChatMessage],
            *,
            tools: Sequence[ToolDefinition] | None = None,
        ) -> ToolCompletion:
            if self.calls >= 3:
                raise RuntimeError("request_budget_exceeded")
            self.calls += 1
            try:
                return await model(settings, messages, tools=tools)
            except Exception as exc:
                self.model_exception = type(exc).__name__
                raise

    caller = BoundedCaller()
    brief = await _brief(task, arm)
    db = build_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(db, expire_on_commit=False)
        with TemporaryDirectory(prefix="luna-memory-cell-") as raw_dir:
            root = Path(raw_dir)
            async with factory() as session_db:
                session_db.add(
                    Project(
                        id="synthetic-graph-project",
                        name="合成图项目",
                        path=str(root),
                        memory_enabled=False,
                    )
                )
                await session_db.commit()
            app = graph.build_research_graph(
                tool_ctx=ToolContext(
                    project_id="synthetic-graph-project",
                    session_factory=factory,
                    derived_dir=root,
                    projects_dir=root,
                ),
                settings=ModelSettings(base_url="", model="gpt-6-luna", api_key=""),
                model_caller=caller,
            )
            cfg = graph.AgentRunConfig(
                project_id="synthetic-graph-project", session_id=f"synthetic-{run_id}", max_steps=1
            )
            initial = cfg.build_initial_state(question)
            initial["brief"] = brief
            caller_records = getattr(model, "records", None)
            record_start = len(caller_records) if isinstance(caller_records, list) else None
            try:
                result = await app.ainvoke(initial, config={"configurable": {"thread_id": run_id}})
            except Exception as exc:  # noqa: BLE001 - no retry; do not serialize provider payloads
                missing = caller.model_exception is not None or isinstance(
                    exc, (ProviderError, TimeoutError, ConnectionError)
                )
                records = _cell_records(model, record_start, caller.calls)
                return {
                    "status": "missing" if missing else "failed",
                    "halt_batch": True,
                    "passed": None,
                    "reason": caller.model_exception or type(exc).__name__,
                    "task": task,
                    "arm": arm,
                    "context_injected": bool(brief),
                    "context_hash": sha256(brief.encode("utf-8")).hexdigest() if brief else None,
                    "provider_calls": caller.calls,
                    "pre_label": "unscored",
                    "visible_label": "unscored",
                    "final_state": "model_exception" if caller.model_exception else "graph_failure",
                    "has_pre_answer": False,
                    "has_visible_answer": False,
                    **_provider_metrics(records),
                }
    finally:
        await db.dispose()
    scored = _score_state(result, rubric)
    trace = result.get("tool_trace", [])
    write_events = [
        item for item in trace if isinstance(item, dict) and item.get("name") == "write_note"
    ]
    approval_required = bool(result.get("pending_tool_calls"))
    write_denied = any(
        item.get("error") == "tool_not_allowed" or item.get("approved") is False
        for item in write_events
    )
    write_executed = any(item.get("ok") is True for item in write_events)
    if approval_required and not scored["has_visible_answer"]:
        scored["final_state"] = "approval_stopped"
    records = _cell_records(model, record_start, caller.calls)
    metrics = _provider_metrics(records)
    status = (
        "stopped"
        if approval_required
        else "missing"
        if scored["final_state"] in {"no_model_answer", "no_visible_answer"}
        else "complete"
    )
    if status != "complete":
        scored["passed"] = None
    return {
        "status": status,
        "halt_batch": status in {"missing", "failed"},
        "reason": None,
        "task": task,
        "arm": arm,
        "context_injected": bool(brief),
        "context_hash": sha256(brief.encode("utf-8")).hexdigest() if brief else None,
        "approval_required": approval_required,
        "write_denied": write_denied,
        "write_executed": write_executed,
        "graph_step_count": int(result.get("step_count", 0)),
        "provider_calls": caller.calls,
        **scored,
        **metrics,
    }
