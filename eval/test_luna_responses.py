"""Offline contract tests for LunaResponses."""

from __future__ import annotations

# Test names are executable specifications; broad raises assert the redacted error boundary.
# ruff: noqa: D103, B017
import asyncio
import json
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


def response(
    output: list[dict[str, Any]], *, usage: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "id": "resp_test",
        "object": "response",
        "status": "completed",
        "model": "gpt-6-luna",
        "reasoning": {"effort": "high"},
        "output": output,
        "usage": usage,
    }


def message(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }


def test_multiturn_function_calls_and_receipts_preserve_order() -> None:
    requests: list[httpx.Request] = []
    replies = [
        response(
            [
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "search_papers",
                    "arguments": '{"query":"alpha"}',
                },
                {
                    "type": "function_call",
                    "call_id": "call_2",
                    "name": "search_papers",
                    "arguments": '{"query":"beta"}',
                },
            ],
            usage={"input_tokens": 18, "output_tokens": 4, "total_tokens": 22},
        ),
        response(
            [message("合并证据后作答。")],
            usage={"input_tokens": 30, "output_tokens": 8, "total_tokens": 38},
        ),
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=replies.pop(0))

    adapter = LunaResponses("test-secret", transport=httpx.MockTransport(handle))
    first = asyncio.run(
        adapter(
            ModelSettings("", "", ""),
            [{"role": "user", "content": "题面 alpha beta"}],
            tools=[TOOL],
        )
    )
    assert first.text == ""
    assert first.reasoning == ""
    assert first.tool_calls == (
        ToolCallRequest("call_1", "search_papers", '{"query":"alpha"}'),
        ToolCallRequest("call_2", "search_papers", '{"query":"beta"}'),
    )
    second = asyncio.run(
        adapter(
            ModelSettings("", "", ""),
            [
                {"role": "user", "content": "题面 alpha beta"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "search_papers", "arguments": '{"query":"alpha"}'},
                        },
                        {
                            "id": "call_2",
                            "type": "function",
                            "function": {"name": "search_papers", "arguments": '{"query":"beta"}'},
                        },
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_1",
                    "name": "search_papers",
                    "content": "证据甲",
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_2",
                    "name": "search_papers",
                    "content": "证据乙",
                },
            ],
            tools=[TOOL],
        )
    )
    assert second.text == "合并证据后作答。"
    assert second.tool_calls == ()
    bodies = [json.loads(request.content) for request in requests]
    assert [request.url for request in requests] == [
        httpx.URL("http://127.0.0.1:8787/v1/responses")
    ] * 2
    assert bodies[0]["model"] == "gpt-6-luna"
    assert bodies[0]["reasoning"] == {"effort": "high"}
    assert bodies[0]["store"] is False and bodies[0]["stream"] is False
    assert bodies[1]["input"] == [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "题面 alpha beta"}],
        },
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "search_papers",
            "arguments": '{"query":"alpha"}',
        },
        {
            "type": "function_call",
            "call_id": "call_2",
            "name": "search_papers",
            "arguments": '{"query":"beta"}',
        },
        {"type": "function_call_output", "call_id": "call_1", "output": "证据甲"},
        {"type": "function_call_output", "call_id": "call_2", "output": "证据乙"},
    ]
    assert adapter.records[0]["usage"] == {
        "input_tokens": 18,
        "output_tokens": 4,
        "total_tokens": 22,
    }
    assert adapter.records[0]["http_status"] == 200
    assert first.usage == {"prompt_tokens": 18, "completion_tokens": 4, "total_tokens": 22}
    assert len(adapter.records) == 2
    assert all("题面" not in json.dumps(record, ensure_ascii=False) for record in adapter.records)


def test_plain_text_without_tools_and_missing_usage_is_unknown() -> None:
    adapter = LunaResponses(
        "secret-token",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=response([message("纯文本回答")]))
        ),
    )
    result = asyncio.run(
        adapter(
            ModelSettings("ignored", "ignored", "ignored"), [{"role": "user", "content": "问题"}]
        )
    )
    assert result.text == "纯文本回答"
    assert result.tool_calls == ()
    assert result.usage is None
    assert adapter.records[0]["usage"] is None
    assert adapter.records[0]["elapsed_ms"] >= 0
    assert adapter.records[0]["effort"] == "high"


