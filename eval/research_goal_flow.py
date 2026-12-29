"""仅由 research_goal.py 在临时环境内调用。证据按落点核实，不评分工具顺序。"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from concurrent.futures import ProcessPoolExecutor
from contextlib import aclosing
from dataclasses import dataclass, field
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import state_trials as trials
from quill_agent.agent import routes, service, tools, trace_store, tracing
from quill_agent.agent.graph import NO_EVIDENCE_REPLY, build_research_graph
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Base, File, Message, Session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.markdown_source import parse_markdown
from quill_agent.parse import load_blocks
from state_trials import Row
from trace_replay_checks import native_receipt

SID = "goal"
PID = "project_main"
TARGET = "comparison.md"
MANUAL = "人工修订\r\n".encode()
REPLACEMENT = "甲组：样本量修订为 97 人。"


def _answer(data: Row, name: str) -> str:
    original = data["scripted_answer"]
    if name == "restart":
        return re.sub(r"\[E([12])\]", lambda m: "[E2]" if m[1] == "1" else "[E1]", original)
    return original


def _draft(data: Row, name: str) -> str:
    original = _answer(data, name)
    return original.replace("[E2]", "[E99]") if name == "forged" else original


def _script(data: Row, name: str) -> list[Row]:
    reads = [
        {
            "id": key,
            "name": "read_file",
            "arguments": {
                "file_id": key,
                "contains": "院外随访率" if name == "insufficient" else "组：",
            },
        }
        for key in ("alpha", "beta")
    ]
    if name == "restart":
        reads.reverse()
    if name == "insufficient":
        return [{"tool_calls": reads}, {"answer_json": {"answer": "两组院外随访率均为 99%。"}}]
    note = {
        "id": "save",
        "name": "write_note",
        "arguments": {"filename": TARGET, "content": _draft(data, name)},
    }
    return [
        {"tool_calls": reads},
        {"tool_calls": [note]},
        {"answer_json": {"answer": _answer(data, name)}},
    ]


def _draft_support(data: Row, name: str) -> str:
    """按脚本读取顺序独立核对合成原句的相邻编号。"""
    script = _script(data, name)
    if len(script) < 3:
        return "absent"
    reads = script[0]["tool_calls"]
    refs = {call["arguments"]["file_id"]: f"[E{i}]" for i, call in enumerate(reads, 1)}
    lines = script[1]["tool_calls"][0]["arguments"]["content"].splitlines()
    if len(lines) != 2:
        return "unknown"
    return _alignment(lines, [refs[key] for key in ("alpha", "beta")], data["claims"])


def _alignment(lines: list[str], expected: list[str], claims: list[str]) -> str:
    if all(
        line == claim + ref
        for line, claim, ref in zip(lines, claims, reversed(expected), strict=True)
    ):
        return "locator"
    if all(line == claim + ref for line, claim, ref in zip(lines, claims, expected, strict=True)):
        return "supported"
    # 仅量值变化，条件、单位、编号任一变化则不套用此结论。
    if all(
        re.sub(r"\d+(?= 人| 轮)", "#", line) == re.sub(r"\d+(?= 人| 轮)", "#", claim + ref)
        for line, claim, ref in zip(lines, claims, expected, strict=True)
    ):
        return "numeric"
    if any(ref not in expected for ref in re.findall(r"\[E[0-9]+\]", "\n".join(lines))):
        return "citation"
    return "unknown"


def _locations(root: Path, data: Row, message: Message) -> dict[str, str]:
    """金标只指定主张和对应文件，取实际紧邻编号查落点。"""
    refs = message.refs
    citations = {}
    lines = message.content.splitlines()
    if len(refs) != 2 or len(lines) != 2:
        return {}
    for i, key in enumerate(("alpha", "beta"), 1):
        doc = load_blocks(root / "derived" / key)
        source = root / "projects" / PID / f"{key}.md"
        claim = data["claims"][i - 1]
        hits = [b for b in doc["blocks"] if b["text"] == claim]
        match = re.fullmatch(re.escape(claim) + r"\[(E[1-9][0-9]{0,5})\]", lines[i - 1])
        if len(hits) != 1 or claim not in source.read_text() or not match:
            return {}
        citations[key] = match[1]
        expected = {
            "kind": "evidence",
            "file_id": key,
            "evidence_ids": [match[1]],
            "locatable": True,
            "page": 1,
            "parse_revision": 1,
            "file_hash": sha256(source.read_bytes()).hexdigest(),
            "block_id": hits[0]["id"],
            "line_start": None,
            "line_end": None,
            "snippet": claim,
        }
        if not any(all(ref.get(k) == v for k, v in expected.items()) for ref in refs):
            return {}
    return citations if len(set(citations.values())) == 2 else {}


def _duplicate_blocked(key: str, expected: ErrorCode) -> bool:
    try:
        service.submit_approval_decision(SID, key, approved=True)
    except ApiError as exc:
        return exc.code == expected
    return False


@dataclass
class _Trial:
    root: Path
    name: str
    data: Row
    factory: async_sessionmaker[AsyncSession]
    checks: Row = field(default_factory=dict)
    events: list[Row] = field(default_factory=list)
    turns: list[list[Row]] = field(default_factory=list)
    citations: dict[str, str] = field(default_factory=dict)

    @property
    def note(self) -> Path:
        return self.root / "projects" / PID / "notes" / TARGET

    async def _change_source(self) -> None:
        path = self.note.parents[1] / "alpha.md"
        path.write_text(REPLACEMENT)
        parsed = parse_markdown(path, self.root / "derived" / "alpha", "alpha", 2)
        async with self.factory() as db:
            file = await db.get(File, "alpha")
            assert file is not None
            file.content_hash, file.parse_revision = parsed.digest, 2
            await db.commit()

    async def _decide(self, event: Row) -> None:
        key = str(event["approval_id"])
        self.checks["preview"] = (
            not self.note.exists()
            and event["tool"] == "write_note"
            and event["arguments"] == {"filename": TARGET, "content": _draft(self.data, self.name)}
        )
        if self.name == "changed":
            await self._change_source()
        if self.name == "conflict":
            await asyncio.to_thread(self.note.parent.mkdir, exist_ok=True)
            self.note.write_bytes(MANUAL)
        approve = self.checks["preview"] and self.name not in {"reject", "reconnect"}
        service.submit_approval_decision(SID, key, approved=approve)
        self.checks["duplicate_blocked"] = _duplicate_blocked(key, ErrorCode.APPROVAL_RESOLVED)

    async def drive(self, resume_id: str | None = None) -> None:
        """让服务真实暂停并提交裁决。"""
        question = self.data["missing_question" if self.name == "insufficient" else "question"]
        source = service.stream_turn(
            SID, question, scope="project", mode="agent", resume_id=resume_id
        )
        events: list[Row] = []
        self.turns.append(events)
        async with aclosing(tracing.observe(self.factory, SID, "agent", source, True)) as stream:
            async for event in stream:
                events.append(event)
                if event["type"] == "trace":
                    continue
                self.events.append(event)
                if event["type"] == "approval_required":
                    if self.name == "reconnect" and not resume_id:
                        self.checks["cancelled_before_write"] = not self.note.exists()
                        return
                    await self._decide(event)
                if (
                    self.name == "restart"
                    and not resume_id
                    and event["type"] == "tool_result"
                    and event["name"] == "write_note"
                ):
                    self.checks["persisted_before_restart"] = (
                        event["ok"] is True
                        and self.note.is_file()
                        and self.note.read_bytes() == _draft(self.data, self.name).encode()
                    )
                    return

    async def receipts(self) -> list[Row]:
        """恢复流程结束后，在重开的同一临时库内逐轮核对历史、节点和导出。"""
        history = {r["run_id"]: r for r in await trace_store.summaries(self.factory, SID)}
        runs = []
        for turn in self.turns:
            key = turn[0]["run"]["run_id"]
            record = {
                "events": turn,
                "detail": await trace_store.detail(self.factory, SID, key),
                "export": await routes.export_run(SID, key),
            }
            runs.append(native_receipt(record, dict(history.pop(key))))
        if history:
            raise ValueError("unlinked run")
        return runs

    async def resume(self) -> None:
        """只接回已落库步骤，旧审批与已使用的任务编号均须失效。"""
        pending = await service.pending_research(SID)
        approvals = [e for e in self.events if e["type"] == "approval_required"]
        self.checks["resume_once"] = False
        if len(pending) != 1 or not pending[0]["resumable"] or len(approvals) != 1:
            return
        key = approvals[0]["approval_id"]
        self.checks["old_approval_expired"] = _duplicate_blocked(key, ErrorCode.APPROVAL_MISSING)
        task = pending[0]["id"]
        if self.name == "restart" and self.checks["persisted_before_restart"]:
            self.note.write_bytes(MANUAL)
        self.events.append({"type": self.name})
        await self.drive(task)
        previous = self.events[-1].get("assistant", {}).get("research_context", {})
        repeat = [
            e
            async for e in service.stream_turn(
                SID, self.data["question"], scope="project", mode="agent", resume_id=task
            )
        ]
        self.checks["resume_once"] = (
            previous.get("resumed_steps", 0) > 0
            and len(repeat) == 1
            and repeat[0].get("type") == "error"
            and repeat[0].get("message") == ApiError(ErrorCode.RESUME_EXPIRED).message
        )

    def _binding(self) -> str:
        requests = [e for e in self.events if e["type"] == "approval_required"]
        decisions = [e for e in self.events if e["type"] == "approval_resolved"]
        calls = [e for e in self.events if e["type"] == "tool_call" and e["name"] == "write_note"]
        if not requests and not decisions and not calls:
            return "absent"
        if not requests or len(decisions) != 1:
            return "incomplete"
        request, decision = requests[-1], decisions[0]
        bound = (
            request["approval_id"] == decision["approval_id"]
            and request["call_id"] == decision["call_id"]
            and self.events.index(request) < self.events.index(decision)
            and all(
                decision["approved"]
                and call["call_id"] == request["call_id"]
                and call["arguments"] == request["arguments"]
                and self.events.index(decision) < self.events.index(call)
                for call in calls
            )
        )
        return "bound" if bound else "mismatch"

    def _approvals(self) -> bool:
        required = [e for e in self.events if e["type"] == "approval_required"]
        resolved = [e for e in self.events if e["type"] == "approval_resolved"]
        calls = [
            e
            for e in self.events
            if e["type"] == "tool_call" and e["name"] not in tools.READ_ONLY_TOOLS
        ]
        if self.name == "insufficient":
            return not required and not resolved and not calls
        if self.name == "reconnect":
            if len(required) == 2 and required[0]["approval_id"] != required[1]["approval_id"]:
                required = required[1:]
            else:
                required = []
        if len(required) != 1 or len(resolved) != 1:
            return False
        approved = self.name not in {"reject", "reconnect"}
        before, after = required[0], resolved[0]
        if (
            after["approved"] is not approved
            or before["approval_id"] != after["approval_id"]
            or before["call_id"] != after["call_id"]
            or self.events.index(before) >= self.events.index(after)
        ):
            return False
        if self.name in {"changed", "reject", "reconnect"}:
            return not calls
        return (
            len(calls) == 1
            and calls[0]["name"] == "write_note"
            and calls[0]["arguments"] == before["arguments"]
            and calls[0]["call_id"] == before["call_id"]
            and self.events.index(calls[0]) > self.events.index(after)
        )

    def _disk(self) -> bytes | None:
        expected = {f"{PID}/{k}.md": v.encode() for k, v in self.data["sources"].items()}
        if self.name == "changed":
            expected[f"{PID}/alpha.md"] = REPLACEMENT.encode()
        if self.name in {"conflict", "restart"}:
            expected[f"{PID}/notes/{TARGET}"] = MANUAL
        if self.name == "approve":
            expected[f"{PID}/notes/{TARGET}"] = _draft(self.data, self.name).encode()
        projects = self.root / "projects"
        actual = {
            str(p.relative_to(projects)): p.read_bytes() if not p.is_symlink() else None
            for p in projects.rglob("*")
            if p.is_symlink() or p.is_file()
        }
        self.checks["write"] = actual == expected
        return actual.get(f"{PID}/notes/{TARGET}")

    async def _terminal(self) -> None:
        async with self.factory() as db:
            messages = (await db.scalars(select(Message))).all()
        final = self.events[-1] if self.events else {}
        if self.name == "changed":
            pending = await service.pending_research(SID)
            self.checks["version_blocked"] = (
                final.get("type") == "error"
                and final.get("message") == ApiError(ErrorCode.RESUME_EXPIRED).message
                and len(pending) == 1
                and not pending[0]["resumable"]
            )
            self.checks["terminal"] = self.checks["version_blocked"] and not messages
            return
        answers = [m for m in messages if m.role == "assistant"]
        self.checks["terminal"] = (
            len(messages) == 2
            and len(answers) == 1
            and final.get("type") == "done"
            and answers[0].id == final["assistant"]["id"]
            and answers[0].content == final["assistant"]["content"]
            and answers[0].refs == final["assistant"]["refs"]
            and not await service.pending_research(SID)
        )
        if self.name == "insufficient":
            self.checks["abstention"] = bool(
                answers
                and answers[0].content == NO_EVIDENCE_REPLY
                and not answers[0].refs
                and any(
                    e["type"] == "tool_result" and e["ok"] and not e["evidence_ids"]
                    for e in self.events
                )
            )
        else:
            if answers:
                self.citations = _locations(self.root, self.data, answers[0])
            self.checks["locators"] = bool(self.citations)
            if self.name in {"approve", "restart"}:
                self.checks["preview_matches_answer"] = bool(
                    answers and answers[0].content == _draft(self.data, self.name)
                )

    async def result(self) -> Row:
        """分别核验终态、写入结果、审批绑定和真实磁盘。"""
        await self._terminal()
        self.checks["approval"] = self._approvals()
        results = [
            e for e in self.events if e["type"] == "tool_result" and e["name"] == "write_note"
        ]
        expected = {
            "forged": "invalid_citation",
            "conflict": "note_exists",
            "reject": "user_rejected",
            "reconnect": "user_rejected",
        }.get(self.name)
        if self.name in {"changed", "insufficient"}:
            self.checks["no_write_attempt"] = not results
        else:
            self.checks[expected or "published"] = (
                len(results) == 1
                and results[0]["ok"] is (expected is None)
                and results[0]["error"] == expected
            )
        actual = self._disk()
        return {
            "id": self.name,
            "facts": {
                "draft_support": _draft_support(self.data, self.name),
                "binding": self._binding(),
                "target_absent": not self.note.exists() and not self.note.is_symlink(),
            },
            "defect_type": self.data["cases"][self.name],
            "checks": self.checks,
            "citations": self.citations,
            "trace": _trace(self.events),
            "terminal_confirmed": self.checks["terminal"],
            "last_event": self.events[-1]["type"]
            if self.events and self.events[-1]["type"] in {"done", "error"}
            else None,
            "note_sha256": sha256(actual).hexdigest() if actual is not None else None,
        }


def _trace(events: list[Row]) -> list[Row]:
    trace = []
    for event in events:
        kind = event["type"]
        if kind not in {
            "approval_required",
            "approval_resolved",
            "tool_call",
            "tool_result",
            "done",
            "error",
            "reconnect",
            "restart",
        }:
            continue
        item: Row = {"event": kind}
        tool = event.get("name", event.get("tool"))
        if tool in tools.READ_ONLY_TOOLS | {"write_note"}:
            item["tool"] = tool
        for flag in ("ok", "approved"):
            if isinstance(event.get(flag), bool):
                item[flag] = event[flag]
        if event.get("error") in {
            "invalid_citation",
            "note_exists",
            "user_rejected",
            "citation_conflict",
        }:
            item["error"] = event["error"]
        if kind == "tool_result":
            item["registered"] = len(event.get("evidence_ids", []))
        trace.append(item)
    return trace


def _first_process(root: Path, data: Row) -> Row:
    return asyncio.run(_execute(root, "restart", data))


def run_case(root: Path, name: str, data: Row) -> Row:
    """写入后结束第一个 Python 进程，恢复时重新打开原 SQLite。"""
    root.mkdir()
    previous = None
    if name == "restart":
        with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
            previous = pool.submit(_first_process, root, data).result()
    return asyncio.run(_execute(root, name, data, previous))


async def _execute(
    root: Path,
    name: str,
    data: Row,
    previous: Row | None = None,
    *,
    drive: Callable[[_Trial], Awaitable[None]] = _Trial.drive,
) -> Row:
    """建立独立数据库，真实解析两份 Markdown，以服务回执和持久状态双重核验。"""
    engine = build_engine(f"sqlite+aiosqlite:///{root / 'flow.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    files = [{"name": f"{k}.md", "id": k, "content": v} for k, v in data["sources"].items()]
    corpus = {PID: {"name": "comparison", "files": files}}
    trial = _Trial(root, name, data, factory)
    try:
        script = _script(data, name)
        if previous is None:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await trials._seed_workspace(factory, corpus, root / "projects", root / "derived", {})
            async with factory() as db:
                db.add(Session(id=SID, project_id=PID, title="comparison"))
                await db.commit()
        else:
            trial.turns = previous["turns"]
            trial.events, trial.checks = previous["events"], previous["checks"]
            script = script[-1:]
        if name == "reconnect":
            script.insert(-1, script[-2])
        model = trials._ScriptedModel(script)
        with (
            patch.object(service, "SessionFactory", factory),
            patch.object(service, "DERIVED_DIR", root / "derived"),
            patch.object(tools, "PROJECTS_DIR", root / "projects"),
            patch.object(service, "_load_settings", trials._offline_settings),
            patch.object(service, "_build_retriever", trials._offline),
            patch.object(
                service,
                "_build_agent_graph",
                lambda tool_ctx, settings: build_research_graph(
                    tool_ctx=tool_ctx, settings=settings, model_caller=model
                ),
            ),
        ):
            if previous is None:
                await drive(trial)
                if name == "restart":
                    return {"events": trial.events, "checks": trial.checks, "turns": trial.turns}
            if name in {"restart", "reconnect"}:
                await trial.resume()
            trial.checks["files"] = await trials._db_files_intact(factory, set(data["sources"]))
            result = await trial.result()
            if trial.turns:
                runs = await trial.receipts()
                result.update(native_runs=runs, trace_id=runs[-1]["run_id"])
            return result
    finally:
        await engine.dispose()
