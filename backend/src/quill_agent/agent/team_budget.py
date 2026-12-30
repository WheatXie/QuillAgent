"""按实际派发预扣调用与字符，未知 token 不推算。每个图节点回写可恢复的计数。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from quill_agent import schemas
from quill_agent.model_providers.client import (
    ProviderTimeoutError,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

if TYPE_CHECKING:
    from quill_agent.agent.graph import ModelCaller

_MIN_CALLS = 2 + 2
_MIN_TOOLS = 2 * 2 + 2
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
        or "stop" in meter
    ):
        meter.setdefault("stop", "timeout" if remaining <= 0 else "budget")
        return ToolCompletion("", "", (), None)
    meter["calls"] += 1
    meter["input_chars"] += chars
    started = time.monotonic()
    try:
        async with asyncio.timeout(remaining):
            reply = await caller(
                replace(settings, max_output_tokens=limits["output_tokens"]), messages, tools=tools
            )
    except (TimeoutError, ProviderTimeoutError):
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


def allocate(meter: schemas.TeamMeter, timeout: float, parent_chars: int) -> schemas.TeamLimits:
    """固定两支，一支一请求、至多两工具。至少为主助手保留两请求、两工具及一半时间。"""
    limits = meter["limits"]
    remaining = limits["seconds"] - meter["elapsed_ms"] / 1000
    left = limits["input_chars"] - meter["input_chars"]
    # 留出一次完整主图请求和有界协作材料（四条短摘录及标签）。
    chars = min(left // 6, (left - parent_chars - 3_000) // 2)
    enough = (
        limits["calls"] - meter["calls"] >= _MIN_CALLS
        and limits["tools"] - meter["tools"] >= _MIN_TOOLS
        and remaining > 0
        and chars > 0
    )
    return {
        "calls": int(enough),
        "tools": 2,
        "seconds": min(timeout, max(0, remaining / 4)),
        "input_chars": max(0, chars),
        "output_tokens": limits["output_tokens"],
    }


def combine(
    meter: schemas.TeamMeter, branches: list[schemas.BranchReport], elapsed: float
) -> schemas.TeamMeter:
    """并行分支的墙钟时间只算一次。"""
    total: schemas.TeamMeter = {**meter, "outputs": list(meter["outputs"])}
    for branch in branches:
        item = branch["meter"]
        total["calls"] += item["calls"]
        total["tools"] += item["tools"]
        total["input_chars"] += item["input_chars"]
        total["outputs"].extend(item["outputs"])
        total["tokens"] = (
            total["tokens"] + item["tokens"]
            if total["tokens"] is not None and item["tokens"] is not None
            else None
        )
    total["elapsed_ms"] += round(elapsed * 1000)
    return total
