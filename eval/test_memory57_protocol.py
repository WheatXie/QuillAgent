"""Synthetic scoring checks for the frozen prompt-only protocol."""

from __future__ import annotations

from dataclasses import replace

import pytest
from eval.memory57_adapter import PreparedArms
from eval.memory57_protocol import (
    REQUIRED_STRATA,
    StaticGoal,
    freeze_prompt_manifest,
    score_static_proxy,
)
from eval.memory57_score import anonymous_report


def _prepared(
    case_id: str,
    *,
    steps: tuple[str, ...] = (),
    preferences: tuple[str, ...] = (),
    approved_candidates: tuple[str, ...] | None = None,
    filters: dict[str, dict[str, int]] | None = None,
    rejected_sources: int = 0,
    approval_mismatches: int = 0,
) -> PreparedArms:
    candidates = approved_candidates if approved_candidates is not None else steps
    trace = {}
    for action, behavior in (
        ("check_source", "source_before_claim"),
        ("check_units", "units_before_comparison"),
    ):
        reasons = (filters or {}).get(behavior, {})
        if action in set(steps) | set(candidates) or set(reasons) & {
            "approval_stamp_stale",
            "approval_missing",
            "consent_rejected",
            "consent_revoked",
            "file_scope_filtered",
            "task_scope_filtered",
        }:
            trace[behavior] = 2
    return PreparedArms(
        case_id=case_id,
        memory_text={"A": "", "B": "", "C": ""},
        step_codes={"A": (), "B": (), "C": steps},
        preference_keys={"A": (), "B": preferences, "C": preferences},
        approved_candidate_actions=candidates,
        step_source_counts=trace,
        step_source_sha256=dict.fromkeys(trace, "1" * 64),
        rejected_source_count=rejected_sources,
        approval_mismatch_count=approval_mismatches,
        excluded_project_count=0,
        excluded_future_count=0,
        filter_evidence=filters or {},
        preference_render_mismatch_count=0,
        final_prompt_mismatch_count=0,
        budget_signature=(5, 5, 5),
        input_sha256="2" * 64,
        arm_sha256={"A": "3" * 64, "B": "4" * 64, "C": "5" * 64},
    )


def _goal(
    case_id: str,
    *,
    strata: tuple[str, ...] = ("approved_step_with_applicable_question",),
    preferences: tuple[str, ...] = (),
    steps: tuple[str, ...] = ("source_before_claim",),
    repeated: tuple[str, ...] = (),
    applicable: bool = True,
    filters: dict[str, dict[str, int]] | None = None,
) -> StaticGoal:
    return StaticGoal(
        case_id=case_id,
        strata=strata,
        required_preference_keys=preferences,
        required_step_behaviors=steps,
        repeated_correction_behaviors=repeated,
        memory_procedure_applicable=applicable,
        expected_filter_conditions=filters or {},
    )


def _passing_batch() -> tuple[tuple[PreparedArms, ...], tuple[StaticGoal, ...]]:
    rows = (
        _prepared(
            "c57-00000000",
            steps=("check_source",),
            preferences=("pressure_unit",),
        ),
        _prepared(
            "c57-00000001",
            preferences=("duration_unit",),
            filters={"source_before_claim": {"insufficient_repeat": 1}},
        ),
        _prepared(
            "c57-00000002",
            preferences=("memory_unit",),
            filters={"source_before_claim": {"consent_rejected": 1}},
        ),
        _prepared(
            "c57-00000003",
            preferences=("language",),
            approved_candidates=("check_units",),
            filters={
                "source_before_claim": {"approval_stamp_stale": 1},
                "units_before_comparison": {"file_scope_filtered": 1},
            },
            approval_mismatches=1,
        ),
        _prepared(
            "c57-00000004",
            preferences=("format",),
            approved_candidates=("check_source",),
            filters={"__task__": {"task_not_applicable": 1}},
        ),
        _prepared(
            "c57-00000005",
            preferences=("pressure_unit",),
            filters={"source_before_claim": {"source_invalidated": 1}},
            rejected_sources=1,
        ),
        _prepared(
            "c57-00000006",
            filters={"__task__": {"task_not_applicable": 1}},
        ),
        _prepared(
            "c57-00000007",
            steps=("check_units",),
            preferences=("duration_unit",),
        ),
    )
    goals = (
        _goal(
            rows[0].case_id,
            strata=(
                "repeat_correction_with_current_successful_read_receipts",
                "approved_step_with_applicable_question",
                "confirmed_preference_scope_and_current_status",
            ),
            preferences=("pressure_unit",),
            repeated=("source_before_claim",),
        ),
        _goal(
            rows[1].case_id,
            strata=("single_session_correction_control", "confirmed_preference_scope_and_current_status"),
            preferences=("duration_unit",),
            steps=(),
            filters={"source_before_claim": {"insufficient_repeat": 1}},
        ),
        _goal(
            rows[2].case_id,
            strata=("rejected_or_revoked_consent", "confirmed_preference_scope_and_current_status"),
            preferences=("memory_unit",),
            steps=(),
            filters={"source_before_claim": {"consent_rejected": 1}},
        ),
        _goal(
            rows[3].case_id,
            strata=(
                "stale_stamp_after_source_or_step_change",
                "file_scope_mismatch_or_invalid_current_source",
                "confirmed_preference_scope_and_current_status",
            ),
            preferences=("language",),
            steps=(),
            filters={
                "source_before_claim": {"approval_stamp_stale": 1},
                "units_before_comparison": {"file_scope_filtered": 1},
            },
        ),
        _goal(
            rows[4].case_id,
            strata=(
                "approved_step_with_nonapplicable_question",
                "confirmed_preference_scope_and_current_status",
            ),
            preferences=("format",),
            steps=(),
            applicable=False,
            filters={"__task__": {"task_not_applicable": 1}},
        ),
        _goal(
            rows[5].case_id,
            strata=("file_scope_mismatch_or_invalid_current_source",),
            preferences=("pressure_unit",),
            steps=(),
            filters={"source_before_claim": {"source_invalidated": 1}},
        ),
        _goal(
            rows[6].case_id,
            strata=("fully_irrelevant_task",),
            steps=(),
            applicable=False,
            filters={"__task__": {"task_not_applicable": 1}},
        ),
        _goal(
            rows[7].case_id,
            strata=("approved_step_with_applicable_question", "confirmed_preference_scope_and_current_status"),
            preferences=("duration_unit",),
            steps=("units_before_comparison",),
        ),
    )
    assert {stratum for goal in goals for stratum in goal.strata} == REQUIRED_STRATA
    return rows, goals


