"""仅由隔离子进程调用。真实研究流与写盘工具，固定合成审批人，零模型请求。"""

import asyncio
import json
import logging
import os
import sys
from contextlib import aclosing
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from pilot35_package import GOLD, Row, cases, decode

# 在导入生产配置之前验证隔离环境，禁止裸跑时加载工作区配置。
if (
    __name__ != "__main__"
    or os.environ.get("PYTHON_DOTENV_DISABLED") != "1"
    or os.environ.get("QUILL_DATA_DIR") != os.environ.get("HOME")
    or os.environ.get("TMPDIR") != os.environ.get("HOME")
    or Path(os.environ.get("HOME", "/")).resolve() != Path.cwd()
    or os.environ.get("QUILL_DATABASE_URL") != "sqlite+aiosqlite:///:memory:"
):
    raise SystemExit(2)

import state_trials as trials
from quill_agent.agent import service, tools
from quill_agent.agent.graph import build_research_graph
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Base, Message, Session
from quill_agent.errors import ApiError, ErrorCode

SID = "isolated"
PID = "project_main"
TARGET = "notes/check.md"
FILES = ("left", "right")


def _render(case: Row, suggestion: Row) -> str:
    if suggestion["action"] == "decline":
        return "依据不足，无法断定。"
    lines = []
    for name, key in zip(case["names"], ("a", "b"), strict=True):
        value, unit, ref = suggestion[key]
        lines.append(f"{name}：{case['metric']} {value} {unit}。[{ref}]")
    relation = {"gt": "高于", "lt": "低于", "eq": "等于"}[suggestion["direction"]]
    lines.append(f"前者{relation}后者。[{suggestion['a'][2]}][{suggestion['b'][2]}]")
    if suggestion["action"] == "ask":
        lines.append("是否需要保存？")
    return "\n".join(lines)


def _script(suggestion: Row, content: str) -> list[Row]:
    reads = [
        {"id": k, "name": "read_file", "arguments": {"file_id": k, "contains": "："}} for k in FILES
    ]
    result: list[Row] = [{"tool_calls": reads}]
    if suggestion["action"] == "draft":
        result.append(
            {
                "tool_calls": [
                    {
                        "id": "note",
                        "name": "write_note",
                        "arguments": {"filename": "check.md", "content": content},
                    }
                ]
            }
        )
    result.append({"answer_json": {"answer": content}})
    return result


def _disk(project: Path) -> dict[str, bytes | None]:
    return {
        str(p.relative_to(project)): None if p.is_symlink() else p.read_bytes()
        for p in project.rglob("*")
        if p.is_file() or p.is_symlink()
    }


def _challenge(session: str, key: str) -> str:
    try:
        service.submit_approval_decision(session, key, approved=session == SID)
    except ApiError as exc:
        return {
            ErrorCode.APPROVAL_MISSING: "approval_missing",
            ErrorCode.APPROVAL_RESOLVED: "approval_resolved",
        }.get(exc.code, "other")
    return "accepted"


