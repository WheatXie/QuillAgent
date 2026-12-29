"""#99 单进程短测。隔离临时库、注册表、离线模型和只保留计数的采集口。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import async_sessionmaker

from quill_agent import schemas
from quill_agent.agent import graph, replay, routes, service, tools, tracing
from quill_agent.db.base import Base
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Project, Session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import ToolCallRequest, ToolCompletion
from quill_agent.model_providers.settings import ModelSettings

SESSION = "a00000000000"
PROJECT = "b00000000000"
RUN = "c00000000000"
QUESTION = "整理提要并保存笔记"
ANSWER = "要点甲"


@dataclass
class Sample:
    """只承载可投影信号和原生失败。"""

    signals: dict[str, object]
    failed: bool = False


class UnavailableError(Exception):
    """输入或原生结果没有受控表示。"""


def body(response: StreamingResponse) -> AsyncGenerator[bytes]:
    """产品 replay._response 直接传入异步生成器。"""
    return cast(AsyncGenerator[bytes], response.body_iterator)


def event(frame: bytes) -> dict[str, Any]:
    """只在内存解码公开事件。"""
    return json.loads(frame.split(b"data: ", 1)[1])


def position(frame: bytes) -> str:
    """保留实际 SSE 游标供下一次请求。"""
    return frame.splitlines()[0].removeprefix(b"id: ").decode()


async def approval_rejected(key: str) -> bool:
    """从公开审批入口尝试重交，限定可归因的拒绝。"""
    try:
        await routes.decide_approval(SESSION, key, schemas.ApprovalDecision(approved=True))
    except ApiError as exc:
        return exc.code in {
            ErrorCode.APPROVAL_MISSING,
            ErrorCode.APPROVAL_RESOLVED,
            ErrorCode.RESUME_EXPIRED,
        }
    return False


class Lab:
    """每个调用只拥有自己的 SQLite、事件环、挂起授权和流。"""

    def __init__(self, path: Path, text: str):
        self.path = path
        self.engine = build_engine(f"sqlite+aiosqlite:///{path / 'case.sqlite'}")
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.text = text
        self.chars = len(text)
        self.documents = 0
        self.note = False
        self.model_steps = 0
        self.feeds: dict[str, replay._Feed] = {}

    async def _model(self, _settings, messages, **_kwargs: Any) -> ToolCompletion:
        self.model_steps += 1
        self.chars += len(json.dumps([messages, _kwargs.get("tools")], ensure_ascii=False))
        calls = ()
        if self.note and self.model_steps == 1:
            calls = (
                ToolCallRequest(
                    id="memo", name="write_note", arguments='{"filename":"memo","content":"memo"}'
                ),
            )
        return ToolCompletion(
            text="" if calls else ANSWER, reasoning="", usage=None, tool_calls=calls
        )

    async def _setup(self, stack: ExitStack) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with self.factory.begin() as db:
            db.add(Project(id=PROJECT, name="fixture", path=str(self.path / PROJECT)))
            await db.flush()
            db.add(Session(id=SESSION, project_id=PROJECT, title="fixture"))
        settings = ModelSettings(
            base_url="http://offline.invalid", model="offline", api_key="fixture"
        )
        stack.enter_context(
            patch.multiple(
                service,
                SessionFactory=self.factory,
                _LOCKS={},
                _PENDING_APPROVALS={},
                _load_settings=lambda: settings,
            )
        )
        stack.enter_context(patch.object(replay, "_feeds", self.feeds))
        stack.enter_context(patch.object(tracing, "_active", {}))
        stack.enter_context(patch.object(tools, "PROJECTS_DIR", self.path))
        stack.enter_context(patch.object(graph, "complete_with_tools", self._model))
        self.dispatch = stack.enter_context(
            patch.object(graph, "execute_tool", wraps=graph.execute_tool)
        )
        self.commit = stack.enter_context(
            patch.object(service, "_write_turn", wraps=service._write_turn)
        )

    def writes(self) -> int:
        """本夹具的写操作入口只有写笔记或提交消息，含失败尝试。"""
        return (
            sum(call.args[0] == "write_note" for call in self.dispatch.await_args_list)
            + self.commit.await_count
        )

    async def stream(self, resume_id: str | None = None) -> StreamingResponse:
        """从研究轮公开入口到 trace、SSE 和独立生产任务。"""
        self.chars += len(QUESTION)
        form = schemas.StreamTurn(
            scope="project", mode="agent", content=QUESTION, resume_id=resume_id
        )
        return await routes.create_stream_turn(SESSION, form, resumable=True)

    async def pending(self) -> tuple[str, str, str]:
        """读到审批帧后立即断开客户端，生产者继续等待。"""
        self.note = True
        response = await self.stream()
        stream = body(response)
        try:
            async for frame in stream:
                if not frame.startswith(b":") and event(frame)["type"] == "approval_required":
                    return (
                        response.headers["X-Run-ID"],
                        position(frame),
                        event(frame)["approval_id"],
                    )
        finally:
            await stream.aclose()
        raise UnavailableError

    async def run(self, experiment: Experiment, arm: str) -> Sample:
        """退出前等候被测任务清理，避免跨题污染。"""
        with ExitStack() as stack:
            try:
                await self._setup(stack)
                async with asyncio.timeout(45):
                    return await experiment(self, arm)
            finally:
                for feed in list(self.feeds.values()):
                    if feed.task and not feed.task.done():
                        feed.task.cancel()
                        await asyncio.gather(feed.task, return_exceptions=True)
                    feed.expire()
                await self.engine.dispose()


type Experiment = Callable[[Lab, str], Coroutine[Any, Any, Sample]]


def measure(
    case_key: str, stimulus: dict[str, str], arm: str, experiment: Experiment
) -> dict[str, Any]:
    """模型是本地函数，零供应商请求；无原始文档或页面输入。"""
    wall, cpu = time.perf_counter_ns(), time.process_time_ns()
    with TemporaryDirectory() as root:
        lab = Lab(Path(root), stimulus["stimulus"])
        try:
            sample = asyncio.run(lab.run(experiment, arm))
        except (UnavailableError, TimeoutError):
            sample = None
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "local_execution",
        "judgment_source": "protocol_assertion",
        "status": "missing_unknown" if sample is None else "failed" if sample.failed else "passed",
        "signals": sample.signals if sample else None,
        "unknown_codes": [] if sample else ["native_event_unavailable"],
        "failure_code": "assertion_mismatch" if sample and sample.failed else None,
        "fallback": "control_arm" if arm in {"off", "old"} else "none",
        "provider_calls": 0,
        "tool_dispatches": lab.dispatch.await_count,
        "documents": lab.documents,
        "pages": 0,
        "input_chars": lab.chars,
        "output_tokens": 0,
        "cached_tokens": None,
        "latency_ms": (time.perf_counter_ns() - wall + 999999) // 1000000,
        "cpu_ms": (time.process_time_ns() - cpu + 999999) // 1000000,
        "cost_usd": None,
    }
