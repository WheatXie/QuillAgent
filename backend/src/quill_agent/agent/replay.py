"""单机短时公开事件环。生产者独占模型流，订阅者只持有一个读游标。"""

import asyncio
import json
import re
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass

from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from quill_agent.agent import service, tracing
from quill_agent.db.models import Project, Session
from quill_agent.errors import ApiError, ErrorCode

HEARTBEAT = 15.0
RETAIN = 120.0
RUN_TIMEOUT = 900.0
MAX_EVENTS = 256
MAX_BYTES = 1024 * 1024
MAX_FEEDS = 32
MAX_ACTIVE = 8
MAX_READERS = 4


@dataclass(frozen=True, slots=True)
class _Frame:
    number: int
    payload: bytes
    approval_id: str | None


def _data(event: tracing.Event) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


async def _invalid(session: str, run: str, reason: str) -> bytes:
    status, node = "unknown", None
    try:
        detail = await tracing.get_run(service.SessionFactory, session, run)
        status = detail["status"]
        if detail["reason"] == "restart":
            reason = "restart"
        node = next((n["kind"] for n in reversed(detail["nodes"]) if n["kind"] != "run"), "run")
        if reason == "unavailable":
            reason = "expired"
    except (ApiError, SQLAlchemyError):
        if reason == "unavailable":
            reason = "unknown"
    return _boundary(run, reason, status, node)


def _boundary(run: str, reason: str, status: str = "unknown", node: str | None = None) -> bytes:
    return b"event: stream_invalid\n" + _data(
        {
            "type": "stream_invalid",
            "run_id": run,
            "reason": reason,
            "status": status,
            "node": node,
            "message": "续接边界已失效，请刷新历史并核对研究进度，勿自动重试操作。",
        }
    )


class _Feed:
    def __init__(self, session: str, run: str) -> None:
        self.session = session
        self.run = run
        self.total = 0
        self.size = 0
        self.readers = 0
        self.frames: deque[_Frame] = deque()
        self.changed = asyncio.Event()
        self.finished = False
        self.task: asyncio.Task[None] | None = None
        self.expiry: asyncio.TimerHandle | None = None

    def _append(self, event: tracing.Event) -> None:
        self.total += 1
        payload = f"id: {self.run}:{self.total}\n".encode() + _data(event)
        key = str(event["approval_id"]) if event["type"] == "approval_required" else None
        self.frames.append(_Frame(self.total, payload, key))
        self.size += len(payload)
        while len(self.frames) > MAX_EVENTS or self.size > MAX_BYTES:
            self.size -= len(self.frames.popleft().payload)
        self.changed.set()
        self.changed = asyncio.Event()

    def expire(self) -> None:
        """不占用热路径的定时清理。"""
        if self.expiry:
            self.expiry.cancel()
        if _feeds.get(self.run) is self:
            del _feeds[self.run]
        self.frames.clear()
        self.changed.set()

    async def produce(self, source: AsyncGenerator[tracing.Event]) -> None:
        """浏览器断开只注销读者，生产任务在自己的时限内继续。"""
        try:
            # 生产者自行记录超时，另为取消后的清理留出有界窗口。
            async with aclosing(source), asyncio.timeout(RUN_TIMEOUT + 5):
                async for event in source:
                    self._append(event)
                    if event["type"] in {"done", "error"}:
                        break
        except TimeoutError:
            self._append({"type": "error", "message": "运行超时，请核对历史和研究进度。"})
        except Exception:  # noqa: BLE001 不透传异常原文
            self._append({"type": "error", "message": "运行中断，请核对历史和研究进度。"})
        finally:
            self.finished = True
            self.changed.set()
            self.expiry = asyncio.get_running_loop().call_later(RETAIN, self.expire)

    async def _next(self, cursor: int) -> AsyncIterator[bytes]:
        while True:
            offset = cursor - (self.total - len(self.frames))
            if cursor < 0 or cursor > self.total:
                yield await _invalid(self.session, self.run, "invalid_cursor")
                return
            if offset < 0:
                yield await _invalid(self.session, self.run, "overwritten")
                return
            if cursor < self.total:
                frame = self.frames[offset]
                cursor = frame.number
                if not frame.approval_id or await service.approval_available(
                    self.session, frame.approval_id, self.run
                ):
                    yield frame.payload
            elif self.finished:
                return
            else:
                try:
                    async with asyncio.timeout(HEARTBEAT):
                        await self.changed.wait()
                except TimeoutError:
                    yield b": ping\n\n"

    async def read(self, cursor: int) -> AsyncIterator[bytes]:
        """读者只在消费时取下一条，慢读者落后于环时明确失效。"""
        if self.readers >= MAX_READERS:
            yield await _invalid(self.session, self.run, "too_many_readers")
            return
        self.readers += 1
        try:
            if not self.finished and 0 < cursor <= self.total:
                # 已收过审批卡的读者也要复核当前授权，不能等到下一条事件才发现换版。
                for frame in reversed(self.frames):
                    if frame.approval_id and frame.number <= cursor:
                        await service.approval_available(self.session, frame.approval_id, self.run)
                        break
            async for payload in self._next(cursor):
                yield payload
        except (ApiError, SQLAlchemyError):
            yield await _invalid(self.session, self.run, "approval_expired")
        finally:
            self.readers -= 1


_feeds: dict[str, _Feed] = {}


def _response(run: str, body: AsyncIterator[bytes]) -> StreamingResponse:
    return StreamingResponse(
        body,
        media_type="text/event-stream",
        headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no", "X-Run-ID": run},
    )


def start(session: str, run: str, source: AsyncGenerator[tracing.Event]) -> StreamingResponse:
    """仅 POST 可启动。全局满载时只允许淘汰已完成运行。"""
    if sum(not item.finished for item in _feeds.values()) >= MAX_ACTIVE:
        raise ApiError(ErrorCode.STREAM_LIMIT)
    if len(_feeds) >= MAX_FEEDS:
        victim = next(
            (item for item in _feeds.values() if item.finished and not item.readers), None
        )
        if victim is None:
            raise ApiError(ErrorCode.STREAM_LIMIT)
        victim.expire()
    feed = _feeds[run] = _Feed(session, run)
    feed.task = asyncio.create_task(feed.produce(source))
    return _response(run, feed.read(0))


async def _session_exists(session: str) -> bool:
    """每次重新订阅只核验一次归属，删除项目后不再下发保留期内的内容。"""
    try:
        async with service.SessionFactory() as db:
            return bool(
                await db.scalar(select(Session.id).join(Project).where(Session.id == session))
            )
    except SQLAlchemyError:
        return False


async def subscribe(
    session: str, run: str, cursor: str | None, last: str | None
) -> StreamingResponse:
    """从浏览器确认消费的最后一条完整事件继续，游标必须属于本轮。"""
    if not re.fullmatch(r"[a-f0-9]{12}", run):
        raise ApiError(ErrorCode.RUN_MISSING)
    exists = await _session_exists(session)
    feed = _feeds.get(run)
    if exists and feed and feed.session == session:
        if feed.readers >= MAX_READERS:
            raise ApiError(ErrorCode.STREAM_LIMIT)
        value = last if last is not None else cursor
        position = 0
        if value not in (None, "0"):
            match = re.fullmatch(rf"{run}:([0-9]{{1,12}})", value or "")
            position = int(match[1]) if match else -1
        if last is not None and cursor is not None and cursor != last:
            position = -1
        return _response(run, feed.read(position))

    async def missing() -> AsyncIterator[bytes]:
        yield await _invalid(session, run, "unavailable") if exists else _boundary(run, "unknown")

    return _response(run, missing())
