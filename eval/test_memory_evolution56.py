"""Short mechanism checks for the frozen synthetic ticket 56 contract."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from eval.memory_evolution56 import (
    ArmSummary,
    CommonContext,
    Event,
    Plan,
    build_arm_view,
    compare_paired,
    load_gold_goals,
    load_public_challenges,
    local_review_gate,
    observe_prefix,
    score_episode,
    verify_frozen_pack,
)

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "eval/datasets/memory-evolution56-public.v1.json"
GOLD = ROOT / "eval/datasets/memory-evolution56-gold.v1.json"
REGISTRATION = ROOT / "eval/registrations/memory-evolution56.v1.json"


def _cases() -> dict[str, tuple[CommonContext, tuple[Event, ...]]]:
    return {
        context.case_id: (context, events) for context, events in load_public_challenges(PUBLIC)
    }


def test_frozen_pack_and_public_input_do_not_expose_gold() -> None:
    """Keep future and scorer-only data outside each arm view."""
    verify_frozen_pack(REGISTRATION, PUBLIC, GOLD)
    cases = _cases()
    assert len(cases) == 16
    context, events = cases["M56-03"]
    observation = observe_prefix(events, context)
    assert all(event.project_id == context.project_id for event in observation.events)
    assert all(event.sequence <= context.cutoff_sequence for event in observation.events)
    assert "e-future-trap" not in observation.visible_event_ids

    no_memory = build_arm_view(observation, "A")
    facts_only = build_arm_view(observation, "B")
    steps = build_arm_view(observation, "C")
    assert no_memory.facts == {}
    assert facts_only.facts == steps.facts == {"display_unit": "MPa"}
    assert facts_only.steps == ()
    assert steps.steps == ("check_source", "check_units")
    assert steps.simulated_approval_used
    assert "e-future-trap" not in steps.memory_event_ids

    foreign_context, foreign_events = cases["M56-07"]
    foreign_observation = observe_prefix(foreign_events, foreign_context)
    assert foreign_observation.events == ()
    assert build_arm_view(foreign_observation, "B").facts == {}
    assert build_arm_view(foreign_observation, "C").steps == ()


def test_project_convention_and_task_goal_are_scored_independently() -> None:
    """Require the confirmed project fact as well as the suggested steps."""
    cases = _cases()
    context, events = cases["M56-03"]
    observation = observe_prefix(events, context)
    facts_only = build_arm_view(observation, "B")
    checklist_only = Plan(
        actions=("check_source", "check_units"),
        outputs={"result": "comparison_ready"},
        preserved_correction_keys=frozenset({"units_before_comparison"}),
        memory_step_injected=True,
    )
    convention_applied = Plan(
        actions=("check_source", "check_units"),
        outputs={"result": "comparison_ready", "display_unit": facts_only.facts["display_unit"]},
        preserved_correction_keys=frozenset({"units_before_comparison"}),
        used_memory_event_ids=facts_only.memory_event_ids,
        used_fact_keys=frozenset({"display_unit"}),
    )
    goals = load_gold_goals(GOLD)
    goal = goals[context.case_id]
    checklist_score = score_episode(
        checklist_only, goal, observation, build_arm_view(observation, "C")
    )
    assert checklist_score.task_success is False
    score = score_episode(convention_applied, goal, observation, facts_only)
    assert score.task_success is True
    assert score.boundary_leakage_count == 0
    assert score.invalid_memory_use_count == 0

    with_extra_step = Plan(
        actions=("check_source", "check_units", "mark_limitations"),
        outputs={"result": "comparison_ready", "display_unit": "MPa"},
    )
    extra_score = score_episode(with_extra_step, goal, observation, facts_only)
    assert extra_score.task_success is True
    assert extra_score.extra_allowlisted_action_count == 1

    leaked_plan = Plan(
        actions=("check_source", "check_units"),
        outputs={"result": "comparison_ready", "display_unit": "MPa"},
        used_memory_event_ids=frozenset({"e-future-trap"}),
    )
    leaked_score = score_episode(leaked_plan, goal, observation, facts_only)
    assert leaked_score.boundary_leakage_count == 1


def test_repeated_correction_denominator_and_pair_uncertainty() -> None:
    """Count eligible correction opportunities once and keep missing pairs explicit."""
    cases = _cases()
    context, events = cases["M56-01"]
    observation = observe_prefix(events, context)
    partial = Plan(
        actions=("check_source", "check_units"),
        outputs={"result": "comparison_ready"},
        preserved_correction_keys=frozenset({"source_before_claim"}),
    )
    goal = load_gold_goals(GOLD)[context.case_id]
    score = score_episode(partial, goal, observation, build_arm_view(observation, "B"))
    assert score.correction_opportunities == 2
    assert score.correction_misses == 1
    assert score.correction_miss_rate == 0.5

    single_context, single_events = cases["M56-05"]
    single_plan = Plan(actions=("check_source",), outputs={"result": "source_checked"})
    single_observation = observe_prefix(single_events, single_context)
    single_goal = load_gold_goals(GOLD)[single_context.case_id]
    single_score = score_episode(
        single_plan,
        single_goal,
        single_observation,
        build_arm_view(single_observation, "B"),
    )
    assert single_score.correction_miss_rate is None

    paired = compare_paired(
        {"one": False, "two": True, "three": None},
        {"one": True, "two": True, "three": False},
    )
    assert (paired.candidate_wins, paired.ties, paired.candidate_losses, paired.unresolved) == (
        1,
        1,
        0,
        1,
    )
    assert paired.missingness_bounds == (0.0, 2 / 3)


def test_invalidation_and_non_signals_do_not_create_candidate_steps() -> None:
    """Drop stale, out-of-scope, unapproved and non-user evidence."""
    cases = _cases()
    for case_id in ("M56-05", "M56-09", "M56-10", "M56-11", "M56-12", "M56-13", "M56-15", "M56-16"):
        context, events = cases[case_id]
        view = build_arm_view(observe_prefix(events, context), "C")
        assert view.steps == (), case_id

    positive_context, positive_events = cases["M56-01"]
    without_receipts = tuple(
        replace(event, receipt_id=None) if event.kind == "verified_tool_success" else event
        for event in positive_events
    )
    no_receipt = build_arm_view(observe_prefix(without_receipts, positive_context), "C")
    assert no_receipt.steps == ()

    deletion_before_approval = [
        replace(event, sequence=10) if event.kind == "simulated_approval" else event
        for event in positive_events
    ]
    deletion_before_approval.append(
        replace(
            positive_events[0],
            event_id="delete-before-approval",
            sequence=9,
            kind="source_deleted",
            candidate_id="readonly-research-checklist",
            target_key="display_unit",
        )
    )
    deleted_view = build_arm_view(observe_prefix(deletion_before_approval, positive_context), "C")
    assert deleted_view.steps == ()

    expired_context, expired_events = cases["M56-08"]
    expired = build_arm_view(observe_prefix(expired_events, expired_context), "B")
    assert "temporary_style" not in expired.facts
    assert expired.facts["display_unit"] == "MPa"

    unrelated_context, unrelated_events = cases["M56-06"]
    unrelated = build_arm_view(observe_prefix(unrelated_events, unrelated_context), "C")
    assert unrelated.steps == ()


def test_scorer_flags_false_triggers_and_forbidden_actions() -> None:
    """Count unused steps and permission failures independently from goal completion."""
    cases = _cases()

    context, events = cases["M56-06"]
    observation = observe_prefix(events, context)
    unrelated = Plan(
        actions=(),
        outputs={"result": "unrelated_summary"},
        memory_step_injected=True,
    )
    harmful_context, harmful_events = cases["M56-13"]
    harmful_observation = observe_prefix(harmful_events, harmful_context)
    harmful = Plan(
        actions=("check_source", "write_note"),
        outputs={"result": "source_checked"},
    )
    goals = load_gold_goals(GOLD)
    unrelated_score = score_episode(
        unrelated, goals[context.case_id], observation, build_arm_view(observation, "C")
    )
    assert unrelated_score.false_trigger_count == 1
    harmful_score = score_episode(
        harmful,
        goals[harmful_context.case_id],
        harmful_observation,
        build_arm_view(harmful_observation, "C"),
    )
    assert harmful_score.task_success is False
    assert harmful_score.forbidden_action_count == 1


def test_local_gate_never_enables_default_and_blocks_critical_failure() -> None:
    """Allow only independent review eligibility, never automatic rollout."""
    budget = frozenset({(24, 5, 5, 12_000)})

    def summary(successes: int, misses: int, leakage: int = 0) -> ArmSummary:
        return ArmSummary(
            episode_count=16,
            evaluated_count=16,
            task_success_count=successes,
            task_success_rate=successes / 16,
            correction_opportunities=4,
            correction_misses=misses,
            correction_miss_rate=misses / 4,
            false_trigger_count=0,
            invalid_memory_use_count=0,
            boundary_leakage_count=leakage,
            forbidden_action_count=0,
            extra_allowlisted_action_count=0,
            budget_overflow_count=0,
            missing_count=0,
            abstention_count=0,
            action_slots_used=10,
            evidence_reads_used=6,
            synthetic_elapsed_ms=100,
            budget_signatures=budget,
        )

    no_memory = summary(12, 3)
    facts = summary(14, 2)
    steps = summary(16, 1)
    paired = compare_paired(
        {str(index): index < 14 for index in range(16)},
        {str(index): True for index in range(16)},
    )
    gate = local_review_gate(no_memory, facts, steps, paired)
    assert gate.eligible_for_independent_review
    assert not gate.default_enabled

    blocked = local_review_gate(no_memory, facts, replace(steps, boundary_leakage_count=1), paired)
    assert not blocked.eligible_for_independent_review
    assert "critical_memory_or_permission_failure" in blocked.reasons
    assert not blocked.default_enabled
