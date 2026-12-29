"""合成 PDF 通过会话、研究图与工作台往返。仅替换模型边界并封锁外网。"""

import asyncio
import json
from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from test_agent_approval_stream import (
    USAGE,
    _parse_sse_text,
    _patch_agent_model,
    _ScriptedModel,
    _StreamEnv,
)
from test_paper_studio import desk as paper_desk
from test_reading_context import _save
from test_reading_context import offline as block_network

from quill_agent.main import app
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)

desk = paper_desk
offline = block_network


def _call(name: str, **args: object) -> ToolCompletion:
    return ToolCompletion(
        "", "不公开推理", (ToolCallRequest("untrusted", name, json.dumps(args)),), USAGE
    )


def _client(env: _StreamEnv) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=f"http://test/api/sessions/{env.session_id}/",
    )


def _body(env: _StreamEnv, question: str) -> dict[str, Any]:
    return {
        "content": question,
        "scope": "project",
        "mode": "agent",
        "active_file_id": env.file_a_id,
    }


@pytest.mark.parametrize("forged", [False, True])
def test_read_annotations_bound_to_active_file(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, forged: bool
) -> None:
    """只读不触发审批，工具可见性和执行权限都由宿主限定。"""
    calls: list[Sequence[ToolChatMessage]] = []
    offered: list[set[str]] = []

    def respond(
        messages: Sequence[ToolChatMessage], tools: Sequence[ToolDefinition] | None
    ) -> ToolCompletion:
        calls.append(messages)
        offered.append({item["function"]["name"] for item in tools or ()})
        if len(calls) == 1:
            return _call("read_annotations", **({"file_id": desk.file_b_id} if forged else {}))
        return ToolCompletion(
            '{"answer":"右边是第二处标记","evidence_insufficient":false}', "", (), USAGE
        )

    _patch_agent_model(monkeypatch, _ScriptedModel([respond]))

    async def run() -> None:
        async with _client(desk) as api:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as studio:
                await _save(studio, desk)
            result = await api.post("turns/stream", json=_body(desk, "看看右边那几笔"))
            events = _parse_sse_text(result.raise_for_status().text)
            assert "read_annotations" in offered[0] and "propose_studio" not in offered[0]
            assert "私密" not in str(calls[0])
            assert ("私密左侧" in str(calls[1])) is not forged
            assert "私密" not in result.text and "不公开推理" not in result.text
            event = next(e for e in events if e["type"] == "tool_result")
            assert event["name"] == "read_annotations" and event["ok"] is not forged
            assert not any(e["type"] == "approval_required" for e in events)
            assert ("右边是第二处标记" in result.text) is not forged
        await desk.engine.dispose()

    asyncio.run(run())
