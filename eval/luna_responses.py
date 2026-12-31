"""Restricted, redacted Responses adapter for the serial Luna evaluation."""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Sequence
from typing import Any

import httpx

from quill_agent.model_providers.client import (
    ProviderError,
    ProviderResponseError,
    ProviderTimeoutError,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)

_URL = "http://127.0.0.1:8787/v1/responses"
_MODEL = "gpt-6-luna"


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
        settings: Any,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        del settings
        if self._disabled is not None:
            raise ProviderError("Luna adapter disabled after prior service failure")
        started = time.perf_counter_ns()
        record: dict[str, Any] = {
            "model": _MODEL,
            "requested_effort": "high",
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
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
            if 300 <= response.status_code < 400:
                raise ProviderResponseError("Luna response redirect rejected")
            if response.status_code == 429:
                retry_after = _safe_header(response.headers.get("retry-after"))
                self._disable(record, "rate_limited", retry_after, started)
                raise ProviderError("Luna rate limited; adapter disabled")
            if response.status_code >= 400:
                raise ProviderError(f"Luna service returned HTTP {response.status_code}")
            data = response.json()
            completion, effort, usage = _completion(data)
            record.update(status="completed", effort=effort, usage=usage, response_model=data.get("model"))
            record["elapsed_ms"] = _elapsed(started)
            return completion
        except httpx.TimeoutException as exc:
            self._disable(record, "timeout", None, started)
            raise ProviderTimeoutError("Luna request timed out; adapter disabled") from None
        except httpx.HTTPError as exc:
            self._disable(record, "connection_error", None, started)
            raise ProviderError("Luna connection failed; adapter disabled") from None
        except ProviderError as exc:
            if record.get("status") == "started":
                record.update(status="error", error_type=type(exc).__name__)
                record["elapsed_ms"] = _elapsed(started)
            raise
        except Exception:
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
    return value[:80] if value and all(c.isprintable() for c in value) else None


def _input(messages: Sequence[ToolChatMessage]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in messages:
        if "image_png_base64" in item:
            raise ProviderResponseError("Luna adapter does not accept images")
        role = item["role"]
        if role == "tool":
            result.append({
                "type": "function_call_output",
                "call_id": item["tool_call_id"],
                "output": item.get("content") or "",
            })
            continue
        if role == "assistant":
            for call in item.get("tool_calls", []):
                result.append({
                    "type": "function_call",
                    "call_id": call["id"],
                    "name": call["function"]["name"],
                    "arguments": call["function"]["arguments"],
                })
        text = item.get("content") or ""
        if text:
            result.append({
                "type": "message",
                "role": "developer" if role == "system" else role,
                "content": [{"type": "input_text", "text": text}],
            })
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


def _completion(data: Any) -> tuple[ToolCompletion, str | None, dict[str, int] | None]:
    if not isinstance(data, dict) or data.get("status") != "completed":
        raise ProviderResponseError("Luna response was incomplete or malformed")
    output = data.get("output")
    if not isinstance(output, list):
        raise ProviderResponseError("Luna response output was malformed")
    text_parts: list[str] = []
    calls: list[ToolCallRequest] = []
    for item in output:
        if not isinstance(item, dict):
            raise ProviderResponseError("Luna response output item was malformed")
        if item.get("type") == "function_call":
            calls.append(ToolCallRequest(item["call_id"], item["name"], item["arguments"]))
        elif item.get("type") == "message":
            content_items = item.get("content")
            if not isinstance(content_items, list):
                raise ProviderResponseError("Luna response content was malformed")
            for content in content_items:
                if not isinstance(content, dict):
                    raise ProviderResponseError("Luna response content was malformed")
                if content.get("type") == "refusal":
                    raise ProviderResponseError("Luna refused the request")
                if content.get("type") == "output_text":
                    text_parts.append(content["text"])
                else:
                    raise ProviderResponseError("Luna response content was malformed")
        else:
            raise ProviderResponseError("Luna response output item was malformed")
    raw_usage = data.get("usage")
    usage = None
    if isinstance(raw_usage, dict) and all(
        isinstance(raw_usage.get(key), int) and not isinstance(raw_usage.get(key), bool)
        for key in ("input_tokens", "output_tokens", "total_tokens")
    ):
        usage = {key: raw_usage[key] for key in ("input_tokens", "output_tokens", "total_tokens")}
    effort = data.get("reasoning", {}).get("effort") if isinstance(data.get("reasoning"), dict) else None
    if effort is not None and not isinstance(effort, str):
        raise ProviderResponseError("Luna response effort was malformed")
    return ToolCompletion("".join(text_parts), "", tuple(calls), usage), effort, usage
