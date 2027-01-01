"""Offline checks for the HTTP steering boundary and evidence-backed outcomes."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence
from pathlib import Path

import luna_steering as probe
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings


class _Model:
    def __init__(self) -> None:
        self.calls = 0
        self.searches: list[str] = []
        self.format_requested = False
        self.lookup_requested = False

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        del tools
        self.calls += 1
        prompt = json.dumps(messages, ensure_ascii=False)
        if self.calls == 1:
            return ToolCompletion("", "", (ToolCallRequest("files", "list_files", "{}"),), None)
        if self.calls == 2:
            self.lookup_requested = "吞吐提升倍数" in prompt
            self.format_requested = "这一轮请用列表回答。" in prompt
            query = "PagedAttention" if self.lookup_requested else "FlashAttention speedup"
            self.searches.append(query)
            return ToolCompletion(
                "",
                "",
                (
                    ToolCallRequest(
                        "search", "search_project", json.dumps({"query": query, "top_k": 1})
                    ),
                ),
                None,
            )
        if self.lookup_requested:
            cited = re.findall(r"\bE\d+\b", json.dumps(messages, ensure_ascii=False))[-1:]
            citation = cited[0] if cited else "E1"
            answer = f"PagedAttention 吞吐提升 2.4× [{citation}]"
        elif self.format_requested:
            cited = re.findall(r"\bE\d+\b", json.dumps(messages, ensure_ascii=False))[-1:]
            citation = cited[0] if cited else "E1"
            answer = f"- FlashAttention 加速比 3.2× [{citation}]"
        else:
            answer = "FlashAttention 加速比 3.2× [E1]"
            citation = "E1"
        return ToolCompletion(
            json.dumps(
                {"answer": answer, "citations": [citation], "evidence_insufficient": False},
                ensure_ascii=False,
            ),
            "",
            (),
            None,
        )


def _run(cell: str, model: _Model, tmp_path: Path) -> dict[str, object]:
    return asyncio.run(probe.run_cell(cell, model, tmp_path / cell))


def test_control_and_format_require_numeric_citation_and_injected_user_turn(tmp_path: Path) -> None:
    """Control and format cells need source A, its value, and the intended layout."""
    control_model, format_model = _Model(), _Model()
    control = _run("baseline", control_model, tmp_path)
    changed = _run("format", format_model, tmp_path)
    assert control["status"] == changed["status"] == "complete", (
        control.get("reason"),
        changed.get("reason"),
    )
    assert control["passed"] is True and len(control_model.searches) == 1, tuple(
        control.get(field)
        for field in ("numeric_3_2", "citation_a", "accepted", "followup_request_injected")
    )
    assert changed["passed"] is True and changed["visible_list"] is True
    assert changed["followup_request_injected"] is True
    assert changed["ack_to_next_model_request_ms"] is not None


def test_lookup_switches_result_and_idempotent_redelivery_is_one_instruction(
    tmp_path: Path,
) -> None:
    """Lookup must switch to B and same-key redelivery must inject only once."""
    lookup_model, repeat_model = _Model(), _Model()
    lookup = _run("lookup", lookup_model, tmp_path)
    repeat = _run("repeat", repeat_model, tmp_path)
    assert lookup["passed"] is True and lookup_model.searches == ["PagedAttention"], tuple(
        lookup.get(field)
        for field in (
            "visible_lookup",
            "visible_old_fact",
            "citation_b",
            "paged_lookup_tool_requested",
            "followup_request_injected",
            "instruction_request_index",
            "max_instruction_per_request",
        )
    )
    assert lookup["visible_lookup"] is True and lookup["visible_old_fact"] is False
    assert lookup["paged_lookup_tool_requested"] is True
    assert repeat["passed"] is True and repeat_model.searches == ["FlashAttention speedup"]
    assert repeat["max_instruction_per_request"] == 1
    assert repeat["duplicate_sequence_match"] is True
    assert "answer" not in json.dumps(repeat)


def test_ratio_boundaries_and_provider_failure_are_missing(tmp_path: Path) -> None:
    """Near-miss values do not score, and a failed caller returns a missing cell."""
    assert probe._ratio("加速比 3.2×", "3.2")
    assert probe._ratio("加速比 3.2 倍的提升。", "3.2")
    assert probe._ratio("speedup is 3.2x.", "3.2")
    assert not probe._ratio("加速比 13.2x", "3.2")
    assert not probe._ratio("3.2xfoo", "3.2")

    class _NoAnswer(_Model):
        async def __call__(self, *args: object, **kwargs: object) -> ToolCompletion:
            del args, kwargs
            self.calls += 1
            return ToolCompletion("", "", (), None)

    no_answer = asyncio.run(probe.run_cell("baseline", _NoAnswer(), tmp_path / "empty"))
    assert no_answer["status"] == "missing" and no_answer["passed"] is None

    class _Fail:
        async def __call__(self, *_args: object, **_kwargs: object) -> ToolCompletion:
            raise RuntimeError("synthetic failure")

    result = asyncio.run(probe.run_cell("lookup", _Fail(), tmp_path / "failed"))  # type: ignore[arg-type]
    assert result["status"] == "missing" and result["passed"] is None
    assert "synthetic failure" not in json.dumps(result)
