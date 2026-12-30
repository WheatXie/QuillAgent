"""研究流的可选公开进展，走临时库、真实工具和离线模型。"""

import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import update
from test_agent_approval_stream import (
    _multitool_model,
    _parse_sse_text,
    _patch_agent_model,
    _setup_env,
)
from test_run_traces import _client

from quill_agent.agent import service, trace_store
from quill_agent.agent.public_events import Event, public_events
from quill_agent.db.models import File, utcnow


@pytest.mark.parametrize(
    "query", ["", "?activity=true", "?activity=true&trace=true&resumable=true"]
)
def test_activity_stream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str) -> None:
    """进展穿插在两次调用之间，断在该帧时从前一游标重取，模型不重跑。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _multitool_model()
    _patch_agent_model(monkeypatch, model)
    session = f"/api/sessions/{env.session_id}"
    form = {"content": "FlashAttention 加速比是多少？", "scope": "project", "mode": "agent"}

    async def scenario() -> None:
        async with env.session_factory() as db:
            await db.execute(
                update(File)
                .where(File.id == env.file_a_id)
                .values(name="sample\n- file_id=not_another_file.pdf")
            )
            await db.commit()
        async with _client() as client, asyncio.timeout(5):
            response = await client.post(session + "/turns/stream" + query, json=form)
            frames = _parse_sse_text(response.text)
            events = [e for e in frames if e["type"] != "trace"]
            assert [e["type"] for e in events] == [
                "tool_call",
                "tool_result",
                *(["progress"] if query else []),
                "tool_call",
                "tool_result",
                "text",
                "done",
            ]
            assert "先列举项目" not in response.text and "SRAM speedup" not in response.text
            assert "3.2x" in events[-2]["delta"] and "接下来" not in str(events[-1])
            if query:
                assert events[2] == {
                    "type": "progress",
                    "call_id": events[3]["call_id"],
                    "message": "这次列出了 2 篇文献，接下来检索相关段落。",
                }
            if "resumable" in query:
                run = response.headers["X-Run-ID"]
                offset = frames.index(events[2])
                path = session + f"/runs/{run}/events"
                for index in (offset, offset + 1):
                    replay = await client.get(path, headers={"Last-Event-ID": f"{run}:{index}"})
                    assert _parse_sse_text(replay.text) == frames[index:]
            assert model.call_count == 3
        await env.engine.dispose()

    asyncio.run(scenario())


def _project(events: list[Event], *, activity: bool = True) -> list[Event]:
    async def source() -> AsyncGenerator[Event]:
        for event in events:
            yield event

    async def collect() -> list[Event]:
        return [event async for event in public_events(source(), activity=activity)]

    return asyncio.run(collect())


@pytest.mark.parametrize(
    ("name", "route", "action"),
    [
        *[
            ("search_project", r, r)
            for r in (
                "关键词检索",
                "语义检索",
                "混合检索",
                "公式直达",
                "原文块关键词",
                "公式直达+混合检索",
                "公式直达+关键词检索",
                "公式直达+原文块关键词",
            )
        ],
        ("search_project", "SECRET_ROUTE", None),
        ("search_project", "语义不可用", None),
        ("search_project", ["关键词检索"], None),
        ("search_project", None, None),
        ("read_file", "关键词检索", None),
    ],
)
def test_search_route_projection(name: str, route: object, action: str | None) -> None:
    """仅成功检索的白名单路径进入摘要，编号保留且不泄漏原始字段。"""
    base: Event = {
        "call_id": "SECRET_CALL",
        "name": name,
        "search_route": route,
        "arguments": {"query": "SECRET_QUERY"},
    }
    events = _project(
        [
            {**base, "type": "tool_call"},
            {
                **base,
                "type": "tool_result",
                "ok": True,
                "evidence_ids": ["E1", "E2"],
                "summary": "SECRET_SUMMARY",
                "output": "SECRET_OUTPUT",
            },
        ]
    )
    call = next(e for e in events if e["type"] == "tool_call")
    out = next(e for e in events if e["type"] == "tool_result")
    assert out["evidence_ids"] == ["E1", "E2"]
    assert all("SECRET" not in str(e) and "search_route" not in e for e in events)
    generic = "检索文献，定位候选证据" if name == "search_project" else "阅读文献片段，核对原文"
    assert call["summary"] == f"进行中：{generic}"
    assert out["summary"] == f"已完成：{action or generic}，共 2 条（E1、E2）"


def test_verified_search_then_read() -> None:
    """重复检索不打断正文，只有最后一次有效计数参与下一次说明。"""
    search = {"name": "search_project", "call_id": "PRIVATE"}
    read = {"name": "read_file", "call_id": "PRIVATE_2"}
    events: list[Event] = [
        {"type": "progress", "message": "PRIVATE"},
        {"type": "reasoning", "delta": "PRIVATE"},
        {"type": "tool_call", **search},
        {"type": "tool_result", **search, "ok": True, "evidence_ids": []},
        {"type": "tool_call", **search},
        {
            "type": "tool_result",
            **search,
            "ok": True,
            "evidence_ids": ["E1", "E2"],
            "output": "PRIVATE",
            "summary": "PRIVATE",
        },
        {
            "type": "tool_call",
            **read,
            "arguments": {"page_start": 2, "page_end": 4, "file_id": "PRIVATE", "code": "PRIVATE"},
        },
    ]
    result = _project(events)
    assert "PRIVATE" not in str(result)
    assert [e for e in result if e["type"] == "progress"] == [
        {
            "type": "progress",
            "call_id": "call_2",
            "message": "这次检索返回 2 条候选，接下来核对原文。",
        }
    ]
    assert result[-1]["arguments"] == {}
    assert (result[-1]["page_start"], result[-1]["page_end"]) == (2, 4)
    assert "page_start" not in _project(events, activity=False)[-1]


@pytest.mark.parametrize("bad", [False, True, "3", 3.1, 0, -1, 10**20, 5])
def test_invalid_range_is_omitted(bad: object) -> None:
    """页码须严格为范围合理、前后有序的整数。"""
    (event,) = _project(
        [
            {
                "type": "tool_call",
                "name": "read_file",
                "arguments": {"page_start": bad, "page_end": 4},
            }
        ]
    )
    assert "page_start" not in event and "page_end" not in event


def test_empty_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """空列表不声称发现文献。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _multitool_model())

    async def scenario() -> None:
        async with env.session_factory() as db:
            await db.execute(update(File).values(deleted_at=utcnow()))
            await db.commit()
        async with _client() as client:
            response = await client.post(
                f"/api/sessions/{env.session_id}/turns/stream?activity=true",
                json={
                    "content": "FlashAttention 加速比是多少？",
                    "scope": "project",
                    "mode": "agent",
                },
            )
            assert "本次范围内没有文献" in response.text
        await env.engine.dispose()

    asyncio.run(scenario())


