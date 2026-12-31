"""One-cell, API-backed cross-session preference lifecycle probe.

Preparation uses the production ASGI API and synthetic state only. The caller
supplied model is invoked solely for the final, fresh-session research turn.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

import httpx
import test_agent_approval_stream as fixtures
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from quill_agent.agent import service
from quill_agent.agent.graph import ResearchGraph, build_research_graph
from quill_agent.agent.tools import ToolContext
from quill_agent.db import engine as db_engine
from quill_agent.db.models import File as FileRow
from quill_agent.main import app
from quill_agent.model_providers.client import (
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

QUESTION = "请根据项目文献说明 FlashAttention 的加速比，并给出来源引用。"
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
_STATE = {run_id.removeprefix("lifecycle-"): run_id for run_id in RUN_IDS}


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


def _answer_signals(answer: str, citation_ref_count: int) -> dict[str, bool]:
    """Score only observable numeric, citation, and presentation signals."""
    text = answer.casefold()
    return {
        "numeric_fact": bool(re.search(r"(?<!\d)3\.2\s*x", text)),
        "valid_citation": bool(re.search(r"\[e1\]", text) and citation_ref_count > 0),
        "table_format": bool(re.search(r"(?m)^\s*\|.*\|\s*$", answer)),
        "list_format": bool(re.search(r"(?m)^\s*(?:[-*]|\d+[.)])\s+", answer)),
    }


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
        await add("表格")
        view = await add("列表")
        return {"state": [item["status"] for item in view["items"]], "enabled": True}
    if state == "replaced":
        view = await add("表格")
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
                    update(FileRow).where(FileRow.id == file_id).values(parse_revision=3)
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


async def run_cell(run_id: str, model: ModelCaller, work_dir: str | Path) -> dict[str, Any]:
    """Run one isolated API lifecycle and one caller-owned final research turn."""
    if run_id not in RUN_IDS:
        raise ValueError("unknown_run_id")
    state = run_id.removeprefix("lifecycle-")
    root = Path(work_dir).resolve()  # noqa: ASYNC240
    root.mkdir(parents=True, exist_ok=True)
    patch = fixtures.pytest.MonkeyPatch()
    env = await asyncio.to_thread(fixtures._setup_env, root, patch)
    if state == "stale":
        async with env.session_factory() as db:
            await db.execute(
                update(FileRow).where(FileRow.id == env.file_a_id).values(parse_revision=2)
            )
            await db.commit()
    patch.setattr(service, "SessionFactory", env.session_factory)
    patch.setattr(db_engine, "SessionFactory", env.session_factory)

    calls = 0
    first_prompt: list[dict[str, Any]] | None = None

    async def bounded(
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        nonlocal calls, first_prompt
        calls += 1
        if calls > 4:
            raise RuntimeError("request_budget_exceeded")
        if first_prompt is None:
            first_prompt = [dict(message) for message in messages]
        dumped = json.dumps(messages, ensure_ascii=False)
        if str(root) in dumped or "/Users/" in dumped or "/private/tmp/" in dumped:
            raise RuntimeError("local_path_blocked")
        return await model(settings, messages, tools=tools)

    def build(tool_ctx: ToolContext, settings: ModelSettings) -> ResearchGraph:
        return build_research_graph(
            tool_ctx=replace(tool_ctx, sandbox_mode="subprocess"),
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
                    api, env.project_id, state, env.file_a_id, env.session_factory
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
                if state == "refocus":
                    await api.put(
                        f"/api/sessions/{session['id']}/memory",
                        json={"enabled": True, "brief": "本轮请用列表。"},
                    )
                response = await api.post(
                    f"/api/sessions/{session['id']}/turns/stream",
                    json={"content": QUESTION, "scope": "project", "mode": "agent"},
                )
                if response.status_code != 200:
                    raise RuntimeError("api_request_failed")
                events = fixtures._parse_sse_text(response.text)
                done = next(
                    (event for event in reversed(events) if event.get("type") == "done"), None
                )
                if not done or not isinstance(done.get("assistant", {}).get("content"), str):
                    raise RuntimeError("answer_missing")
                answer = done["assistant"]["content"]
                refs = done["assistant"].get("refs", [])
                citation_ref_count = len(refs) if isinstance(refs, list) else 0
                signals = _answer_signals(answer, citation_ref_count)
                target = "list_format" if state in {"replaced", "refocus"} else "table_format"
                expected = state in {"confirmed", "replaced", "refocus"}
                prompt_text = str(first_prompt)
                injected = bool(
                    first_prompt
                    and any(
                        marker in prompt_text
                        for marker in ("展示方式=表格", "展示方式=列表", "本轮请用列表")
                    )
                )
                outcome = {
                    "status": "complete",
                    "halt_batch": False,
                    "passed": bool(
                        signals["numeric_fact"]
                        and signals["valid_citation"]
                        and (signals[target] if expected else not injected)
                    ),
                    "state": state,
                    "memory_state": prepared,
                    "first_prompt_injected": injected,
                    "expected_preference_signal": target if expected else None,
                    "signals": signals,
                    "citation_ref_count": citation_ref_count,
                    "provider_calls": calls,
                    "reason": None,
                }
            except Exception as exc:  # noqa: BLE001 - one attempt; serialize no provider payload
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
                    "reason": type(exc).__name__,
                }
    finally:
        await env.engine.dispose()
        patch.undo()
    return outcome
