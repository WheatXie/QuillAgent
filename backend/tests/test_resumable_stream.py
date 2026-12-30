"""本机 SSE 断线与只读重订阅，真实 ASGI、临时迁移库和离线模型。"""

import asyncio
from contextlib import suppress
from pathlib import Path

import httpx
import pytest
from sqlalchemy import update
from starlette.types import Message, Receive, Scope, Send
from test_agent_approval_stream import (
    _parse_sse_text,
    _patch_agent_model,
    _setup_env,
    _wait_for_pending_approval,
    _write_note_model,
)
from test_run_traces import _client
from test_steering import DONE, FIRST, FORM, NOTE_FORM, _Provider

from quill_agent import main
from quill_agent.agent import replay, service, trace_store
from quill_agent.db import engine
from quill_agent.db.models import File
from quill_agent.main import app


@pytest.mark.parametrize("resumable", [False, True])
@pytest.mark.parametrize("activity", [False, True])
def test_failed_commit_never_publishes_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resumable: bool, activity: bool
) -> None:
    """终态写入失败时不先下发最终正文，也不返回成功。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _Provider(monkeypatch, answer=DONE)
    model.release.set()

    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with env.engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TRIGGER fail_final BEFORE INSERT ON messages WHEN NEW.role='assistant' "
                "BEGIN SELECT RAISE(ABORT, 'PRIVATE_COMMIT_FAILURE'); END"
            )
        async with _client() as client:
            response = await client.post(
                session + "/turns/stream",
                params={"resumable": resumable, "activity": activity},
                json=FORM,
            )
            events = _parse_sse_text(response.text)
            assert [e["type"] for e in events if e["type"] != "trace"] == ["error"]
            assert "PRIVATE_COMMIT_FAILURE" not in response.text
            assert len((await client.get(session + "/paused")).json()) == 1
            async with env.session_factory() as db:
                assert not await service.list_messages(db, env.session_id)
            if resumable:
                run = response.headers["X-Run-ID"]
                assert (await client.get(session + f"/runs/{run}/events")).text == response.text
                assert len(model.seen) == 1
        await env.engine.dispose()

    asyncio.run(scenario())


def test_replay_reads_only_unseen_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GET 重复读取同一段，不重做研究；题目、工具信息与旧协议不混入游标。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _Provider(monkeypatch)
    model.release.set()
    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            response = await client.post(
                session + "/turns/stream?resumable=true&trace=true", json=FORM
            )
            run = response.headers["X-Run-ID"]
            events = _parse_sse_text(response.text)
            assert events[0]["run"]["run_id"] == run
            ids = [s[4:] for s in response.text.splitlines() if s.startswith("id: ")]
            assert ids == [f"{run}:{i + 1}" for i in range(len(events))]
            assert events[-1]["type"] == "done"
            path = session + f"/runs/{run}/events"
            first = await client.get(path, headers={"Last-Event-ID": ids[-3]})
            second = await client.get(path, params={"cursor": ids[-3]})
            assert first.text == second.text
            assert _parse_sse_text(first.text) == events[-2:]
            assert (await client.get(path, params={"cursor": ids[-1]})).text == ""
            assert len(model.seen) == 2
        await env.engine.dispose()

    asyncio.run(scenario())


def test_completed_approval_is_not_a_replayable_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一次显式批准执行一次写入，回放保留结果，绝不再次显示旧授权。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _write_note_model())
    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(session + "/turns/stream?resumable=true", json=NOTE_FORM)
            )
            approval = await _wait_for_pending_approval(env.session_id)
            path = session + f"/approvals/{approval}"
            assert (await client.post(path, json={"approved": True})).is_success
            response = await task
            run = response.headers["X-Run-ID"]
            replayed = _parse_sse_text((await client.get(session + f"/runs/{run}/events")).text)
            assert "approval_required" not in [e["type"] for e in replayed]
            assert replayed[-1]["type"] == "done"
            assert (await client.post(path, json={"approved": True})).status_code == 404
            assert len(list(env.projects_dir.rglob("*.md"))) == 1
        await env.engine.dispose()

    asyncio.run(scenario())


async def _disconnect(task: asyncio.Task[object]) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


def test_disconnect_keeps_steering_and_heartbeat_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """客户端断开后原研究仍接收用户指令，GET 接回实时进展，注释心跳不占序号。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _Provider(monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    assert 10 <= replay.HEARTBEAT <= 20
    monkeypatch.setattr(replay, "HEARTBEAT", 0.005)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(session + "/turns/stream?resumable=true", json=FORM)
            )
            await model.first.wait()
            run = (await client.get(session + "/runs")).json()[0]["run_id"]
            await _disconnect(task)
            path = session + f"/runs/{run}"
            assert (await client.post(path + "/steer", json=FIRST)).is_success
            waiting = asyncio.create_task(
                client.get(path + "/events", params={"cursor": run + ":1"})
            )
            await asyncio.sleep(0.04)
            model.release.set()
            response = await waiting
            assert ": ping\n\n" in response.text
            events = _parse_sse_text(response.text)
            assert events[-1]["type"] == "done"
            assert [e["status"] for e in events if e["type"] == "steering"] == [
                "received",
                "applied",
            ]
            assert FIRST["content"] not in response.text
            assert len(model.seen) == 2 and model.seen[1][-1]["content"] == FIRST["content"]
            assert response.text.count("id: ") == len(events)
        await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("expired", [True, False])
