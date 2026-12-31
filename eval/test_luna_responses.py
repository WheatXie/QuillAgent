from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from luna_responses import LunaResponses
from quill_agent.model_providers.client import ToolCallRequest, ToolChatMessage, ToolDefinition
from quill_agent.model_providers.settings import ModelSettings


TOOL: ToolDefinition = {
    "type": "function",
    "function": {
        "name": "search_papers",
        "description": "Search the local paper index",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
}


def response(output: list[dict[str, Any]], *, usage: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "id": "resp_test",
        "object": "response",
        "status": "completed",
        "model": "gpt-6-luna-2026-12-01",
        "output": output,
        "usage": usage,
    }


def message(text: str) -> dict[str, Any]:
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}


def test_multiturn_function_calls_and_receipts_preserve_order() -> None:
    requests: list[httpx.Request] = []
    replies = [
        response([
            {"type": "function_call", "call_id": "call_1", "name": "search_papers", "arguments": '{"query":"alpha"}'},
            {"type": "function_call", "call_id": "call_2", "name": "search_papers", "arguments": '{"query":"beta"}'},
        ], usage={"input_tokens": 18, "output_tokens": 4, "total_tokens": 22}),
        response([message("合并证据后作答。")], usage={"input_tokens": 30, "output_tokens": 8, "total_tokens": 38}),
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=replies.pop(0))

    adapter = LunaResponses("test-secret", transport=httpx.MockTransport(handle))
    first = asyncio.run(adapter(ModelSettings("", "", ""), [{"role": "user", "content": "题面 alpha beta"}], tools=[TOOL]))
    assert first.text == ""
    assert first.reasoning == ""
    assert first.tool_calls == (
        ToolCallRequest("call_1", "search_papers", '{"query":"alpha"}'),
        ToolCallRequest("call_2", "search_papers", '{"query":"beta"}'),
    )
    second = asyncio.run(adapter(ModelSettings("", "", ""), [
        {"role": "user", "content": "题面 alpha beta"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "search_papers", "arguments": '{"query":"alpha"}'}},
            {"id": "call_2", "type": "function", "function": {"name": "search_papers", "arguments": '{"query":"beta"}'}},
        ]},
        {"role": "tool", "tool_call_id": "call_1", "name": "search_papers", "content": "证据甲"},
        {"role": "tool", "tool_call_id": "call_2", "name": "search_papers", "content": "证据乙"},
    ], tools=[TOOL]))
    assert second.text == "合并证据后作答。"
    assert second.tool_calls == ()
    bodies = [json.loads(request.content) for request in requests]
    assert [request.url for request in requests] == [httpx.URL("http://127.0.0.1:8787/v1/responses")] * 2
    assert bodies[0]["model"] == "gpt-6-luna"
    assert bodies[0]["reasoning"] == {"effort": "high"}
    assert bodies[0]["store"] is False and bodies[0]["stream"] is False
    assert bodies[1]["input"] == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "题面 alpha beta"}]},
        {"type": "function_call", "call_id": "call_1", "name": "search_papers", "arguments": '{"query":"alpha"}'},
        {"type": "function_call", "call_id": "call_2", "name": "search_papers", "arguments": '{"query":"beta"}'},
        {"type": "function_call_output", "call_id": "call_1", "output": "证据甲"},
        {"type": "function_call_output", "call_id": "call_2", "output": "证据乙"},
    ]
    assert adapter.records[0]["usage"] == {"input_tokens": 18, "output_tokens": 4, "total_tokens": 22}
    assert len(adapter.records) == 2
    assert all("题面" not in json.dumps(record, ensure_ascii=False) for record in adapter.records)



