"""Restricted, redacted Responses adapter for the serial Luna evaluation."""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Sequence
from typing import Any

import httpx

from quill_agent.model_providers.client import (
    ProviderError,
    ProviderResponseError,
    ProviderTimeoutError,
    TokenUsage,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

_URL = "http://127.0.0.1:8787/v1/responses"
_MODEL = "gpt-6-luna"
_USAGE_DETAIL_KEYS = {
    "input_tokens_details": ("cached_tokens", "cache_write_tokens"),
    "output_tokens_details": ("reasoning_tokens",),
}


class LunaResponses:
    """One-request-at-a-time Responses adapter with a redacted append-only ledger."""

    def __init__(self, api_key: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not api_key:
            raise ValueError("api_key_required")
        self._api_key = api_key
        self._transport = transport
        self._disabled: str | None = None
        self.records: list[dict[str, Any]] = []

    async def __call__(
        self,
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """Convert graph messages, make one fixed request, and return public output."""
        del settings
        if self._disabled is not None:
            raise ProviderError("Luna adapter disabled after prior service failure")
        started = time.perf_counter_ns()
        record: dict[str, Any] = {
            "model": _MODEL,
            "requested_effort": "high",
            "started_at": dt.datetime.now(dt.UTC).isoformat(),
            "status": "started",
        }
        self.records.append(record)
        try:
            body: dict[str, Any] = {
                "model": _MODEL,
                "reasoning": {"effort": "high"},
                "input": _input(messages),
                "store": False,
                "stream": False,
            }
            if tools:
                body["tools"] = [_tool(item) for item in tools]
            async with httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                timeout=60.0,
            ) as client:
                response = await client.post(
                    _URL,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=body,
                )
            record["http_status"] = response.status_code
            if 300 <= response.status_code < 400:
                self._disable(record, "redirect_rejected", None, started)
                raise ProviderResponseError("Luna response redirect rejected")
            if response.status_code >= 400:
                retry_after = (
                    _safe_header(response.headers.get("retry-after"))
                    if response.status_code == 429
                    else None
                )
                failure = "rate_limited" if response.status_code == 429 else "http_error"
                self._disable(record, failure, retry_after, started)
                raise ProviderError(
                    f"Luna service returned HTTP {response.status_code}; adapter disabled"
                )
            data = response.json()
            completion, effort, _, response_model, raw_usage = _completion(data)
            record.update(
                status="completed", effort=effort, usage=raw_usage, response_model=response_model
            )
            record["elapsed_ms"] = _elapsed(started)
            return completion
        except httpx.TimeoutException:
            self._disable(record, "timeout", None, started)
            raise ProviderTimeoutError("Luna request timed out; adapter disabled") from None
        except httpx.HTTPError:
            self._disable(record, "connection_error", None, started)
            raise ProviderError("Luna connection failed; adapter disabled") from None
        except ProviderError as exc:
            if record.get("status") == "started":
                if "http_status" in record:
                    self._disabled = "invalid_response"
                record.update(status="error", error_type=type(exc).__name__)
                record["elapsed_ms"] = _elapsed(started)
            raise
        except Exception:  # noqa: BLE001 - sanitize unknown upstream decoding failures
            if "http_status" in record:
                self._disabled = "invalid_response"
            record.update(status="error", error_type="ProviderResponseError")
            record["elapsed_ms"] = _elapsed(started)
            raise ProviderResponseError("Luna returned an invalid response") from None

    def _disable(
        self, record: dict[str, Any], status: str, retry_after: str | None, started: int
    ) -> None:
        self._disabled = status
        record.update(status=status, error_type=status, retry_after=retry_after)
        record["elapsed_ms"] = _elapsed(started)


def _elapsed(started: int) -> float:
    return round((time.perf_counter_ns() - started) / 1_000_000, 3)


def _safe_header(value: str | None) -> str | None:
    if value is None:
        return None
    # Accept only a delta-seconds value; never echo arbitrary server-controlled header text.
    return value if value.isascii() and value.isdecimal() and len(value) <= 6 else None


def _input(messages: Sequence[ToolChatMessage]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in messages:
        if "image_png_base64" in item:
            raise ProviderResponseError("Luna adapter does not accept images")
        role = item["role"]
        if role == "tool":
            call_id = item.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                raise ProviderResponseError("Tool receipt was malformed")
            result.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": item.get("content") or "",
                }
            )
            continue
        if role == "assistant":
            for call in item.get("tool_calls", []):
                function = call.get("function")
                call_id = call.get("id")
                if not isinstance(function, dict):
                    raise ProviderResponseError("Assistant tool call was malformed")
                name = function.get("name")
                arguments = function.get("arguments")
                if not all(
                    isinstance(value, str) and value for value in (call_id, name, arguments)
                ):
                    raise ProviderResponseError("Assistant tool call was malformed")
                result.append(
                    {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": name,
                        "arguments": arguments,
                    }
                )
        text = item.get("content") or ""
        if text:
            if role == "assistant":
                content: str | list[dict[str, str]] = text
            else:
                content = [{"type": "input_text", "text": text}]
            result.append(
                {
                    "type": "message",
                    "role": "developer" if role == "system" else role,
                    "content": content,
                }
            )
    return result


def _tool(item: ToolDefinition) -> dict[str, Any]:
    function = item["function"]
    return {
        "type": "function",
        "name": function["name"],
        "description": function["description"],
        "parameters": function["parameters"],
        "strict": False,
    }


def _completion(
    data: object,
) -> tuple[ToolCompletion, str | None, TokenUsage | None, str | None, dict[str, Any] | None]:
    if not isinstance(data, dict) or data.get("status") != "completed":
        raise ProviderResponseError("Luna response was incomplete or malformed")
    response_model = data.get("model")
    if response_model is not None and (
        not isinstance(response_model, str) or response_model != _MODEL
    ):
        raise ProviderResponseError("Luna response model did not match request")
    reasoning = data.get("reasoning")
    if reasoning is not None and not isinstance(reasoning, dict):
        raise ProviderResponseError("Luna response reasoning metadata was malformed")
    effort = reasoning.get("effort") if isinstance(reasoning, dict) else None
    if effort is not None and (not isinstance(effort, str) or effort != "high"):
        raise ProviderResponseError("Luna response effort did not match request")
    output = data.get("output")
    if not isinstance(output, list):
        raise ProviderResponseError("Luna response output was malformed")
    text_parts: list[str] = []
    calls: list[ToolCallRequest] = []
    for item in output:
        if not isinstance(item, dict):
            raise ProviderResponseError("Luna response output item was malformed")
        if item.get("type") == "reasoning":
            continue
        if item.get("type") == "function_call":
            call_id = item.get("call_id")
            name = item.get("name")
            arguments = item.get("arguments")
            if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
                raise ProviderResponseError("Luna function call was malformed")
            if not isinstance(arguments, str) or not arguments:
                raise ProviderResponseError("Luna function call was malformed")
            try:
                decoded_arguments = json.loads(arguments)
            except json.JSONDecodeError:
                raise ProviderResponseError("Luna function call arguments were malformed") from None
            if not isinstance(decoded_arguments, dict):
                raise ProviderResponseError("Luna function call arguments were malformed")
            calls.append(ToolCallRequest(call_id, name, arguments))
        elif item.get("type") == "message":
            content_items = item.get("content")
            if not isinstance(content_items, list):
                raise ProviderResponseError("Luna response content was malformed")
            for content in content_items:
                if not isinstance(content, dict):
                    raise ProviderResponseError("Luna response content was malformed")
                if content.get("type") == "refusal":
                    raise ProviderResponseError("Luna refused the request")
                text = content.get("text")
                if content.get("type") == "output_text" and isinstance(text, str):
                    text_parts.append(text)
                else:
                    raise ProviderResponseError("Luna response content was malformed")
        else:
            raise ProviderResponseError("Luna response output item was malformed")
    if not text_parts and not calls:
        raise ProviderResponseError("Luna response contained no public output")
    raw_usage = _raw_usage(data.get("usage"))
    usage: TokenUsage | None = None
    if raw_usage is not None:
        usage = {
            "prompt_tokens": int(raw_usage["input_tokens"]),
            "completion_tokens": int(raw_usage["output_tokens"]),
            "total_tokens": int(raw_usage["total_tokens"]),
        }
    return (
        ToolCompletion("".join(text_parts), "", tuple(calls), usage),
        effort,
        usage,
        response_model,
        raw_usage,
    )


def _raw_usage(value: object) -> dict[str, Any] | None:
    if value is None or value == {}:
        return None
    if not isinstance(value, dict):
        raise ProviderResponseError("Luna usage was malformed")
    required = ("input_tokens", "output_tokens", "total_tokens")
    if any(not _token_count(value.get(key)) for key in required):
        raise ProviderResponseError("Luna usage was malformed")
    result: dict[str, Any] = {key: value[key] for key in required}
    for detail_key, allowed_keys in _USAGE_DETAIL_KEYS.items():
        details = value.get(detail_key)
        if details is None:
            continue
        if not isinstance(details, dict):
            raise ProviderResponseError("Luna usage details were malformed")
        safe_details = {key: details[key] for key in allowed_keys if key in details}
        if any(not _token_count(item) for item in safe_details.values()):
            raise ProviderResponseError("Luna usage details were malformed")
        result[detail_key] = safe_details
    return result


def _token_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
