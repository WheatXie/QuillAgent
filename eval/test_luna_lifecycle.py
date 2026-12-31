"""Short offline contracts for the API-backed lifecycle probe."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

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

    def __init__(self) -> None:
        self.sent: list[list[dict[str, Any]]] = []
        self.turn = 0

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,  # noqa: ARG002
    ) -> ToolCompletion:
        self.sent.append([dict(row) for row in messages])
        self.turn += 1
        if self.turn == 1:
            return ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(ToolCallRequest("lifecycle_list", "list_files", "{}"),),
                usage=None,
            )
        if self.turn == 2:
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
        if "展示方式=列表" in prompt or "本轮请用列表" in prompt:
            answer = "- 加速比：3.2x [E1]"
        elif "展示方式=表格" in prompt:
            answer = "| 加速比 | 来源 |\n|---|---|\n| 3.2x | [E1] |"
        else:
            answer = "3.2x [E1]"
        return ToolCompletion(
            text=json.dumps(
                {"answer": answer, "citations": ["E1"], "evidence_insufficient": False},
                ensure_ascii=False,
            ),
            reasoning="",
            tool_calls=(),
            usage=None,
        )


def test_answer_signals_are_redacted_booleans() -> None:
    """Only objective signal booleans leave the local scorer."""
    scored = luna_lifecycle._answer_signals("| 3.2x | [E1] |", 1)
    assert scored == {
        "numeric_fact": True,
        "valid_citation": True,
        "table_format": True,
        "list_format": False,
    }


def test_confirmed_preference_flows_through_http_to_fresh_session(tmp_path: Path) -> None:
    """A confirmed preference reaches the actual first provider prompt."""
    model = _Model()
    result = asyncio.run(luna_lifecycle.run_cell("lifecycle-confirmed", model, tmp_path))

    assert result["status"] == "complete", result
    assert result["passed"] is True
    assert result["memory_state"] == {"state": "confirmed", "enabled": True}
    assert result["first_prompt_injected"] is True
    assert result["signals"] == {
        "numeric_fact": True,
        "valid_citation": True,
        "table_format": True,
        "list_format": False,
    }
    assert result["citation_ref_count"] > 0
    assert len(model.sent) == 3
    assert "3.2x" not in json.dumps(result)


def test_unconfirmed_preference_does_not_enter_prompt(tmp_path: Path) -> None:
    """A pending item stays out of the new session's first prompt."""
    model = _Model()
    result = asyncio.run(luna_lifecycle.run_cell("lifecycle-pending", model, tmp_path))

    assert result["status"] == "complete", result
    assert result["passed"] is True
    assert result["memory_state"]["state"] == "pending"
    assert result["first_prompt_injected"] is False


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
        assert result["status"] == "complete", result
        assert result["passed"] is True, (
            run_id,
            result.get("signals"),
            result.get("first_prompt_injected"),
            result.get("reason"),
        )
        state = result["memory_state"]
        assert state["state"] == status, (run_id, state)
        assert result["first_prompt_injected"] is injected, (run_id, result)
