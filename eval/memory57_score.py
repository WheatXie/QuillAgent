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
from eval.memory57_protocol import StaticGoal, freeze_prompt_manifest, score_static_proxy

PREPARED_SCHEMA = "quill.memory57.prepared-contexts.v1"
GOALS_SCHEMA = "quill.memory57.scorer-goals.v1"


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
            "step_source_counts",
            "step_source_sha256",
            "rejected_source_count",
            "approval_mismatch_count",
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
            if not isinstance(digest, str) or len(digest) != 64:
                raise ValueError("context digest must be a 64-character string")
            memory_text[arm] = ""
            step_codes[arm] = _string_list(row.get("step_codes"), f"{arm} step codes")
            preference_keys[arm] = _string_list(
                row.get("preference_keys"), f"{arm} preference keys"
            )
            arm_hashes[arm] = digest
        counts_raw = _mapping(case.get("step_source_counts"), "step_source_counts")
        source_hashes_raw = _mapping(case.get("step_source_sha256"), "step_source_sha256")
        counts = dict(counts_raw)
        if not all(
            isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool)
            for key, value in counts.items()
        ):
            raise ValueError("step source counts must be integer counts")
        source_hashes = dict(source_hashes_raw)
        if not all(
            isinstance(key, str) and isinstance(value, str) and len(value) == 64
            for key, value in source_hashes.items()
        ):
            raise ValueError("step source hashes must be 64-character digests")
        counts_numeric = []
        for name in (
            "rejected_source_count",
            "approval_mismatch_count",
            "excluded_project_count",
            "excluded_future_count",
        ):
            value = case.get(name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
            counts_numeric.append(value)
        input_hash = case.get("input_sha256")
        if not isinstance(input_hash, str) or len(input_hash) != 64:
            raise ValueError("input fingerprint must be a digest")
        prepared.append(
            PreparedArms(
                case_id=case_id,
                memory_text=memory_text,
                step_codes=step_codes,
                preference_keys=preference_keys,
                step_source_counts=counts,
                step_source_sha256=source_hashes,
                rejected_source_count=counts_numeric[0],
                approval_mismatch_count=counts_numeric[1],
                excluded_project_count=counts_numeric[2],
                excluded_future_count=counts_numeric[3],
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
            "required_preference_keys",
            "required_step_behaviors",
            "repeated_correction_behaviors",
            "memory_procedure_applicable",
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
        goals.append(
            StaticGoal(
                case_id=case_id,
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
            )
        )
    if len({goal.case_id for goal in goals}) != len(goals):
        raise ValueError("goal case ids must be unique")
    return tuple(goals)


def anonymous_report(
    prepared: tuple[PreparedArms, ...], goals: tuple[StaticGoal, ...], manifest: str
) -> dict[str, object]:
    """Return redacted aggregates and short divergence codes only."""
    prepared_by_id = {row.case_id: row for row in prepared}
    goal_ids = {goal.case_id for goal in goals}
    if set(prepared_by_id) - goal_ids:
        raise ValueError("prepared pack contains a case without a scorer goal")
    ordered = tuple(prepared_by_id.get(goal.case_id) for goal in goals)
    report = score_static_proxy(ordered, goals, frozen_manifest_sha256=manifest)
    arm_summary: dict[str, object] = {}
    for arm in ARMS:
        scores = report.arm_scores[arm]
        arm_summary[arm] = {
            "episodes": len(scores),
            "missing": sum(score.missing for score in scores),
            "expected_preferences": sum(
                score.expected_preference_count for score in scores
            ),
            "preferences_covered": sum(
                score.preference_covered_count or 0 for score in scores
            ),
            "expected_steps": sum(score.expected_step_count for score in scores),
            "steps_covered": sum(score.step_covered_count or 0 for score in scores),
            "fully_covered_cases": sum(score.complete_step_coverage is True for score in scores),
            "repeated_correction_opportunities": sum(
                score.repeated_correction_opportunities for score in scores
            ),
            "repeated_correction_static_misses": sum(
                score.repeated_correction_misses or 0 for score in scores
            ),
            "extra_steps": sum(score.extra_step_count or 0 for score in scores),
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
    first_divergence: list[dict[str, str]] = []
    for index, (goal, row) in enumerate(zip(goals, ordered, strict=True)):
        if row is None:
            continue
        scores = [report.arm_scores[arm][index] for arm in ARMS]
        # A short opaque code is sufficient to refer back to a local case ledger.
        outcomes = {
            arm: (
                report.arm_scores[arm][index].preference_covered_count,
                report.arm_scores[arm][index].step_covered_count,
            )
            for arm in ARMS
        }
        if len(set(outcomes.values())) > 1:
            case_code = hashlib.sha256(goal.case_id.encode("utf-8")).hexdigest()[:8]
            pair = next(
                f"{left}_vs_{right}"
                for left, right in (("A", "B"), ("A", "C"), ("B", "C"))
                if outcomes[left] != outcomes[right]
            )
            first_divergence.append(
                {
                    "case_code": case_code,
                    "first_pair": pair,
                    "opportunity_count": str(len(set(goal.repeated_correction_behaviors))),
                    "category": "prompt_coverage_differs",
                }
            )
    return {
        "schema": "quill.memory57.static-report.v1",
        "status": "static_prompt_coverage_only",
        "manifest_sha256": manifest,
        "arms": arm_summary,
        "paired_C_vs_B": {
            "pairs": report.c_vs_b.pair_count,
            "wins": report.c_vs_b.wins,
            "ties": report.c_vs_b.ties,
            "losses": report.c_vs_b.losses,
            "unresolved": report.c_vs_b.unresolved,
            "net_complete_cases": report.c_minus_b_complete_coverage,
            "net_repeated_correction_static_misses": report.c_minus_b_repeated_correction_misses,
            "filtered_negative_control_events": report.filtered_negative_control_count,
        },
        "first_divergence_codes": first_divergence,
        "behavioral_repeat_reminder_outcome": "not_measured",
        "equal_budget_signature": prepared[0].budget_signature if prepared else None,
        "gate": {
            "eligible_for_independent_review": report.gate_eligible_for_independent_review,
            "default_enabled": False,
            "reasons": list(report.gate_reasons),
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
