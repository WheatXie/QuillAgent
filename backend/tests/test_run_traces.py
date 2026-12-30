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
    SETTINGS,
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

from quill_agent.agent import graph, numeric_evidence, service, team_budget, trace_store, tracing
from quill_agent.agent.tools import EvidenceRegistry
from quill_agent.db.models import Message, TraceRow
from quill_agent.main import app
from quill_agent.model_providers.client import (
    ProviderTimeoutError,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)

SECRET = "PRIVATE_KEY_/Users/secret/问题"
NOTE_MARKER = "PRIVATE_NOTE_MARKER"
FORM = {"content": SECRET, "mode": "agent", "scope": "project"}


@pytest.mark.parametrize(
    ("payload", "expected", "unknown"),
    [
        ({"answer": SECRET, "evidence_insufficient": True}, "insufficient_evidence", 0),
        ({"answer": ""}, "empty_answer", 0),
        ({"answer": SECRET}, "missing_citation", 0),
        ({"answer": SECRET, "citations": [SECRET, SECRET]}, "unknown_citation", 1),
        ({"answer": SECRET + " [E1]"}, "missing_locator", 0),
    ],
)
def test_citation_failure_distinctions(
    payload: dict[str, Any], expected: str, unknown: int
) -> None:
    """拒答和异常都不能自动补引。统计只留数量，不复述任意未知编号。"""
    registry = EvidenceRegistry()
    registry.register(file_id=SECRET, file_name=SECRET, parse_revision=1, source_locators=[])
    step = tracing.Step()
    answer, refs, _ = graph._verify_final_answer(
        json.dumps(payload), registry, [], notes="[]", step=step
    )
    assert answer in (graph.NO_EVIDENCE_REPLY, graph.UNVERIFIED_REPLY) and not refs
    assert step.reason == expected and step.citations
    assert step.citations["unknown"] == unknown and step.citations["retained"] == 0
    assert SECRET not in json.dumps(step.citations, ensure_ascii=False)


def test_quantity_locator_and_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """对照完整定位文字而非前 160 字。附加核对失败时完全保留原回答和引文。"""
    registry = EvidenceRegistry()
    for i, quote in enumerate(("x " * 160 + "6123.47 ms", "7213.16 ms")):
        registry.register(
            file_id=SECRET,
            file_name=SECRET,
            parse_revision=1,
            source_locators=[
                {
                    "file_id": SECRET,
                    "file_hash": SECRET,
                    "block_id": str(i),
                    "parse_revision": 1,
                    "page": 1,
                    "line_start": None,
                    "line_end": None,
                    "quote": quote,
                }
            ],
        )
    text = "A 耗时 6123.47 ms [E1]。B 耗时 8920.41 ms [E2]。"
    step = tracing.Step()
    baseline = graph._verify_final_answer(text, registry, [])
    assert graph._verify_final_answer(text, registry, [], step=step) == baseline
    assert baseline[0] == text and step.status == "completed" and not step.reason
    assert step.citations and step.citations["quantities"] == {
        "checked": 2,
        "missing": 1,
        "sources": [2],
    }
    clean = tracing._safe_counts(step.citations, quantities=False)
    assert clean and "quantities" not in clean
    extra: Any = {**step.citations["quantities"], "value": SECRET}
    assert tracing._safe_counts({**step.citations, "quantities": extra}, quantities=True) == clean
    assert not tracing._safe_quantities({"checked": 1, "missing": 1, "sources": [3]}, 2)

    def fail(*_args: object) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(numeric_evidence, "summarize", fail)
    fallback = tracing.Step()
    assert graph._verify_final_answer(text, registry, [], step=fallback) == baseline
    assert fallback.citations == clean and fallback.status == "completed"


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
    check = next(n["citations"] for n in nodes if n["kind"] == "verification")
    assert check["retained"] == check["inline"] == 1
    assert not check["unknown"] and not check["team_retained"]
    assert nodes[0]["node_id"] == detail["run_id"] and nodes[0]["parent_id"] is None
    assert detail["schema_version"] == "trace.v2"
    assert detail["policy_version"] == "research.v1"
    assert detail["citation_count"] == 1
    models = [node for node in nodes if node["kind"] == "model"]
    assert [node["attempt"] for node in models] == [1, 2, 3]
    assert (models[0]["prompt_tokens"], models[0]["completion_tokens"]) == (20, 10)
    assert [node["attempt"] for node in nodes if node["kind"] == "tool"] == [1, 1]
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
    assert [e["run"]["event_count"] for e in updates] == list(range(1, len(updates) + 1))
    assert detail["event_count"] == len(updates)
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
    model = _multitool_model()
    _patch_agent_model(monkeypatch, model)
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
                detail = (await client.get(url)).json()
                _assert_tree(events, detail)
                expected = [
                    {"reason": "unknown", "candidate_count": 5, "tools": list(tools)}
                    for tools in model.offered
                ]
                _assert_routes(events, detail, (await client.get(url + "/export")).json(), expected)
                await _assert_export(client, url, run["run_id"])
                other = url.replace(env.session_id, "other")
                assert (await client.get(other)).status_code == 404
                assert (await client.get(other + "/export")).status_code == 404
                assert (await client.delete(other)).status_code == 404
                assert (await client.delete(url)).json() == {"ok": True}
                assert (await client.get(url)).status_code == 404
                assert await _count(env, Message) == 2
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _assert_routes(
    events: list[dict[str, Any]],
    detail: dict[str, Any],
    export: dict[str, Any],
    expected: list[dict[str, Any]],
) -> None:
    live = [e["node"] for e in events if e["type"] == "trace" and e["node"]["kind"] == "model"]
    assert [n.get("route") for n in live] == [r for r in expected for _ in range(2)]
    for rows in (detail["nodes"], export["spans"]):
        assert [n.get("route") for n in rows if n["kind"] == "model"] == expected
        assert all("route" not in n for n in rows if n["kind"] != "model")


