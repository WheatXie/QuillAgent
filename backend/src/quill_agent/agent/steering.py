"""单进程、逐轮串行的纠偏收件箱。原文不进入诊断、消息历史或公开事件。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Iterable, Sequence
from datetime import UTC
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from quill_agent.agent.trace_store import Factory
from quill_agent.db.models import RunSteering, TraceRow, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import ToolCompletion

LIMIT = 16
TOTAL_CHARS = 4096
type Event = dict[str, object]


class Instruction(BaseModel):
    """同一次投递重试须沿用客户端标识、序号和原文。"""

    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")
    client_sequence: int | None = Field(default=None, strict=True, ge=1, le=LIMIT)
    content: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")

    @field_validator("client_sequence")
    @classmethod
    def _provided_sequence(cls, value: int | None) -> int:
        if value is None:
            raise ValueError("请省略序号或传入正整数")
        return value


async def _commit[T](operation: Coroutine[Any, Any, T]) -> T:
    """请求断开或取消时，等已经开始的本机事务与内存状态一起结算。"""
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _missing(rows: Iterable[RunSteering]) -> int | None:
    numbers = sorted(row.sequence for row in rows)
    return next((i for i, number in enumerate(numbers, 1) if i != number), None)


def _status(row: RunSteering, active: bool, missing: int | None = None) -> Event:
    event: Event = {
        "run_id": row.run_id,
        "sequence": row.sequence,
        "status": "applied" if row.step else "received" if active else "unapplied",
        "step": row.step,
    }
    if missing and event["status"] == "unapplied":
        event["missing_sequence"] = missing
    return event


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
    missing = _missing(rows)
    return [
        {
            **_status(row, active, missing),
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
        self.before_approval = True
        self.approval: asyncio.Future[bool] | None = None
        self.pause_id: str | None = None
        self.client_ordered = False
        self.rows: dict[str, RunSteering] = {}
        self.applied: list[str] = []

    async def resume(self) -> None:
        """仅在停顿凭据已经核验、轮换后调用，外键随断点一起轮换。"""
        self.before_approval = False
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
                    .order_by(
                        # 以每轮首条收件时间排轮次，轮内只看序号。
                        func.min(RunSteering.created_at).over(partition_by=RunSteering.run_id),
                        RunSteering.run_id,
                        RunSteering.sequence,
                    )
                )
            )

    @property
    def pending(self) -> list[RunSteering]:
        """旧客户端的序号由服务端按收件顺序生成。"""
        return sorted((r for r in self.rows.values() if r.step is None), key=lambda r: r.sequence)

    def _emit(self, row: RunSteering, missing: int | None = None) -> None:
        self.publish({"type": "steering", **_status(row, self.active, missing)})

    def watch_approval(self, future: asyncio.Future[bool]) -> None:
        """新指令使旧批次尚未执行的授权失效，包括稍后才抵达的审批请求。"""
        self.before_approval = False
        self.approval = future
        if self.pending or self.stopping:
            future.set_result(False)

    async def allow_action(self) -> bool:
        """等待已开始的收件事务。返回后同步进入原子动作，期间没有可插入的等待。"""
        async with self.lock:
            return self.active and not self.stopping and not self.pending

    async def receive(self, form: Instruction) -> Event:
        """同键同序同文可重试。落库成功之后才能对外确认。"""
        async with self.lock:
            if not self.active or self.stopping:
                raise ApiError(ErrorCode.STEERING_CLOSED)
            ordered = form.client_sequence is not None
            if self.rows and ordered != self.client_ordered:
                raise ApiError(ErrorCode.STEERING_CONFLICT)
            if existing := self.rows.get(form.client_id):
                if existing.content != form.content or (
                    ordered and existing.sequence != form.client_sequence
                ):
                    raise ApiError(ErrorCode.STEERING_CONFLICT)
                return _status(existing, True)
            sequence = form.client_sequence or len(self.rows) + 1
            if any(row.sequence == sequence for row in self.rows.values()):
                raise ApiError(ErrorCode.STEERING_CONFLICT)
            used = sum(map(len, self.applied)) + sum(len(r.content) for r in self.pending)
            if len(self.rows) >= LIMIT or used + len(form.content) > TOTAL_CHARS:
                raise ApiError(ErrorCode.STEERING_LIMIT)
            row = RunSteering(
                session_id=self.session_id,
                run_id=self.run_id,
                sequence=sequence,
                pause_id=self.pause_id,
                client_id=form.client_id,
                content=form.content,
            )
            return await _commit(self._save(row, ordered))

    async def _save(self, row: RunSteering, ordered: bool) -> Event:
        try:
            async with self.factory.begin() as db:
                db.add(row)
        except SQLAlchemyError:
            raise ApiError(ErrorCode.STEERING_UNAVAILABLE) from None
        self.client_ordered = ordered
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
            self._check_order()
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

    def _finish(self, missing: int | None) -> None:
        self.active = False
        for row in self.pending:
            self._emit(row, missing)

    def _check_order(self) -> None:
        """决策时仍有缺号则整批停下，锁内关门，避免迟到的前序被误收。"""
        if missing := _missing(self.rows.values()):
            self._finish(missing)
            raise ApiError(ErrorCode.STEERING_GAP)

    async def settle(self, *, allow_follow_up: bool = False) -> bool:
        """与收件共用同一把锁。要么为待采用指令再决策一次，要么关闭投递。"""
        async with self.lock:
            if not self.active:
                return False
            if self.stopping:
                self._finish(_missing(self.rows.values()))
                return False
            self._check_order()
            if allow_follow_up and not self.followed_up and self.pending:
                self.followed_up = True
                return True
            self._finish(None)
            return False

    async def close(self) -> None:
        """错误和取消时不再请求模型。"""
        async with self.lock:
            if self.active:
                self._finish(_missing(self.rows.values()))