def test_image_payload_is_rejected_before_transport() -> None:
    called = False

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=response([message("bad")]))

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    with pytest.raises(Exception, match="does not accept images"):
        asyncio.run(
            adapter(
                ModelSettings("", "", ""),
                [{"role": "user", "content": "photo", "image_png_base64": "private-image-data"}],
            )
        )
    assert not called
    assert adapter.records[0]["status"] == "error"
    assert "private-image-data" not in json.dumps(adapter.records)


@pytest.mark.parametrize(
    "body",
    [
        {"status": "incomplete", "output": []},
        {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "refusal", "refusal": "no"}],
                }
            ],
        },
        {"status": "completed", "output": [{"type": "function_call", "name": "broken"}]},
        {
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "c1",
                    "name": "search_papers",
                    "arguments": "not-json",
                }
            ],
        },
    ],
)
def test_incomplete_refused_and_malformed_responses_are_rejected_without_body_leak(
    body: dict[str, Any],
) -> None:
    adapter = LunaResponses(
        "do-not-log-this-key",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
    )
    with pytest.raises(Exception):
        asyncio.run(
            adapter(ModelSettings("", "", ""), [{"role": "user", "content": "SECRET_PROMPT"}])
        )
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
    arguments: tuple[ModelSettings, list[ToolChatMessage]] = (
        ModelSettings("", "", ""),
        [{"role": "user", "content": "SECRET_PROMPT"}],
    )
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
        request_settings.append(
            (request.extensions.get("timeout") is not None, request.headers.get("authorization"))
        )
        return httpx.Response(429, headers={"Retry-After": "37"}, text="SECRET_PROMPT secret-token")

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    args: tuple[ModelSettings, list[ToolChatMessage]] = (
        ModelSettings("", "", ""),
        [{"role": "user", "content": "SECRET_PROMPT"}],
    )
    with pytest.raises(Exception, match="HTTP 429"):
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
        return httpx.Response(
            302, headers={"Location": "http://example.invalid/collect"}, text="SECRET_PROMPT"
        )

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    with pytest.raises(Exception, match="redirect"):
        asyncio.run(
            adapter(ModelSettings("", "", ""), [{"role": "user", "content": "SECRET_PROMPT"}])
        )
    assert seen == ["http://127.0.0.1:8787/v1/responses"]
    assert "SECRET_PROMPT" not in json.dumps(adapter.records)
    assert "secret-token" not in json.dumps(adapter.records)


def test_reasoning_item_is_discarded_and_assistant_history_uses_plain_text() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=response(
                [
                    {
                        "type": "reasoning",
                        "id": "rs_1",
                        "summary": [{"type": "summary_text", "text": "private reasoning"}],
                    },
                    message("公开回答"),
                ]
            ),
        )

    adapter = LunaResponses("secret-token", transport=httpx.MockTransport(handle))
    result = asyncio.run(
        adapter(ModelSettings("", "", ""), [{"role": "assistant", "content": "先前公开回答"}])
    )
    assert result.text == "公开回答"
    assert "private reasoning" not in json.dumps(adapter.records)
    assert json.loads(requests[0].content)["input"] == [
        {"type": "message", "role": "assistant", "content": "先前公开回答"}
    ]


def test_response_model_and_effort_omission_is_preserved_as_unknown() -> None:
    body = {"status": "completed", "output": [message("ok")]}
    adapter = LunaResponses(
        "k", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    )
    asyncio.run(adapter(ModelSettings("", "", ""), [{"role": "user", "content": "x"}]))
    assert adapter.records[0]["response_model"] is None
    assert adapter.records[0]["effort"] is None