def test_model_route_after_budget_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """相同请求分别开放、只读和强制收尾。预算提前拒绝的请求不得多算一次模型调用。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _ScriptedModel([ToolCompletion("完成", "", (), None)])

    async def source() -> AsyncGenerator[tracing.Event]:
        meter = team_budget.start()
        state: graph.AgentState = {"question": "请保存笔记", "turn_budget": meter}
        await graph._decide(state, SETTINGS, model, None)
        await graph._decide({**state, "question": "只读，不要保存笔记"}, SETTINGS, model, None)
        await graph._decide({**state, "force_final": True}, SETTINGS, model, None)
        meter["calls"] = meter["limits"]["calls"]
        await graph._decide(state, SETTINGS, model, None)
        yield {"type": "done", "assistant": {"refs": []}}

    async def scenario() -> None:
        try:
            factory, sid = env.session_factory, env.session_id
            events = [e async for e in tracing.observe(factory, sid, "agent", source(), True)]
            assert events[-1]["type"] == "done" and model.call_count == 3
            write, read, closed = model.offered
            assert "write_note" in write and "write_note" not in read and not closed
            async with _client() as client:
                url = f"/api/sessions/{sid}/runs/" + events[-2]["run"]["run_id"]
                detail = (await client.get(url)).raise_for_status().json()
                export = (await client.get(url + "/export")).raise_for_status().json()
            _assert_routes(
                events,
                detail,
                export,
                [
                    {"reason": "explicit", "candidate_count": 5, "tools": list(write)},
                    {"reason": "read_only", "candidate_count": 5, "tools": list(read)},
                    {"reason": "closed", "candidate_count": 0, "tools": []},
                ],
            )
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_invalid_route_discarded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """无效回执整项丢弃，不能借嵌套字段、非模型节点或诊断导出泄露数据。"""
    env = _setup_env(tmp_path, monkeypatch)
    valid = {"reason": "explicit", "candidate_count": 5, "tools": ["write_note"]}
    invalid: list[Any] = [
        valid | {"arguments": SECRET},
        valid | {"tools": ["read_file", SECRET]},
        valid | {"reason": SECRET},
        valid | {"tools": [{"name": SECRET}]},
        valid | {"candidate_count": True},
        valid | {"candidate_count": 1000},
        valid | {"tools": ["read_file", "read_file"]},
        SECRET,
    ]

    async def source() -> AsyncGenerator[tracing.Event]:
        for bad in invalid:
            async with tracing.span("model", route=bad):
                pass
        yield {"type": "done", "assistant": {"refs": []}}

    async def scenario() -> None:
        try:
            factory, sid = env.session_factory, env.session_id
            events = [e async for e in tracing.observe(factory, sid, "agent", source(), True)]
            assert events[-1]["type"] == "done" and SECRET not in str(events)
            assert all("route" not in e["node"] for e in events if e["type"] == "trace")
            run = events[-2]["run"]
            raw = await trace_store.detail(factory, sid, run["run_id"])
            for node, bad in zip(raw["nodes"], [valid, *invalid], strict=True):
                node["route"] = bad
            await trace_store.save(factory, run, raw["nodes"], prune=False, active=())
            async with _client() as client:
                url = f"/api/sessions/{sid}/runs/" + run["run_id"]
                for suffix, key in (("", "nodes"), ("/export", "spans")):
                    response = (await client.get(url + suffix)).raise_for_status()
                    assert SECRET not in response.text
                    assert all("route" not in n for n in response.json()[key])
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_quantities_in_trace_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实合成索引、研究 SSE 和 SQLite 快照一致。未出现的量值不影响消息回执。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _multitool_model()
    text = "合成耗时 7169.405 ms [E1]。"
    model._steps[-1] = ToolCompletion(text=text, reasoning=SECRET, tool_calls=(), usage=None)
    _patch_agent_model(monkeypatch, model)
    path = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        try:
            async with _client() as client:
                reply = await client.post(path + "/turns/stream?trace=true", json=FORM)
                events = _parse_sse_text(reply.text)
                assert events[-1]["type"] == "done" and text in str(events[-1]["assistant"])
                assert "quantities" not in events[-1]["assistant"]
                run_id = events[-2]["run"]["run_id"]
                detail = (await client.get(path + "/runs/" + run_id)).json()
                _assert_tree(events, detail)
                audit = next(n for n in detail["nodes"] if n["kind"] == "verification")
                assert audit["status"] == "completed" and audit["reason"] is None
                assert audit["citations"]["quantities"] == {
                    "checked": 1,
                    "missing": 1,
                    "sources": [1],
                }
                assert "7169.405" not in json.dumps(detail)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_path_in_note_request_blocks_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """原含路径样例仍须拦截，即使模型强行调用也不能产生审批或泄露输入。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _write_note_model()
    _patch_agent_model(monkeypatch, model)
    path = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        try:
            async with _client() as client, asyncio.timeout(4):
                reply = await client.post(
                    path + "/turns/stream?trace=true",
                    json={**FORM, "content": SECRET + "，保存笔记"},
                )
                events = _parse_sse_text(reply.raise_for_status().text)
                assert events[-1]["type"] == "done"
                assert model.offered and all("write_note" not in tools for tools in model.offered)
                assert not any(e["type"] == "approval_required" for e in events)
                (run,) = (await client.get(path + "/runs")).json()
                url = path + "/runs/" + run["run_id"]
                detail = (await client.get(url)).raise_for_status().json()
                export = (await client.get(url + "/export")).raise_for_status().json()
                assert not any(n["kind"] == "approval" for n in detail["nodes"])
                traces = [e for e in events if e["type"] == "trace"]
                assert SECRET not in json.dumps([traces, detail, export], ensure_ascii=False)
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
                req = asyncio.create_task(
                    client.post(
                        path + "/turns/stream?trace=true",
                        json={**FORM, "content": NOTE_MARKER + "，请保存笔记"},
                    )
                )
                approval_id = await _wait_for_pending_approval(env.session_id)
                (run,) = (await client.get(path + "/runs")).json()
                url = path + "/runs/" + run["run_id"]
                pending = (await client.get(url)).json()
                waiting = pending["nodes"][-1]
                assert waiting["kind"] == "approval" and waiting["status"] == "running"
                assert waiting["name"] == "write_note" and not waiting["ended_at"]
                snapshot = (await client.get(url + "/export")).json()
                assert not snapshot["terminal_confirmed"] and snapshot["missing_end_count"] == 0
                assert snapshot["duration_ms"] is snapshot["spans"][-1]["duration_ms"] is None
                assert (await client.delete(url)).status_code == 409
                await _resolve(client, req, path + "/approvals/" + approval_id, url, decision)
                detail = (await client.get(url)).json()
                await _assert_stopped(env, detail, decision)
                final = (await client.get(url + "/export")).raise_for_status().json()
                assert NOTE_MARKER not in json.dumps(
                    [pending, snapshot, detail, final], ensure_ascii=False
                )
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
    async with tracing.span("verification") as step:
        extra: Any = {"unrecognized": SECRET}
        step.citations = extra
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
            assert detail["dropped_count"] == events[-2]["run"]["dropped_count"] == 11
            assert detail["citation_count"] is None
            assert [n["attempt"] for n in nodes if n["kind"] == "model"] == [1, 1]
            assert SECRET not in json.dumps(detail, ensure_ascii=False)
            agents = {n["node_id"] for n in nodes if n["kind"] == "agent"}
            assert {n["parent_id"] for n in nodes if n["kind"] == "model"} == agents
            assert len(agents) == 2
            await _recover_snapshot(env, events)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _recover_snapshot(env: _StreamEnv, events: list[dict[str, Any]]) -> None:
    run = events[2]["run"].copy()
    for key in (
        "schema_version",
        "policy_version",
        "citation_count",
        "write_failures",
        "event_count",
        "dropped_count",
    ):
        run.pop(key, None)
    run["assistant_id"] = SECRET
    run["reasoning"] = SECRET
    nodes = [item["node"].copy() for item in events[:3]]
    for node in nodes:
        for key in ("attempt", "prompt_tokens", "completion_tokens"):
            node.pop(key, None)
        node["arguments"] = SECRET
        node["name"] = SECRET
    await trace_store.save(env.session_factory, run, nodes, prune=False, active=())
    restored = await tracing.get_run(env.session_factory, env.session_id, run["run_id"])
    async with _client() as client:
        url = f"/api/sessions/{env.session_id}/runs/{run['run_id']}"
        result = await client.get(url)
        assert result.status_code == 200 and SECRET not in result.text
        assert SECRET not in (await client.get(f"/api/sessions/{env.session_id}/runs")).text
        response = await client.get(url + "/export")
        assert SECRET not in response.text
        export = response.json()
        assert not export["terminal_confirmed"] and export["missing_end_count"] == 3
        assert export["duration_ms"] is export["ended_at"] is export["dropped_count"] is None
        assert (
            export["schema_version"] is export["policy_version"] is export["citation_count"] is None
        )
        assert all(n["attempt"] is n["duration_ms"] is None for n in export["spans"])
        assert all(n["citations"] is None for n in export["spans"])
        assert all("route" not in n for n in [*restored["nodes"], *export["spans"]])
    assert restored["status"] == "interrupted" and restored["reason"] == "restart"
    assert all(step["status"] == "interrupted" and step["ended_at"] for step in restored["nodes"])