@pytest.mark.parametrize("activity", [False, True])
def test_cancel_or_replace_while_awaiting_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expired: bool, activity: bool
) -> None:
    """换版的审批卡和取消后的授权不能通过重连继续执行。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _write_note_model())
    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(
                    session + "/turns/stream",
                    params={"activity": activity, "resumable": True},
                    json=NOTE_FORM,
                )
            )
            approval = await _wait_for_pending_approval(env.session_id)
            run = (await client.get(session + "/runs")).json()[0]["run_id"]
            await _disconnect(task)
            path = session + f"/runs/{run}"
            decide = session + f"/approvals/{approval}"
            if expired:
                async with env.session_factory.begin() as db:
                    await db.execute(
                        update(File).where(File.id == env.file_a_id).values(parse_revision=7)
                    )
                response = await client.get(path + "/events")
                assert _parse_sse_text(response.text)[-1]["reason"] == "approval_expired"
                assert approval not in response.text
                assert (await client.post(decide, json={"approved": True})).status_code == 409
            assert (await client.post(path + "/cancel")).is_success
            response = await client.get(path + "/events")
            assert "approval_required" not in response.text
            assert not any(e["type"] in {"done", "text"} for e in _parse_sse_text(response.text))
            assert _parse_sse_text(response.text)[-1]["run"]["reason"] == "cancelled"
            assert not (await client.post(decide, json={"approved": True})).is_success
            assert not list(env.projects_dir.rglob("*.md"))
        await env.engine.dispose()

    asyncio.run(scenario())


def _set_limits(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    if kind == "overwritten":
        monkeypatch.setattr(replay, "MAX_EVENTS", 3)
    if kind == "bytes":
        monkeypatch.setattr(replay, "MAX_BYTES", 100)
    if kind == "expired":
        monkeypatch.setattr(replay, "RETAIN", 0.02)


@pytest.mark.parametrize(
    "kind",
    ["overwritten", "bytes", "expired", "wrong_cursor", "future", "other_session", "unknown"],
)
def test_invalid_boundaries_never_restart_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """环上限、超时过期、错轮与错误游标均明确报告核对边界。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _Provider(monkeypatch, answer=DONE)
    model.release.set()
    session = f"/api/sessions/{env.session_id}"
    _set_limits(monkeypatch, kind)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            response = await client.post(session + "/turns/stream?resumable=true", json=FORM)
            run = response.headers["X-Run-ID"]
            path = session + f"/runs/{run}/events"
            while (await client.get(session + "/runs")).json()[0]["status"] == "running":  # noqa: ASYNC110 客户端只能轮询运行状态，不能读取后台事件
                await asyncio.sleep(0.005)
            if kind == "expired":
                await asyncio.sleep(0.05)
            if kind == "other_session":
                path = path.replace(env.session_id, "other")
            if kind == "unknown":
                path = path.replace(run, "0" * 12)
            cursor = {"wrong_cursor": "bad:1", "future": run + ":9999"}.get(kind, "0")
            restored = await client.get(path, params={"cursor": cursor})
            [boundary] = _parse_sse_text(restored.text)
            assert boundary["type"] == "stream_invalid"
            assert boundary["status"] == (
                "unknown" if kind in {"other_session", "unknown"} else "completed"
            )
            if kind in {"wrong_cursor", "future"}:
                assert boundary["reason"] == "invalid_cursor"
            assert len(model.seen) == 1
        await env.engine.dispose()

    asyncio.run(scenario())


