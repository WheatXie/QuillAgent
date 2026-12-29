"""#99 提交顺序。old 只恢复 63ae874^1 的 text → _write_turn → done，其他路径共用。"""

from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

from eval.runtime99_lab import (
    QUESTION,
    SESSION,
    Lab,
    Sample,
    UnavailableError,
    approval_rejected,
    body,
    event,
    measure,
)
from sqlalchemy import event as database_event
from sqlalchemy import select

from quill_agent.agent import pauses, routes, service
from quill_agent.db.models import Message, ResearchPause, Session


async def _snapshot(lab: Lab) -> tuple[list[str], list[str]]:
    async with lab.factory() as db:
        return list(await db.scalars(select(Message.role).order_by(Message.created_at))), list(
            await db.scalars(select(ResearchPause.id))
        )


async def _cancel(lab: Lab, arm: str, at_text: list) -> Sample:
    run, cursor, key = await lab.pending()
    await routes.cancel_run(SESSION, run)
    baseline = lab.writes()
    rejected = await approval_rejected(key)
    response = await routes.resume_events(SESSION, run, cursor)
    frames = [event(frame) async for frame in body(response) if not frame.startswith(b":")]
    detail = await routes.get_run(SESSION, run)
    roles, _ = await _snapshot(lab)
    stopped = detail["reason"] == "cancelled"
    kinds = [f["type"] for f in frames if f["type"] in {"text", "done", "error"}]
    if kinds == ["text", "done"]:
        kind = "text_done"
    elif kinds and kinds[-1] == "error":
        kind = "error"
    elif stopped and not kinds:
        kind = "cancelled"
    else:
        raise UnavailableError
    resumed = lab.writes() - baseline
    return Sample(
        {
            "commit_mode": arm,
            "persisted_before_final": at_text == [(["user", "assistant"], [])],
            "final_kind": kind,
            "write_count": roles.count("assistant"),
            "resume_write_count": resumed,
            "cancelled": stopped,
        },
        bool(
            not rejected
            or roles
            or kinds
            or resumed
            or not stopped
            or lab.dispatch.await_count
            or lab.model_steps != 1
        ),
    )


async def _seed(lab: Lab) -> str:
    async with lab.factory() as db:
        session = await db.get(Session, SESSION)
        if not session:
            raise UnavailableError
        scope = await pauses.begin(db, session, QUESTION, None, pauses.Continuation("balanced"))
        if not scope.pause:
            raise UnavailableError
        return scope.pause.id


async def _commit(lab: Lab, arm: str, at_text: list) -> Sample:
    resume_id = await _seed(lab) if "断点" in lab.text else None
    failure = "失败" in lab.text
    aborted = False
    if failure:

        @database_event.listens_for(lab.engine.sync_engine, "handle_error")
        def record(context):
            nonlocal aborted
            aborted |= (
                getattr(context.original_exception, "sqlite_errorname", None)
                == "SQLITE_CONSTRAINT_TRIGGER"
            )

        async with lab.engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TRIGGER block_insert BEFORE INSERT ON messages WHEN NEW.role='assistant' BEGIN SELECT RAISE(ABORT,'fixture'); END"
            )
    response = await lab.stream(resume_id)
    frames = [event(frame) async for frame in body(response) if not frame.startswith(b":")]
    kinds = [f["type"] for f in frames if f["type"] in {"text", "done", "error"}]
    roles, remaining = await _snapshot(lab)
    if not kinds or lab.commit.await_args is None:
        raise UnavailableError
    baseline = lab.writes()
    replayed = await routes.resume_events(SESSION, response.headers["X-Run-ID"])
    tail = [event(frame) async for frame in body(replayed) if not frame.startswith(b":")]
    resumed = lab.writes() - baseline
    written = (["user", "assistant"], [])
    if kinds == ["text", "done"]:
        kind = "text_done"
        failed = (roles, remaining) != written or failure
    elif kinds[-1] == "error":
        kind = "error"
        failed = bool(
            not aborted
            or roles
            or remaining != [lab.commit.await_args.kwargs["pause_id"]]
            or kinds != ["error"]
        )
    else:
        raise UnavailableError
    if resume_id and (
        resume_id in remaining or lab.commit.await_args.kwargs["pause_id"] == resume_id
    ):
        failed = True
    return Sample(
        {
            "commit_mode": arm,
            "persisted_before_final": at_text == [written],
            "final_kind": kind,
            "write_count": roles.count("assistant"),
            "cancelled": any(f.get("run", {}).get("reason") == "cancelled" for f in frames),
            "resume_write_count": resumed,
        },
        failed
        or bool(resumed)
        or frames != tail
        or lab.commit.await_count != 1
        or lab.model_steps != 1
        or bool(lab.dispatch.await_count),
    )


async def _experiment(lab: Lab, arm: str) -> Sample:
    if arm not in {"old", "atomic"}:
        raise UnavailableError
    original = service._emit_agent_final
    at_text = []

    async def observe(session_id, content, ctx, final) -> AsyncGenerator[dict[str, object]]:
        if arm == "old":
            at_text.append(await _snapshot(lab))
            yield {"type": "text", "delta": final["answer"]}
        async for item in original(session_id, content, ctx, final):
            if item["type"] == "text":
                if arm == "old":
                    continue
                at_text.append(await _snapshot(lab))
            yield item

    with patch.object(service, "_emit_agent_final", observe):
        if "停止" in lab.text:
            return await _cancel(lab, arm, at_text)
        if any(token in lab.text for token in ("写库", "写入", "断点")):
            return await _commit(lab, arm, at_text)
    raise UnavailableError


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """同步测量单次终态。"""
    return measure(case_key, stimulus, arm, _experiment)