async def _unfinished(cancelled: bool) -> AsyncGenerator[tracing.Event]:
    async with tracing.span("model"):
        if cancelled:
            raise asyncio.CancelledError
        try:
            yield {"type": "done", "assistant": {"id": "ok"}}
        finally:
            raise OSError(SECRET)


@pytest.mark.parametrize("cancelled", [False, True])
def test_unfinished_step_and_single_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancelled: bool
) -> None:
    """缺少步骤终态时不能补成功。回执后的清理失败也不能覆盖回执。"""
    env = _setup_env(tmp_path, monkeypatch)
    factory, sid = env.session_factory, env.session_id

    async def scenario() -> None:
        try:
            source = _unfinished(cancelled)
            events = [e async for e in tracing.observe(factory, sid, "chat", source, True)]
            assert [e["type"] for e in events if e["type"] != "trace"] == [
                "error" if cancelled else "done"
            ]
            (run,) = await tracing.list_runs(factory, sid)
            assert run["status"] == ("interrupted" if cancelled else "completed")
            detail = await tracing.get_run(factory, sid, run["run_id"])
            root, child = detail["nodes"]
            assert child["status"] == "interrupted"
            assert child["reason"] == ("producer_cancelled" if cancelled else "missing_end")
            assert SECRET not in json.dumps(events, ensure_ascii=False)
            # 兼容旧快照中只有整轮收到终态，子步骤仍停留在 running 的情况。
            child.update(status="running", reason=None, ended_at=None)
            await trace_store.save(factory, run, [root, child], prune=False, active=())
            reread = await tracing.get_run(factory, sid, run["run_id"])
            assert reread["nodes"][1]["reason"] == "missing_end"
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _slow(pulse: asyncio.Event) -> AsyncGenerator[tracing.Event]:
    async with tracing.span("model"):
        yield {"type": "text", "delta": SECRET}
        await pulse.wait()
        yield {"type": "text", "delta": SECRET}
    yield {"type": "done", "assistant": {"id": "ok"}}


