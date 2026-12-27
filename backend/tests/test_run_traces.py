"""离线验证运行轨迹。仅使用临时 SQLite、预设模型和 ASGI 内存传输。"""

import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from test_agent_approval_stream import (
    _multitool_model,
    _parse_sse_text,
    _patch_agent_model,
    _ScriptedModel,
    _setup_env,
    _StreamEnv,
    _wait_for_pending_approval,
    _write_note_model,
)
from test_agent_stream import _fake_stream

from quill_agent.agent import service, trace_store, tracing
from quill_agent.db.models import Message, TraceRow
from quill_agent.main import app
from quill_agent.model_providers.client import (
    ProviderTimeoutError,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)

SECRET = "PRIVATE_KEY_/Users/secret/问题"
FORM = {"content": SECRET, "mode": "agent", "scope": "project"}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _count(env: _StreamEnv, model: type[Message] | type[TraceRow]) -> int | None:
    async with env.session_factory() as db:
        return await db.scalar(select(func.count()).select_from(model))


def _assert_tree(events: list[dict[str, Any]], detail: dict[str, Any]) -> None:
    assert events[0]["type"] == "trace" and events[0]["node"]["status"] == "running"
    assert events[-2]["run"]["status"] == "completed"
    assert detail["assistant_id"] == events[-1]["assistant"]["id"]
    nodes = detail["nodes"]
    assert nodes[0]["node_id"] == detail["run_id"] and nodes[0]["parent_id"] is None
    assert len([node for node in nodes if node["kind"] == "model"]) == 3
    assert all(node["ended_at"] and node["duration_ms"] >= 0 for node in nodes)
    for item in nodes:
        if item["kind"] == "tool":
            parent = next(n for n in nodes if n["node_id"] == item["parent_id"])
            assert parent["kind"] == "model" and parent["tokens"] == 30
    assert {node["name"] for node in nodes} >= {
        "prepare",
        "list_files",
        "search_project",
        "compression",
        "verification",
        "save",
    }
    updates = [event for event in events if event["type"] == "trace"]
    assert [*{event["node"]["node_id"]: event["node"] for event in updates}.values()] == nodes
    raw = json.dumps([detail, updates], ensure_ascii=False)
    for value in (
        SECRET,
        "FlashAttention",
        "证据充分",
        "模型",
        "arguments",
        "reasoning",
        "api_key",
    ):
        assert value not in raw


