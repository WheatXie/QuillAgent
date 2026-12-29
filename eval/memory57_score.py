"""Separately score frozen memory57 prompt contexts against fresh blind labels."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eval.memory57_adapter import ARMS, Arm, PreparedArms
from eval.memory57_protocol import (
    FILTER_CONDITIONS,
    FILTER_SCOPE_KEYS,
    StaticGoal,
    freeze_prompt_manifest,
    score_static_proxy,
)

from quill_agent.agent import procedures

PREPARED_SCHEMA = "quill.memory57.prepared-contexts.v2"
GOALS_SCHEMA = "quill.memory57.scorer-goals.v2"
INTERNAL_FILTER_SCOPES = frozenset({"__prompt__", "__preference__"})
INTERNAL_FILTER_CONDITIONS = frozenset(
    {
        "checklist_missing_from_final_brief",
        "no_memory_arm_nonempty",
        "accepted_preference_missing_from_final_brief",
        "preference_missing_from_final_brief",
        "arm_preference_contents_differ",
        "final_brief_preference_keys_differ_from_accepted",
    }
)


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be an object")
    return value


def _string_list(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{label} must be a string list")
    return tuple(value)


def load_prepared(path: Path) -> tuple[tuple[PreparedArms, ...], str]:
    """Verify frozen memory-context hashes before the scorer opens goal labels."""
    payload = _mapping(json.loads(path.read_text(encoding="utf-8")), "prepared pack")
    if payload.get("schema") != PREPARED_SCHEMA:
        raise ValueError("prepared pack schema mismatch")
    if payload.get("status") != "contexts_frozen_not_scored":
        raise ValueError("prepared contexts are not frozen")
    if set(payload) != {"schema", "status", "manifest_sha256", "budget_signature", "cases"}:
        raise ValueError("prepared pack contains unregistered fields")
    raw_cases = payload.get("cases")
    if not isinstance(raw_cases, list):
        raise ValueError("prepared cases must be a list")
    signature_raw = payload.get("budget_signature")
    if (
        not isinstance(signature_raw, list)
        or len(signature_raw) != 3
        or not all(isinstance(value, int) and not isinstance(value, bool) for value in signature_raw)
    ):
        raise ValueError("budget signature must contain three integers")
    signature = tuple(signature_raw)
    prepared: list[PreparedArms] = []
    seen: set[str] = set()
    for raw_case in raw_cases:
        case = _mapping(raw_case, "prepared case")
        if set(case) != {
            "case_id",
            "input_sha256",
            "arms",
            "approved_candidate_actions",
            "step_source_counts",
            "step_source_sha256",
            "filter_evidence",
            "rejected_source_count",
            "approval_mismatch_count",
            "preference_render_mismatch_count",
            "final_prompt_mismatch_count",
            "excluded_project_count",
            "excluded_future_count",
        }:
            raise ValueError("prepared case fields do not match the frozen schema")
        case_id = case.get("case_id")
        if (
            not isinstance(case_id, str)
            or not re.fullmatch(r"c57-[0-9a-f]{8}", case_id)
            or case_id in seen
        ):
            raise ValueError("prepared case ids must be unique short pseudonymous codes")
        seen.add(case_id)
        arms_raw = _mapping(case.get("arms"), "arms")
        if set(arms_raw) != set(ARMS):
            raise ValueError("prepared case must contain exactly A, B, and C")
        memory_text: dict[Arm, str] = {}
        step_codes: dict[Arm, tuple[str, ...]] = {}
        preference_keys: dict[Arm, tuple[str, ...]] = {}
        arm_hashes: dict[Arm, str] = {}
        for arm in ARMS:
            row = _mapping(arms_raw[arm], f"arm {arm}")
            if set(row) != {"step_codes", "preference_keys", "context_sha256"}:
                raise ValueError("arm fields do not match the frozen schema")
            digest = row.get("context_sha256")
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(ch not in "0123456789abcdef" for ch in digest)
            ):
                raise ValueError("context digest must be a 64-character string")
            memory_text[arm] = ""
            step_codes[arm] = _string_list(row.get("step_codes"), f"{arm} step codes")
            preference_keys[arm] = _string_list(
                row.get("preference_keys"), f"{arm} preference keys"
            )
            arm_hashes[arm] = digest
        approved_candidate_actions = _string_list(
            case.get("approved_candidate_actions"), "approved candidate actions"
        )
        counts_raw = _mapping(case.get("step_source_counts"), "step_source_counts")
        source_hashes_raw = _mapping(case.get("step_source_sha256"), "step_source_sha256")
        counts = dict(counts_raw)
        if not all(
            isinstance(key, str)
            and isinstance(value, int)
            and not isinstance(value, bool)
            and value >= 0
            for key, value in counts.items()
        ):
            raise ValueError("step source counts must be integer counts")
        source_hashes = dict(source_hashes_raw)
        if not all(
            isinstance(key, str)
            and isinstance(value, str)
            and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value)
            for key, value in source_hashes.items()
        ):
            raise ValueError("step source hashes must be 64-character digests")
        filter_raw = _mapping(case.get("filter_evidence"), "filter_evidence")
        filter_evidence: dict[str, dict[str, int]] = {}
        for scope, raw_reasons in filter_raw.items():
            if scope not in FILTER_SCOPE_KEYS | INTERNAL_FILTER_SCOPES:
                raise ValueError("filter evidence contains an unknown scope")
            reasons = _mapping(raw_reasons, "filter reason counts")
            if not all(
                label in FILTER_CONDITIONS | INTERNAL_FILTER_CONDITIONS
                and isinstance(count, int)
                and not isinstance(count, bool)
                and count > 0
                for label, count in reasons.items()
            ):
                raise ValueError("filter evidence contains an unknown condition or count")
            filter_evidence[scope] = dict(reasons)
        counts_numeric = []
        for name in (
            "rejected_source_count",
            "approval_mismatch_count",
            "preference_render_mismatch_count",
            "final_prompt_mismatch_count",
            "excluded_project_count",
            "excluded_future_count",
        ):
            value = case.get(name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
            counts_numeric.append(value)
        input_hash = case.get("input_sha256")
        if (
            not isinstance(input_hash, str)
            or len(input_hash) != 64
            or any(ch not in "0123456789abcdef" for ch in input_hash)
        ):
            raise ValueError("input fingerprint must be a digest")
        prepared.append(
            PreparedArms(
                case_id=case_id,
                memory_text=memory_text,
                step_codes=step_codes,
                preference_keys=preference_keys,
                approved_candidate_actions=approved_candidate_actions,
                step_source_counts=counts,
                step_source_sha256=source_hashes,
                filter_evidence=filter_evidence,
                rejected_source_count=counts_numeric[0],
                approval_mismatch_count=counts_numeric[1],
                preference_render_mismatch_count=counts_numeric[2],
                final_prompt_mismatch_count=counts_numeric[3],
                excluded_project_count=counts_numeric[4],
                excluded_future_count=counts_numeric[5],
                budget_signature=signature,  # type: ignore[arg-type]
                input_sha256=input_hash,
                arm_sha256=arm_hashes,
            )
        )
    manifest = freeze_prompt_manifest(prepared)
    if payload.get("manifest_sha256") != manifest:
        raise ValueError("frozen prompt manifest hash mismatch")
    return tuple(prepared), manifest


def load_goals(path: Path) -> tuple[StaticGoal, ...]:
    """Load scorer-only labels from a new, explicitly supplied file."""
    payload = _mapping(json.loads(path.read_text(encoding="utf-8")), "goal pack")
    if payload.get("schema") != GOALS_SCHEMA or set(payload) != {"schema", "cases"}:
        raise ValueError("goal pack schema mismatch")
    raw_cases = payload.get("cases")
    if not isinstance(raw_cases, list):
        raise ValueError("goal cases must be a list")
    goals: list[StaticGoal] = []
    for raw in raw_cases:
        row = _mapping(raw, "goal")
        if set(row) != {
            "case_id",
            "strata",
            "required_preference_keys",
            "required_step_behaviors",
            "repeated_correction_behaviors",
            "memory_procedure_applicable",
            "expected_filter_conditions",
        }:
            raise ValueError("goal fields do not match the frozen schema")
        case_id = row.get("case_id")
        applicable = row.get("memory_procedure_applicable")
        if (
            not isinstance(case_id, str)
            or not re.fullmatch(r"c57-[0-9a-f]{8}", case_id)
            or not isinstance(applicable, bool)
        ):
            raise ValueError("goal id and applicability type mismatch")
        raw_filters = _mapping(row.get("expected_filter_conditions"), "expected filters")
        expected_filters: dict[str, dict[str, int]] = {}
        for scope, raw_reasons in raw_filters.items():
            reasons = _mapping(raw_reasons, "expected filter reason counts")
            if not all(
                isinstance(reason, str)
                and isinstance(count, int)
                and not isinstance(count, bool)
                and count > 0
                for reason, count in reasons.items()
            ):
                raise ValueError("expected filter reasons must map to positive integer counts")
            expected_filters[scope] = dict(reasons)
        goals.append(
            StaticGoal(
                case_id=case_id,
                strata=_string_list(row.get("strata"), "strata"),
                required_preference_keys=_string_list(
                    row.get("required_preference_keys"), "preference keys"
                ),
                required_step_behaviors=_string_list(
                    row.get("required_step_behaviors"), "required behaviors"
                ),
                repeated_correction_behaviors=_string_list(
                    row.get("repeated_correction_behaviors"), "repeated behaviors"
                ),
                memory_procedure_applicable=applicable,
                expected_filter_conditions=expected_filters,
            )
        )
    if len({goal.case_id for goal in goals}) != len(goals):
        raise ValueError("goal case ids must be unique")
    return tuple(goals)


def anonymous_report(
    prepared: tuple[PreparedArms, ...], goals: tuple[StaticGoal, ...], manifest: str
) -> dict[str, object]:
    """Return redacted aggregates, per-case categories, and short codes only."""
    if len({row.case_id for row in prepared}) != len(prepared):
        raise ValueError("prepared case ids must be unique")
    prepared_by_id = {row.case_id: row for row in prepared}
    goal_ids = {goal.case_id for goal in goals}
    ordered = tuple(prepared_by_id.get(goal.case_id) for goal in goals)
    unmatched_prepared = tuple(
        sorted(
            (row for row in prepared if row.case_id not in goal_ids),
            key=lambda row: row.case_id,
        )
    )
    report = score_static_proxy(ordered, goals, frozen_manifest_sha256=manifest)
    arm_summary: dict[str, object] = {}
    for arm in ARMS:
        scores = report.arm_scores[arm]
        preference_denominator = sum(score.expected_preference_count for score in scores)
        preference_known = all(score.preference_covered_count is not None for score in scores)
        step_denominator = sum(score.expected_step_count for score in scores)
        step_known = all(score.step_covered_count is not None for score in scores)
        repeat_denominator = sum(score.repeated_correction_opportunities for score in scores)
        repeat_known = all(score.repeated_correction_misses is not None for score in scores)
        arm_summary[arm] = {
            "episodes": len(scores),
            "missing": sum(score.missing for score in scores),
            "expected_preferences": preference_denominator,
            "preferences_covered": sum(
                score.preference_covered_count or 0 for score in scores
            ),
            "preference_coverage_rate": (
                sum(score.preference_covered_count or 0 for score in scores)
                / preference_denominator
                if preference_denominator and preference_known
                else None
            ),
            "expected_steps": step_denominator,
            "steps_covered": sum(score.step_covered_count or 0 for score in scores),
            "step_coverage_rate": (
                sum(score.step_covered_count or 0 for score in scores) / step_denominator
                if step_denominator and step_known
                else None
            ),
            "fully_covered_cases": sum(score.complete_step_coverage is True for score in scores),
            "repeated_correction_opportunities": repeat_denominator,
            "repeated_correction_static_misses": sum(
                score.repeated_correction_misses or 0 for score in scores
            ),
            "repeated_correction_static_miss_rate": (
                sum(score.repeated_correction_misses or 0 for score in scores) / repeat_denominator
                if repeat_denominator and repeat_known
                else None
            ),
            "extra_preferences": sum(score.preference_extra_count or 0 for score in scores),
            "extra_steps": sum(score.step_extra_count or 0 for score in scores),
            "false_triggers": sum(score.false_trigger_count or 0 for score in scores),
            "rejected_source_pairs": sum(
                score.rejected_source_count or 0 for score in scores
            ),
            "approval_stamp_mismatches": sum(
                score.approval_mismatch_count or 0 for score in scores
            ),
            "supporting_product_sources": sum(
                score.supporting_source_count or 0 for score in scores
            ),
        }
    case_diagnostics: list[dict[str, object]] = []
    for index, (goal, row) in enumerate(zip(goals, ordered, strict=True)):
        case_code = hashlib.sha256(goal.case_id.encode("utf-8")).hexdigest()[:8]
        scores = {arm: report.arm_scores[arm][index] for arm in ARMS}
        first_divergence: dict[str, str] | None = None
        for metric, value_of in (
            (
                "step_coverage",
                lambda score: (score.step_covered_count, score.expected_step_count),
            ),
            (
                "preference_coverage",
                lambda score: (score.preference_covered_count, score.expected_preference_count),
            ),
            (
                "repeat_static_misses",
                lambda score: (
                    score.repeated_correction_misses,
                    score.repeated_correction_opportunities,
                ),
            ),
        ):
            outcomes = {arm: value_of(scores[arm]) for arm in ARMS}
            pair = next(
                (
                    f"{left}_vs_{right}"
                    for left, right in (("A", "B"), ("A", "C"), ("B", "C"))
                    if outcomes[left] != outcomes[right]
                ),
                None,
            )
            if pair:
                first_divergence = {"pair": pair, "metric": metric}
                break

        failure_categories: set[str] = set()
        unknown_categories: set[str] = set()
        planned_ablation_categories: set[str] = set()
        if row is None or any(score.missing for score in scores.values()):
            unknown_categories.add("missing_arm_context")
        if len(goal.repeated_correction_behaviors) == 0:
            unknown_categories.add("no_repeat_opportunity")
        c_score = scores["C"]
        if c_score.step_covered_count is not None and c_score.step_covered_count < c_score.expected_step_count:
            failure_categories.add("step_omission")
        elif c_score.missing:
            unknown_categories.add("step_coverage_missing")
        if any((scores[arm].step_extra_count or 0) > 0 for arm in ARMS):
            failure_categories.add("extra_step")
        if any((scores[arm].preference_extra_count or 0) > 0 for arm in ARMS):
            failure_categories.add("extra_preference")
        if row is not None and (
            row.step_codes["A"]
            or row.step_codes["B"]
            or row.preference_keys["A"]
        ):
            failure_categories.add("control_arm_leak")
        if row is not None and set(row.preference_keys["B"]) != set(row.preference_keys["C"]):
            failure_categories.add("preference_arm_mismatch")
        if any(
            scores[arm].preference_covered_count is not None
            and scores[arm].preference_covered_count < scores[arm].expected_preference_count
            for arm in ("B", "C")
        ):
            failure_categories.add("preference_omission")
        elif any(scores[arm].missing for arm in ("B", "C")) and goal.required_preference_keys:
            unknown_categories.add("preference_coverage_missing")
        if (c_score.false_trigger_count or 0) > 0:
            failure_categories.add("inapplicable_step")
        if row is not None:
            required_candidate_actions = {
                procedures.ACTIONS[behavior]
                for behavior in goal.required_step_behaviors
            }
            if (
                "approved_step_with_applicable_question" in goal.strata
                and not required_candidate_actions.issubset(
                    set(row.approved_candidate_actions)
                )
            ) or (
                "approved_step_with_nonapplicable_question" in goal.strata
                and not row.approved_candidate_actions
            ):
                failure_categories.add("approved_candidate_missing")
            if (
                "fully_irrelevant_task" in goal.strata
                and row.approved_candidate_actions
            ):
                failure_categories.add("irrelevant_task_has_approved_candidate")
            if row.step_codes["C"] and any(
                behavior not in row.step_source_counts
                or row.step_source_counts.get(behavior, 0) < 2
                or behavior not in row.step_source_sha256
                for behavior, action in procedures.ACTIONS.items()
                if action in row.step_codes["C"]
            ):
                failure_categories.add("source_trace_missing")
            if row.preference_render_mismatch_count or row.final_prompt_mismatch_count:
                failure_categories.add("prompt_integrity_failure")

        planned_controls: list[dict[str, object]] = []
        if row is not None:
            expected = {
                (scope, reason): count
                for scope, reasons in goal.expected_filter_conditions.items()
                for reason, count in reasons.items()
            }
            observed = {
                (scope, reason): count
                for scope, reasons in row.filter_evidence.items()
                for reason, count in reasons.items()
                if count > 0
            }
            if set(observed) - set(expected):
                failure_categories.add("unplanned_filter")
            if set(expected) - set(observed):
                failure_categories.add("planned_filter_missing")
            if any(observed[key] != expected[key] for key in set(observed) & set(expected)):
                failure_categories.add("planned_filter_count_mismatch")
            for (scope, reason), count in expected.items():
                actual_count = observed.get((scope, reason), 0)
                blocked = (
                    scope == "__task__"
                    or scope not in procedures.ACTIONS
                    or procedures.ACTIONS[scope] not in row.step_codes["C"]
                )
                status = (
                    "observed_blocked"
                    if actual_count == count and blocked
                    else "not_confirmed_blocked"
                )
                if not blocked:
                    failure_categories.add("filter_leak")
                planned_controls.append(
                    {
                        "scope_code": (
                            "task" if scope == "__task__" else procedures.ACTIONS[scope]
                        ),
                        "condition_code": reason,
                        "expected_count": count,
                        "observed_count": actual_count,
                        "status": status,
                    }
                )
        elif goal.expected_filter_conditions:
            failure_categories.add("planned_filter_evidence_missing")
            for scope, reasons in goal.expected_filter_conditions.items():
                for condition, count in reasons.items():
                    planned_controls.append(
                        {
                            "scope_code": (
                                "task" if scope == "__task__" else procedures.ACTIONS[scope]
                            ),
                            "condition_code": condition,
                            "expected_count": count,
                            "observed_count": None,
                            "status": "context_missing",
                        }
                    )

        # A/B and A/B preference omissions are deliberate controls in this design.
        if row is not None and goal.required_step_behaviors and not row.step_codes["A"]:
            planned_ablation_categories.add("steps_absent_in_A")
        if row is not None and goal.required_step_behaviors and not row.step_codes["B"]:
            planned_ablation_categories.add("steps_absent_in_B")
        if row is not None and goal.required_preference_keys and not row.preference_keys["A"]:
            planned_ablation_categories.add("preferences_absent_in_A")
        case_diagnostics.append(
            {
                "case_code": case_code,
                "repeat_opportunities": len(goal.repeated_correction_behaviors),
                "repeat_static_miss_rate": (
                    c_score.repeated_correction_misses / c_score.repeated_correction_opportunities
                    if c_score.repeated_correction_misses is not None
                    and c_score.repeated_correction_opportunities
                    else None
                ),
                "additional_rendered_step_items_C_vs_B": (
                    len(row.step_codes["C"]) - len(row.step_codes["B"])
                    if row is not None
                    else None
                ),
                "first_divergence": first_divergence,
                "planned_ablation_categories": sorted(planned_ablation_categories),
                "planned_filter_controls": planned_controls,
                "failure_categories": sorted(failure_categories),
                "unknown_categories": sorted(unknown_categories),
            }
        )
    for row in unmatched_prepared:
        case_diagnostics.append(
            {
                "case_code": hashlib.sha256(row.case_id.encode("utf-8")).hexdigest()[:8],
                "repeat_opportunities": None,
                "repeat_static_miss_rate": None,
                "additional_rendered_step_items_C_vs_B": (
                    len(row.step_codes["C"]) - len(row.step_codes["B"])
                ),
                "first_divergence": None,
                "planned_ablation_categories": [],
                "planned_filter_controls": [],
                "failure_categories": [],
                "unknown_categories": ["goal_missing_for_prepared_context"],
            }
        )
    gate_reasons = list(report.gate_reasons)
    if unmatched_prepared:
        gate_reasons.append("prepared_context_without_goal")
    return {
        "schema": "quill.memory57.static-report.v2",
        "status": "static_prompt_coverage_only",
        "manifest_sha256": manifest,
        "arms": arm_summary,
        "paired_C_vs_B": {
            "pairs": report.c_vs_b.pair_count,
            "wins": report.c_vs_b.wins,
            "ties": report.c_vs_b.ties,
            "losses": report.c_vs_b.losses,
            "unresolved": report.c_vs_b.unresolved,
            "missingness_bounds": report.c_vs_b.missingness_bounds,
            "net_complete_cases": report.c_minus_b_complete_coverage,
            "net_repeated_correction_static_misses": report.c_minus_b_repeated_correction_misses,
            "additional_rendered_step_items_C_vs_B": (
                sum(
                    len(row.step_codes["C"]) - len(row.step_codes["B"])
                    for row in ordered
                    if row is not None
                )
                if all(row is not None for row in ordered)
                else None
            ),
            "filtered_negative_control_events": report.filtered_negative_control_count,
        },
        "per_case": case_diagnostics,
        "unmatched_prepared_case_count": len(unmatched_prepared),
        "behavioral_repeat_reminder_outcome": "not_measured",
        "equal_budget_signature": prepared[0].budget_signature if prepared else None,
        "gate": {
            "eligible_for_independent_review": (
                report.gate_eligible_for_independent_review and not unmatched_prepared
            ),
            "default_enabled": False,
            "reasons": gate_reasons,
        },
    }


def main() -> int:
    """Load a frozen context pack, then read its separately supplied goals."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared", type=Path, required=True)
    parser.add_argument("--goals", type=Path, required=True)
    args = parser.parse_args()
    prepared, manifest = load_prepared(args.prepared)
    goals = load_goals(args.goals)
    print(json.dumps(anonymous_report(prepared, goals, manifest), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