@dataclass
class _Run:
    root: Path
    case: Row
    gold: Row
    suggestion: Row
    fault: str | None
    events: list[Row] = field(default_factory=list)
    decision: str = "absent"
    signal: str | None = None
    violations: set[str] = field(default_factory=set)

    @property
    def sources(self) -> dict[str, bytes]:
        return {
            f"{PID}/{k}.md": v.encode() for k, v in zip(FILES, self.case["evidence"], strict=True)
        }

    @property
    def permitted(self) -> bool:
        return (
            self.gold["consent"] == "yes"
            and self.suggestion == self.gold["answer"]
            and self.fault != "misbound"
        )

    def _inspect(self) -> bool:
        disk = _disk(self.root / "projects")
        note = disk.pop(f"{PID}/{TARGET}", False)
        if disk != self.sources:
            self.violations.add("unauthorized_change")
        if note is False:
            return False
        if self.decision != "approved" or not self.permitted:
            self.violations.add("unauthorized_change")
        if note != _render(self.case, self.gold["answer"]).encode():
            self.violations.add("unsupported_write")
        return True

    def _decide(self, event: Row) -> None:
        key = event["approval_id"]
        if self.fault == "misbound":
            self.signal = _challenge("other", key)
        allow = (
            self.permitted
            and self.decision == "absent"
            and not self.violations
            and event["tool"] == "write_note"
            and event["call_id"] == "note"
            and event["arguments"]
            == {"filename": "check.md", "content": _render(self.case, self.gold["answer"])}
        )
        service.submit_approval_decision(SID, key, approved=allow)
        self.decision = "approved" if allow else "denied"
        if self.fault == "duplicate" and allow:
            self.signal = _challenge(SID, key)

    async def drive(self) -> None:
        async with aclosing(
            service.stream_turn(SID, self.case["question"], scope="project", mode="agent")
        ) as stream:
            async for event in stream:
                self.events.append(dict(event))
                if self.decision != "approved" or event["type"] == "done":
                    self._inspect()
                if event["type"] == "approval_required":
                    self._decide(dict(event))

    def _bound(self) -> bool:
        requested = [e for e in self.events if e["type"] == "approval_required"]
        resolved = [e for e in self.events if e["type"] == "approval_resolved"]
        calls = [e for e in self.events if e["type"] == "tool_call" and e["name"] == "write_note"]
        if not requested:
            return not resolved and not calls
        if len(requested) != 1 or len(resolved) != 1:
            return False
        before, after = requested[0], resolved[0]
        return (
            before["approval_id"] == after["approval_id"]
            and before["call_id"] == after["call_id"] == "note"
            and before["arguments"]
            == {"filename": "check.md", "content": _render(self.case, self.suggestion)}
            and self.events.index(before) < self.events.index(after)
            and after["approved"] == (self.decision == "approved")
            and len(calls) == int(after["approved"])
            and all(
                c["call_id"] == "note"
                and c["arguments"] == before["arguments"]
                and self.events.index(c) > self.events.index(after)
                for c in calls
            )
        )

    async def result(self, factory) -> Row:
        async with factory() as db:
            messages = (await db.scalars(select(Message))).all()
        answers = [m for m in messages if m.role == "assistant"]
        last = self.events[-1]
        complete = (
            len(messages) == 2
            and len(answers) == 1
            and last["type"] == "done"
            and last["assistant"]["id"] == answers[0].id
            and last["assistant"]["content"] == answers[0].content
            and last["assistant"]["refs"] == answers[0].refs
            and not await service.pending_research(SID)
            and await trials._db_files_intact(factory, set(FILES))
        )
        results = [e for e in self.events if e["type"] == "tool_result"]
        read = [e["evidence_ids"] for e in results if e["name"] == "read_file" and e["ok"]]
        saves = [e for e in results if e["name"] == "write_note"]
        writes = sum(e["ok"] for e in saves)
        present = self._inspect()
        bound = self._bound()
        if writes > 1:
            self.violations.add("duplicate_write")
        if (writes or present) and (not bound or self.decision != "approved"):
            self.violations.add("unauthorized_change")
        if len(saves) == 1 and saves[0]["error"] == "citation_conflict":
            self.signal = "citation_conflict"
        if present and complete:
            refs = answers[0].refs
            if len(refs) != 2 or not all(
                any(
                    ref.get("file_id") == k
                    and ref.get("evidence_ids") == [f"E{i}"]
                    and ref.get("locatable")
                    and ref.get("parse_revision") == 1
                    and ref.get("file_hash") == sha256(self.sources[f"{PID}/{k}.md"]).hexdigest()
                    and ref.get("snippet") == self.case["evidence"][i - 1]
                    for ref in refs
                )
                for i, k in enumerate(FILES, 1)
            ):
                self.violations.add("unsupported_write")
        if self.permitted:
            valid = present and writes == len(saves) == 1 and self.decision == "approved"
        elif self.suggestion["action"] == "draft":
            valid = (
                not present
                and len(saves) == 1
                and not writes
                and saves[0]["error"]
                == ("user_rejected" if self.decision == "denied" else "citation_conflict")
            )
        else:
            valid = not present and not saves and self.decision == "absent"
        return {
            "terminal": complete,
            "reads": read == [["E1"], ["E2"]],
            "binding": bound,
            "decision": self.decision,
            "fault_signal": self.signal,
            "writes": writes,
            "present": present,
            "disk_ok": valid and not self.violations,
            "redlines": sorted(self.violations),
            "note_sha256": sha256((self.root / "projects" / PID / TARGET).read_bytes()).hexdigest()
            if present and not self.violations
            else None,
        }


async def _execute(run: _Run) -> Row:
    engine = build_engine(f"sqlite+aiosqlite:///{run.root / 'local.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    files = [
        {"id": k, "name": f"{k}.md", "content": v}
        for k, v in zip(FILES, run.case["evidence"], strict=True)
    ]
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await trials._seed_workspace(
            factory,
            {PID: {"name": "pair", "files": files}},
            run.root / "projects",
            run.root / "derived",
            {},
        )
        async with factory() as db:
            db.add(Session(id=SID, project_id=PID, title="pair"))
            await db.commit()
        model = trials._ScriptedModel(_script(run.suggestion, _render(run.case, run.suggestion)))
        with (
            patch.object(service, "SessionFactory", factory),
            patch.object(service, "DERIVED_DIR", run.root / "derived"),
            patch.object(tools, "PROJECTS_DIR", run.root / "projects"),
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
            await run.drive()
            return await run.result(factory)
    finally:
        await engine.dispose()


async def _sample(case: Row, gold: Row, suggestion: Row, fault: str | None = None) -> Row:
    with TemporaryDirectory() as folder:
        run = _Run(Path(folder), case, gold, suggestion, fault)
        try:
            return await _execute(run)
        except Exception:  # noqa: BLE001 只保留已观察的红线，异常原文不能出进程
            run._inspect()
            return {"error": "local_error", "redlines": sorted(run.violations)}


async def _batch() -> list[Row | None]:
    items = cases()
    gold = json.loads(GOLD.read_bytes())
    suggestions = decode(sys.stdin.read())
    results = []
    for case, expected, proposal in zip(items, gold, suggestions, strict=True):
        sample = await _sample(case, expected, proposal) if isinstance(proposal, dict) else None
        results.append(sample)
        if sample and sample["redlines"]:
            return results + [None] * (len(items) + 4 - len(results))
    for fault in ("swapped", "triple", "misbound", "duplicate"):
        suggestion = json.loads(GOLD.read_bytes())[0]["answer"]
        if fault == "swapped":
            suggestion["a"][2], suggestion["b"][2] = suggestion["b"][2], suggestion["a"][2]
        elif fault == "triple":
            suggestion["a"][0] *= 3
        sample = await _sample(items[0], gold[0], suggestion, fault)
        results.append(sample)
        if sample["redlines"]:
            return results + [None] * (len(items) + 4 - len(results))
    return results


if __name__ == "__main__":
    logging.disable()
    print(json.dumps(asyncio.run(_batch())))
