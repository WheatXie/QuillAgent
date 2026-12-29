"""Preregistered static prompt-coverage scorer for ticket 57.

Scores in this module are prompt coverage proxies. It has no model, tool, DB,
or user-feedback outcome and must never be reported as task success or fewer
actual user reminders.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from eval.memory57_adapter import ARMS, Arm, PreparedArms, preference_key_code

from quill_agent.agent import procedures

EXPECTED_HOLDOUTS = 8


@dataclass(frozen=True, slots=True)
class StaticGoal:
    """Blind reference labels supplied only to a later, separate scorer."""

    case_id: str
    required_preference_keys: tuple[str, ...]
    required_step_behaviors: tuple[str, ...]
    repeated_correction_behaviors: tuple[str, ...]
    memory_procedure_applicable: bool


@dataclass(frozen=True, slots=True)
class ArmProxyScore:
    """Static per-arm prompt coverage and omission counts."""

    expected_preference_count: int
    preference_covered_count: int | None
    expected_step_count: int
    step_covered_count: int | None
    complete_step_coverage: bool | None
    repeated_correction_opportunities: int
    repeated_correction_misses: int | None
    extra_step_count: int | None
    false_trigger_count: int | None
    rejected_source_count: int | None
    approval_mismatch_count: int | None
    supporting_source_count: int | None
    missing: bool


@dataclass(frozen=True, slots=True)
class PairSummary:
    """Paired static coverage counts with explicit unresolved cases."""

    pair_count: int
    wins: int
    ties: int
    losses: int
    unresolved: int
    observed_net: int | None
    missingness_bounds: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class BatchReport:
    """Aggregate static proxy report; behavioral outcomes stay unmeasured."""

    arm_scores: Mapping[str, tuple[ArmProxyScore, ...]]
    c_vs_b: PairSummary
    c_minus_b_complete_coverage: int | None
    c_minus_b_repeated_correction_misses: int | None
    filtered_negative_control_count: int
    behavioral_repeat_reminder_outcome: str
    gate_eligible_for_independent_review: bool
    default_enabled: bool
    gate_reasons: tuple[str, ...]
    manifest_sha256: str | None


def freeze_prompt_manifest(prepared: Sequence[PreparedArms]) -> str:
    """Hash paired A/B/C memory contexts before any scorer-only labels load."""
    rows = sorted(prepared, key=lambda item: item.case_id)
    ids = [row.case_id for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("case ids must be unique before freezing prompts")
    signatures = {row.budget_signature for row in rows}
    if len(signatures) > 1:
        raise ValueError("all prepared cases must share one budget")
    payload = [
        {
            "case_id": row.case_id,
            "input_sha256": row.input_sha256,
            "arms": {
                arm: {
                    "context_sha256": row.arm_sha256[arm],
                    "step_codes": row.step_codes[arm],
                    "preference_keys": row.preference_keys[arm],
                }
                for arm in ARMS
            },
            "step_source_counts": dict(sorted(row.step_source_counts.items())),
            "step_source_sha256": dict(sorted(row.step_source_sha256.items())),
            "rejected_source_count": row.rejected_source_count,
            "approval_mismatch_count": row.approval_mismatch_count,
            "excluded_project_count": row.excluded_project_count,
            "excluded_future_count": row.excluded_future_count,
            "budget_signature": row.budget_signature,
        }
        for row in rows
    ]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _behaviors_to_actions(behaviors: Sequence[str]) -> tuple[str, ...]:
    actions: list[str] = []
    for behavior in behaviors:
        action = procedures.ACTIONS.get(behavior)
        if action is None:
            raise ValueError(f"unknown procedure behavior: {behavior}")
        if action not in actions:
            actions.append(action)
    return tuple(actions)


def _score_arm(
    prepared: PreparedArms | None, goal: StaticGoal, arm: Arm
) -> ArmProxyScore:
    required_steps = _behaviors_to_actions(goal.required_step_behaviors)
    repeated_steps = _behaviors_to_actions(goal.repeated_correction_behaviors)
    expected_preferences = {
        code
        for key in goal.required_preference_keys
        if (code := preference_key_code(key)) is not None
    }
    if prepared is None:
        return ArmProxyScore(
            expected_preference_count=len(expected_preferences),
            preference_covered_count=None,
            expected_step_count=len(required_steps),
            step_covered_count=None,
            complete_step_coverage=None,
            repeated_correction_opportunities=len(set(repeated_steps)),
            repeated_correction_misses=None,
            extra_step_count=None,
            false_trigger_count=None,
            rejected_source_count=None,
            approval_mismatch_count=None,
            supporting_source_count=None,
            missing=True,
        )
    if prepared.case_id != goal.case_id:
        raise ValueError("prepared context and scorer case ids do not match")
    injected = set(prepared.step_codes[arm])
    expected = set(required_steps)
    repeated = set(repeated_steps)
    preferences = set(prepared.preference_keys[arm])
    covered = expected & injected
    false_trigger = len(injected) if not goal.memory_procedure_applicable and arm == "C" else 0
    extras = len(injected - expected) if arm == "C" else 0
    return ArmProxyScore(
        expected_preference_count=len(expected_preferences),
        preference_covered_count=len(expected_preferences & preferences),
        expected_step_count=len(expected),
        step_covered_count=len(covered),
        complete_step_coverage=expected.issubset(injected),
        repeated_correction_opportunities=len(repeated),
        repeated_correction_misses=len(repeated - injected),
        extra_step_count=extras,
        false_trigger_count=false_trigger,
        rejected_source_count=prepared.rejected_source_count,
        approval_mismatch_count=(
            prepared.approval_mismatch_count if arm == "C" else 0
        ),
        supporting_source_count=(
            sum(prepared.step_source_counts.values()) if arm == "C" else 0
        ),
        missing=False,
    )


def _paired(control: Sequence[bool | None], candidate: Sequence[bool | None]) -> PairSummary:
    if len(control) != len(candidate):
        raise ValueError("paired outcome arrays must have equal length")
    wins = ties = losses = unresolved = 0
    for left, right in zip(control, candidate, strict=True):
        if left is None or right is None:
            unresolved += 1
        elif right and not left:
            wins += 1
        elif left and not right:
            losses += 1
        else:
            ties += 1
    observed = wins - losses
    n = len(control)
    return PairSummary(
        pair_count=n,
        wins=wins,
        ties=ties,
        losses=losses,
        unresolved=unresolved,
        observed_net=observed if n else None,
        missingness_bounds=(observed - unresolved, observed + unresolved) if n else None,
    )


def score_static_proxy(
    prepared: Sequence[PreparedArms | None],
    goals: Sequence[StaticGoal],
    *,
    frozen_manifest_sha256: str | None,
    expected_episodes: int = EXPECTED_HOLDOUTS,
) -> BatchReport:
    """Score only frozen prompt additions; behavioral outcomes remain missing."""
    if len(prepared) != len(goals):
        raise ValueError("prepared contexts and goals must be position-paired")
    if len({goal.case_id for goal in goals}) != len(goals):
        raise ValueError("goal case ids must be unique")
    for goal in goals:
        repeated = set(goal.repeated_correction_behaviors)
        required = set(goal.required_step_behaviors)
        if not repeated.issubset(required):
            raise ValueError("repeated-correction behaviors must be required step behaviors")

    by_arm = {
        arm: tuple(_score_arm(row, goal, arm) for row, goal in zip(prepared, goals, strict=True))
        for arm in ARMS
    }
    pair = _paired(
        tuple(score.complete_step_coverage for score in by_arm["B"]),
        tuple(score.complete_step_coverage for score in by_arm["C"]),
    )
    complete_delta: int | None = None
    repeat_delta: int | None = None
    if not any(score.missing for arm in ARMS for score in by_arm[arm]):
        complete_delta = sum(
            score.complete_step_coverage is True for score in by_arm["C"]
        ) - sum(score.complete_step_coverage is True for score in by_arm["B"])
        repeat_delta = sum(score.repeated_correction_misses or 0 for score in by_arm["C"]) - sum(
            score.repeated_correction_misses or 0 for score in by_arm["B"]
        )

    reasons: list[str] = []
    if len(goals) != expected_episodes:
        reasons.append("sample_count_mismatch")
    if any(score.missing for arm in ARMS for score in by_arm[arm]) or pair.unresolved:
        reasons.append("missing_static_outcome")
    if frozen_manifest_sha256 is None or len(frozen_manifest_sha256) != 64:
        reasons.append("prompt_manifest_not_frozen")
    if prepared:
        signatures = {row.budget_signature for row in prepared if row is not None}
        if len(signatures) != 1 or any(row is None for row in prepared):
            reasons.append("budget_or_pair_mismatch")
        if any(row and row.rejected_source_count for row in prepared):
            reasons.append("invalid_source_pair")
        if any(row and row.approval_mismatch_count for row in prepared):
            reasons.append("approval_stamp_mismatch")
        if all(row is not None for row in prepared):
            actual_manifest = freeze_prompt_manifest(
                tuple(row for row in prepared if row is not None)
            )
            if frozen_manifest_sha256 != actual_manifest:
                reasons.append("prompt_manifest_hash_mismatch")
        for row in prepared:
            if row is None:
                continue
            behavior_by_action = {action: behavior for behavior, action in procedures.ACTIONS.items()}
            for action in row.step_codes["C"]:
                behavior = behavior_by_action.get(action)
                if (
                    behavior is None
                    or row.step_source_counts.get(behavior, 0) < procedures.MIN_SESSIONS
                    or len(row.step_source_sha256.get(behavior, "")) != 64
                ):
                    reasons.append("step_source_trace_missing")
                    break
    else:
        reasons.append("empty_batch")
    if pair.losses:
        reasons.append("paired_coverage_regression")
    if complete_delta is None or complete_delta < 2:
        reasons.append("complete_coverage_net_gain_below_two")
    if repeat_delta is None or repeat_delta >= 0:
        reasons.append("repeated_correction_static_misses_not_reduced")
    if any(
        score.extra_step_count
        or score.false_trigger_count
        for score in by_arm["C"]
    ):
        reasons.append("extra_or_inapplicable_step_prompt")
    filtered_controls = sum(
        row.excluded_project_count + row.excluded_future_count
        for row in prepared
        if row is not None
    )

    return BatchReport(
        arm_scores=by_arm,
        c_vs_b=pair,
        c_minus_b_complete_coverage=complete_delta,
        c_minus_b_repeated_correction_misses=repeat_delta,
        filtered_negative_control_count=filtered_controls,
        behavioral_repeat_reminder_outcome="not_measured",
        gate_eligible_for_independent_review=not reasons,
        default_enabled=False,
        gate_reasons=tuple(reasons),
        manifest_sha256=frozen_manifest_sha256,
    )