def test_stalled_model_liveness_and_final_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """长等待只更新存活时间，重启耗时截至最后快照。模拟一次终态写失败。"""
    env = _setup_env(tmp_path, monkeypatch)
    factory, sid = env.session_factory, env.session_id
    saved, touched = trace_store.save, trace_store.touch
    writes: list[str] = []
    pulse = asyncio.Event()

    async def save(*args: Any, **kwargs: Any) -> None:
        status = args[1]["status"]
        writes.append(status)
        if status == "completed" and writes.count(status) == 1:
            raise OSError(SECRET)
        await saved(*args, **kwargs)

    async def touch(store: trace_store.Factory, run_id: str) -> None:
        await touched(store, run_id)
        pulse.set()

    monkeypatch.setattr(tracing, "_HEARTBEAT_SECONDS", 0.03)
    monkeypatch.setattr(trace_store, "save", save)
    monkeypatch.setattr(trace_store, "touch", touch)

    async def scenario() -> None:
        try:
            async with asyncio.timeout(4):
                async for event in tracing.observe(factory, sid, "chat", _slow(pulse), False):
                    if event["type"] == "text" and pulse.is_set():
                        await _assert_heartbeat(factory, sid)
            (run,) = await tracing.list_runs(factory, sid)
            assert run["status"] == "completed" and writes.count("completed") == 2
            assert run["write_failures"] == 1 and run["dropped_count"] == 0
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _assert_heartbeat(factory: trace_store.Factory, sid: str) -> None:
    (run,) = await tracing.list_runs(factory, sid)
    live = await tracing.get_run(factory, sid, run["run_id"])
    model = live["nodes"][-1]
    assert model["status"] == "running" and model["duration_ms"] >= 30
    # 直接读取本地快照，模拟进程重启后不再有内存对象。
    replay = await trace_store.detail(factory, sid, run["run_id"])
    assert replay["reason"] == "restart"
    assert replay["nodes"][-1]["duration_ms"] >= 30
    assert SECRET not in json.dumps(replay, ensure_ascii=False)