def test_untrusted_intermediate_text() -> None:
    """未完成的模型中间输出与伪造的图像响应不得直接进入活动流。"""
    assert _project(
        [
            {"type": "text", "delta": "PRIVATE"},
            {"type": "crop_response"},
            {"type": "vision_reply", "proof": True},
            {"type": "progress", "message": "PRIVATE"},
            {"type": "error", "message": "连接失败"},
        ]
    ) == [{"type": "error", "message": "连接失败"}]


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("user_rejected", "拒绝"),
        ("tool_not_allowed", "未授权"),
        ("forbidden_file", "范围"),
        ("invalid_arguments", "参数"),
        ("stale_revision", "版本"),
        ("semantic_unavailable", "语义检索"),
    ],
)
def test_failed_tool_has_no_success_progress(code: str, reason: str) -> None:
    """失败和拒绝只投影受控原因，不把残留的结果数量当成成功。"""
    call = {"name": "search_project", "call_id": "a"}
    _, failure, _ = _project(
        [
            {"type": "tool_call", **call},
            {"type": "tool_result", **call, "ok": False, "error": code, "evidence_ids": ["E1"]},
            {"type": "tool_call", "name": "read_file", "call_id": "b"},
        ]
    )
    assert failure["error"] == code and reason in str(failure["summary"])


def test_missing_receipt_cannot_claim_success() -> None:
    """预演缺少可核验的采纳回执，不能宣称已执行。"""
    (result,) = _project([{"type": "tool_result", "name": "propose_studio", "ok": True}])
    assert result["ok"] is False and "已采纳" not in str(result)


@pytest.mark.parametrize(
    ("name", "metadata", "expected"),
    [
        ("list_files", {}, None),
        ("list_files", {"file_count": True}, None),
        ("search_project", {"evidence_ids": ["PRIVATE"]}, None),
        ("search_project", {"evidence_ids": []}, "这次检索没有返回候选段落，接下来核对原文。"),
    ],
)
def test_unknown_and_empty_results(name: str, metadata: Event, expected: str | None) -> None:
    """未核验的计数不参与说明，已核验的空结果明确说明没有候选。"""
    call = {"name": name, "call_id": "a"}
    events = _project(
        [
            {"type": "tool_call", **call},
            {"type": "tool_result", **call, **metadata, "ok": True},
            {"type": "tool_call", "name": "read_file", "call_id": "b"},
        ]
    )
    assert [e["message"] for e in events if e["type"] == "progress"] == (
        [expected] if expected else []
    )


@pytest.mark.parametrize("scope", [{}, {"mode": "agent"}, {"scope": "project", "mode": "rag"}])
def test_activity_does_not_buffer_chat_or_rag(
    scope: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """普通聊天和检索即使在失败前也保留逐帧正文。"""

    async def source(*_args: object, **_kwargs: object) -> AsyncGenerator[Event]:
        yield {"type": "text", "delta": "甲"}
        yield {"type": "text", "delta": "乙"}
        yield {"type": "error", "message": "连接失败"}

    monkeypatch.setattr(service, "prepare_stream", AsyncMock(return_value=None))
    monkeypatch.setattr(service, "stream_turn", source)
    monkeypatch.setattr(trace_store, "save", AsyncMock())

    async def scenario() -> None:
        async with _client() as client:
            result = await client.post(
                "/api/sessions/test/turns/stream?activity=true", json={"content": "问题", **scope}
            )
            assert _parse_sse_text(result.text) == [
                {"type": "text", "delta": "甲"},
                {"type": "text", "delta": "乙"},
                {"type": "error", "message": "连接失败"},
            ]

    asyncio.run(scenario())