def test_interrupted_snapshot_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模拟旧进程只写下进行中的模型节点。诊断可查，业务事件不可恢复。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _Provider(monkeypatch, answer=DONE)
    model.release.set()
    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with _client() as client:
            response = await client.post(session + "/turns/stream?trace=true", json=FORM)
            events = _parse_sse_text(response.text)
            model_event = next(e for e in events if e["node"]["kind"] == "model")
            run = model_event["run"]
            await trace_store.save(
                env.session_factory,
                run,
                [events[0]["node"], model_event["node"]],
                prune=False,
                active=(),
            )
            response = await client.get(session + "/runs/" + run["run_id"] + "/events")
            [boundary] = _parse_sse_text(response.text)
            assert boundary["type"] == "stream_invalid"
            assert (boundary["reason"], boundary["status"], boundary["node"]) == (
                "restart",
                "interrupted",
                "model",
            )
            assert len(model.seen) == 1
        await env.engine.dispose()

    asyncio.run(scenario())


def test_active_limits_and_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """并发生产与订阅都有硬上限。读者离开不停止任务，生产结束后可再开一轮。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _Provider(monkeypatch, answer=DONE)
    session = f"/api/sessions/{env.session_id}"
    monkeypatch.setattr(replay, "MAX_ACTIVE", 1)
    monkeypatch.setattr(replay, "MAX_READERS", 1)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            url = session + "/turns/stream?resumable=true"
            task = asyncio.create_task(client.post(url, json=FORM))
            await model.first.wait()
            run = (await client.get(session + "/runs")).json()[0]["run_id"]
            path = session + f"/runs/{run}/events"
            assert (await client.get(path)).status_code == 409
            assert (await client.post(url, json=FORM)).status_code == 409
            await _disconnect(task)
            model.release.set()
            assert _parse_sse_text((await client.get(path)).text)[-1]["type"] == "done"
            assert (await client.post(url, json=FORM)).is_success
            assert len(model.seen) == 2
        await env.engine.dispose()

    asyncio.run(scenario())


def test_deadline_is_not_a_browser_disconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无人处理的审批到期，释放旧授权，断点可查。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _write_note_model())
    session = f"/api/sessions/{env.session_id}"
    monkeypatch.setattr(replay, "RUN_TIMEOUT", 0.25)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(session + "/turns/stream?resumable=true", json=NOTE_FORM)
            )
            approval = await _wait_for_pending_approval(env.session_id)
            response = await task
            events = _parse_sse_text(response.text)
            assert events[-1]["type"] == "error"
            assert events[-2]["run"]["reason"] == "timeout"
            assert not (
                await client.post(session + f"/approvals/{approval}", json={"approved": True})
            ).is_success
            assert not list(env.projects_dir.rglob("*.md"))
            assert len((await client.get(session + "/paused")).json()) == 1
        await env.engine.dispose()

    asyncio.run(scenario())


async def _cut_at(path: str, kind: str, *, activity: bool = False) -> str:
    """截获并完整消费指定 SSE 帧，连接随后断开。"""
    arrived = asyncio.Event()
    cursor = ""

    async def intercept(scope: Scope, receive: Receive, send: Send) -> None:
        async def forward(message: Message) -> None:
            nonlocal cursor
            await send(message)
            payload = message.get("body", b"").decode()
            if any(e["type"] == kind for e in _parse_sse_text(payload)):
                cursor = payload.splitlines()[0].removeprefix("id: ")
                arrived.set()
                await asyncio.Event().wait()

        await app(scope, receive, forward)

    transport = httpx.ASGITransport(app=intercept)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        form = NOTE_FORM if kind == "approval_required" else FORM
        task = asyncio.create_task(
            client.post(
                path + "/turns/stream", params={"activity": activity, "resumable": True}, json=form
            )
        )
        await arrived.wait()
        await _disconnect(task)
    return cursor


@pytest.mark.parametrize("activity", [False, True])
def test_disconnect_after_text_reads_committed_turn_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, activity: bool
) -> None:
    """真实响应读到 text 时消息已提交，重连只补其后步骤和唯一完成回执。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _Provider(monkeypatch, answer=DONE)
    model.release.set()
    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            cursor = await _cut_at(session, "text", activity=activity)
            async with env.session_factory() as db:
                messages = await service.list_messages(db, env.session_id)
                assert len(messages) == 2
            assert (await client.get(session + "/paused")).json() == []
            path = session + "/runs/" + cursor.split(":")[0] + "/events"
            tail = _parse_sse_text((await client.get(path, params={"cursor": cursor})).text)
            assert [e["type"] for e in tail if e["type"] != "trace"] == ["done"]
            assert tail[-1]["assistant"]["id"] == messages[-1].id
            assert len(model.seen) == 1
        await env.engine.dispose()

    asyncio.run(scenario())


