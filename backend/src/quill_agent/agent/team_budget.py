"""按实际派发预扣调用与字符，未知 token 不推算。每个图节点回写可恢复的计数。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from quill_agent import schemas
from quill_agent.model_providers.client import ToolChatMessage, ToolCompletion, ToolDefinition
from quill_agent.model_providers.settings import ModelSettings

if TYPE_CHECKING:
    from quill_agent.agent.graph import ModelCaller

LIMITS: schemas.TeamLimits = {
    "calls": 4,
    "tools": 8,
    "input_chars": 24_000,
    "output_tokens": 512,
    "seconds": 60,
}


def start() -> schemas.TeamMeter:
    """独立状态只在显式选择预算策略时创建。"""
    return {
        "limits": LIMITS.copy(),
        "calls": 0,
        "tools": 0,
        "input_chars": 0,
        "tokens": 0,
        "outputs": [],
        "elapsed_ms": 0,
    }


def size(messages: Sequence[ToolChatMessage], tools: Sequence[ToolDefinition] | None) -> int:
    """连同工具清单计量序列化输入。"""
    return len(
        json.dumps(
            {"messages": messages, "tools": tools}, ensure_ascii=False, separators=(",", ":")
        )
    )


def closed(meter: schemas.TeamMeter) -> bool:
    """最后一次模型请求只用于核验，不再开启工具批次。"""
    return (
        meter["calls"] + 1 >= meter["limits"]["calls"] or meter["tools"] >= meter["limits"]["tools"]
    )


async def decide(
    meter: schemas.TeamMeter,
    caller: ModelCaller,
    settings: ModelSettings,
    messages: Sequence[ToolChatMessage],
    tools: Sequence[ToolDefinition] | None,
) -> ToolCompletion:
    """仅在配额内请求，超限时丢弃任何新动作。"""
    limits = meter["limits"]
    chars = size(messages, tools)
    remaining = limits["seconds"] - meter["elapsed_ms"] / 1000
    if (
        meter["calls"] >= limits["calls"]
        or meter["input_chars"] + chars > limits["input_chars"]
        or remaining <= 0
    ):
        meter["stop"] = "budget"
        return ToolCompletion("", "", (), None)
    meter["calls"] += 1
    meter["input_chars"] += chars
    started = time.monotonic()
    try:
        async with asyncio.timeout(remaining):
            reply = await caller(
                replace(settings, max_output_tokens=limits["output_tokens"]), messages, tools=tools
            )
    except TimeoutError:
        meter["stop"] = "timeout"
        reply = ToolCompletion("", "", (), None)
    finally:
        meter["elapsed_ms"] += round((time.monotonic() - started) * 1000)
    usage = reply.usage
    meter["outputs"].append(usage["completion_tokens"] if usage else None)
    meter["tokens"] = (
        meter["tokens"] + usage["total_tokens"] if usage and meter["tokens"] is not None else None
    )
    if (usage and usage["completion_tokens"] > limits["output_tokens"]) or (
        reply.tool_calls
        and (
            meter["calls"] >= limits["calls"]
            or meter["tools"] + len(reply.tool_calls) > limits["tools"]
        )
    ):
        meter["stop"] = "budget"
        return ToolCompletion("", "", (), usage)
    return reply
