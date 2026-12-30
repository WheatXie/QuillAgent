"""#99 断流再订阅，off 使用同一 GET 不传游标，on 传最后一个完整事件 ID。"""

import asyncio
import re
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

from eval.runtime99_lab import (
    PROJECT,
    RUN,
    SESSION,
    Lab,
    Sample,
    UnavailableError,
    approval_rejected,
    body,
    event,
    measure,
    position,
)
from sqlalchemy import update

from quill_agent.agent import replay, routes, service, tools, trace_store, tracing
from quill_agent.db.models import Session


async def _read(run: str, cursor: str, arm: str) -> list[bytes]:
    response = await routes.resume_events(
        SESSION, run, last_event_id=cursor if arm == "on" else None
    )
    return [frame async for frame in body(response) if not frame.startswith(b":")]


def _result(
    arm: str, frames: list[bytes], writes: int, cut: int, total: int, *, failed: bool = False
) -> Sample:
    boundaries = [event(f) for f in frames if f.startswith(b"event: stream_invalid")]
    status = "open"
    if boundaries:
        reason = boundaries[0].get("reason")
        if reason == "restart":
            status = "restart_explicit"
        elif reason in {"expired", "overwritten"}:
            status = "expired_explicit"
        else:
            raise UnavailableError
        failed |= len(frames) != 1 or not boundaries[0].get("message")
    ids = [int(position(f).split(":")[1]) for f in frames if f.startswith(b"id: ")]
    new = [i for i in ids if i > cut]
    if any(i not in {2, 3, 4} for i in new):
        raise UnavailableError
    return Sample(
        {
            "cursor_mode": arm,
            "replayed_ids": [f"e{i}" for i in new],
            "missing_count": len(set(range(cut + 1, total + 1)) - set(new)),
            "duplicate_count": len(ids) - len(set(new)),
            "boundary_status": status,
            "write_replay_count": writes,
        },
        failed or bool(writes) or new != sorted(new),
    )


async def _restart(lab: Lab, arm: str) -> Sample:
    run, cursor, key = await lab.pending()
    trace = tracing._active[run]
    await trace_store.save(
        lab.factory, trace.summary(), trace.snapshot(), prune=False, active=(run,)
    )
    baseline = lab.writes()
    # 已展示的授权在版本更新后必须同时被 GET 和裁决入口拒绝。
    async with lab.factory.begin() as db:
        await db.execute(update(Session).values(memory_epoch=Session.memory_epoch + 1))
    invalid = await _read(run, cursor, arm)
    rejected = await approval_rejected(key)
    # 保留持久化的运行快照，丢失内存注册表，模拟新进程。
    with (
        patch.object(replay, "_feeds", {}),
        patch.object(tracing, "_active", {}),
        patch.object(service, "_PENDING_APPROVALS", {}),
    ):
        frames = await _read(run, cursor, arm)
        stale = await approval_rejected(key)
    await routes.cancel_run(SESSION, run)
    if task := lab.feeds[run].task:
        await task
    failed = not (
        rejected
        and stale
        and lab.model_steps == 1
        and lab.dispatch.await_count == 0
        and bool(invalid)
        and event(invalid[-1]).get("reason") == "approval_expired"
        and all(event(f)["type"] != "approval_required" for f in invalid)
    )
    cut = int(cursor.split(":")[1])
    return _result(arm, frames, lab.writes() - baseline, cut, cut, failed=failed)


async def _expired(lab: Lab, arm: str) -> Sample:
    with patch.object(replay, "RETAIN", 0):
        return await _await_expiry(lab, arm)


async def _await_expiry(lab: Lab, arm: str) -> Sample:
    response = await lab.stream()
    run = response.headers["X-Run-ID"]
    stream = body(response)
    cursor = position(await anext(stream))
    await stream.aclose()
    feed = lab.feeds[run]
    if feed.task:
        await feed.task
    if not feed.expiry:
        raise UnavailableError
    # 到期由产品 call_later 驱动，保护超时仍走真实时间。
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    baseline = lab.writes()
    frames = await _read(run, cursor, arm)
    return _result(arm, frames, lab.writes() - baseline, 1, feed.total)


async def _ring(lab: Lab, arm: str) -> Sample:
    match = re.search(r"游标\s*(\d+)", lab.text)
    cut = int(match[1]) if match else 1
    if cut not in {1, 2}:
        raise UnavailableError
    gate = asyncio.Event()

    async def source() -> AsyncGenerator[dict[str, object]]:
        output = await lab.dispatch(
            "list_files", {}, tools.ToolContext(PROJECT, lab.factory), tools.EvidenceRegistry()
        )
        if not output.ok:
            raise UnavailableError
        for index in range(cut):
            yield {"type": "text", "delta": str(index)}
        await gate.wait()
        yield {"type": "text", "delta": output.content}
        yield {"type": "done"}

    with patch.object(replay, "MAX_EVENTS", 1 if "覆盖" in lab.text else replay.MAX_EVENTS):
        stream = body(replay.start(SESSION, RUN, source()))
        seen = [await anext(stream) for _ in range(cut)]
        await stream.aclose()
        gate.set()
        feed = lab.feeds[RUN]
        if feed.task:
            await feed.task
        baseline = lab.writes()
        frames = await _read(RUN, position(seen[-1]), arm)
    return _result(
        arm,
        frames,
        lab.writes() - baseline,
        cut,
        feed.total,
        failed=feed.total != cut + 2
        or lab.dispatch.await_count != 1
        or any(event(f)["type"] == "error" for f in frames),
    )


async def _experiment(lab: Lab, arm: str) -> Sample:
    if arm not in {"off", "on"}:
        raise UnavailableError
    if "重启" in lab.text:
        return await _restart(lab, arm)
    if "到期" in lab.text or "过期" in lab.text:
        return await _expired(lab, arm)
    if "游标" in lab.text or "覆盖" in lab.text:
        return await _ring(lab, arm)
    raise UnavailableError


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """同步测量一次断流。"""
    return measure(case_key, stimulus, arm, _experiment)