def test_trace_history_sse_and_remove(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 SSE 的步骤增量可无损拼回详情、旧消息关联、清理和越权隔离。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _multitool_model())
    path = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        try:
            async with _client() as client:
                assert (await client.get(path + "/runs")).json() == []
                reply = await client.post(path + "/turns/stream?trace=true", json=FORM)
                events = _parse_sse_text(reply.text)
                (run,) = (await client.get(path + "/runs")).json()
                assert "nodes" not in run and run == events[-2]["run"]
                url = path + "/runs/" + run["run_id"]
                _assert_tree(events, (await client.get(url)).json())
                other = url.replace(env.session_id, "other")
                assert (await client.get(other)).status_code == 404
                assert (await client.delete(other)).status_code == 404
                assert (await client.delete(url)).json() == {"ok": True}
                assert (await client.get(url)).status_code == 404
                assert await _count(env, Message) == 2
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("decision", ["reject", "cancel", "disconnect"])
def test_waiting_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: str) -> None:
    """审批未决时直接查详情。裁决、主动停止和中断连接均释放会话。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _write_note_model())
    path = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        try:
            async with _client() as client, asyncio.timeout(4):
                req = asyncio.create_task(client.post(path + "/turns/stream?trace=true", json=FORM))
                approval_id = await _wait_for_pending_approval(env.session_id)
                (run,) = (await client.get(path + "/runs")).json()
                url = path + "/runs/" + run["run_id"]
                pending = (await client.get(url)).json()
                waiting = pending["nodes"][-1]
                assert waiting["kind"] == "approval" and waiting["status"] == "running"
                assert waiting["name"] == "write_note" and not waiting["ended_at"]
                assert (await client.delete(url)).status_code == 409
                await _resolve(client, req, path + "/approvals/" + approval_id, url, decision)
                detail = (await client.get(url)).json()
                await _assert_stopped(env, detail, decision)
                assert (env.session_id, approval_id) not in service._PENDING_APPROVALS
                assert not service._lock_for(env.session_id).locked()
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _resolve(
    client: httpx.AsyncClient,
    req: asyncio.Task[httpx.Response],
    approval: str,
    url: str,
    choice: str,
) -> None:
    if choice == "reject":
        assert (await client.post(approval, json={"approved": False})).status_code == 200
        await req
    elif choice == "cancel":
        assert (await client.post(url + "/cancel")).status_code == 200
        await req
    else:
        req.cancel()
        with pytest.raises(asyncio.CancelledError):
            await req


async def _assert_stopped(env: _StreamEnv, detail: dict[str, Any], decision: str) -> None:
    approval = next(n for n in detail["nodes"] if n["kind"] == "approval")
    if decision == "reject":
        assert approval["status"] == "rejected" and detail["status"] == "completed"
        assert await _count(env, Message) == 2
    else:
        reason = "cancelled" if decision == "cancel" else "disconnected"
        assert detail["status"] == "paused" and detail["reason"] == reason
        assert approval["status"] == reason
        assert await _count(env, Message) == 0
        assert len(await service.pending_research(env.session_id)) == 1


def test_failed_model_and_diagnostic_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上游故障只入短码；模拟整个追踪库不可写时，普通聊天仍可正常提交。"""
    env = _setup_env(tmp_path, monkeypatch)
    path = f"/api/sessions/{env.session_id}"

    def fail(
        _messages: Sequence[ToolChatMessage], _tools: Sequence[ToolDefinition] | None
    ) -> ToolCompletion:
        raise ProviderTimeoutError(SECRET)

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise OSError(SECRET)

    async def scenario() -> None:
        try:
            async with _client() as client:
                _patch_agent_model(monkeypatch, _ScriptedModel([fail]))
                events = _parse_sse_text(
                    (await client.post(path + "/turns/stream", json=FORM)).text
                )
                assert [event["type"] for event in events] == ["error"]
                (run,) = (await client.get(path + "/runs")).json()
                detail = (await client.get(path + "/runs/" + run["run_id"])).json()
                assert detail["status"] == "failed" and detail["reason"] == "provider_timeout"
                assert detail["nodes"][-1]["status"] == "failed"
                assert SECRET not in json.dumps(detail, ensure_ascii=False)
                monkeypatch.setattr(trace_store, "save", broken)
                monkeypatch.setattr(
                    service, "stream_complete", _fake_stream([{"type": "text", "delta": SECRET}])
                )
                reply = await client.post(
                    path + "/turns/stream?trace=true", json={"content": SECRET}
                )
                assert _parse_sse_text(reply.text)[-1]["type"] == "done"
                assert await _count(env, Message) == 2
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _child(name: str) -> None:
    async with tracing.span("agent", name), tracing.span("model"):
        await asyncio.sleep(0)


async def _children() -> AsyncGenerator[tracing.Event]:
    await asyncio.gather(_child("evidence_scout"), _child("claim_reviewer"))
    for _ in range(12):
        async with tracing.span("tool", SECRET) as step:
            step.reason = SECRET
    yield {"type": "error", "message": SECRET}


def test_bounds_recovery_and_concurrent_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """缩小上限，模拟没有终态的快照，确认并行助手不会串父节点。"""
    env = _setup_env(tmp_path, monkeypatch)
    factory, sid = env.session_factory, env.session_id
    monkeypatch.setattr(trace_store, "SESSION_LIMIT", 2)
    monkeypatch.setattr(trace_store, "NODE_LIMIT", 7)

    async def scenario() -> None:
        try:
            for _ in range(3):
                events = [
                    e async for e in tracing.observe(factory, sid, "agent", _children(), True)
                ]
            assert await _count(env, TraceRow) == 2
            run = (await tracing.list_runs(factory, sid))[0]
            detail = await tracing.get_run(factory, sid, run["run_id"])
            nodes = detail["nodes"]
            assert detail["truncated"] and len(nodes) == 7
            assert SECRET not in json.dumps(detail, ensure_ascii=False)
            agents = {n["node_id"] for n in nodes if n["kind"] == "agent"}
            assert {n["parent_id"] for n in nodes if n["kind"] == "model"} == agents
            assert len(agents) == 2
            await _recover_snapshot(env, events)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _recover_snapshot(env: _StreamEnv, events: list[dict[str, Any]]) -> None:
    run = events[2]["run"]
    nodes = [item["node"] for item in events[:3]]
    await trace_store.save(env.session_factory, run, nodes, prune=False, active=())
    restored = await tracing.get_run(env.session_factory, env.session_id, run["run_id"])
    assert restored["status"] == "interrupted" and restored["reason"] == "restart"
    assert all(step["status"] == "interrupted" and step["ended_at"] for step in restored["nodes"])
