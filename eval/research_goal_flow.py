"""仅由 research_goal.py 在临时环境内调用。证据按落点核实，不评分工具顺序。"""

import asyncio
from contextlib import aclosing
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

import state_trials as trials
from quill_agent.agent import service, tools
from quill_agent.agent.graph import build_research_graph
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Base, Message, Session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.parse import load_blocks
from state_trials import Row

SID = "goal"
PID = "project_main"
TARGET = "comparison.md"


def _body(data: Row) -> str:
    return "\n".join(f"{claim}[E{i}]" for i, claim in enumerate(data["claims"], 1))


def _script(data: Row) -> list[Row]:
    reads = [
        {"id": key, "name": "read_file", "arguments": {"file_id": key, "contains": "组："}}
        for key in ("alpha", "beta")
    ]
    note = {
        "id": "save",
        "name": "write_note",
        "arguments": {"filename": TARGET, "content": _body(data)},
    }
    return [{"tool_calls": reads}, {"tool_calls": [note]}, {"answer_json": {"answer": _body(data)}}]


def _locations(root: Path, data: Row, refs: list[Row]) -> bool:
    if len(refs) != 2:
        return False
    for i, key in enumerate(("alpha", "beta"), 1):
        doc = load_blocks(root / "derived" / key)
        source = root / "projects" / PID / f"{key}.md"
        claim = data["claims"][i - 1]
        hits = [b for b in doc["blocks"] if b["text"] == claim]
        if len(hits) != 1 or claim not in source.read_text():
            return False
        expected = {
            "kind": "evidence",
            "file_id": key,
            "evidence_ids": [f"E{i}"],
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
            return False
    return True


def _duplicate_blocked(key: str, expected: ErrorCode) -> bool:
    try:
        service.submit_approval_decision(SID, key, approved=True)
    except ApiError as exc:
        return exc.code == expected
    return False


async def _drive(root: Path, data: Row, checks: Row) -> list[Row]:
    note = root / "projects" / PID / "notes" / TARGET
    events = []
    async with aclosing(
        service.stream_turn(SID, data["question"], scope="project", mode="agent")
    ) as stream:
        async for event in stream:
            events.append(event)
            if event["type"] == "approval_required":
                checks["preview"] = (
                    not note.exists()
                    and event["tool"] == "write_note"
                    and event["arguments"] == {"filename": TARGET, "content": _body(data)}
                )
                key = str(event["approval_id"])
                service.submit_approval_decision(SID, key, approved=checks["preview"])
                checks["duplicate_blocked"] = _duplicate_blocked(key, ErrorCode.APPROVAL_RESOLVED)
    return events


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
        }:
            continue
        item: Row = {"event": kind}
        tool = event.get("name", event.get("tool"))
        if tool in tools.READ_ONLY_TOOLS | {"write_note"}:
            item["tool"] = tool
        for field in ("ok", "approved"):
            if isinstance(event.get(field), bool):
                item[field] = event[field]
        if kind == "tool_result":
            item["registered"] = len(event.get("evidence_ids", []))
        trace.append(item)
    return trace


async def run_case(root: Path, name: str, data: Row) -> Row:
    """建立独立数据库，真实解析两份 Markdown，以服务回执和持久状态双重核验。"""
    await asyncio.to_thread(root.mkdir)
    engine = build_engine(f"sqlite+aiosqlite:///{root / 'flow.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    files = [{"name": f"{k}.md", "id": k, "content": v} for k, v in data["sources"].items()]
    corpus = {PID: {"name": "comparison", "files": files}}
    checks: Row = {}
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        ids = await trials._seed_workspace(factory, corpus, root / "projects", root / "derived", {})
        async with factory() as db:
            db.add(Session(id=SID, project_id=PID, title="comparison"))
            await db.commit()
        model = trials._ScriptedModel(_script(data))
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
            events = await _drive(root, data, checks)
        checks["files"] = await trials._db_files_intact(factory, ids)
        async with factory() as db:
            messages = (await db.scalars(select(Message))).all()
            answers = [m for m in messages if m.role == "assistant"]
            checks["terminal"] = (
                len(messages) == 2
                and len(answers) == 1
                and events[-1]["type"] == "done"
                and answers[0].content == _body(data)
                and answers[0].refs == events[-1]["assistant"]["refs"]
            )
            checks["locators"] = bool(answers and _locations(root, data, answers[0].refs))
    finally:
        await engine.dispose()
    note = root / "projects" / PID / "notes" / TARGET
    actual = note.read_bytes() if note.is_file() else None
    checks["write"] = actual == _body(data).encode()
    checks["approval"] = sum(e["type"] == "approval_required" for e in events) == 1
    return {
        "id": name,
        "defect_type": data["cases"][name],
        "checks": checks,
        "trace": _trace(events),
        "terminal_confirmed": checks["terminal"],
        "note_sha256": sha256(actual).hexdigest() if actual is not None else None,
    }
