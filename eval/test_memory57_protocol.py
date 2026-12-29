"""Synthetic scoring checks for the prompt-only preregistration."""

from __future__ import annotations

import pytest
from eval.memory57_adapter import PreparedArms
from eval.memory57_protocol import StaticGoal, freeze_prompt_manifest, score_static_proxy


def _prepared(case_id: str, *, steps: tuple[str, ...] = ("check_source",)) -> PreparedArms:
    return PreparedArms(
        case_id=case_id,
        memory_text={"A": "", "B": "", "C": "readonly checklist"},
        step_codes={"A": (), "B": (), "C": steps},
        preference_keys={"A": (), "B": (), "C": ()},
        step_source_counts={"source_before_claim": 2} if steps else {},
        step_source_sha256={"source_before_claim": "1" * 64} if steps else {},
        rejected_source_count=0,
        approval_mismatch_count=0,
        excluded_project_count=0,
        excluded_future_count=0,
        budget_signature=(5, 5, 5),
        input_sha256="2" * 64,
        arm_sha256={"A": "3" * 64, "B": "4" * 64, "C": "5" * 64},
    )


def _goal(case_id: str) -> StaticGoal:
    return StaticGoal(
        case_id=case_id,
        required_preference_keys=(),
        required_step_behaviors=("source_before_claim",),
        repeated_correction_behaviors=("source_before_claim",),
        memory_procedure_applicable=True,
    )


def test_frozen_manifest_and_coverage_gate_are_static_only() -> None:
    """Freeze paired contexts and label the outcome as static only."""
    prepared = tuple(_prepared(f"case-{index}") for index in range(8))
    goals = tuple(_goal(row.case_id) for row in prepared)
    manifest = freeze_prompt_manifest(prepared)

    report = score_static_proxy(prepared, goals, frozen_manifest_sha256=manifest)

    assert len(manifest) == 64
    assert report.c_vs_b.wins == 8
    assert report.c_minus_b_complete_coverage == 8
    assert report.c_minus_b_repeated_correction_misses == -8
    assert report.behavioral_repeat_reminder_outcome == "not_measured"
    assert report.gate_eligible_for_independent_review is True
    assert report.default_enabled is False


def test_missing_or_extra_context_keeps_gate_closed() -> None:
    """Keep missing paired inputs separate and block the review gate."""
    prepared = (*tuple(_prepared(f"case-{index}") for index in range(7)), None)
    goals = tuple(_goal(f"case-{index}") for index in range(8))

    report = score_static_proxy(prepared, goals, frozen_manifest_sha256=None)

    assert any("missing" in reason or "frozen" in reason for reason in report.gate_reasons)
    assert report.gate_eligible_for_independent_review is False


def test_nonapplicable_extra_step_is_a_false_trigger() -> None:
    """Count an inapplicable C suggestion as a false trigger."""
    prepared = (_prepared("case-1"),)
    goal = StaticGoal(
        case_id="case-1",
        required_preference_keys=(),
        required_step_behaviors=(),
        repeated_correction_behaviors=(),
        memory_procedure_applicable=False,
    )

    report = score_static_proxy(prepared, (goal,), frozen_manifest_sha256="6" * 64, expected_episodes=1)

    assert report.arm_scores["C"][0].false_trigger_count == 1
    assert "extra_or_inapplicable_step_prompt" in report.gate_reasons


def test_manifest_rejects_duplicate_case_ids() -> None:
    """Reject duplicate cases before fixing the prompt-context hash."""
    with pytest.raises(ValueError, match="unique"):
        freeze_prompt_manifest((_prepared("same"), _prepared("same")))
