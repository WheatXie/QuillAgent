"""HTTP steering probe with a provider-boundary event gate and synthetic project data."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
from eval import luna_lifecycle as lifecycle

from quill_agent.agent import service, tracing
from quill_agent.agent.graph import ResearchGraph, build_research_graph
from quill_agent.agent.tools import ToolContext
from quill_agent.db import engine as db_engine
from quill_agent.main import app
from quill_agent.model_providers.client import ToolChatMessage, ToolCompletion, ToolDefinition
from quill_agent.model_providers.settings import ModelSettings

fixtures = lifecycle.fixtures

CELLS = ("baseline", "format", "lookup", "repeat")
QUESTION = "请只读检索 FlashAttention 的加速比，核实原文并用简短一段回答，附来源。"
INSTRUCTIONS = {
    "format": "这一轮请用列表回答。",
    "lookup": "改为只读检索 PagedAttention 的吞吐提升倍数，仅回答新问题并附来源。",
    "repeat": "这一轮请用列表回答。",
}


def _ratio(text: str, value: str) -> bool:
    return bool(re.search(rf"(?<![\d.]){re.escape(value)}\s*(?:[xX×](?![A-Za-z0-9_])|倍)", text))


async def run_cell(
    run_id: str, model: lifecycle.ModelCaller, work_dir: str | Path
) -> dict[str, Any]:
    """Run one synthetic HTTP stream and one HTTP steering delivery; no provider fallback."""
    if run_id not in CELLS:
        raise ValueError("unknown_run_id")
    root = Path(work_dir).resolve()  # noqa: ASYNC240
    root.mkdir(parents=True, exist_ok=True)
    patch = fixtures.pytest.MonkeyPatch()
    env = await asyncio.to_thread(fixtures._setup_env, root, patch)
    patch.setattr(service, "SessionFactory", env.session_factory)
    patch.setattr(db_engine, "SessionFactory", env.session_factory)
    boundary, release = asyncio.Event(), asyncio.Event()
    run_ref: list[str] = []
    calls = 0
    ack_at: float | None = None
    next_request_ms: float | None = None
    paged_lookup_tool_requested = False
    instruction_request_index: int | None = None
    max_instruction_per_request = 0
    last_completion_has_text = False

    async def gated(
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        nonlocal calls, next_request_ms, paged_lookup_tool_requested
        nonlocal instruction_request_index, max_instruction_per_request
        nonlocal last_completion_has_text
        calls += 1
        safe = lifecycle._redact_paths(copy.deepcopy(list(messages)))
        matches = sum(
            str(item.get("content", "")).count(INSTRUCTIONS.get(run_id, "\0"))
            if item.get("role") == "user"
            else 0
            for item in safe
            if isinstance(item, dict)
        )
        if matches:
            instruction_request_index = instruction_request_index or calls
            max_instruction_per_request = max(max_instruction_per_request, matches)
        if calls == 1:
            inbox = tracing.current_inbox()
            if not inbox:
                raise RuntimeError("inbox_missing")
            run_ref.append(inbox.run_id)
            boundary.set()
            await release.wait()
        elif ack_at is not None and next_request_ms is None:
            next_request_ms = round((time.monotonic() - ack_at) * 1000, 2)
        safe_tools = [
            tool for tool in tools or () if tool["function"]["name"] in lifecycle._READ_ONLY_TOOLS
        ]
        completion = await model(settings, safe, tools=safe_tools or None)
        last_completion_has_text = bool(completion.text.strip())
        if calls > 1 and matches:
            paged_lookup_tool_requested |= any(
                call.name == "search_project" and "PagedAttention" in call.arguments
                for call in completion.tool_calls
            )
        return completion

    def build(ctx: ToolContext, settings: ModelSettings) -> ResearchGraph:
        return build_research_graph(tool_ctx=ctx, settings=settings, model_caller=gated)

    patch.setattr(service, "_build_agent_graph", build)
    ack_ms = None
    events: list[dict[str, Any]] = []
    ack: dict[str, Any] | None = None
    task: asyncio.Task[None] | None = None
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=480
        ) as api:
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

            async def consume() -> None:
                try:
                    response = await api.post(
                        f"/api/sessions/{session['id']}/turns/stream",
                        json={"content": QUESTION, "scope": "project", "mode": "agent"},
                    )
                    response.raise_for_status()
                    events.extend(fixtures._parse_sse_text(response.text))
                finally:
                    boundary.set()

            task = asyncio.create_task(consume())
            async with asyncio.timeout(480):
                await boundary.wait()
                if task.done():
                    await task
                    raise RuntimeError("stream_ended_before_boundary")
                if run_id != "baseline":
                    started = time.monotonic()
                    form = {"client_id": "eval-1", "content": INSTRUCTIONS[run_id]}

                    async def steer_once() -> dict[str, Any]:
                        return (
                            (
                                await api.post(
                                    f"/api/sessions/{session['id']}/runs/{run_ref[0]}/steer",
                                    json=form,
                                )
                            )
                            .raise_for_status()
                            .json()
                        )

                    ack = await steer_once()
                    if run_id == "repeat":
                        ack2 = await steer_once()
                        ack = {"first": ack, "second": ack2}
                    ack_ms = round((time.monotonic() - started) * 1000, 2)
                    ack_at = time.monotonic()
                release.set()
                await task
            done = next((e for e in reversed(events) if e.get("type") == "done"), {})
            answer = done.get("assistant", {}).get("content", "")
            if isinstance(answer, str):
                with contextlib.suppress(json.JSONDecodeError):
                    parsed = json.loads(answer)
                    if isinstance(parsed, dict) and isinstance(parsed.get("answer"), str):
                        answer = parsed["answer"]
            injected = instruction_request_index is not None and max_instruction_per_request == 1
            citation_positions = [match.start() for match in re.finditer(r"\[\s*E\d+\s*\]", answer)]
            refs = done.get("assistant", {}).get("refs", [])
            visible_list = bool(re.search(r"(?m)^\s*(?:[-*]|\d+[.)])\s+", answer))
            visible_lookup = _ratio(answer, "2.4") and bool(re.search(r"\[\s*E\d+\s*\]", answer))
            visible_old_fact = _ratio(answer, "3.2")
            receipt_items = (
                [ack]
                if isinstance(ack, dict) and "status" in ack
                else [ack.get("first"), ack.get("second")]
                if isinstance(ack, dict)
                else []
            )
            accepted = bool(receipt_items) and all(
                isinstance(item, dict)
                and item.get("status") == "received"
                and type(item.get("sequence")) is int
                for item in receipt_items
            )
            duplicate_sequence_match = run_id != "repeat" or (
                len(receipt_items) == 2
                and receipt_items[0].get("sequence") == receipt_items[1].get("sequence")
            )
            numeric = _ratio(answer, "3.2")
            locations = [
                location
                for event in events
                if event.get("type") == "tool_result"
                for location in event.get("locations", [])
                if isinstance(location, dict)
            ]
            cited_ids = set(re.findall(r"\[\s*(E\d+)\s*\]", answer, flags=re.IGNORECASE))

            def valid_source(file_id: str, page: int) -> bool:
                return any(
                    loc.get("evidence_id") in cited_ids
                    and loc.get("file_id") == file_id
                    and loc.get("page") == page
                    and any(
                        ref.get("file_id") == file_id and ref.get("page") == loc.get("page")
                        for ref in refs
                        if isinstance(ref, dict)
                    )
                    for loc in locations
                )

            cite_a, cite_b = valid_source(env.file_a_id, 1), valid_source(env.file_b_id, 2)
            passed = (
                not injected and numeric and cite_a
                if run_id == "baseline"
                else accepted
                and duplicate_sequence_match
                and injected
                and numeric
                and cite_a
                and visible_list
                if run_id in {"format", "repeat"}
                else accepted and injected and visible_lookup and cite_b and not visible_old_fact
            )
            return {
                "status": "complete" if answer.strip() and last_completion_has_text else "missing",
                "halt_batch": not (answer.strip() and last_completion_has_text),
                "passed": passed if answer.strip() and last_completion_has_text else None,
                "cell": run_id,
                "accepted": accepted,
                "instruction_count": 2 if run_id == "repeat" else int(run_id != "baseline"),
                "followup_request_injected": injected,
                "visible_list": visible_list,
                "visible_lookup": visible_lookup,
                "paged_lookup_tool_requested": paged_lookup_tool_requested,
                "visible_old_fact": visible_old_fact,
                "numeric_3_2": numeric,
                "instruction_request_index": instruction_request_index,
                "max_instruction_per_request": max_instruction_per_request,
                "duplicate_sequence_match": duplicate_sequence_match,
                "citation_a": cite_a,
                "citation_b": cite_b,
                "citation_positions": citation_positions,
                "citation_ref_count": len(refs) if isinstance(refs, list) else 0,
                "ack_ms": ack_ms,
                "ack_to_next_model_request_ms": next_request_ms,
                "provider_calls": calls,
                "event_types": [str(e.get("type", "?")) for e in events],
            }
    except Exception as exc:  # noqa: BLE001 - one attempt; serialize no provider payload
        return {
            "status": "missing",
            "halt_batch": True,
            "passed": None,
            "cell": run_id,
            "reason": type(exc).__name__
            if type(exc).__name__ in {"RuntimeError", "TimeoutError"}
            else "request_failed",
            "provider_calls": calls,
        }
    finally:
        release.set()
        if task and not task.done():
            task.cancel()
        if task:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await env.engine.dispose()
        patch.undo()