def test_reconnect_after_seen_approval_rechecks_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """游标恰在审批卡之后也要发现换版，不允许沿用已展示的预览。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _write_note_model())
    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            cursor = await _cut_at(session, "approval_required")
            path = session + "/runs/" + cursor.split(":")[0]
            async with env.session_factory.begin() as db:
                await db.execute(
                    update(File).where(File.id == env.file_a_id).values(parse_revision=7)
                )
            [boundary] = _parse_sse_text(
                (await client.get(path + "/events", params={"cursor": cursor})).text
            )
            assert boundary["reason"] == "approval_expired"
            assert (await client.post(path + "/cancel")).is_success
            assert (await client.get(path + "/events")).is_success
            assert not list(env.projects_dir.rglob("*.md"))
        await env.engine.dispose()

    asyncio.run(scenario())


def test_project_delete_revokes_retained_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """临时项目经正常删除后，尚在保留期的旧 URL 不得返回答案或预览。"""
    env = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(engine, "SessionFactory", env.session_factory)
    monkeypatch.setattr(main, "TRASH_DIR", tmp_path / "trash")
    monkeypatch.setattr(main, "DERIVED_DIR", env.derived_dir)
    model = _Provider(monkeypatch, answer=DONE)
    model.release.set()
    session = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        async with _client() as client:
            response = await client.post(session + "/turns/stream?resumable=true", json=FORM)
            path = session + "/runs/" + response.headers["X-Run-ID"] + "/events"
            assert _parse_sse_text((await client.get(path)).text)[-1]["type"] == "done"
            assert (await client.delete(f"/api/projects/{env.project_id}")).is_success
            [boundary] = _parse_sse_text((await client.get(path)).text)
            assert boundary["type"] == "stream_invalid"
            assert boundary["status"] == "unknown" and boundary["node"] is None
            assert len(model.seen) == 1
        await env.engine.dispose()

    asyncio.run(scenario())
