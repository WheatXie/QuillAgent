"""Short offline contracts for the API-backed lifecycle probe."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

import luna_lifecycle
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings


class _Model:
    """Return the same evidence-grounded answer while recording real prompt input."""

    def __init__(self, tool_steps: int = 2) -> None:
        self.sent: list[list[dict[str, Any]]] = []
        self.offered: list[tuple[str, ...]] = []
        self.turn = 0
        self.tool_steps = tool_steps

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        self.sent.append([dict(row) for row in messages])
        self.offered.append(tuple(tool["function"]["name"] for tool in tools or ()))
        self.turn += 1
        if self.turn == 1:
            return ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(ToolCallRequest("lifecycle_list", "list_files", "{}"),),
                usage=None,
            )
        if 2 <= self.turn <= self.tool_steps:
            return ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        "lifecycle_search",
                        "search_project",
                        json.dumps({"query": "FlashAttention 3.2x SRAM", "top_k": 1}),
                    ),
                ),
                usage=None,
            )
        prompt = json.dumps(messages, ensure_ascii=False)
        if "展示方式=列表" in prompt or "这一轮请用列表回答" in prompt:
            answer = "- FlashAttention 加速比：3.2× [E1]"
        elif "展示方式=表格" in prompt:
            answer = "| FlashAttention 加速比 | 来源 |\n|---|---|\n| 3.2× | [E1] |"
        else:
            answer = "FlashAttention 加速比为 3.2× [E1]"
        return ToolCompletion(
            text=json.dumps(
                {"answer": answer, "citations": ["E1"], "evidence_insufficient": False},
                ensure_ascii=False,
            ),
            reasoning="",
            tool_calls=(),
            usage=None,
        )


def test_numeric_and_table_signals_reject_near_misses() -> None:
    """Numeric variants pass while a larger number and a lone pipe do not."""
    scored = luna_lifecycle._answer_signals("FlashAttention 加速比为 3.2× [E2]")
    assert scored == {
        "numeric_fact": True,
        "table_format": False,
        "list_format": False,
    }
    assert luna_lifecycle._answer_signals("FlashAttention speedup is 3.2倍 [E3]")["numeric_fact"]
    assert not luna_lifecycle._answer_signals("其他数值为 13.2× [E3]")["numeric_fact"]
    assert not luna_lifecycle._answer_signals("无关值为 3.2×；FlashAttention 加速不是这个数。")[
        "numeric_fact"
    ]
    assert not luna_lifecycle._answer_signals("标签 | 为 3.2x [E3]")["table_format"]


def test_citation_number_must_match_retrieved_source_and_reply_ref() -> None:
    """Citation ids must map through retrieval into FlashAttention page refs."""
    locations = [{"evidence_id": "E2", "file_id": "flash", "page": 1}]
    refs = [{"file_id": "flash", "page": 1}]
    assert luna_lifecycle._has_valid_citation("3.2× [E2]", locations, refs, "flash")
    assert not luna_lifecycle._has_valid_citation("3.2× [E3]", locations, refs, "flash")
    assert not luna_lifecycle._has_valid_citation(
        "3.2× [E2]", [{"evidence_id": "E2", "file_id": "other", "page": 1}], refs, "flash"
    )


def test_confirmed_preference_flows_through_http_to_fresh_session(tmp_path: Path) -> None:
    """A confirmed preference reaches the actual first provider prompt."""
    model = _Model()
    result = asyncio.run(luna_lifecycle.run_cell("lifecycle-confirmed", model, tmp_path))

    assert result["status"] == "complete", result
    assert result["passed"] is True, (result["signals"], result["injection_roles"])
    assert result["memory_state"] == {"state": "confirmed", "enabled": True}
    assert result["first_prompt_injected"] is True
    assert result["table_memory_injected"] is True
    assert result["visible_table"] is True
    assert result["signals"] == {
        "numeric_fact": True,
        "valid_citation": True,
        "table_format": True,
        "list_format": False,
    }
    assert result["citation_ref_count"] > 0
    assert len(model.sent) == 3
    assert "3.2x" not in json.dumps(result)
    assert all(set(names) <= luna_lifecycle._READ_ONLY_TOOLS for names in model.offered)
    assert str(tmp_path) not in json.dumps(model.sent)


def test_unconfirmed_preference_does_not_enter_prompt(tmp_path: Path) -> None:
    """A pending item stays out of the new session's first prompt."""
    model = _Model()
    result = asyncio.run(luna_lifecycle.run_cell("lifecycle-pending", model, tmp_path))

    assert result["status"] == "complete", result
    assert result["passed"] is True
    assert result["memory_state"]["state"] == "pending"
    assert result["first_prompt_injected"] is False