def test_stuck_diagnostic_cleanup_does_not_block_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模拟 SQLite 写锁，驱动收到取消仍需等锁释放才能结束清理。"""
    env = _setup_env(tmp_path, monkeypatch)
    release = asyncio.Event()

    async def blocked(*_args: Any, **_kwargs: Any) -> None:
        try:
            await release.wait()
        finally:
            await release.wait()

    async def immediate() -> AsyncGenerator[tracing.Event]:
        yield {"type": "done", "assistant": {"id": "synthetic"}}

    monkeypatch.setattr(tracing, "_SAVE_TIMEOUT", 0.03)
    monkeypatch.setattr(trace_store, "save", blocked)

    async def scenario() -> None:
        try:
            stream = tracing.observe(
                env.session_factory, env.session_id, "chat", immediate(), False
            )
            async with asyncio.timeout(1):
                assert [e["type"] async for e in stream] == ["done"]
            (run,) = await tracing.list_runs(env.session_factory, env.session_id)
            writer = tracing._active[run["run_id"]].writer
            assert run["status"] == "completed" and writer and not writer.done()
            release.set()
            await asyncio.wait_for(writer, 1)
            assert run["run_id"] not in tracing._active
        finally:
            release.set()
            await env.engine.dispose()

    asyncio.run(scenario())


async def _assert_export(client: httpx.AsyncClient, url: str, run_id: str) -> None:
    response = await client.get(url + "/export")
    assert response.status_code == 200
    result = response.json()
    assert result == (await client.get(url + "/export")).json()
    assert result["schema_version"] == "trace.v2" and result["policy_version"] == "research.v1"
    assert result["run_id"] == run_id
    assert result["purpose"] == "diagnostic" and result["replayable"] is False
    assert result["terminal_confirmed"] and result["citation_count"] == 1
    assert not result["truncated"] and result["dropped_count"] == 0
    assert result["event_count"] == len(result["spans"]) * 2
    root, *children = result["spans"]
    assert root["span_id"] == run_id and root["parent_span_id"] is None
    models = [n for n in children if n["kind"] == "model"]
    assert [n["attempt"] for n in models] == [1, 2, 3]
    assert [n["parent_span_id"] for n in children if n["kind"] == "tool"] == [
        models[0]["span_id"],
        models[1]["span_id"],
    ]
    assert models[0]["tokens"] == 30 and models[0]["duration_ms"] >= 0
    audit = next(n["citations"] for n in children if n["kind"] == "verification")
    assert audit["registered"] >= 1 and audit["locators"] >= 1
    assert audit["cited"] == audit["inline"] == audit["retained"] == 1
    assert audit["unknown"] == 0
    for word in (SECRET, "FlashAttention", "session_id", "assistant_id", "reasoning", "arguments"):
        assert word not in response.text


async def _unsafe_metadata() -> AsyncGenerator[tracing.Event]:
    injected: Any = SECRET
    async with tracing.span("model", SECRET) as model:
        usage: Any = {"total_tokens": False, "prompt_tokens": SECRET, "completion_tokens": -4}
        model.usage(usage)
        model.status = injected
    for _ in range(2):
        async with tracing.span("tool", SECRET) as tool:
            tool.reason = injected
            tool.tokens = injected
    refs = [
        {"kind": "evidence", "locatable": True, "evidence_ids": ["E1"], "snippet": SECRET},
        {"kind": "evidence", "locatable": True, "evidence_ids": ["E1", "E2"]},
        {"kind": "evidence", "locatable": False, "evidence_ids": ["E3"]},
        {"kind": "file", "file_id": SECRET},
    ]
    yield {"type": "done", "assistant": {"id": SECRET, "content": SECRET, "refs": refs}}


def test_untrusted_metadata_is_never_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模型和工具的自由文本不能借短码、标签、用量或关联号进入诊断。"""
    env = _setup_env(tmp_path, monkeypatch)
    sid = env.session_id

    async def scenario() -> None:
        try:
            events = [
                e
                async for e in tracing.observe(
                    env.session_factory, sid, "agent", _unsafe_metadata(), True
                )
            ]
            assert events[-1]["type"] == "done"
            assert SECRET not in json.dumps(events[:-1], ensure_ascii=False)
            async with _client() as client:
                (run,) = (await client.get(f"/api/sessions/{sid}/runs")).json()
                url = f"/api/sessions/{sid}/runs/{run['run_id']}"
                assert SECRET not in (await client.get(url)).text
                response = await client.get(url + "/export")
                assert SECRET not in response.text
                result = response.json()
                assert result["citation_count"] == 2
                _, model, first, second = result["spans"]
                assert (
                    model["tokens"] is model["prompt_tokens"] is model["completion_tokens"] is None
                )
                assert model["status"] == "interrupted"
                assert (first["attempt"], second["attempt"]) == (1, 2)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())
