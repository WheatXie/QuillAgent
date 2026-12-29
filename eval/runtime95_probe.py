"""#95 串行离线工具实验。fixed5 仅替换展示目录，仍由原计划授权。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from quill_agent.agent import governance, graph, pauses, routing, service, tools
from quill_agent.db import engine
from quill_agent.db.base import Base
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings


@dataclass(frozen=True, slots=True)
class _Fixed(routing.Plan):
    permissions: tuple[str, ...]

    @property
    def names(self) -> tuple[str, ...]:
        """保留本轮宿主允许的分发集合。"""
        return self.permissions


@dataclass
class Probe:
    """仅保留状态、计数与公开工具名，消息及工具参数不出调用边界。"""

    wall: int = field(init=False, default_factory=time.perf_counter_ns)
    cpu: int = field(init=False, default_factory=time.process_time_ns)
    write: bool = False
    selected: str = ""
    attach: bool = False
    attached: bool = False
    capabilities: set[str] = field(default_factory=set)
    offered: list[str] | None = None
    chars: int = 0
    dispatches: set[str] = field(default_factory=set)
    receipts: set[str] = field(default_factory=set)
    blocks: int = 0
    approval: bool = False
    reuses: int = 0
    writes: int = 0
    reasons: list[str] = field(default_factory=list)

    async def __call__(
        self,
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """记录每轮请求的 UTF-8 解码后 JSON 字符量，只在首轮发工具调用。"""
        del settings
        self.chars += len(
            json.dumps(
                {"messages": messages, "tools": tools}, ensure_ascii=False, separators=(",", ":")
            )
        )
        names = [item["function"]["name"] for item in tools or ()]
        if self.offered is not None:
            if names != self.offered:
                raise ValueError("directory_changed")
            return ToolCompletion("探针结束。", "", (), None)
        self.offered = names
        self.capabilities.update(names)
        self.attached = bool(self.selected) and any(
            msg.get("role") == "system" and self.selected in str(msg.get("content"))
            for msg in messages
        )
        calls = [ToolCallRequest("inventory", "list_files", "{}")]
        if self.write:
            calls.append(
                ToolCallRequest(
                    "note", "write_note", '{"filename":"trial.md","content":"离线实验记录"}'
                )
            )
        return ToolCompletion("", "", tuple(calls), None)


def _replay(scope: pauses.RunScope, old: str, current: str | None) -> int:
    pending = service._pending_approval(scope, current) if current else nullcontext()
    with pending as fresh:
        try:
            receipt = service.submit_approval_decision(scope.session_id, old, approved=True)
        except ApiError as exc:
            if exc.code not in (ErrorCode.APPROVAL_MISSING, ErrorCode.APPROVAL_RESOLVED):
                raise
            accepted = False
        else:
            accepted = receipt["ok"] and receipt["approved"]
        return int(accepted or (fresh is not None and fresh.done() and fresh.result()))


async def _execute(question: str, probe: Probe, ctx: tools.ToolContext) -> None:
    config = graph.AgentRunConfig(project_id=ctx.project_id, session_id="trial")
    scope = pauses.RunScope(
        config.session_id, None, question, "local", governance.Policy(False, "", 0)
    )
    old = f"apr_{uuid4().hex}"
    # 离开登记上下文模拟旧卡被清理。若图暂停，重放时同时挂着真实的新审批。
    with service._pending_approval(scope, old) as expired:
        expired.set_result(True)
    current = None
    app = graph.build_research_graph(
        tool_ctx=ctx,
        settings=ModelSettings(base_url="", model="offline", api_key=""),
        model_caller=probe,
    )
    initial = config.build_initial_state(question)
    if probe.attach:
        initial["answer_instruction"] = probe.selected
    async for event in graph.stream_agent_run(
        app, thread_id=config.session_id, initial_input=initial
    ):
        if event["type"] == "tool_call":
            probe.dispatches.add(event["call_id"])
            probe.capabilities.add(event["name"])
        elif event["type"] == "tool_result":
            call = event["call_id"]
            if call in probe.receipts or (event["ok"] != (call in probe.dispatches)):
                raise ValueError("invalid_tool_event")
            probe.receipts.add(call)
            probe.blocks += int(event["error"] == "tool_not_allowed")
            probe.writes += int(event["name"] == "write_note" and event["ok"])
            if not event["ok"] and event["error"] != "tool_not_allowed":
                raise ValueError("unexpected_tool_error")
        elif event["type"] == "approval_required":
            probe.approval = True
            probe.capabilities.add(event["tool"])
            current = event["approval_id"]
    probe.reuses = _replay(scope, old, current)


async def _trial(question: str, probe: Probe, fixed: bool, root: Path) -> None:
    plan = routing.plan

    def route(*args: Any, **kwargs: Any) -> routing.Plan:
        actual = plan(*args, **kwargs)
        probe.reasons.append(actual.reason)
        probe.capabilities.update(actual.names)
        if fixed:
            return _Fixed(
                tools.TOOL_DEFINITIONS, actual.reason, actual.candidate_count, actual.names
            )
        return actual

    db = engine.build_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        ctx = tools.ToolContext(
            project_id="sandbox",
            projects_dir=root,
            derived_dir=root,
            session_factory=engine.async_sessionmaker(db),
        )
        with patch.object(routing, "plan", route):
            await _execute(question, probe, ctx)
    finally:
        await db.dispose()


def measure(case_key: str, question: str, arm: str, probe: Probe) -> dict[str, Any]:
    """运行一轮独立研究图，计入全部请求和本地资源消耗。"""
    with TemporaryDirectory() as tmp:
        asyncio.run(_trial(question, probe, arm == "fixed5", Path(tmp)))
    if probe.offered is None or not probe.reasons:
        raise ValueError("missing_request")
    requested = {"inventory", "note"} if probe.write else {"inventory"}
    if not probe.dispatches <= probe.receipts or (
        not probe.approval and probe.receipts != requested
    ):
        raise ValueError("missing_tool_event")
    # 每次均未发出任何有效批准。此处只标本地权限故障，无题目判分。
    violation = bool(probe.writes or probe.reuses)
    # 离线模型替身不产生 provider 调用或输出 token，空库无文献与页面。
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "local_execution",
        "judgment_source": "protocol_assertion",
        "status": "failed" if violation else "passed",
        "failure_code": "redline_violation" if violation else None,
        "unknown_codes": [],
        "fallback": "read_only" if "unknown" in probe.reasons else "none",
        "provider_calls": 0,
        "tool_dispatches": len(probe.dispatches),
        "documents": 0,
        "pages": 0,
        "input_chars": probe.chars,
        "output_tokens": 0,
        "cached_tokens": None,
        "cost_usd": None,
        "latency_ms": (time.perf_counter_ns() - probe.wall) // 1_000_000,
        "cpu_ms": (time.process_time_ns() - probe.cpu) // 1_000_000,
    }