def test_plain_text_without_tools_and_missing_usage_is_unknown() -> None:
    adapter = LunaResponses(
        "secret-token",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response([message("纯文本回答")]))),
    )
    result = asyncio.run(adapter(ModelSettings("ignored", "ignored", "ignored"), [{"role": "user", "content": "问题"}]))
    assert result.text == "纯文本回答"
    assert result.tool_calls == ()
    assert result.usage is None
    assert adapter.records[0]["usage"] is None
    assert adapter.records[0]["elapsed_ms"] >= 0
    assert adapter.records[0]["effort"] is None


def test_image_payload_is_rejected_before_transport() -> None:
    called = False

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=response([message("bad")]))

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    with pytest.raises(Exception, match="does not accept images"):
        asyncio.run(adapter(ModelSettings("", "", ""), [{
            "role": "user", "content": "photo", "image_png_base64": "private-image-data"
        }]))
    assert not called
    assert adapter.records[0]["status"] == "error"
    assert "private-image-data" not in json.dumps(adapter.records)


@pytest.mark.parametrize("body", [
    {"status": "incomplete", "output": []},
    {"status": "completed", "output": [{"type": "message", "role": "assistant", "content": [{"type": "refusal", "refusal": "no"}]}]},
    {"status": "completed", "output": [{"type": "function_call", "name": "broken"}]},
])
def test_incomplete_refused_and_malformed_responses_are_rejected_without_body_leak(body: dict[str, Any]) -> None:
    adapter = LunaResponses(
        "do-not-log-this-key",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
    )
    with pytest.raises(Exception):
        asyncio.run(adapter(ModelSettings("", "", ""), [{"role": "user", "content": "SECRET_PROMPT"}]))
    serialized = json.dumps(adapter.records)
    assert "SECRET_PROMPT" not in serialized
    assert "do-not-log-this-key" not in serialized
    assert "refusal" not in serialized
    assert adapter.records[0]["status"] == "error"
    assert adapter.records[0]["elapsed_ms"] >= 0


def test_timeout_disables_adapter_and_records_only_safe_failure_state() -> None:
    attempts = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("request included SECRET_PROMPT and secret-token")

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    arguments = (ModelSettings("", "", ""), [{"role": "user", "content": "SECRET_PROMPT"}])
    with pytest.raises(Exception, match="timed out"):
        asyncio.run(adapter(*arguments))
    with pytest.raises(Exception, match="disabled"):
        asyncio.run(adapter(*arguments))
    assert attempts == 1
    assert adapter.records[0]["status"] == "timeout"
    assert adapter.records[0]["error_type"] == "timeout"
    assert "SECRET_PROMPT" not in json.dumps(adapter.records)
    assert "secret-token" not in json.dumps(adapter.records)


def test_rate_limit_records_retry_after_and_disables_without_retry_or_redirect() -> None:
    attempts = 0
    request_settings: list[tuple[bool, str | None]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        request_settings.append((request.extensions.get("timeout") is not None, request.headers.get("authorization")))
        return httpx.Response(429, headers={"Retry-After": "37"}, text="SECRET_PROMPT secret-token")

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    args = (ModelSettings("", "", ""), [{"role": "user", "content": "SECRET_PROMPT"}])
    with pytest.raises(Exception, match="rate limited"):
        asyncio.run(adapter(*args))
    with pytest.raises(Exception, match="disabled"):
        asyncio.run(adapter(*args))
    assert attempts == 1
    assert adapter.records[0]["status"] == "rate_limited"
    assert adapter.records[0]["retry_after"] == "37"
    serialized = json.dumps(adapter.records)
    assert "SECRET_PROMPT" not in serialized and "secret-token" not in serialized


def test_redirect_is_not_followed_and_response_is_redacted() -> None:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://example.invalid/collect"}, text="SECRET_PROMPT")

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    with pytest.raises(Exception, match="redirect"):
        asyncio.run(adapter(ModelSettings("", "", ""), [{"role": "user", "content": "SECRET_PROMPT"}]))
    assert seen == ["http://127.0.0.1:8787/v1/responses"]
    assert "SECRET_PROMPT" not in json.dumps(adapter.records)
    assert "secret-token" not in json.dumps(adapter.records)