def test_model_and_effort_mismatch_and_empty_output_are_rejected() -> None:
    for body in (
        {**response([message("x")]), "model": "unknown-model"},
        {**response([message("x")]), "reasoning": {"effort": "low"}},
        response([]),
    ):
        adapter = LunaResponses(
            "k", transport=httpx.MockTransport(lambda _, body=body: httpx.Response(200, json=body))
        )
        with pytest.raises(Exception):
            asyncio.run(adapter(ModelSettings("", "", ""), [{"role": "user", "content": "x"}]))


def test_usage_is_mapped_and_invalid_counts_are_rejected() -> None:
    good = response(
        [message("ok")],
        usage={
            "input_tokens": 3,
            "output_tokens": 2,
            "total_tokens": 5,
            "input_tokens_details": {"cached_tokens": 1},
            "output_tokens_details": {"reasoning_tokens": 1},
        },
    )
    adapter = LunaResponses(
        "k", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=good))
    )
    assert asyncio.run(
        adapter(ModelSettings("", "", ""), [{"role": "user", "content": "x"}])
    ).usage == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    assert adapter.records[0]["usage"] == good["usage"]
    bad_usages = [
        {"input_tokens": value, "output_tokens": 2, "total_tokens": 5} for value in (-1, True)
    ] + [
        {
            "input_tokens": 3,
            "output_tokens": 2,
            "total_tokens": 5,
            "input_tokens_details": detail,
        }
        for detail in ({"cached_tokens": -1}, {"cached_tokens": True}, "malformed")
    ]
    for usage in bad_usages:
        bad = response([message("ok")], usage=usage)
        adapter = LunaResponses(
            "k", transport=httpx.MockTransport(lambda _, bad=bad: httpx.Response(200, json=bad))
        )
        with pytest.raises(Exception):
            asyncio.run(adapter(ModelSettings("", "", ""), [{"role": "user", "content": "x"}]))


def test_usage_drops_unknown_detail_extensions_and_keeps_known_integer_counts() -> None:
    usage = {
        "input_tokens": 10,
        "output_tokens": 4,
        "total_tokens": 14,
        "input_tokens_details": {
            "cached_tokens": 2,
            "cache_write_tokens": 3,
            "cache_write_tokens_details": {"secret": "must not be recorded"},
            "future_extension": ["opaque", {"arbitrary": True}],
        },
        "output_tokens_details": {
            "reasoning_tokens": 1,
            "future_extension": {"secret": "must not be recorded"},
        },
    }
    adapter = LunaResponses(
        "k",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=response([message("ok")], usage=usage))
        ),
    )

    asyncio.run(adapter(ModelSettings("", "", ""), [{"role": "user", "content": "x"}]))

    assert adapter.records[0]["usage"] == {
        "input_tokens": 10,
        "output_tokens": 4,
        "total_tokens": 14,
        "input_tokens_details": {"cached_tokens": 2, "cache_write_tokens": 3},
        "output_tokens_details": {"reasoning_tokens": 1},
    }
    assert "must not be recorded" not in json.dumps(adapter.records)


@pytest.mark.parametrize(
    ("status_code", "body"),
    [(503, "secret response"), (200, "{secret response"), (200, '["secret response"]')],
    ids=["http-503", "invalid-json", "invalid-shape"],
)
def test_http_error_status_is_recorded_and_disables_instance(status_code: int, body: str) -> None:
    attempts = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status_code, text=body)

    adapter = LunaResponses("key", transport=httpx.MockTransport(handle))
    args: tuple[ModelSettings, list[ToolChatMessage]] = (
        ModelSettings("", "", ""),
        [{"role": "user", "content": "x"}],
    )
    with pytest.raises(Exception):
        asyncio.run(adapter(*args))
    with pytest.raises(Exception, match="disabled"):
        asyncio.run(adapter(*args))
    assert attempts == 1
    assert len(adapter.records) == 1
    assert adapter.records[0]["status"] == ("error" if status_code == 200 else "http_error")
    assert adapter.records[0]["http_status"] == status_code
    assert "secret response" not in json.dumps(adapter.records)
