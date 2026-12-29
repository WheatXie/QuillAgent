"""#99 短事件源 + 产品 SSE 读取器，推进事件循环时钟一次。"""

import asyncio
import json
from collections.abc import AsyncGenerator
from difflib import SequenceMatcher
from typing import Any
from unittest.mock import patch

from eval.runtime99_lab import (
    RUN,
    SESSION,
    Lab,
    Sample,
    UnavailableError,
    body,
    event,
    measure,
    position,
)

from quill_agent.agent import replay, routes

_INTERVAL = replay.HEARTBEAT


def _changes(reference: list[bytes], frames: list[bytes]) -> int:
    actual = [
        f.split(b"data: ", 1)[-1].removesuffix(b"\n\n") for f in frames if not f.startswith(b":")
    ]
    return sum(
        max(b - a, d - c)
        for tag, a, b, c, d in SequenceMatcher(None, reference, actual).get_opcodes()
        if tag != "equal"
    )


async def _advance(reader: AsyncGenerator[bytes]) -> bytes | None:
    # 在静默等待注册后移过一个生产心跳间隔，不改变生产者的时限。
    loop = asyncio.get_running_loop()
    read = asyncio.create_task(anext(reader, None))
    await asyncio.sleep(0)
    with patch.object(loop, "time", return_value=loop.time() + _INTERVAL + 0.01):
        for _ in range(3):
            await asyncio.sleep(0)
    if read.done():
        return read.result()
    read.cancel()
    await asyncio.gather(read, return_exceptions=True)
    return None


async def _experiment(lab: Lab, arm: str) -> Sample:
    if arm not in {"off", "on"} or not any(s in lab.text for s in ("静默", "JSON", "断开", "终态")):
        raise UnavailableError
    gate = asyncio.Event()
    reference: list[bytes] = []

    async def source() -> AsyncGenerator[dict[str, object]]:
        for item in ({"type": "text", "delta": "甲\nβ"}, {"type": "done"}):
            if item["type"] == "done":
                await gate.wait()
            reference.append(json.dumps(item, ensure_ascii=False).encode())
            yield dict(item)

    reader = body(replay.start(SESSION, RUN, source()))
    feed = lab.feeds[RUN]
    frames = [await anext(reader)]
    cursor = position(frames[0])
    if "断开" in lab.text:
        await reader.aclose()
        reader = body(await routes.resume_events(SESSION, RUN, cursor))
    terminal = "终态" in lab.text
    if terminal:
        gate.set()
        frames.append(await anext(reader))
    with patch.object(replay, "HEARTBEAT", replay.HEARTBEAT if arm == "on" else float("inf")):
        extra = await _advance(reader)
    if extra:
        frames.append(extra)
    await reader.aclose()
    if feed.task is None:
        raise UnavailableError
    cancelled = feed.task.cancelled() or bool(feed.task.cancelling())
    if feed.finished and any(event(f)["type"] == "done" for f in frames if not f.startswith(b":")):
        state = "done"
    elif not feed.finished and not feed.task.done():
        state = "running"
    else:
        raise UnavailableError

    # The live state above is sampled before releasing the business fixture's done event.
    gate.set()
    await feed.task
    if not terminal:
        tail = await routes.resume_events(SESSION, RUN, cursor)
        frames.extend([f async for f in body(tail)])
    if not feed.finished or not feed.task.done() or feed.task.cancelled():
        raise UnavailableError
    cleanup_state = "done"
    changes = _changes(reference, frames)
    pings = frames.count(b": ping\n\n")
    return Sample(
        {
            "heartbeat_mode": arm,
            "heartbeat_count": pings,
            "business_json_changes": changes,
            "cancelled": cancelled,
            "terminal_state": state,
            "cleanup_state": cleanup_state,
        },
        bool(changes or cancelled or bool(pings) != (arm == "on" and not terminal)),
    )


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """同步测量一次固定时钟窗。"""
    return measure(case_key, stimulus, arm, _experiment)
