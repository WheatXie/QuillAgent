"""合成业务流穿过真实 ASGI、观测队列与历史路由，不使用项目数据或模型。"""

import asyncio
import json
from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from test_agent_stream import _turn_result

from quill_agent import schemas
from quill_agent.agent import routes, service, trace_store
from quill_agent.db.engine import get_session

PRIVATE = "PRIVATE_SENTINEL"


async def _source(receipt: schemas.TurnOut) -> AsyncGenerator[dict[str, object]]:
    yield {"type": "reasoning", "delta": PRIVATE}
    yield {"type": "unknown", "delta": PRIVATE}
    yield {"type": "trace", "node": {"name": PRIVATE}}
    yield {
        "type": "tool_call",
        "call_id": PRIVATE,
        "name": "search_project",
        "arguments": {"query": PRIVATE},
    }
    yield {
        "type": "tool_result",
        "call_id": PRIVATE,
        "name": "search_project",
        "ok": True,
        "evidence_ids": ["E1", "E2", PRIVATE],
        "locations": [
            {"evidence_id": "E1", "file_id": "invalid", "page": 99, "secret": PRIVATE},
            {
                "evidence_id": "E1",
                "file_id": "a" * 12,
                "parse_revision": 1,
                "page": 2,
                "snippet": PRIVATE,
            },
            {"evidence_id": "E1", "file_id": "b" * 12, "parse_revision": 2, "page": 3},
            {
                "evidence_id": "E2",
                "file_id": "c" * 12,
                "parse_revision": 3,
                "page": 4,
                "line_start": 5,
                "line_end": 7,
            },
            {"evidence_id": "E3", "file_id": "d" * 12, "page": 8},
            {"evidence_id": PRIVATE, "file_id": "e" * 12, "page": 9},
        ],
        "output": PRIVATE,
        "summary": PRIVATE,
        "error": PRIVATE,
    }
    yield {"type": "text", "delta": "回答", "reasoning_content": PRIVATE}
    yield {"type": "done", **receipt, "assistant": {**receipt["assistant"], "api_key": PRIVATE}}


@pytest.mark.parametrize(
    "scope", [{}, {"file_id": "f"}, {"scope": "project"}, {"scope": "project", "mode": "agent"}]
)
@pytest.mark.parametrize("show", [None, False, True])
@pytest.mark.parametrize("trace", [False, True])
def test_public_stream(
    monkeypatch: pytest.MonkeyPatch, scope: dict[str, str], show: bool | None, trace: bool
) -> None:
    """所有兼容选项共用同一条公开边界。"""
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_session] = lambda: None
    turn = _turn_result("问题", "回答")
    turn.assistant.refs = [
        {"kind": "evidence", "evidence_ids": ["E1", PRIVATE], "snippet": "摘要", "stdout": PRIVATE},
        {"kind": "evidence", "snippet": "sk-" + PRIVATE},
        {"kind": "evidence", "snippet": "文" * 160 + PRIVATE},
    ]
    receipt = schemas.turn_out(turn.session, turn.user, turn.assistant)

    monkeypatch.setattr(service, "prepare_stream", AsyncMock())
    monkeypatch.setattr(service, "stream_turn", lambda *_a, **_kw: _source(receipt))
    monkeypatch.setattr(
        service, "list_messages", AsyncMock(return_value=[turn.user, turn.assistant])
    )
    save = AsyncMock()
    monkeypatch.setattr(trace_store, "save", save)

    async def scenario() -> None:
        body = {"content": "问题", **scope, **({} if show is None else {"show_reasoning": show})}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/api/sessions/s1/"
        ) as client:
            response = await client.post("turns/stream", params={"trace": trace}, json=body)
            history = await client.get("messages")
        assert response.status_code == history.status_code == 200
        assert save.await_count and PRIVATE not in repr(save.await_args_list)
        assert PRIVATE not in response.text + history.text
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert any(e["type"] == "trace" for e in events) == trace
        call, result, text, done = [e for e in events if e["type"] != "trace"]
        assert call["arguments"] == {}
        assert result["evidence_ids"] == ["E1", "E2"] and "2" in result["summary"]
        assert result["locations"] == [
            {"evidence_id": "E1", "file_id": "a" * 12, "parse_revision": 1, "page": 2},
            {
                "evidence_id": "E2",
                "file_id": "c" * 12,
                "parse_revision": 3,
                "page": 4,
                "line_start": 5,
                "line_end": 7,
            },
        ]
        assert text["delta"] == done["assistant"]["content"] == "回答"
        assert history.json() == [done["user"], done["assistant"]]
        assert history.json()[1]["refs"][0]["snippet"] == "摘要"

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))


def test_approval_projection() -> None:
    """只显示实际写入内容，保留行号、授权对象和拒绝提示，凭据不做截断后盲批。"""
    request = {
        "type": "approval_required",
        "tool": "write_note",
        "approval_id": "apr_" + "a" * 32,
        "call_id": PRIVATE,
        "arguments": {"filename": "笔记", "content": "结果\n待核对", "api_key": PRIVATE},
        "reason": PRIVATE,
        "unverified_lines": [2],
    }

    async def source() -> AsyncGenerator[dict[str, object]]:
        yield request
        yield {
            "type": "tool_result",
            "name": "write_note",
            "call_id": PRIVATE,
            "ok": False,
            "error": "note_exists",
            "summary": PRIVATE,
            "stdout": PRIVATE,
        }
        yield {**request, "arguments": {"filename": "笔记", "content": "sk-" + PRIVATE}}
        pytest.fail("禁止审批内容不完整的动作")

    async def scenario() -> None:
        events = [e async for e in routes.public_events(source())]
        assert PRIVATE not in str(events)
        preview, result, blocked = events
        assert preview["arguments"] == {"filename": "笔记", "content": "结果\n待核对"}
        assert "notes/笔记.md" in str(preview["reason"]) and preview["unverified_lines"] == [2]
        assert "换个文件名" in str(result["summary"])
        assert blocked["type"] == "error" and "未执行" in str(blocked["message"])

    asyncio.run(scenario())