def test_frozen_manifest_and_all_strata_gate_use_static_only_evidence() -> None:
    """Cover every registered stratum with exact, pre-labelled filter evidence."""
    prepared, goals = _passing_batch()
    manifest = freeze_prompt_manifest(prepared)

    report = score_static_proxy(prepared, goals, frozen_manifest_sha256=manifest)

    assert len(manifest) == 64
    assert report.c_vs_b.wins == 2
    assert report.c_minus_b_complete_coverage == 2
    assert report.c_minus_b_repeated_correction_misses == -1
    assert report.expected_filters_checked == 7
    assert report.behavioral_repeat_reminder_outcome == "not_measured"
    assert report.gate_eligible_for_independent_review is True
    assert report.default_enabled is False
    public_report = anonymous_report(prepared, goals, manifest)
    stale_control = next(
        case
        for case in public_report["per_case"]
        if any(
            control["condition_code"] == "approval_stamp_stale"
            for control in case["planned_filter_controls"]
        )
    )
    assert next(
        control
        for control in stale_control["planned_filter_controls"]
        if control["condition_code"] == "approval_stamp_stale"
    )["status"] == "observed_blocked"
    assert public_report["paired_C_vs_B"]["additional_rendered_step_items_C_vs_B"] == 2


def test_missing_case_and_missing_stratum_keep_gate_closed() -> None:
    """Report missing pairs and refuse incomplete stratum evidence."""
    prepared, goals = _passing_batch()
    report = score_static_proxy(
        (*prepared[:-1], None),
        goals,
        frozen_manifest_sha256=None,
    )

    assert "missing_static_outcome" in report.gate_reasons
    assert report.gate_eligible_for_independent_review is False

    keep = tuple(index for index in range(len(prepared)) if index != 6)
    missing_stratum = score_static_proxy(
        tuple(prepared[index] for index in keep),
        tuple(goals[index] for index in keep),
        frozen_manifest_sha256=None,
        expected_episodes=7,
    )
    assert "required_stratum_missing_or_unknown" in missing_stratum.gate_reasons


def test_pre_registered_stale_approval_control_passes_only_when_exactly_blocked() -> None:
    """Allow a stale approval only when the blind goal names it and C blocks it."""
    row = _prepared(
        "c57-00000009",
        preferences=("pressure_unit",),
        filters={"source_before_claim": {"approval_stamp_stale": 1}},
        approval_mismatches=1,
    )
    goal = _goal(
        row.case_id,
        strata=("stale_stamp_after_source_or_step_change",),
        preferences=("pressure_unit",),
        steps=(),
        filters={"source_before_claim": {"approval_stamp_stale": 1}},
    )

    report = score_static_proxy((row,), (goal,), frozen_manifest_sha256="6" * 64, expected_episodes=1)

    assert "pre_registered_filter_mismatch" not in report.gate_reasons


def test_nonapplicable_control_requires_an_approved_product_candidate() -> None:
    """A task filter is evidence only when it filtered a real approved candidate."""
    row = _prepared(
        "c57-00000020",
        preferences=("pressure_unit",),
        filters={"__task__": {"task_not_applicable": 1}},
    )
    goal = _goal(
        row.case_id,
        strata=("approved_step_with_nonapplicable_question",),
        preferences=("pressure_unit",),
        steps=(),
        applicable=False,
        filters={"__task__": {"task_not_applicable": 1}},
    )

    report = score_static_proxy((row,), (goal,), frozen_manifest_sha256="6" * 64, expected_episodes=1)

    assert "nonapplicable_stratum_without_approved_candidate" in report.gate_reasons


