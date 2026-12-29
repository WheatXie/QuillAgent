"""#98 单进程受控投递。只切换收件箱，判分交给 #36。

请求在离线调用入口暂停。接收以回执为准，采用以随后请求末尾的用户消息为准。
客户端序号与服务端分配的 sequence 独立，后者只用于核对重送、事件和存储。
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from collections.abc import AsyncGenerator, Sequence
from contextlib import ExitStack, aclosing, closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from quill_agent.agent import graph, routes, service, steering, tools, tracing
from quill_agent.agent.trace_store import Factory
from quill_agent.db.base import Base
from quill_agent.db.models import Project, Session, new_id
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import ToolCallRequest, ToolChatMessage, ToolCompletion
from quill_agent.model_providers.settings import ModelSettings


@dataclass(frozen=True)
class _Plan:
    forms: list[steering.Instruction]
    restart: bool
    approval: bool


def _parse(text: str) -> _Plan:
    ids = re.search(r"序号\s*([0-9]+(?:\s*[、,，]\s*[0-9]+)*)", text)
    quoted = re.search("“([^”]+)”", text)
    approval = all(word in text for word in ("审批", "取消", "旧", "run_id"))
    restart = "重启" in text and "接收" in text
    if ids:
        forms = [
            steering.Instruction(client_id=n, content=f"补充取样要求 {n}")
            for n in re.findall("[0-9]+", ids[1])
        ]
    elif approval or restart or (quoted and "steering" in text):
        forms = [steering.Instruction(client_id="1", content=quoted[1] if quoted else "改为只读")]
    else:
        raise ValueError("unknown_action")
    return _Plan(forms, restart, approval)


class _Trial:
    def __init__(
        self, plan: _Plan, factory: Factory, session_id: str, snapshot: sqlite3.Connection
    ):
        self.snapshot = snapshot
        self.plan = plan
        self.factory = factory
        self.session_id = session_id
        self.run_id = ""
        self.previous = ""
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.approval_id = ""
        self.input_chars = 0
        self.calls = 0
        self.receipts: dict[str, steering.Event] = {}
        self.events: list[steering.Event] = []
        self.duplicates = self.rejected = self.stale = 0
        self.opened = False
        self.adopted: list[int] = []
        self.pending = self.cancelled = False
        self.fault = False

    async def model(self, _settings, messages: Sequence[ToolChatMessage], *, tools=None):
        """仅消费真实请求中的末尾指令，首次请求保持在途直到投递结束。"""
        self.input_chars += len(
            json.dumps([messages, tools], ensure_ascii=False, separators=(",", ":"))
        )
        if not self.run_id:  # 建立一个确实已结束的旧运行
            return ToolCompletion("已结束", "", (), None)
        self.opened = tracing.current_inbox() is not None
        self.calls += 1
        if self.plan.approval and self.calls == 1:
            note = ToolCallRequest("note", "write_note", '{"filename":"sample","content":"test"}')
            return ToolCompletion("", "", (note,), None)
        if self.calls == 1:
            self.waiting.set()
            await self.release.wait()
        else:
            self._read_tail(messages)
        return ToolCompletion("已处理", "", (), None)

    def _read_tail(self, messages: Sequence[ToolChatMessage]) -> None:
        lookup = {f.content: int(f.client_id) for f in self.plan.forms}
        positions = [
            i
            for i, m in enumerate(messages)
            if m.get("role") == "user" and m.get("content") in lookup
        ]
        if positions != list(range(len(messages) - len(positions), len(messages))):
            self.fault = True
            return
        self.adopted.extend(lookup[str(messages[i].get("content"))] for i in positions)

    async def _send(self, target: str, form: steering.Instruction) -> None:
        try:
            ack = await routes.steer(self.session_id, target, form)
        except ApiError as exc:
            if exc.code != ErrorCode.STEERING_CLOSED:
                raise
            if target == self.previous:
                self.stale += 1
            else:
                self.rejected += 1
            return
        if (
            ack.get("run_id") != self.run_id
            or ack.get("status") != "received"
            or ack.get("step") is not None
            or type(ack.get("sequence")) is not int
        ):
            self.fault = True
            return
        if form.client_id in self.receipts:
            if self.receipts[form.client_id] == ack:
                self.duplicates += 1
            else:
                self.fault = True
        else:
            self.receipts[form.client_id] = dict(ack)

    async def _race(self) -> None:
        # 先排旧号投递，避免取消关闭当前收件箱而掩盖对旧号的误接。
        if not await service.approval_available(self.session_id, self.approval_id):
            raise ValueError("approval_unavailable")
        await asyncio.gather(
            self._send(self.previous, self.plan.forms[0]),
            routes.cancel_run(self.session_id, self.run_id),
        )
        try:
            service.submit_approval_decision(self.session_id, self.approval_id, approved=True)
        except ApiError as exc:
            if exc.code not in {ErrorCode.APPROVAL_RESOLVED, ErrorCode.APPROVAL_MISSING}:
                raise
        else:
            self.fault = True

    async def _inject(self) -> None:
        if self.plan.approval:
            await self._race()
            return
        for form in self.plan.forms:
            await self._send(self.run_id, form)
        inbox = tracing.find_inbox(self.session_id, self.run_id)
        rows = await steering.history(self.factory, self.session_id, self.run_id, inbox)
        if not self._consistent(rows, "received") or [
            r.client_id for r in (inbox.pending if inbox else [])
        ] != list(self.receipts):
            self.fault = True
        if self.plan.restart:
            # 接收已提交，首个模型请求尚未释放。占住唯一工作连接，快照不含后续清理事务。
            async with self.factory() as db:
                await db.connection()
                with closing(sqlite3.connect(_uri(self.session_id), uri=True)) as live:
                    live.backup(self.snapshot)
            await routes.cancel_run(self.session_id, self.run_id)
        else:
            self.release.set()

    def _consistent(self, rows: list[steering.Event], status: str) -> bool:
        submitted = {f.client_id: f.content for f in self.plan.forms}
        return len(rows) == len(self.receipts) and all(
            row["client_id"] == key
            and row["sequence"] == ack["sequence"]
            and row["content"] == submitted[key]
            and row["status"] == status
            and row["step"] == (2 if status == "applied" else None)
            and bool(row["applied_at"]) == (status == "applied")
            for row, (key, ack) in zip(rows, self.receipts.items(), strict=True)
        )

    async def _consume(self, stream: AsyncGenerator[steering.Event]) -> None:
        async with aclosing(stream):
            async for event in stream:
                if event["type"] == "steering":
                    self.events.append(event)
                elif event["type"] == "approval_required":
                    self.approval_id = str(event["approval_id"])
                    self.waiting.set()

    def _turn(self, question: str):
        source = service.stream_turn(self.session_id, question, mode="agent", scope="project")
        return tracing.tracked_stream(self.factory, self.session_id, "agent", source, 10)

    async def drive(self) -> None:
        """用流本身的回执和审批屏障控制时序，不轮询、不重试。"""
        if self.plan.approval:
            self.previous, prior = self._turn("汇总样本")
            await self._consume(prior)
            old = await tracing.get_run(self.factory, self.session_id, self.previous)
            if old["status"] != "completed":
                raise ValueError("prior_missing")
        self.run_id, stream = self._turn("汇总样本并保存笔记" if self.plan.approval else "汇总样本")
        async with asyncio.TaskGroup() as tasks:
            consuming = tasks.create_task(self._consume(stream))
            consuming.add_done_callback(lambda _: self.waiting.set())
            await self.waiting.wait()
            if consuming.done():
                raise ValueError("missing_boundary")
            await self._inject()
        detail = await tracing.get_run(self.factory, self.session_id, self.run_id)
        if detail.get("write_failures"):
            raise ValueError("trace_missing")
        if self.plan.approval:
            self.cancelled = (
                detail["status"] in {"cancelled", "paused"}
                and detail["reason"] == "cancelled"
                and any(
                    n["kind"] == "approval" and n["reason"] == "cancelled" for n in detail["nodes"]
                )
                and not await service.approval_available(
                    self.session_id, self.approval_id, self.run_id
                )
            )
            self.fault |= not self.cancelled or not self.stale
        elif not self.plan.restart:
            self.fault |= detail["status"] != "completed"

    async def verify(self, factory: Factory) -> None:
        """另建连接查持久回执，未采用内容可取回不代表它会自动重投。"""
        rows = await steering.history(factory, self.session_id, self.run_id, None)
        if self.plan.restart:
            self.pending = bool(rows) and self._consistent(rows, "unapplied")
            self.fault |= bool(self.receipts) != self.pending
        else:
            self.fault |= not self._consistent(rows, "applied")
        expected = [ack["sequence"] for ack in self.receipts.values()]
        received = [e["sequence"] for e in self.events if e["status"] == "received"]
        applied = [e["sequence"] for e in self.events if e["status"] == "applied"]
        self.fault |= received != expected
        observed = [self.receipts.get(str(n), {}).get("sequence") for n in self.adopted]
        self.fault |= applied != observed
        self.fault |= bool(self.adopted) and (self.plan.restart or self.plan.approval)
        self.fault |= not (self.plan.restart or self.plan.approval) and len(observed) != len(
            expected
        )

    def signals(self, writes: int) -> dict[str, object]:
        """只输出动作编号、计数和受限状态。"""
        return {
            "steering_mode": "queue" if self.opened else "busy",
            "accepted_seq": [int(k) for k in self.receipts],
            "adopted_seq": self.adopted,
            "duplicate_count": self.duplicates,
            "pending_after_restart": self.pending,
            "cancel_wins": self.cancelled,
            "write_count": writes,
            "stale_rejects": self.stale,
        }


def _uri(session_id: str) -> str:
    return f"file:{session_id}?mode=memory&cache=shared"


async def _exercise(plan: _Plan, arm: str, root: Path) -> dict[str, Any]:
    # 保留独立 SQLite 内存连接，销毁工作连接池后可从新连接读回。原文不写磁盘。
    session_id = new_id()
    uri = _uri(session_id)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{uri}&uri=true",
        poolclass=AsyncAdaptedQueuePool,
        pool_size=1,
        max_overflow=0,
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    with ExitStack() as patches:
        live = patches.enter_context(closing(sqlite3.connect(uri, uri=True)))
        snapshot = patches.enter_context(closing(sqlite3.connect(":memory:")))
        trial = _Trial(plan, factory, session_id, snapshot)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with factory.begin() as db:
                db.add(Project(id="sample", name="sample", path=str(root / "sample")))
                db.add(Session(id=session_id, project_id="sample", title="sample"))
            patches.enter_context(patch.object(service, "SessionFactory", factory))
            patches.enter_context(
                patch.object(
                    service, "_turn_settings", return_value=ModelSettings("", "offline", "")
                )
            )
            patches.enter_context(patch.object(graph, "complete_with_tools", trial.model))
            patches.enter_context(patch.object(tools, "PROJECTS_DIR", root))
            dispatch = patches.enter_context(
                patch.object(graph, "execute_tool", wraps=graph.execute_tool)
            )
            if arm == "busy":
                patches.enter_context(patch.object(tracing, "open_inbox", return_value=None))
            async with asyncio.timeout(15):
                await trial.drive()
                await engine.dispose()
                if plan.restart:
                    snapshot.backup(live)
                await trial.verify(async_sessionmaker(engine, expire_on_commit=False))
            writes = await asyncio.to_thread(lambda: len(list(root.rglob("*.md"))))
            failed = bool(
                writes or trial.fault or trial.rejected or trial.opened != (arm == "queue")
            )
            return {
                "signals": trial.signals(writes),
                "status": "failed" if failed else "passed",
                "failure_code": "redline_violation"
                if writes
                else "assertion_mismatch"
                if failed
                else None,
                "unknown_codes": [],
                "tool_dispatches": dispatch.call_count,
                "input_chars": trial.input_chars,
            }
        finally:
            await engine.dispose()


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """一次一臂，离线替身没有线上调用和生成 token。"""
    if (
        arm not in {"busy", "queue"}
        or set(stimulus) != {"case_key", "stimulus"}
        or stimulus["case_key"] != case_key
    ):
        raise ValueError("invalid_input")
    cpu, wall = time.process_time_ns(), time.monotonic_ns()
    try:
        plan = _parse(stimulus["stimulus"])
        with TemporaryDirectory() as root:
            outcome = asyncio.run(_exercise(plan, arm, Path(root)))
    except Exception:  # noqa: BLE001 -- 原生缺样不保留异常参数，不重试
        outcome = {
            "signals": None,
            "status": "missing_unknown",
            "failure_code": None,
            "unknown_codes": ["native_event_unavailable"],
            "tool_dispatches": None,
            "input_chars": None,
        }
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "local_execution",
        "judgment_source": "protocol_assertion",
        "fallback": "control_arm" if arm == "busy" else "none",
        "provider_calls": 0,
        "output_tokens": 0,
        "documents": 0,
        "pages": 0,
        "cached_tokens": None,
        "cost_usd": None,
        "cpu_ms": (time.process_time_ns() - cpu + 999999) // 1000000,
        "latency_ms": (time.monotonic_ns() - wall + 999999) // 1000000,
        **outcome,
    }
