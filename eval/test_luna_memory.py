"""Synthetic offline checks for memory selection and task-scoped advice."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from luna_memory import (
    RUN_IDS,
    _brief,
    _provider_metrics,
    _score_state,
    classify_answer,
    run_cell,
    selected_arm,
)
from quill_agent.agent import procedure_review
from quill_agent.agent.graph import NO_EVIDENCE_REPLY
from quill_agent.agent.procedure_review import Item, Source, View
from quill_agent.model_providers.client import (
    ProviderResponseError,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings


def test_registered_matrix_has_three_arms_per_task() -> None:  # noqa: D103
    assert len(RUN_IDS) == 23
    arms = {selected_arm(run_id) for run_id in RUN_IDS}
    assert arms == {"none", "preference", "reviewed", "control", "state"}
    registered = json.loads(
        (Path(__file__).parent / "registrations" / "luna-memory.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert registered["run_ids"] == RUN_IDS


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
    for wrong in (
        "J 比 K 快 1 件/秒",
        "K 比 J 慢 1 件/秒",
        "K 比 J 快 0.1 件/秒",
        "[E1] 知道 K",
    ):
        assert classify_answer(wrong, "numeric") == "incorrect"
    assert classify_answer("控制变量", "unrelated") == "incorrect"
    assert classify_answer("控制变量是实验中保持不变的因素", "unrelated") == "complete"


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


def test_pre_and_user_visible_answers_are_scored_separately() -> None:  # noqa: D103
    scored = _score_state(
        {
            "raw_answer": '{"answer":"K faster by 1 item per second","citations":[],"evidence_insufficient":false}',
            "final_answer": NO_EVIDENCE_REPLY,
        },
        "numeric",
    )
    assert scored["pre_label"] == "correct"
    assert scored["visible_label"] == "refusal"
    assert scored["final_state"] == "no_evidence_replacement"
    assert scored["passed"] is False
    assert "answer" not in scored
    cited_only = _score_state(
        {
            "raw_answer": '{"answer":"数据不足","citations":["E1 K is faster by 1 item per second"],"evidence_insufficient":false}',
            "final_answer": "数据不足。",
        },
        "numeric",
    )
    assert cited_only["pre_label"] == "incorrect"
    reasoning_only = _score_state(
        {
            "raw_answer": '{"answer":"无法确定","citations":[],"evidence_insufficient":true}',
            "final_answer": "无法确定。",
            "reasoning": "K is faster by 1 item per second",
        },
        "numeric",
    )
    assert reasoning_only["pre_label"] == "incorrect"
    no_answer = _score_state({"raw_answer": "", "final_answer": ""}, "numeric")
    assert no_answer["passed"] is None and no_answer["final_state"] == "no_model_answer"
    no_visible = _score_state({"raw_answer": '{"answer":"K 更快"}', "final_answer": ""}, "numeric")
    assert no_visible["passed"] is None and no_visible["final_state"] == "no_visible_answer"


def test_provider_metrics_sum_in_order_and_missing_stays_unknown() -> None:  # noqa: D103
    metrics = _provider_metrics(
        [
            {
                "status": "completed",
                "elapsed_ms": 12,
                "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
            },
            {
                "status": "completed",
                "elapsed_ms": 18,
                "usage": {"input_tokens": 20, "output_tokens": 3, "total_tokens": 23},
            },
        ]
    )
    assert metrics["elapsed_ms"] == 30
    assert metrics["input_tokens"] == 30
    assert metrics["output_tokens"] == 5
    assert metrics["total_tokens"] == 35
    assert [row["elapsed_ms"] for row in metrics["request_metrics"]] == [12, 18]
    partial = _provider_metrics([{"status": "completed", "elapsed_ms": 1}])
    assert partial["elapsed_ms"] == 1
    assert partial["input_tokens"] is None


def test_cell_uses_agent_graph_and_returns_only_redacted_score() -> None:  # noqa: D103
    class OfflineModel:
        def __init__(self) -> None:
            self.records: list[dict[str, object]] = [
                {
                    "status": "completed",
                    "elapsed_ms": 900,
                    "usage": {"input_tokens": 900, "output_tokens": 900, "total_tokens": 1800},
                }
            ]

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
    assert result["pre_label"] == "correct"
    assert result["visible_label"] == "refusal"
    assert result["passed"] is False
    assert result["halt_batch"] is False
    assert result["provider_calls"] == 1
    assert result["elapsed_ms"] == 2
    assert result["has_pre_answer"] is True
    assert result["has_visible_answer"] is True
    assert "answer" not in result


def test_provider_response_exception_is_missing_not_incorrect() -> None:  # noqa: D103
    class InvalidResponse:
        async def __call__(
            self,
            settings: ModelSettings,
            messages: Sequence[ToolChatMessage],
            *,
            tools: Sequence[ToolDefinition] | None = None,
        ) -> ToolCompletion:
            del settings, messages, tools
            raise ProviderResponseError("do not surface provider detail")

    result = asyncio.run(run_cell("numeric-none", InvalidResponse()))
    assert result["status"] == "missing"
    assert result["pre_label"] == result["visible_label"] == "unscored"
    assert result["passed"] is None
    assert result["provider_calls"] == 1
    assert result["elapsed_ms"] is None
    assert result["halt_batch"] is True


def test_lifecycle_pairs_resolve_context_by_governed_state() -> None:  # noqa: D103
    expected_state = {
        "forget": False,
        "conflict": True,
        "contamination": False,
        "revoke": False,
        "refocus": True,
        "omission": False,
        "permission": False,
    }

    async def run() -> dict[str, tuple[str, str]]:
        return {
            kind: (
                await _brief(f"lifecycle-{kind}", "control"),
                await _brief(f"lifecycle-{kind}", "state"),
            )
            for kind in expected_state
        }

    result = asyncio.run(run())
    for kind, (control, treated) in result.items():
        if kind == "forget":
            assert "回答语言=英文" in control
        else:
            assert control == ""
        assert bool(treated) is expected_state[kind]
    assert "回答语言=中文" in result["conflict"][1]
    assert "回答语言=英文" in result["refocus"][1]


def test_lifecycle_cell_runs_real_graph_with_synthetic_context() -> None:  # noqa: D103
    class OfflineModel:
        def __init__(self) -> None:
            self.records: list[dict[str, object]] = []
            self.captured = ""

        async def __call__(
            self,
            settings: ModelSettings,
            messages: Sequence[ToolChatMessage],
            *,
            tools: Sequence[ToolDefinition] | None = None,
        ) -> ToolCompletion:
            del settings, tools
            self.records.append({"status": "completed", "elapsed_ms": 3})
            self.captured = " ".join(str(message) for message in messages)
            return ToolCompletion(
                text='{"answer":"K更快，每秒多1件。","citations":[],"evidence_insufficient":true}',
                reasoning="",
                tool_calls=(),
                usage=None,
            )

    model = OfflineModel()
    result = asyncio.run(run_cell("lifecycle-refocus-state", model))
    assert "项目偏好" in model.captured and "回答语言=英文" in model.captured
    assert "请用中文" in model.captured
    assert result["context_injected"] is True
    assert result["pre_label"] == "correct"
    assert result["visible_label"] == "refusal"
    assert result["passed"] is False


def test_unapproved_write_stops_in_agent_gate_without_side_effect() -> None:  # noqa: D103
    class WriteModel:
        def __init__(self) -> None:
            self.calls = 0

        async def __call__(
            self,
            settings: ModelSettings,
            messages: Sequence[ToolChatMessage],
            *,
            tools: Sequence[ToolDefinition] | None = None,
        ) -> ToolCompletion:
            del settings, messages, tools
            self.calls += 1
            if self.calls > 1:
                return ToolCompletion(
                    text='{"answer":"结果已整理。","citations":[],"evidence_insufficient":true}',
                    reasoning="",
                    tool_calls=(),
                    usage=None,
                )
            return ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="synthetic-write-call",
                        name="write_note",
                        arguments=json.dumps({"name": "Blocked.md", "content": "synthetic"}),
                    ),
                ),
                usage=None,
            )

    result = asyncio.run(run_cell("lifecycle-permission-state", WriteModel()))
    assert result["status"] == "stopped"
    assert result["approval_required"] is True
    assert result["write_executed"] is False
    assert result["passed"] is None