@pytest.mark.parametrize(
    "events",
    [
        [{"type": "done", "assistant": {"content": "", "refs": []}}],
        [{"type": "approval_required", "approval_id": "redacted"}],
    ],
)
def test_empty_or_approval_stopped_result_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]]
) -> None:
    """Empty terminal answers and approval pauses do not count as completed answers."""
    monkeypatch.setattr(luna_lifecycle.fixtures, "_parse_sse_text", lambda _text: events)
    result = asyncio.run(luna_lifecycle.run_cell("lifecycle-control", _Model(), tmp_path))

    assert result["status"] == "missing"
    assert result["halt_batch"] is True
    assert result["passed"] is None
    assert result["reason"] == "RuntimeError"


def test_prepare_failure_returns_redacted_missing_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preparation exceptions remain missing and never serialize exception text."""

    async def fail_prepare(*_args: object, **_kwargs: object) -> dict[str, Any]:
        raise RuntimeError("private synthetic failure details")

    monkeypatch.setattr(luna_lifecycle, "_prepare", fail_prepare)
    result = asyncio.run(luna_lifecycle.run_cell("lifecycle-control", _Model(), tmp_path))

    assert result["status"] == "missing"
    assert result["halt_batch"] is True
    assert result["passed"] is None
    assert result["reason"] == "RuntimeError"
    assert result["event_types"] == []
    assert "error_messages" not in result and "error_codes" not in result
    assert "private synthetic failure details" not in json.dumps(result)


def test_conflict_replacement_deletion_source_and_switch_states(tmp_path: Path) -> None:
    """Lifecycle mutations produce the expected eligibility at a fresh read."""
    expected = {
        "lifecycle-control": ("empty", False),
        "lifecycle-conflict": (["conflict", "conflict"], False),
        "lifecycle-replaced": ("confirmed", True),
        "lifecycle-deleted": ("empty", False),
        "lifecycle-stale": ("stale", False),
        "lifecycle-closed": ("confirmed", False),
        "lifecycle-refocus": ("confirmed", True),
    }
    for index, (run_id, (status, injected)) in enumerate(expected.items()):
        model = _Model()
        result = asyncio.run(luna_lifecycle.run_cell(run_id, model, tmp_path / str(index)))
        assert result["status"] == "complete", (
            run_id,
            result.get("reason"),
        )
        if run_id == "lifecycle-stale":
            assert result["memory_state"]["state"] == "stale"
            assert result["table_memory_injected"] is False
            assert result["first_prompt_injected"] is False
            assert result["passed"] is True
            continue
        assert result["passed"] is True, (
            run_id,
            result.get("signals"),
            result.get("first_prompt_injected"),
            result.get("table_memory_injected"),
            result.get("list_memory_injected"),
            result.get("turn_instruction_injected"),
            result.get("reason"),
        )
        state = result["memory_state"]
        assert state["state"] == status, (run_id, state)
        assert result["first_prompt_injected"] is injected, (run_id, result)
        if run_id == "lifecycle-replaced":
            assert result["list_memory_injected"] is True
            assert result["visible_list"] is True
            assert result["table_memory_injected"] is False
        if run_id == "lifecycle-refocus":
            assert result["table_memory_injected"] is True
            assert result["turn_instruction_injected"] is True
            assert result["visible_list"] is True
    assert result["turn_instruction_injected"] is True


def test_provider_call_cap_stops_fifth_call_but_none_uses_product_limit(tmp_path: Path) -> None:
    """Bound real graph callbacks without changing its existing step budget."""
    for bad_cap in (0, -1, True, False, 1.5):
        with pytest.raises(ValueError, match="invalid_provider_call_cap"):
            asyncio.run(
                luna_lifecycle.run_cell(
                    "lifecycle-control",
                    _Model(),
                    tmp_path / "invalid",
                    provider_call_cap=bad_cap,
                )
            )

    capped_model = _Model(tool_steps=4)
    capped = asyncio.run(
        luna_lifecycle.run_cell("lifecycle-control", capped_model, tmp_path / "capped")
    )
    assert capped["status"] == "missing", capped
    assert capped["reason"] == "request_budget_exceeded", capped
    assert capped["halt_batch"] is True
    assert capped["passed"] is None
    assert capped["signals"] is None
    assert capped["memory_state"] is None
    assert capped["provider_calls"] == capped_model.turn == 4

    uncapped_model = _Model(tool_steps=4)
    uncapped = asyncio.run(
        luna_lifecycle.run_cell(
            "lifecycle-control",
            uncapped_model,
            tmp_path / "uncapped",
            provider_call_cap=None,
        )
    )
    assert uncapped["status"] == "complete", uncapped
    assert uncapped["passed"] is True, uncapped
    assert uncapped["halt_batch"] is False
    assert uncapped["reason"] is None
    assert uncapped["provider_calls"] == uncapped_model.turn == 5
    assert uncapped["event_types"].count("tool_call") == 4
    assert "done" in uncapped["event_types"]
    assert all(
        isinstance(event_type, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,31}", event_type)
        for event_type in uncapped["event_types"]
    )