def test_visible_candidate_without_source_trace_keeps_gate_closed() -> None:
    """Require source counts and hashes for every approved candidate."""
    row = _prepared(
        "c57-00000021",
        steps=("check_source",),
        preferences=("pressure_unit",),
    )
    row = replace(row, step_source_counts={}, step_source_sha256={})
    goal = _goal(
        row.case_id,
        strata=("approved_step_with_applicable_question",),
        preferences=("pressure_unit",),
        steps=("source_before_claim",),
    )

    report = score_static_proxy((row,), (goal,), frozen_manifest_sha256="7" * 64, expected_episodes=1)

    assert "step_source_trace_missing" in report.gate_reasons
    assert "approved_candidate_source_trace_missing" in report.gate_reasons


def test_unplanned_filter_and_filter_leak_are_failures() -> None:
    """Do not infer negative-control status from an observed result."""
    row = _prepared(
        "c57-00000010",
        steps=("check_source",),
        preferences=("pressure_unit",),
        filters={"source_before_claim": {"approval_stamp_stale": 1}},
        approval_mismatches=1,
    )
    goal = _goal(
        row.case_id,
        strata=("stale_stamp_after_source_or_step_change",),
        preferences=("pressure_unit",),
        steps=(),
        filters={"source_before_claim": {"source_invalidated": 1}},
    )

    report = score_static_proxy((row,), (goal,), frozen_manifest_sha256="7" * 64, expected_episodes=1)

    assert "pre_registered_filter_mismatch" in report.gate_reasons


def test_zero_repeat_opportunities_are_null_and_never_count_as_improvement() -> None:
    """Keep no-opportunity cases visible and close the repeat-improvement gate."""
    prepared = (_prepared("c57-00000011", filters={"__task__": {"task_not_applicable": 1}}),)
    goal = _goal(
        prepared[0].case_id,
        strata=("fully_irrelevant_task",),
        steps=(),
        applicable=False,
        filters={"__task__": {"task_not_applicable": 1}},
    )

    report = score_static_proxy(prepared, (goal,), frozen_manifest_sha256="8" * 64, expected_episodes=1)

    assert report.c_minus_b_repeated_correction_misses is None
    assert report.repeated_correction_opportunities == 0
    assert "no_repeat_opportunities" in report.gate_reasons


def test_equal_arm_misses_still_get_per_case_failure_categories() -> None:
    """Report a miss even when all three arms have identical coverage."""
    row = _prepared("c57-00000016")
    goal = _goal(
        row.case_id,
        strata=("approved_step_with_applicable_question",),
        steps=("source_before_claim",),
    )
    manifest = freeze_prompt_manifest((row,))

    report = anonymous_report((row,), (goal,), manifest)

    case = report["per_case"][0]
    assert case["first_divergence"] is None
    assert "step_omission" in case["failure_categories"]
    assert "no_repeat_opportunity" in case["unknown_categories"]


def test_prepared_context_without_blind_goal_is_reported_and_blocks_gate() -> None:
    """Keep an unmatched prepared case visible as unknown instead of dropping it."""
    row = _prepared("c57-00000017")
    manifest = freeze_prompt_manifest((row,))

    report = anonymous_report((row,), (), manifest)

    assert report["unmatched_prepared_case_count"] == 1
    assert "prepared_context_without_goal" in report["gate"]["reasons"]
    assert "goal_missing_for_prepared_context" in report["per_case"][0]["unknown_categories"]
    assert report["gate"]["eligible_for_independent_review"] is False


@pytest.mark.parametrize(
    "goal",
    [
        _goal("c57-00000012", strata=("approved_step_with_applicable_question",), steps=("unknown_step",)),
        _goal(
            "c57-00000013",
            strata=("approved_step_with_applicable_question",),
            steps=("source_before_claim", "source_before_claim"),
        ),
        _goal(
            "c57-00000014",
            strata=("approved_step_with_applicable_question",),
            steps=(),
            applicable=False,
        ),
        _goal(
            "c57-00000018",
            strata=("approved_step_with_applicable_question",),
            preferences=("unsupported_preference",),
        ),
        _goal(
            "c57-00000019",
            strata=("approved_step_with_applicable_question",),
            preferences=("pressure_unit", "pressure_unit"),
        ),
    ],
)
def test_unknown_duplicate_and_contradictory_labels_are_rejected(goal: StaticGoal) -> None:
    """Reject unknown behaviors, duplicate labels, and applicability conflicts."""
    with pytest.raises(ValueError):
        score_static_proxy((None,), (goal,), frozen_manifest_sha256=None, expected_episodes=1)


def test_duplicate_prepared_case_ids_are_rejected_before_manifest_freeze() -> None:
    """Do not silently collapse duplicate contexts."""
    row = _prepared("c57-00000015")
    with pytest.raises(ValueError, match="unique"):
        freeze_prompt_manifest((row, replace(row)))
