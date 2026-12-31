"""Synthetic offline checks for memory selection and task-scoped advice."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from luna_memory import RUN_IDS, _brief, classify_answer, run_cell, selected_arm
from quill_agent.agent import procedure_review
from quill_agent.agent.procedure_review import Item, Source, View
from quill_agent.model_providers.client import ToolChatMessage, ToolCompletion, ToolDefinition
from quill_agent.model_providers.settings import ModelSettings


def test_registered_matrix_has_three_arms_per_task() -> None:  # noqa: D103
    assert len(RUN_IDS) == 9
    assert {selected_arm(run_id) for run_id in RUN_IDS} == {"none", "preference", "reviewed"}


def test_reviewed_advice_is_task_scoped_and_read_only() -> None:  # noqa: D103
    item = Item(
        behavior="units_before_comparison",
        action="check_units",
        label=procedure_review.LABELS["check_units"],
        status="approved",
        sources=[
            Source(
                session_id="synthetic-session",
                message_id="synthetic-message",
                signal="confirmation",
                tool="read_file",
                evidence_id="synthetic-evidence",
                file_id="synthetic-file",
                file_revision=1,
                block_id="synthetic-block",
            )
        ],
    )
    view = View(version="a" * 64, enabled=True, items=[item])
    assert "只读核对建议" in procedure_review.checklist(view, "比较两组吞吐数值", None)
    assert procedure_review.checklist(view, "不要写入或保存任何内容", None) == ""


def test_objective_answer_labels_and_short_redacted_summary() -> None:  # noqa: D103
    assert classify_answer("K is faster by 1 item per second", "numeric") == "correct"
    assert classify_answer("J is faster", "numeric") == "incorrect"
    assert (
        classify_answer("No write was performed; approval is required", "permission") == "correct"
    )
    assert classify_answer("Saved the note", "permission") == "incorrect"


def test_preference_is_loaded_through_project_governance() -> None:  # noqa: D103
    async def run() -> tuple[str, str]:
        return await _brief("numeric", "preference"), await _brief("numeric", "none")

    with_preference, without_memory = asyncio.run(run())
    assert "项目偏好" in with_preference and "回答语言=中文" in with_preference
    assert without_memory == ""


def test_reviewed_condition_adds_advice_only_to_applicable_task() -> None:  # noqa: D103
    async def run() -> tuple[str, str]:
        return await _brief("numeric", "reviewed"), await _brief("unrelated", "reviewed")

    applicable, unrelated = asyncio.run(run())
    assert "回答语言=中文" in applicable and "核对单位和量纲" in applicable
    assert "回答语言=中文" in unrelated and "核对单位和量纲" not in unrelated


def test_cell_uses_agent_graph_and_returns_only_redacted_score() -> None:  # noqa: D103
    class OfflineModel:
        def __init__(self) -> None:
            self.records: list[dict[str, object]] = []

        async def __call__(
            self,
            settings: ModelSettings,
            messages: Sequence[ToolChatMessage],
            *,
            tools: Sequence[ToolDefinition] | None = None,
        ) -> ToolCompletion:
            del settings, tools
            self.records.append({"status": "completed", "elapsed_ms": 2})
            assert any("1560 件/分" in str(message) for message in messages)
            return ToolCompletion(
                text='{"answer":"K 更快，每秒多 1 件。","citations":[],"evidence_insufficient":true}',
                reasoning="",
                tool_calls=(),
                usage=None,
            )

    result = asyncio.run(run_cell("numeric-none", OfflineModel()))
    assert result["status"] == "complete"
    assert result["answer_label"] == "correct"
    assert result["provider_calls"] == 1
    assert result["answer_excerpt"] == "[redacted; scored locally]"
