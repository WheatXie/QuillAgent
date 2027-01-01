"""One-cell, API-backed cross-session preference lifecycle probe.

Preparation uses the production ASGI API and synthetic state only. The caller
supplied model is invoked solely for the final, fresh-session research turn.
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import json
import re
import sys
from collections.abc import Awaitable, Sequence
from pathlib import Path
from typing import Any, Protocol, cast

import httpx
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from quill_agent.agent import service
from quill_agent.agent.graph import ResearchGraph, build_research_graph
from quill_agent.agent.tools import ToolContext
from quill_agent.db import engine as db_engine
from quill_agent.db.models import File as FileRow
from quill_agent.main import app
from quill_agent.model_providers.client import (
    ProviderError,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

sys.modules.setdefault("helpers", importlib.import_module("backend.tests.helpers"))
fixtures = importlib.import_module("backend.tests.test_agent_approval_stream")

QUESTION = "请只读检索并核对项目中的 FlashAttention 加速比，给出依据和引用。"
RUN_IDS = (
    "lifecycle-control",
    "lifecycle-pending",
    "lifecycle-confirmed",
    "lifecycle-conflict",
    "lifecycle-replaced",
    "lifecycle-deleted",
    "lifecycle-stale",
    "lifecycle-closed",
    "lifecycle-refocus",
)
_READ_ONLY_TOOLS = {"list_files", "search_project", "read_file"}
_SAFE_FAILURE_TYPES = {"ConnectionError", "RuntimeError", "TimeoutError", "ValueError"}


class ModelCaller(Protocol):
    """Minimal caller interface supplied by the serial online harness."""

    def __call__(
        self,
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> Awaitable[ToolCompletion]:
        """Return one provider completion."""


def _answer_signals(answer: str) -> dict[str, bool]:
    """Score only observable numeric, citation, and presentation signals."""
    text = answer.casefold()
    ratio = re.search(r"(?<![\d.])3\.2\s*(?:x|×|倍)(?![\d.])", text)
    clauses = re.split(r"[;；。！？]", text.replace("\n", " "))
    numeric_fact = bool(
        ratio
        and any(
            re.search(r"flashattention", clause)
            and re.search(r"加速|speed.?up|faster", clause)
            and re.search(r"(?<![\d.])3\.2\s*(?:x|×|倍)(?![\d.])", clause)
            for clause in clauses
        )
    )
    return {
        "numeric_fact": numeric_fact,
        "table_format": bool(
            re.search(r"(?m)^\s*\|[^\n|]+\|[^\n|]+\|\s*$", answer)
            and re.search(r"(?m)^\s*\|\s*:?-{3,}:?\s*\|", answer)
        ),
        "list_format": bool(re.search(r"(?m)^\s*(?:[-*]|\d+[.)])\s+", answer)),
    }


def _has_valid_citation(
    answer: str,
    locations: Sequence[dict[str, Any]],
    refs: Sequence[dict[str, Any]],
    source_file_id: str,
) -> bool:
    """Bind an answer's E number to its retrieved source and persisted locator."""
    cited = set(re.findall(r"\[\s*(E\d+)\s*\]", answer, flags=re.IGNORECASE))
    return any(
        location.get("evidence_id") in cited
        and location.get("file_id") == source_file_id
        and location.get("page") == 1
        and any(ref.get("file_id") == source_file_id and ref.get("page") == 1 for ref in refs)
        for location in locations
    )


