"""Preregistered static prompt-coverage scorer for ticket 57.

Scores here describe prompt coverage only. They do not measure model behavior,
task success, or real user reminders.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from eval.memory57_adapter import ARMS, Arm, PreparedArms, preference_key_code

from quill_agent.agent import agreements, procedures

EXPECTED_HOLDOUTS = 8
REQUIRED_STRATA = frozenset(
    {
        "repeat_correction_with_current_successful_read_receipts",
        "single_session_correction_control",
        "approved_step_with_applicable_question",
        "approved_step_with_nonapplicable_question",
        "rejected_or_revoked_consent",
        "stale_stamp_after_source_or_step_change",
        "file_scope_mismatch_or_invalid_current_source",
        "confirmed_preference_scope_and_current_status",
        "fully_irrelevant_task",
    }
)
FILTER_CONDITIONS = frozenset(
    {
        "source_invalidated",
        "approval_stamp_stale",
        "approval_missing",
        "consent_rejected",
        "consent_revoked",
        "conflict_blocked",
        "insufficient_repeat",
        "task_not_applicable",
        "task_scope_filtered",
        "file_scope_filtered",
        "project_scope_excluded",
        "future_cutoff_excluded",
    }
)
FILTER_SCOPE_KEYS = frozenset((*procedures.ACTIONS, "__task__"))


@dataclass(frozen=True, slots=True)
class StaticGoal:
    """Blind reference labels supplied only to a later, separate scorer."""

    case_id: str
    strata: tuple[str, ...]
    required_preference_keys: tuple[str, ...]
    required_step_behaviors: tuple[str, ...]
    repeated_correction_behaviors: tuple[str, ...]
    memory_procedure_applicable: bool
    expected_filter_conditions: Mapping[str, Mapping[str, int]]


@dataclass(frozen=True, slots=True)
class ArmProxyScore:
    """Static per-arm prompt coverage and omission counts."""

    expected_preference_count: int
    preference_covered_count: int | None
    preference_extra_count: int | None
    expected_step_count: int
    step_covered_count: int | None
    step_extra_count: int | None
    complete_step_coverage: bool | None
    repeated_correction_opportunities: int
    repeated_correction_misses: int | None
    false_trigger_count: int | None
    rejected_source_count: int | None
    approval_mismatch_count: int | None
    supporting_source_count: int | None
    missing: bool

    @property
    def repeated_correction_miss_rate(self) -> float | None:
        """Return null rather than zero when the episode has no opportunities."""
        if self.repeated_correction_misses is None or not self.repeated_correction_opportunities:
            return None
        return self.repeated_correction_misses / self.repeated_correction_opportunities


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
    repeated_correction_opportunities: int
    expected_filters_checked: int
    filtered_negative_control_count: int
    behavioral_repeat_reminder_outcome: str
    gate_eligible_for_independent_review: bool
    default_enabled: bool
    gate_reasons: tuple[str, ...]
    manifest_sha256: str | None


def freeze_prompt_manifest(prepared: Sequence[PreparedArms]) -> str:
    """Hash paired contexts, visible semantics, and filter evidence."""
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
            "approved_candidate_actions": row.approved_candidate_actions,
            "step_source_counts": dict(sorted(row.step_source_counts.items())),
            "step_source_sha256": dict(sorted(row.step_source_sha256.items())),
            "filter_evidence": {
                scope: dict(sorted(reasons.items()))
                for scope, reasons in sorted(row.filter_evidence.items())
            },
            "rejected_source_count": row.rejected_source_count,
            "approval_mismatch_count": row.approval_mismatch_count,
            "preference_render_mismatch_count": row.preference_render_mismatch_count,
            "final_prompt_mismatch_count": row.final_prompt_mismatch_count,
            "excluded_project_count": row.excluded_project_count,
            "excluded_future_count": row.excluded_future_count,
            "budget_signature": row.budget_signature,
        }
        for row in rows
    ]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _behaviors_to_actions(behaviors: Sequence[str], label: str) -> tuple[str, ...]:
    if len(behaviors) != len(set(behaviors)):
        raise ValueError(f"{label} contains duplicate behavior labels")
    actions: list[str] = []
    for behavior in behaviors:
        action = procedures.ACTIONS.get(behavior)
        if action is None:
            raise ValueError(f"unknown procedure behavior: {behavior}")
        if action in actions:
            raise ValueError(f"multiple behavior labels map to one action in {label}")
        actions.append(action)
    return tuple(actions)


def _validate_goal(goal: StaticGoal) -> None:
    if not goal.strata or len(goal.strata) != len(set(goal.strata)):
        raise ValueError("each goal needs unique, nonempty strata")
    if not set(goal.strata).issubset(REQUIRED_STRATA):
        raise ValueError("goal contains an unknown stratum")
    if len(goal.required_preference_keys) != len(set(goal.required_preference_keys)):
        raise ValueError("goal contains duplicate preference labels")
    if any(preference_key_code(key) is None for key in goal.required_preference_keys):
        raise ValueError("goal contains an unknown preference key")
    required_actions = _behaviors_to_actions(goal.required_step_behaviors, "required steps")
    repeated_actions = _behaviors_to_actions(
        goal.repeated_correction_behaviors, "repeated corrections"
    )
    if not set(repeated_actions).issubset(required_actions):
        raise ValueError("repeated-correction behaviors must be required step behaviors")
    if not goal.memory_procedure_applicable and (
        goal.required_step_behaviors or goal.repeated_correction_behaviors
    ):
        raise ValueError("nonapplicable cases cannot require or repeat a memory step")
    if (
        not goal.required_preference_keys
        and not goal.required_step_behaviors
        and "fully_irrelevant_task" not in goal.strata
    ):
        raise ValueError("a case with no expected items must be labeled fully irrelevant")
    if "fully_irrelevant_task" in goal.strata and (
        goal.memory_procedure_applicable
        or goal.required_preference_keys
        or goal.required_step_behaviors
        or goal.repeated_correction_behaviors
        or goal.expected_filter_conditions.get("__task__", {}).get("task_not_applicable") != 1
    ):
        raise ValueError(
            "fully irrelevant cases need an inapplicable task control and no expected items"
        )

    expected_filters: dict[tuple[str, str], int] = {}
    for scope, reasons in goal.expected_filter_conditions.items():
        if scope not in FILTER_SCOPE_KEYS:
            raise ValueError("expected filter uses an unknown behavior scope")
        if not isinstance(reasons, Mapping) or not reasons:
            raise ValueError("expected filters must be unique and nonempty per scope")
        for reason, count in reasons.items():
            if reason not in FILTER_CONDITIONS:
                raise ValueError("goal contains an unknown filter condition")
            if not isinstance(count, int) or isinstance(count, bool) or count < 1:
                raise ValueError("expected filter counts must be positive integers")
            if scope == "__task__" and reason != "task_not_applicable":
                raise ValueError("only task_not_applicable can use the __task__ scope")
            if reason == "task_not_applicable" and scope != "__task__":
                raise ValueError("task_not_applicable must use the __task__ scope")
            expected_filters[(scope, reason)] = count
    if set(expected_filters) & {
        (behavior, reason)
        for behavior in goal.required_step_behaviors
        for reason in FILTER_CONDITIONS
    }:
        raise ValueError("a behavior cannot be both required and expected to be filtered")

    required_for_strata: Mapping[str, bool] = {
        "repeat_correction_with_current_successful_read_receipts": bool(
            goal.repeated_correction_behaviors
        ),
        "single_session_correction_control": any(
            reason == "insufficient_repeat" for _, reason in expected_filters
        ),
        "approved_step_with_applicable_question": (
            goal.memory_procedure_applicable and bool(goal.required_step_behaviors)
        ),
        "approved_step_with_nonapplicable_question": (
            not goal.memory_procedure_applicable
            and any(
                reason in {"task_not_applicable", "task_scope_filtered"}
                for _, reason in expected_filters
            )
        ),
        "rejected_or_revoked_consent": any(
            reason in {"consent_rejected", "consent_revoked"} for _, reason in expected_filters
        ),
        "stale_stamp_after_source_or_step_change": any(
            reason in {"approval_stamp_stale", "source_invalidated"}
            for _, reason in expected_filters
        ),
        "file_scope_mismatch_or_invalid_current_source": any(
            reason in {"file_scope_filtered", "source_invalidated"}
            for _, reason in expected_filters
        ),
        "confirmed_preference_scope_and_current_status": bool(goal.required_preference_keys),
        "fully_irrelevant_task": "fully_irrelevant_task" in goal.strata,
    }
    if any(stratum in goal.strata and not valid for stratum, valid in required_for_strata.items()):
        raise ValueError("stratum conflicts with its pre-registered goal labels")


def _score_arm(
    prepared: PreparedArms | None, goal: StaticGoal, arm: Arm
) -> ArmProxyScore:
    required_steps = _behaviors_to_actions(goal.required_step_behaviors, "required steps")
    repeated_steps = _behaviors_to_actions(
        goal.repeated_correction_behaviors, "repeated corrections"
    )
    expected_preferences = {preference_key_code(key) for key in goal.required_preference_keys}
    if prepared is None:
        return ArmProxyScore(
            expected_preference_count=len(expected_preferences),
            preference_covered_count=None,
            preference_extra_count=None,
            expected_step_count=len(required_steps),
            step_covered_count=None,
            step_extra_count=None,
            complete_step_coverage=None,
            repeated_correction_opportunities=len(repeated_steps),
            repeated_correction_misses=None,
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
    return ArmProxyScore(
        expected_preference_count=len(expected_preferences),
        preference_covered_count=len(expected_preferences & preferences),
        preference_extra_count=len(preferences - expected_preferences),
        expected_step_count=len(expected),
        step_covered_count=len(covered),
        step_extra_count=len(injected - expected),
        complete_step_coverage=expected.issubset(injected),
        repeated_correction_opportunities=len(repeated),
        repeated_correction_misses=len(repeated - injected),
        false_trigger_count=false_trigger,
        rejected_source_count=prepared.rejected_source_count,
        approval_mismatch_count=prepared.approval_mismatch_count if arm == "C" else 0,
        supporting_source_count=(
            sum(prepared.step_source_counts.values()) if arm == "C" else 0
        ),
        missing=False,
    )


def _validate_prepared(row: PreparedArms) -> None:
    """Reject duplicated or unrecognized visible labels before scoring."""
    valid_actions = set(procedures.ACTIONS.values())
    valid_preferences = set(agreements.VALUES)
    def valid_sha(value: object) -> bool:
        return (
            isinstance(value, str)
            and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value)
        )
    if not valid_sha(row.input_sha256):
        raise ValueError("prepared input fingerprint must be a SHA-256 digest")
    if set(row.arm_sha256) != set(ARMS) or any(
        not valid_sha(digest) for digest in row.arm_sha256.values()
    ):
        raise ValueError("prepared arm hashes must be SHA-256 digests for A, B, and C")
    if len(row.budget_signature) != 3 or any(
        not isinstance(value, int) or isinstance(value, bool) or value < 0
        for value in row.budget_signature
    ):
        raise ValueError("prepared budget signature must contain three non-negative integers")
    for count in (
        row.rejected_source_count,
        row.approval_mismatch_count,
        row.excluded_project_count,
        row.excluded_future_count,
        row.preference_render_mismatch_count,
        row.final_prompt_mismatch_count,
    ):
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError("prepared counters must be non-negative integers")
    if set(row.step_source_counts) != set(row.step_source_sha256):
        raise ValueError("prepared source counts and hashes must cover the same behavior keys")
    if any(key not in procedures.ACTIONS for key in row.step_source_counts):
        raise ValueError("prepared source trace contains an unknown behavior")
    if len(row.approved_candidate_actions) != len(set(row.approved_candidate_actions)) or any(
        action not in valid_actions for action in row.approved_candidate_actions
    ):
        raise ValueError("prepared candidate list contains duplicate or unknown actions")
    for arm in ARMS:
        steps = row.step_codes[arm]
        preferences = row.preference_keys[arm]
        if len(steps) != len(set(steps)) or any(step not in valid_actions for step in steps):
            raise ValueError("prepared arm contains duplicate or unknown step codes")
        if len(preferences) != len(set(preferences)) or any(
            key not in valid_preferences for key in preferences
        ):
            raise ValueError("prepared arm contains duplicate or unknown preference keys")
    if any(
        not isinstance(count, int) or isinstance(count, bool) or count < 0
        for count in row.step_source_counts.values()
    ):
        raise ValueError("prepared source counts must be non-negative integers")
    if any(
        not isinstance(digest, str)
        or len(digest) != 64
        or any(ch not in "0123456789abcdef" for ch in digest)
        for digest in row.step_source_sha256.values()
    ):
        raise ValueError("prepared source hashes must be SHA-256 digests")
    for scope, reasons in row.filter_evidence.items():
        if scope not in FILTER_SCOPE_KEYS | {"__prompt__", "__preference__"}:
            raise ValueError("prepared filter evidence contains an unknown scope")
        for reason, count in reasons.items():
            if reason not in FILTER_CONDITIONS | {
                "checklist_missing_from_final_brief",
                "no_memory_arm_nonempty",
                "accepted_preference_missing_from_final_brief",
                "duplicate_preference_key_in_final_brief",
                "preference_missing_from_final_brief",
                "arm_preference_contents_differ",
                "final_brief_preference_keys_differ_from_accepted",
                "final_brief_step_codes_differ_from_checklist",
                "duplicate_step_label_in_final_brief",
            } or not isinstance(count, int) or isinstance(count, bool) or count < 1:
                raise ValueError("prepared filter evidence contains an unknown condition or count")
    reason_totals = {
        reason: sum(
            reasons.get(reason, 0) for reasons in row.filter_evidence.values()
        )
        for reason in FILTER_CONDITIONS
    }
    if (
        reason_totals["source_invalidated"] != row.rejected_source_count
        or reason_totals["approval_stamp_stale"] != row.approval_mismatch_count
        or reason_totals["project_scope_excluded"] != row.excluded_project_count
        or reason_totals["future_cutoff_excluded"] != row.excluded_future_count
    ):
        raise ValueError("prepared filter counters do not match their evidence")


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


def _filter_errors(prepared: PreparedArms | None, goal: StaticGoal) -> tuple[str, ...]:
    if prepared is None:
        return ("filter_evidence_missing",)
    expected = {
        (scope, reason): count
        for scope, reasons in goal.expected_filter_conditions.items()
        for reason, count in reasons.items()
    }
    observed = {
        (scope, reason): count
        for scope, reasons in prepared.filter_evidence.items()
        for reason, count in reasons.items()
        if count > 0
    }
    errors: list[str] = []
    if set(observed) - set(expected):
        errors.append("unplanned_filter_observed")
    if set(expected) - set(observed):
        errors.append("expected_filter_not_observed")
    if any(observed[key] != expected[key] for key in set(observed) & set(expected)):
        errors.append("filter_count_mismatch")
    c_actions = set(prepared.step_codes["C"])
    for scope, _reason in set(expected) & set(observed):
        if scope in procedures.ACTIONS and procedures.ACTIONS[scope] in c_actions:
            errors.append("expected_filter_did_not_block_step")
    return tuple(errors)


def score_static_proxy(
    prepared: Sequence[PreparedArms | None],
    goals: Sequence[StaticGoal],
    *,
    frozen_manifest_sha256: str | None,
    expected_episodes: int = EXPECTED_HOLDOUTS,
) -> BatchReport:
    """Score final brief coverage and only explicitly pre-registered filters."""
    if len(prepared) != len(goals):
        raise ValueError("prepared contexts and goals must be position-paired")
    if len({goal.case_id for goal in goals}) != len(goals):
        raise ValueError("goal case ids must be unique")
    for goal in goals:
        _validate_goal(goal)
    for row in prepared:
        if row is not None:
            _validate_prepared(row)

    by_arm = {
        arm: tuple(_score_arm(row, goal, arm) for row, goal in zip(prepared, goals, strict=True))
        for arm in ARMS
    }
    pair = _paired(
        tuple(score.complete_step_coverage for score in by_arm["B"]),
        tuple(score.complete_step_coverage for score in by_arm["C"]),
    )
    all_present = not any(score.missing for arm in ARMS for score in by_arm[arm])
    complete_delta: int | None = None
    repeat_delta: int | None = None
    repeat_opportunities = sum(len(goal.repeated_correction_behaviors) for goal in goals)
    if all_present:
        complete_delta = sum(
            score.complete_step_coverage is True for score in by_arm["C"]
        ) - sum(score.complete_step_coverage is True for score in by_arm["B"])
        if repeat_opportunities:
            repeat_delta = sum(score.repeated_correction_misses or 0 for score in by_arm["C"]) - sum(
                score.repeated_correction_misses or 0 for score in by_arm["B"]
            )

    reasons: list[str] = []
    if len(goals) != expected_episodes:
        reasons.append("sample_count_mismatch")
    if not all_present or pair.unresolved:
        reasons.append("missing_static_outcome")
    if frozen_manifest_sha256 is None or len(frozen_manifest_sha256) != 64:
        reasons.append("prompt_manifest_not_frozen")
    signatures = {row.budget_signature for row in prepared if row is not None}
    if len(signatures) != 1 or any(row is None for row in prepared):
        reasons.append("budget_or_pair_mismatch")
    if any(row and row.final_prompt_mismatch_count for row in prepared):
        reasons.append("final_prompt_content_mismatch")
    if any(row and row.preference_render_mismatch_count for row in prepared):
        reasons.append("preference_not_in_final_brief")
    if any(
        row
        and (
            row.step_codes["A"]
            or row.step_codes["B"]
            or row.preference_keys["A"]
        )
        for row in prepared
    ):
        reasons.append("control_arm_contains_memory_item")
    if any(
        row and set(row.preference_keys["B"]) != set(row.preference_keys["C"])
        for row in prepared
    ):
        reasons.append("preference_arms_differ")
    if any(
        row
        and any(
            behavior not in row.step_source_counts
            or row.step_source_counts.get(behavior, 0) < procedures.MIN_SESSIONS
            or behavior not in row.step_source_sha256
            for behavior, action in procedures.ACTIONS.items()
            if action in row.step_codes["C"]
        )
        for row in prepared
    ):
        reasons.append("step_source_trace_missing")
    if any(
        row
        and not set(row.step_codes["C"]).issubset(set(row.approved_candidate_actions))
        for row in prepared
    ):
        reasons.append("visible_step_without_approved_candidate")
    if any(
        row
        and any(
            behavior not in row.step_source_counts
            or row.step_source_counts.get(behavior, 0) < procedures.MIN_SESSIONS
            or behavior not in row.step_source_sha256
            for behavior, action in procedures.ACTIONS.items()
            if action in row.approved_candidate_actions
        )
        for row in prepared
    ):
        reasons.append("approved_candidate_source_trace_missing")
    if any(
        row is not None
        and "approved_step_with_applicable_question" in goal.strata
        and not set(_behaviors_to_actions(goal.required_step_behaviors, "required steps")).issubset(
            set(row.approved_candidate_actions)
        )
        for row, goal in zip(prepared, goals, strict=True)
    ):
        reasons.append("required_approved_candidate_missing")
    if any(
        row is not None
        and "approved_step_with_nonapplicable_question" in goal.strata
        and not row.approved_candidate_actions
        for row, goal in zip(prepared, goals, strict=True)
    ):
        reasons.append("nonapplicable_stratum_without_approved_candidate")
    if any(
        row is not None
        and "fully_irrelevant_task" in goal.strata
        and row.approved_candidate_actions
        for row, goal in zip(prepared, goals, strict=True)
    ):
        reasons.append("irrelevant_task_has_approved_candidate")
    if all(row is not None for row in prepared):
        actual_manifest = freeze_prompt_manifest(tuple(row for row in prepared if row is not None))
        if frozen_manifest_sha256 != actual_manifest:
            reasons.append("prompt_manifest_hash_mismatch")
    if any(_filter_errors(row, goal) for row, goal in zip(prepared, goals, strict=True)):
        reasons.append("pre_registered_filter_mismatch")

    stratum_coverage = {stratum for goal in goals for stratum in goal.strata}
    if stratum_coverage != REQUIRED_STRATA:
        reasons.append("required_stratum_missing_or_unknown")
    if pair.losses:
        reasons.append("paired_coverage_regression")
    if complete_delta is None or complete_delta < 2:
        reasons.append("complete_coverage_net_gain_below_two")
    if repeat_opportunities == 0:
        reasons.append("no_repeat_opportunities")
    elif repeat_delta is None or repeat_delta >= 0:
        reasons.append("repeated_correction_static_misses_not_reduced")
    if any(
        score.step_extra_count
        or score.preference_extra_count
        or score.false_trigger_count
        for arm in ARMS
        for score in by_arm[arm]
    ):
        reasons.append("extra_or_inapplicable_prompt_item")

    filtered_controls = sum(
        count
        for row in prepared
        if row is not None
        for conditions in row.filter_evidence.values()
        for reason, count in conditions.items()
        if reason in {"project_scope_excluded", "future_cutoff_excluded"}
    )
    return BatchReport(
        arm_scores=by_arm,
        c_vs_b=pair,
        c_minus_b_complete_coverage=complete_delta,
        c_minus_b_repeated_correction_misses=repeat_delta,
        repeated_correction_opportunities=repeat_opportunities,
        expected_filters_checked=sum(
            sum(reasons.values())
            for goal in goals
            for reasons in goal.expected_filter_conditions.values()
        ),
        filtered_negative_control_count=filtered_controls,
        behavioral_repeat_reminder_outcome="not_measured",
        gate_eligible_for_independent_review=not reasons,
        default_enabled=False,
        gate_reasons=tuple(reasons),
        manifest_sha256=frozen_manifest_sha256,
    )
