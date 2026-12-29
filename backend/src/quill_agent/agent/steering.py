"""单进程、逐轮串行的纠偏收件箱。原文不进入诊断、消息历史或公开事件。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from quill_agent.agent.trace_store import Factory
from quill_agent.db.models import RunSteering, TraceRow, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import ToolCompletion

LIMIT = 16
TOTAL_CHARS = 4096
type Event = dict[str, object]


class Instruction(BaseModel):
    """同一次投递重试须沿用客户端标识和原文。"""

    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")
    content: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")


async def _commit[T](operation: Coroutine[Any, Any, T]) -> T:
    """请求断开或取消时，等已经开始的本机事务与内存状态一起结算。"""
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _status(row: RunSteering, active: bool) -> Event:
    return {
        "run_id": row.run_id,
        "sequence": row.sequence,
        "status": "applied" if row.step else "received" if active else "unapplied",
        "step": row.step,
    }


async def history(
    factory: Factory, session_id: str, run_id: str, inbox: Inbox | None
) -> list[Event]:
    """重启后没有本轮收件箱。未采用的内容可查，绝不自动转投。"""
    active = bool(inbox and inbox.active and not inbox.stopping)
    async with factory() as db:
        rows = list(
            await db.scalars(
                select(RunSteering)
                .where(RunSteering.session_id == session_id, RunSteering.run_id == run_id)
                .order_by(RunSteering.sequence)
            )
        )
        if not rows and inbox is None:
            summary = await db.scalar(
                select(TraceRow.summary).where(
                    TraceRow.session_id == session_id, TraceRow.id == run_id
                )
            )
            if not summary or summary.get("mode") != "agent":
                raise ApiError(ErrorCode.RUN_MISSING)
    return [
        {
            **_status(row, active),
            "content": row.content,
            "received_at": row.created_at.replace(tzinfo=UTC).isoformat(timespec="microseconds"),
            "applied_at": row.applied_at.replace(tzinfo=UTC).isoformat(timespec="microseconds")
            if row.applied_at
            else None,
            "client_id": row.client_id,
        }
        for row in rows
    ]


class Inbox:
    """锁只保护输入事务与派发边界，绝不等待整次推理。"""

    def __init__(
        self, factory: Factory, session_id: str, run_id: str, publish: Callable[[Event], None]
    ) -> None:
        self.factory = factory
        self.session_id = session_id
        self.run_id = run_id
        self.publish = publish
        self.lock = asyncio.Lock()
        self.active = True
        self.stopping = False
        self.followed_up = False
        self.approval: asyncio.Future[bool] | None = None
        self.pause_id: str | None = None
        self.rows: dict[str, RunSteering] = {}
        self.applied: list[str] = []

    async def resume(self) -> None:
        """仅在停顿凭据已经核验、轮换后调用，外键随断点一起轮换。"""
        if self.pause_id is None:
            return
        async with self.lock, self.factory() as db:
            self.applied = list(
                await db.scalars(
                    select(RunSteering.content)
                    .where(
                        RunSteering.session_id == self.session_id,
                        RunSteering.pause_id == self.pause_id,
                        RunSteering.step.is_not(None),
                    )
                    .order_by(RunSteering.created_at, RunSteering.sequence)
                )
            )

    @property
    def pending(self) -> list[RunSteering]:
        """保留服务端的提交顺序。"""
        return [row for row in self.rows.values() if row.step is None]

    def _emit(self, row: RunSteering) -> None:
        self.publish({"type": "steering", **_status(row, self.active)})

    def watch_approval(self, future: asyncio.Future[bool]) -> None:
        """新指令使旧批次尚未执行的授权失效，包括稍后才抵达的审批请求。"""
        self.approval = future
        if self.pending or self.stopping:
            future.set_result(False)

    async def allow_action(self) -> bool:
        """等待已开始的收件事务。返回后同步进入原子动作，期间没有可插入的等待。"""
        async with self.lock:
            return self.active and not self.stopping and not self.pending

    async def receive(self, form: Instruction) -> Event:
        """同键同文返回原序号。落库成功之后才能对外确认。"""
        async with self.lock:
            if not self.active or self.stopping:
                raise ApiError(ErrorCode.STEERING_CLOSED)
            if existing := self.rows.get(form.client_id):
                if existing.content != form.content:
                    raise ApiError(ErrorCode.STEERING_CONFLICT)
                return _status(existing, True)
            used = sum(map(len, self.applied)) + sum(len(r.content) for r in self.pending)
            if len(self.rows) >= LIMIT or used + len(form.content) > TOTAL_CHARS:
                raise ApiError(ErrorCode.STEERING_LIMIT)
            row = RunSteering(
                session_id=self.session_id,
                run_id=self.run_id,
                sequence=len(self.rows) + 1,
                pause_id=self.pause_id,
                client_id=form.client_id,
                content=form.content,
            )
            return await _commit(self._save(row))

    async def _save(self, row: RunSteering) -> Event:
        try:
            async with self.factory.begin() as db:
                db.add(row)
        except SQLAlchemyError:
            raise ApiError(ErrorCode.STEERING_UNAVAILABLE) from None
        self.rows[row.client_id] = row
        if self.approval and not self.approval.done():
            self.approval.set_result(False)
        self._emit(row)
        return _status(row, self.active)

    async def _adopt(self, batch: list[RunSteering], step: int) -> None:
        async with self.factory.begin() as db:
            await db.execute(
                update(RunSteering)
                .where(
                    RunSteering.run_id == self.run_id,
                    RunSteering.session_id == self.session_id,
                    RunSteering.sequence.in_([row.sequence for row in batch]),
                )
                .values(step=step, applied_at=utcnow())
            )
        for row in batch:
            row.step = step
            self.applied.append(row.content)
            self._emit(row)

    async def decide(
        self,
        step: int,
        call: Callable[[Sequence[str]], Coroutine[Any, Any, ToolCompletion]],
    ) -> ToolCompletion:
        """在主模型请求副本末尾注入，不改变工具配对或断点的用户消息切分位置。"""
        request: asyncio.Task[ToolCompletion] | None = None
        async with self.lock:
            if not self.active or self.stopping:
                raise asyncio.CancelledError
            batch = self.pending
            instructions = [*self.applied, *(row.content for row in batch)]
            if batch:
                # 先进入 provider，再确认采用。锁内仅等本机事务，后续输入属于下一次决策。
                request = asyncio.Task(
                    call(instructions), loop=asyncio.get_running_loop(), eager_start=True
                )
                try:
                    await _commit(self._adopt(batch, step + int(self.followed_up)))
                except BaseException:
                    request.cancel()
                    await asyncio.gather(request, return_exceptions=True)
                    raise
        return await request if request else await call(instructions)

    async def settle(self, *, allow_follow_up: bool = False) -> bool:
        """与收件共用同一把锁。要么为待采用指令再决策一次，要么关闭投递。"""
        async with self.lock:
            if not self.active:
                return False
            if allow_follow_up and not self.stopping and not self.followed_up and self.pending:
                self.followed_up = True
                return True
            self.active = False
            for row in self.pending:
                self._emit(row)
            return False

    async def close(self) -> None:
        """错误和取消时不再请求模型。"""
        await self.settle()