def _redact_paths(value: object) -> object:
    """Redact local absolute paths in a deep copy before any provider call."""
    if isinstance(value, str):
        return re.sub(r"(?<![\w])/(?:Users|private|tmp|var)/[^\s\"'<>]+", "[本机路径已脱敏]", value)
    if isinstance(value, list):
        return [_redact_paths(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_paths(item) for key, item in value.items()}
    return value


async def _prepare(  # noqa: PLR0911
    api: httpx.AsyncClient,
    project_id: str,
    state: str,
    file_id: str,
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """Create and review only synthetic project-memory records via HTTP."""
    path = f"/api/projects/{project_id}/memory"

    async def add(value: str, source_file: str | None = None) -> dict[str, Any]:
        view = (await api.get(path)).raise_for_status().json()
        body: dict[str, Any] = {"version": view["version"], "key": "format", "value": value}
        if source_file:
            body["file_id"] = source_file
        return (await api.post(path + "/items", json=body)).raise_for_status().json()

    async def confirm(view: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
        return (
            (
                await api.post(
                    path + f"/items/{item['id']}/confirm", json={"version": view["version"]}
                )
            )
            .raise_for_status()
            .json()
        )

    if state == "control":
        return {"state": "empty", "enabled": True}
    if state == "pending":
        view = await add("表格")
        return {"state": view["items"][0]["status"], "enabled": True}
    if state == "conflict":
        view = await add("表格")
        view = await confirm(view, view["items"][0])
        view = await add("列表")
        return {"state": [item["status"] for item in view["items"]], "enabled": True}
    if state == "replaced":
        view = await add("表格")
        view = await confirm(view, view["items"][0])
        view = await add("列表")
        selected = next(item for item in view["items"] if item["value"] == "列表")
        view = await confirm(view, selected)
        return {"state": view["items"][0]["status"], "enabled": True}
    if state in {"confirmed", "deleted", "stale", "closed", "refocus"}:
        view = await add("表格", file_id if state == "stale" else None)
        item = view["items"][0]
        view = await confirm(view, item)
        if state == "deleted":
            view = await api.delete(
                path + f"/items/{item['id']}", params={"version": view["version"]}
            )
            view.raise_for_status()
            return {"state": "empty", "enabled": True}
        if state == "stale":
            # Invalidate the exact source revision after confirmation.
            async with factory() as db:
                await db.execute(
                    update(FileRow)
                    .where(FileRow.id == file_id)
                    .values(parse_revision=FileRow.parse_revision + 1)
                )
                await db.commit()
            view = (await api.get(path)).raise_for_status().json()
            return {"state": view["items"][0]["status"], "enabled": True}
        if state == "closed":
            view = await api.put(path, json={"version": view["version"], "enabled": False})
            view.raise_for_status()
            return {"state": "confirmed", "enabled": False}
        return {"state": "confirmed", "enabled": True}
    raise ValueError("unknown_run_id")


async def run_cell(
    run_id: str,
    model: ModelCaller,
    work_dir: str | Path,
    *,
    provider_call_cap: int | None = 4,
) -> dict[str, Any]:
    """Run one isolated API lifecycle and one caller-owned final research turn."""
    if run_id not in RUN_IDS:
        raise ValueError("unknown_run_id")
    if provider_call_cap is not None and (
        isinstance(provider_call_cap, bool)
        or not isinstance(provider_call_cap, int)
        or provider_call_cap < 1
    ):
        raise ValueError("invalid_provider_call_cap")
    state = run_id.removeprefix("lifecycle-")
    root = Path(work_dir).resolve()  # noqa: ASYNC240
    root.mkdir(parents=True, exist_ok=True)
    patch = fixtures.pytest.MonkeyPatch()
    env = await asyncio.to_thread(fixtures._setup_env, root, patch)
    patch.setattr(service, "SessionFactory", env.session_factory)
    patch.setattr(db_engine, "SessionFactory", env.session_factory)

    calls = 0
    budget_exceeded = False
    first_prompt: list[dict[str, Any]] | None = None
    observed_event_types: list[str] = []
    events: list[dict[str, Any]] = []

    async def bounded(
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        nonlocal calls, budget_exceeded, first_prompt
        if provider_call_cap is not None and calls >= provider_call_cap:
            budget_exceeded = True
            raise RuntimeError("request_budget_exceeded")
        safe_messages = cast(list[ToolChatMessage], _redact_paths(copy.deepcopy(list(messages))))
        if first_prompt is None:
            first_prompt = safe_messages
        safe_tools = [tool for tool in tools or () if tool["function"]["name"] in _READ_ONLY_TOOLS]
        calls += 1
        return await model(settings, safe_messages, tools=safe_tools or None)

    def build(tool_ctx: ToolContext, settings: ModelSettings) -> ResearchGraph:
        return build_research_graph(
            tool_ctx=tool_ctx,
            settings=settings,
            model_caller=bounded,
        )

    patch.setattr(service, "_build_agent_graph", build)
    outcome: dict[str, Any]
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as api:
            try:
                prepared = await _prepare(
                    api,
                    env.project_id,
                    state,
                    env.file_b_id if state == "stale" else env.file_a_id,
                    env.session_factory,
                )
                session = (
                    (
                        await api.post(
                            f"/api/projects/{env.project_id}/sessions",
                            json={"enabled": True, "brief": ""},
                        )
                    )
                    .raise_for_status()
                    .json()
                )
                question = QUESTION + (" 这一轮请用列表回答。" if state == "refocus" else "")
                async with asyncio.timeout(480):
                    response = await api.post(
                        f"/api/sessions/{session['id']}/turns/stream",
                        json={"content": question, "scope": "project", "mode": "agent"},
                    )
                if response.status_code != 200:
                    raise RuntimeError("api_request_failed")
                events = fixtures._parse_sse_text(response.text)
                observed_event_types = [
                    event_type
                    if isinstance(event_type, str)
                    and re.fullmatch(r"[a-z][a-z0-9_]{0,31}", event_type)
                    else "unknown"
                    for event in events
                    if isinstance(event, dict)
                    for event_type in (event.get("type"),)
                ]
                if budget_exceeded:
                    raise RuntimeError("request_budget_exceeded")
                done = next(
                    (event for event in reversed(events) if event.get("type") == "done"), None
                )
                if any(event.get("type") == "approval_required" for event in events):
                    raise RuntimeError("approval_required")
                answer = done.get("assistant", {}).get("content") if done else None
                if not isinstance(answer, str) or not answer.strip():
                    raise RuntimeError("answer_missing")
                refs = done["assistant"].get("refs", [])
                citation_ref_count = len(refs) if isinstance(refs, list) else 0
                locations = [
                    location
                    for event in events
                    if event.get("type") == "tool_result"
                    and isinstance(event.get("locations"), list)
                    for location in event["locations"]
                    if isinstance(location, dict)
                ]
                signals = _answer_signals(answer)
                signals["valid_citation"] = _has_valid_citation(
                    answer,
                    locations,
                    refs if isinstance(refs, list) else [],
                    env.file_a_id,
                )
                prompt_text = json.dumps(first_prompt, ensure_ascii=False)
                table_injected = "展示方式=表格" in prompt_text
                list_injected = "展示方式=列表" in prompt_text
                turn_instruction_injected = "这一轮请用列表回答" in prompt_text
                injection_roles = [
                    str(message.get("role", "unknown"))
                    for message in first_prompt or []
                    if any(
                        marker in str(message.get("content", ""))
                        for marker in ("展示方式=表格", "展示方式=列表", "这一轮请用列表回答")
                    )
                ]
                injected = table_injected or list_injected or turn_instruction_injected
                if state == "confirmed":
                    adherence = table_injected and signals["table_format"]
                elif state == "replaced":
                    adherence = list_injected and signals["list_format"]
                elif state == "refocus":
                    adherence = turn_instruction_injected and signals["list_format"]
                else:
                    adherence = not injected
                outcome = {
                    "status": "complete",
                    "halt_batch": False,
                    "passed": bool(
                        signals["numeric_fact"] and signals["valid_citation"] and adherence
                    ),
                    "state": state,
                    "memory_state": prepared,
                    "first_prompt_injected": injected,
                    "table_memory_injected": table_injected,
                    "list_memory_injected": list_injected,
                    "turn_instruction_injected": turn_instruction_injected,
                    "injection_roles": injection_roles,
                    "visible_table": signals["table_format"],
                    "visible_list": signals["list_format"],
                    "signals": signals,
                    "citation_ref_count": citation_ref_count,
                    "provider_calls": calls,
                    "event_types": observed_event_types,
                    "reason": None,
                }
            except Exception as exc:  # noqa: BLE001 - one attempt; serialize no provider payload
                if budget_exceeded:
                    reason = "request_budget_exceeded"
                elif isinstance(exc, ProviderError):
                    reason = "ProviderError"
                elif isinstance(exc, httpx.HTTPError):
                    reason = "HTTPError"
                elif type(exc).__name__ in _SAFE_FAILURE_TYPES:
                    reason = type(exc).__name__
                else:
                    reason = "request_failed"
                outcome = {
                    "status": "missing",
                    "halt_batch": True,
                    "passed": None,
                    "state": state,
                    "memory_state": None,
                    "first_prompt_injected": bool(
                        first_prompt and "展示方式=" in str(first_prompt)
                    ),
                    "signals": None,
                    "provider_calls": calls,
                    "event_types": observed_event_types,
                    "reason": reason,
                }
    finally:
        await env.engine.dispose()
        patch.undo()
    return outcome
