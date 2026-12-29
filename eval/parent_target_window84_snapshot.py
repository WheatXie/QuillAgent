"""Read-only validation and recomputation for anonymous ticket 84 archives."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

from eval.parent_target_window83 import (
    BootstrapInterval,
    PairedGroupCounts,
    Window83Error,
    comparison_effective,
    paired_group_bootstrap,
)

SCHEMA = "qasper-test-v0.3-window84-anonymous.v1"
BASE_REGISTRATION_SHA256 = "6cf828dfb37219d9a299d306338113dcadc6ae2fa38ddf906acc7d59f8e4d271"
INTERPRETATION_SHA256 = "8a0caadfc5409c1bb346aa8eeacb57ce4de40e541b51f7a6fcd99420b6410677"
STRUCTURE_RECEIPT_SHA256 = "fc36909eabf57daeb48bb94956d730eb8b822a03a94be0880868b0a0bf81484c"
EXPECTED_ARCHIVE_BYTES = 3_865_061
EXPECTED_ARCHIVE_SHA256 = "72a52a41193e2838b8074f80ac074b94f956b84886c36a61c58a7df4171bdd72"
EXPECTED_MEMBER_BYTES = 18_078_957
EXPECTED_MEMBER_SHA256 = "6e29ad410e6e39aa1936017fb965b30a20eb2e7751997f55b97c9d281aa884e5"
EXPECTED_PAPERS = 416
EXPECTED_QUESTIONS = 1_451
EXPECTED_GROUPS = 52
EXPECTED_ELIGIBLE = 1_289
EXPECTED_EXCLUDED = 162
BOOTSTRAP_SEED = 830_084
BOOTSTRAP_ITERATIONS = 10_000
ARM_IDS = ("A", "B", "C")
PAIR_IDS = ("A_to_B", "B_to_C")
STATES = ("strict", "partial", "outside")
TRANSITION_KEYS = tuple(f"{left}_to_{right}" for left in STATES for right in STATES)
PATTERN_KEYS = {
    "A_to_B": (
        "rank_improved_1800",
        "rank_worsened_1800",
        "window_only_delta",
        "rank_changed_no_strict_delta",
        "top50_reachability_delta",
        "partial_top50_delta",
        "not_reachable_both_arms",
        "no_observed_pair_delta",
    ),
    "B_to_C": ("strict_gain", "strict_regression", "both_strict", "both_non_strict"),
}
FAILURE_MODE_KEYS = (
    "strict_complete",
    "first_parent_overflow",
    "top50_reachable_not_fully_windowed",
    "top50_partial_only",
    "outside_top50",
)
AB_LOSS_KEYS = (
    "b_top50_not_complete",
    "b_first_parent_overflow",
    "b_top50_reachable_not_fully_windowed",
)
GROUP_FIELDS = {
    "group_id",
    "eligible",
    "processed_eligible",
    "arms",
    "transitions",
    "regression_patterns",
    "failure_modes",
    "a_to_b_regressions",
    "audit",
    "costs",
}
ARM_FIELDS = {
    "strict_complete",
    "strict_partial",
    "strict_outside",
    "native_complete",
    "overflow_first",
    "extra_estimated_tokens",
    "overflow_native_tokens_total",
    "used_tokens_total",
}
AUDIT_FIELDS = {
    "shared_order_pairs",
    "retention_proof_pairs",
    "relative_order_proof_pairs",
    "scanned_hits_total",
    "max_scanned_hits_per_question",
    "b_parent_items_total",
    "c_parent_items_total",
}
COST_FIELDS = {
    "a_chunk_count",
    "b_chunk_count",
    "a_search_text_utf8_bytes",
    "b_search_text_utf8_bytes",
    "a_query_cpu_ns",
    "b_query_cpu_ns",
    "a_query_elapsed_ms",
    "b_query_elapsed_ms",
    "a_setup_elapsed_ms",
    "b_setup_elapsed_ms",
    "b_window_cpu_ns",
    "c_window_cpu_ns",
}
EXECUTION_SOURCE_NAMES = {
    "window84_run.py",
    "window84_snapshot.py",
    "window83.py",
    "protocol.py",
    "parent_target_run.py",
    "chunking_eval.py",
    "production_chunker.py",
    "window84_synthetic_test.py",
}
EXCLUSION_REASONS = {
    "no_answer_or_empty_evidence",
    "unanswerable_only",
    "float_only",
    "unmapped_only",
    "ambiguous_only",
    "mixed_without_usable_set",
}


class Run84Error(ValueError):
    """Stable, content-free archive validation code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise Run84Error("snapshot_duplicate_json_key")
        value[key] = item
    return value


def _is_int(value: object) -> bool:
    return type(value) is int and value >= 0


def _expect_keys(value: object, expected: set[str], code: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise Run84Error(code)
    return cast(dict[str, Any], value)


def _validate_source(source: object) -> None:
    value = _expect_keys(
        source,
        {
            "archive_bytes",
            "archive_sha256",
            "selected_member",
            "selected_member_bytes",
            "selected_member_sha256",
            "verified_from_local_source",
        },
        "source_projection_shape_invalid",
    )
    if (
        value.get("archive_bytes") != EXPECTED_ARCHIVE_BYTES
        or value.get("archive_sha256") != EXPECTED_ARCHIVE_SHA256
        or value.get("selected_member") != "qasper-test-v0.3.json"
        or value.get("selected_member_bytes") != EXPECTED_MEMBER_BYTES
        or value.get("selected_member_sha256") != EXPECTED_MEMBER_SHA256
        or not isinstance(value.get("verified_from_local_source"), bool)
    ):
        raise Run84Error("source_member_pin_mismatch")


def _validate_group(row: object) -> dict[str, Any]:
    group = _expect_keys(row, GROUP_FIELDS, "group_projection_shape_invalid")
    group_id = group["group_id"]
    if not isinstance(group_id, str) or re.fullmatch(r"[0-9a-f]{16}", group_id) is None:
        raise Run84Error("opaque_group_id_invalid")
    if not _is_int(group["eligible"]) or not _is_int(group["processed_eligible"]):
        raise Run84Error("group_denominator_invalid")
    if group["processed_eligible"] > group["eligible"]:
        raise Run84Error("group_denominator_invalid")

    arms = _expect_keys(group["arms"], set(ARM_IDS), "arm_projection_shape_invalid")
    for arm_id in ARM_IDS:
        arm = _expect_keys(arms[arm_id], ARM_FIELDS, "arm_projection_shape_invalid")
        if any(not _is_int(arm[key]) for key in ARM_FIELDS):
            raise Run84Error("arm_aggregate_invalid")
        if (
            sum(arm[key] for key in ("strict_complete", "strict_partial", "strict_outside"))
            != (group["processed_eligible"])
        ):
            raise Run84Error("group_state_conservation_failed")
        if (
            arm["strict_complete"] > arm["native_complete"]
            or arm["native_complete"] > group["processed_eligible"]
            or arm["native_complete"] - arm["strict_complete"] > arm["overflow_first"]
            or arm["overflow_first"] > group["processed_eligible"]
            or (arm["overflow_first"] > 0 and arm["strict_complete"] > 0)
            or arm["overflow_native_tokens_total"] - arm["extra_estimated_tokens"]
            != arm["overflow_first"] * 1500
        ):
            raise Run84Error("arm_overflow_accounting_failed")
        budgeted_tokens = arm["used_tokens_total"] - arm["overflow_native_tokens_total"]
        if (
            budgeted_tokens < 0
            or budgeted_tokens > (group["processed_eligible"] - arm["overflow_first"]) * 1500
        ):
            raise Run84Error("arm_token_budget_accounting_failed")

    transitions = _expect_keys(
        group["transitions"], set(PAIR_IDS), "group_transition_shape_invalid"
    )
    for pair_id in PAIR_IDS:
        table = _expect_keys(
            transitions[pair_id], set(TRANSITION_KEYS), "group_transition_shape_invalid"
        )
        if (
            any(not _is_int(value) for value in table.values())
            or sum(table.values()) != (group["processed_eligible"])
        ):
            raise Run84Error("group_transition_conservation_failed")
    pair_arms = {"A_to_B": ("A", "B"), "B_to_C": ("B", "C")}
    state_fields = {
        "strict": "strict_complete",
        "partial": "strict_partial",
        "outside": "strict_outside",
    }
    for pair_id, (left_arm, right_arm) in pair_arms.items():
        table = transitions[pair_id]
        for state in STATES:
            row_total = sum(table[f"{state}_to_{right}"] for right in STATES)
            column_total = sum(table[f"{left}_to_{state}"] for left in STATES)
            if (
                row_total != arms[left_arm][state_fields[state]]
                or column_total != arms[right_arm][state_fields[state]]
            ):
                raise Run84Error("group_transition_marginal_mismatch")
    b_to_c = transitions["B_to_C"]
    if (
        b_to_c["strict_to_partial"] != 0
        or b_to_c["strict_to_outside"] != 0
        or b_to_c["partial_to_outside"] != 0
    ):
        raise Run84Error("b_to_c_state_monotonicity_failed")

    patterns = _expect_keys(
        group["regression_patterns"], set(PAIR_IDS), "regression_pattern_shape_invalid"
    )
    for pair_id in PAIR_IDS:
        pattern = _expect_keys(
            patterns[pair_id], set(PATTERN_KEYS[pair_id]), "regression_pattern_shape_invalid"
        )
        if (
            any(not _is_int(value) for value in pattern.values())
            or sum(pattern.values()) != (group["processed_eligible"])
        ):
            raise Run84Error("regression_pattern_conservation_failed")
    expected_b_to_c_patterns = {
        "strict_gain": b_to_c["partial_to_strict"] + b_to_c["outside_to_strict"],
        "strict_regression": b_to_c["strict_to_partial"] + b_to_c["strict_to_outside"],
        "both_strict": b_to_c["strict_to_strict"],
        "both_non_strict": sum(
            b_to_c[f"{left}_to_{right}"]
            for left in ("partial", "outside")
            for right in ("partial", "outside")
        ),
    }
    if patterns["B_to_C"] != expected_b_to_c_patterns:
        raise Run84Error("b_to_c_pattern_transition_mismatch")

    failure_modes = _expect_keys(group["failure_modes"], set(ARM_IDS), "failure_mode_shape_invalid")
    for arm_id in ARM_IDS:
        modes = _expect_keys(
            failure_modes[arm_id], set(FAILURE_MODE_KEYS), "failure_mode_shape_invalid"
        )
        if (
            any(not _is_int(value) for value in modes.values())
            or sum(modes.values()) != (group["processed_eligible"])
        ):
            raise Run84Error("failure_mode_conservation_failed")
        if modes["strict_complete"] != arms[arm_id]["strict_complete"]:
            raise Run84Error("failure_mode_state_mismatch")
    ab_regressions = _expect_keys(
        group["a_to_b_regressions"], set(AB_LOSS_KEYS), "a_b_regression_shape_invalid"
    )
    if any(not _is_int(value) for value in ab_regressions.values()) or sum(
        ab_regressions.values()
    ) != (transitions["A_to_B"]["strict_to_partial"] + transitions["A_to_B"]["strict_to_outside"]):
        raise Run84Error("a_b_regression_conservation_failed")
    b_modes = failure_modes["B"]
    if (
        ab_regressions["b_top50_not_complete"]
        > b_modes["top50_partial_only"] + b_modes["outside_top50"]
        or ab_regressions["b_first_parent_overflow"] > b_modes["first_parent_overflow"]
        or ab_regressions["b_top50_reachable_not_fully_windowed"]
        > b_modes["top50_reachable_not_fully_windowed"]
    ):
        raise Run84Error("a_b_regression_mode_mismatch")

    audit = _expect_keys(group["audit"], AUDIT_FIELDS, "group_audit_shape_invalid")
    if any(not _is_int(value) for value in audit.values()):
        raise Run84Error("group_audit_invalid")
    if any(
        audit[key] != group["processed_eligible"]
        for key in ("shared_order_pairs", "retention_proof_pairs", "relative_order_proof_pairs")
    ):
        raise Run84Error("group_audit_conservation_failed")
    if audit["max_scanned_hits_per_question"] > 50:
        raise Run84Error("candidate_scan_cap_exceeded")
    if (
        audit["max_scanned_hits_per_question"] > audit["scanned_hits_total"]
        or audit["scanned_hits_total"] > group["processed_eligible"] * 50
        or audit["b_parent_items_total"] > group["processed_eligible"] * 50
        or audit["c_parent_items_total"] < audit["b_parent_items_total"]
        or audit["c_parent_items_total"] > group["processed_eligible"] * 50
    ):
        raise Run84Error("group_audit_bound_invalid")
    if (
        arms["B"]["overflow_first"] != arms["C"]["overflow_first"]
        or arms["B"]["extra_estimated_tokens"] != arms["C"]["extra_estimated_tokens"]
        or arms["B"]["overflow_native_tokens_total"] != arms["C"]["overflow_native_tokens_total"]
    ):
        raise Run84Error("b_to_c_overflow_mismatch")

    costs = _expect_keys(group["costs"], COST_FIELDS, "group_cost_shape_invalid")
    if any(not _is_int(value) for value in costs.values()):
        raise Run84Error("group_cost_invalid")
    if costs["a_query_cpu_ns"] < 0 or costs["b_query_cpu_ns"] < 0:
        raise Run84Error("group_cost_invalid")
    return group


def _sum_field(groups: list[dict[str, Any]], field: str) -> int:
    return sum(int(group[field]) for group in groups)


def _sum_nested(groups: list[dict[str, Any]], parent: str, child: str, field: str) -> int:
    return sum(int(group[parent][child][field]) for group in groups)


def _transition_totals(groups: list[dict[str, Any]], pair_id: str) -> dict[str, int]:
    return {key: _sum_nested(groups, "transitions", pair_id, key) for key in TRANSITION_KEYS}


def _pattern_totals(groups: list[dict[str, Any]], pair_id: str) -> dict[str, int]:
    return {
        key: _sum_nested(groups, "regression_patterns", pair_id, key)
        for key in PATTERN_KEYS[pair_id]
    }


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator > 0 else None


def _within_cap(value: int | float | bool | None, cap: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value <= cap


def _comparison(
    name: str,
    interval: BootstrapInterval,
    minimum: float,
    gates_pass: bool,
) -> dict[str, Any]:
    point = interval.point_difference
    lower = interval.lower_97_5
    upper = interval.upper_97_5
    effective = comparison_effective(point, lower, minimum, gates_pass)
    if not gates_pass:
        result = "cost_or_safety_rejection"
    elif effective:
        result = "effective_for_proxy_task"
    elif point <= -minimum and upper < 0:
        result = "clear_reversal"
    else:
        result = "evidence_insufficient"
    return {
        "comparison": name,
        "point_difference": round(point, 12),
        "lower_97_5": round(lower, 12),
        "upper_97_5": round(upper, 12),
        "minimum_useful_change": minimum,
        "cost_and_safety_pass": gates_pass,
        "effective": effective,
        "classification": result,
    }


def build_summary(
    groups: list[dict[str, Any]],
    *,
    counts: dict[str, Any],
    elapsed_seconds: float,
    status: str,
) -> dict[str, Any]:
    """Rebuild every public metric from the anonymous per-group projection."""
    group_count = len(groups)
    eligible = int(counts["eligible_questions"])
    completed = _sum_field(groups, "processed_eligible")
    missing = eligible - completed
    arm_summary: dict[str, dict[str, int]] = {}
    for arm_id in ARM_IDS:
        arm_summary[arm_id] = {
            field: _sum_nested(groups, "arms", arm_id, field) for field in ARM_FIELDS
        }
    transitions = {pair_id: _transition_totals(groups, pair_id) for pair_id in PAIR_IDS}
    patterns = {pair_id: _pattern_totals(groups, pair_id) for pair_id in PAIR_IDS}
    failure_modes = {
        arm_id: {
            key: sum(int(group["failure_modes"][arm_id][key]) for group in groups)
            for key in FAILURE_MODE_KEYS
        }
        for arm_id in ARM_IDS
    }
    ab_regressions = {
        key: sum(int(group["a_to_b_regressions"][key]) for group in groups) for key in AB_LOSS_KEYS
    }
    costs: dict[str, int | float | bool | None] = {
        key: sum(int(group["costs"][key]) for group in groups) for key in COST_FIELDS
    }
    audits = {
        key: sum(int(group["audit"][key]) for group in groups)
        for key in AUDIT_FIELDS
        if key != "max_scanned_hits_per_question"
    }
    audits["max_scanned_hits_per_question"] = max(
        (int(group["audit"]["max_scanned_hits_per_question"]) for group in groups),
        default=0,
    )
    costs["search_text_utf8_bytes_growth"] = _ratio(
        int(cast(int, costs["b_search_text_utf8_bytes"]))
        - int(cast(int, costs["a_search_text_utf8_bytes"])),
        int(cast(int, costs["a_search_text_utf8_bytes"])),
    )
    costs["chunk_count_growth"] = _ratio(
        int(cast(int, costs["b_chunk_count"])) - int(cast(int, costs["a_chunk_count"])),
        int(cast(int, costs["a_chunk_count"])),
    )
    costs["bm25_query_cpu_ratio_b_over_a"] = _ratio(
        int(cast(int, costs["b_query_cpu_ns"])), int(cast(int, costs["a_query_cpu_ns"]))
    )
    costs["window_cpu_ratio_c_over_b"] = _ratio(
        int(cast(int, costs["c_window_cpu_ns"])), int(cast(int, costs["b_window_cpu_ns"]))
    )
    a_b_costs_pass = all(
        _within_cap(costs[key], limit)
        for key, limit in (
            ("search_text_utf8_bytes_growth", 0.25),
            ("chunk_count_growth", 0.25),
            ("bm25_query_cpu_ratio_b_over_a", 2.0),
        )
    )
    b_c_costs_pass = (
        _within_cap(costs["window_cpu_ratio_c_over_b"], 3.0)
        and int(counts["physical_bm25_calls"].get("C_additional", 0)) == 0
        and int(audits["max_scanned_hits_per_question"]) <= 50
    )
    costs["a_vs_b_gate_pass"] = a_b_costs_pass
    costs["b_vs_c_gate_pass"] = b_c_costs_pass
    paired = {
        "A_vs_B": {
            "wins_for_B": sum(
                transitions["A_to_B"][f"{left}_to_strict"] for left in ("partial", "outside")
            ),
            "ties": transitions["A_to_B"]["strict_to_strict"]
            + sum(
                transitions["A_to_B"][f"{left}_to_{right}"]
                for left in ("partial", "outside")
                for right in ("partial", "outside")
            ),
            "losses_for_B": transitions["A_to_B"]["strict_to_partial"]
            + transitions["A_to_B"]["strict_to_outside"],
        },
        "B_vs_C": {
            "wins_for_C": sum(
                transitions["B_to_C"][f"{left}_to_strict"] for left in ("partial", "outside")
            ),
            "ties": transitions["B_to_C"]["strict_to_strict"]
            + sum(
                transitions["B_to_C"][f"{left}_to_{right}"]
                for left in ("partial", "outside")
                for right in ("partial", "outside")
            ),
            "losses_for_C": transitions["B_to_C"]["strict_to_partial"]
            + transitions["B_to_C"]["strict_to_outside"],
        },
    }

    bootstrap: dict[str, Any] | None = None
    decisions: dict[str, Any] | None = None
    if status == "completed":
        if completed != eligible or group_count == 0:
            raise Run84Error("completed_snapshot_has_missing_pairs")
        if (
            group_count == EXPECTED_GROUPS
            and counts.get("run_mode") == "registered_local"
            and eligible != EXPECTED_ELIGIBLE
        ):
            raise Run84Error("eligible_denominator_mismatch")
        paired_groups = [
            PairedGroupCounts(
                eligible=int(group["eligible"]),
                a_successes=int(group["arms"]["A"]["strict_complete"]),
                b_successes=int(group["arms"]["B"]["strict_complete"]),
                c_successes=int(group["arms"]["C"]["strict_complete"]),
            )
            for group in groups
        ]
        if group_count != EXPECTED_GROUPS:
            raise Run84Error("bootstrap_group_count_mismatch")
        try:
            boot = paired_group_bootstrap(paired_groups)
        except Window83Error as exc:
            raise Run84Error(exc.code) from exc
        bootstrap = asdict(boot)
        decisions = {
            "A_vs_B": _comparison("A_vs_B", boot.a_vs_b, 0.02, bool(a_b_costs_pass)),
            "B_vs_C": _comparison("B_vs_C", boot.b_vs_c, 0.01, bool(b_c_costs_pass)),
        }
    return {
        "group_count": group_count,
        "eligible_denominator": eligible,
        "completed_eligible": completed,
        "missing_eligible": missing,
        "total_questions": counts["total_questions"],
        "exclusion_counts": counts["exclusions"],
        "physical_bm25_calls": counts["physical_bm25_calls"],
        "shared_candidate_sequences": counts["shared_candidate_sequences"],
        "logical_arm_candidate_uses": counts["logical_arm_candidate_uses"],
        "qualification_state": counts["qualification_state"],
        "observed_papers": counts["observed_papers"],
        "observed_questions": counts["observed_questions"],
        "arms": arm_summary,
        "transitions": transitions,
        "regression_patterns": patterns,
        "failure_modes": failure_modes,
        "a_to_b_regressions": ab_regressions,
        "paired": paired,
        "audit": audits,
        "costs": costs,
        "elapsed_seconds": round(elapsed_seconds, 6),
        "bootstrap": bootstrap,
        "decisions": decisions,
    }


def _validate_snapshot(value: object) -> dict[str, Any]:
    snapshot = _expect_keys(
        value,
        {
            "schema",
            "status",
            "failure_code",
            "protocol_sha256",
            "interpretation_sha256",
            "structure_receipt_sha256",
            "execution_source_sha256",
            "runner_snapshot_sha256",
            "source",
            "run_mode",
            "started_at_utc",
            "elapsed_seconds",
            "one_shot_lock_sha256",
            "counts",
            "groups",
            "summary",
        },
        "snapshot_top_shape_invalid",
    )
    if snapshot["schema"] != SCHEMA or snapshot["status"] not in {
        "completed",
        "interrupted",
        "failed",
    }:
        raise Run84Error("snapshot_identity_invalid")
    failure_code = snapshot["failure_code"]
    if failure_code is not None and (
        not isinstance(failure_code, str) or re.fullmatch(r"[a-z0-9_]+", failure_code) is None
    ):
        raise Run84Error("failure_code_invalid")
    if snapshot["status"] == "completed" and failure_code is not None:
        raise Run84Error("completed_snapshot_has_failure_code")
    if snapshot["status"] != "completed" and failure_code is None:
        raise Run84Error("failed_snapshot_missing_failure_code")
    if (
        snapshot["protocol_sha256"] != BASE_REGISTRATION_SHA256
        or snapshot["interpretation_sha256"] != INTERPRETATION_SHA256
        or snapshot["structure_receipt_sha256"] != STRUCTURE_RECEIPT_SHA256
    ):
        raise Run84Error("registration_pin_mismatch")
    _validate_source(snapshot["source"])
    if snapshot["run_mode"] not in {"registered_local", "synthetic_fixture"}:
        raise Run84Error("run_mode_invalid")
    if not isinstance(snapshot["started_at_utc"], str):
        raise Run84Error("snapshot_metadata_invalid")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", snapshot["started_at_utc"]) is None:
        raise Run84Error("snapshot_metadata_invalid")
    elapsed = snapshot["elapsed_seconds"]
    if (
        not isinstance(elapsed, (float, int))
        or isinstance(elapsed, bool)
        or not math.isfinite(elapsed)
        or elapsed < 0
    ):
        raise Run84Error("snapshot_metadata_invalid")
    if snapshot["status"] == "completed" and elapsed > 300:
        raise Run84Error("wall_clock_limit_exceeded")
    lock_hash = snapshot["one_shot_lock_sha256"]
    if lock_hash is not None and (
        not isinstance(lock_hash, str) or re.fullmatch(r"[0-9a-f]{64}", lock_hash) is None
    ):
        raise Run84Error("lock_hash_invalid")
    source_hashes = snapshot["execution_source_sha256"]
    if not isinstance(source_hashes, dict) or set(source_hashes) != EXECUTION_SOURCE_NAMES:
        raise Run84Error("execution_hash_projection_invalid")
    if any(
        not isinstance(name, str)
        or "/" in name
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        for name, digest in source_hashes.items()
    ):
        raise Run84Error("execution_hash_projection_invalid")
    manifest_bytes = json.dumps(
        source_hashes, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")
    if snapshot["runner_snapshot_sha256"] != hashlib.sha256(manifest_bytes).hexdigest():
        raise Run84Error("runner_snapshot_hash_mismatch")

    counts = _expect_keys(
        snapshot["counts"],
        {
            "papers",
            "total_questions",
            "eligible_questions",
            "observed_papers",
            "observed_questions",
            "qualification_state",
            "exclusions",
            "physical_bm25_calls",
            "shared_candidate_sequences",
            "logical_arm_candidate_uses",
            "run_mode",
        },
        "count_projection_shape_invalid",
    )
    for key in (
        "papers",
        "total_questions",
        "eligible_questions",
        "observed_papers",
        "observed_questions",
        "shared_candidate_sequences",
        "logical_arm_candidate_uses",
    ):
        if not _is_int(counts[key]):
            raise Run84Error("count_projection_invalid")
    if counts["qualification_state"] not in {
        "observed",
        "locked_expected_not_observed",
    }:
        raise Run84Error("qualification_state_invalid")
    if counts["run_mode"] != snapshot["run_mode"]:
        raise Run84Error("run_mode_invalid")
    exclusions = counts["exclusions"]
    if not isinstance(exclusions, dict) or any(
        not isinstance(reason, str) or reason not in EXCLUSION_REASONS or not _is_int(count)
        for reason, count in exclusions.items()
    ):
        raise Run84Error("exclusion_projection_invalid")
    calls = _expect_keys(
        counts["physical_bm25_calls"],
        {"A", "B", "C_additional", "total"},
        "retrieval_projection_shape_invalid",
    )
    if any(not _is_int(count) for count in calls.values()):
        raise Run84Error("retrieval_projection_invalid")
    if calls["C_additional"] != 0 or calls["total"] != calls["A"] + calls["B"]:
        raise Run84Error("retrieval_call_accounting_failed")
    if counts["logical_arm_candidate_uses"] != 3 * counts["shared_candidate_sequences"]:
        raise Run84Error("logical_candidate_accounting_failed")
    if counts["total_questions"] != counts["eligible_questions"] + sum(exclusions.values()):
        raise Run84Error("qualification_denominator_conservation_failed")

    raw_groups = snapshot["groups"]
    if not isinstance(raw_groups, list):
        raise Run84Error("group_rows_invalid")
    groups = [_validate_group(row) for row in raw_groups]
    ids = [group["group_id"] for group in groups]
    if len(ids) != len(set(ids)):
        raise Run84Error("duplicate_opaque_group_id")
    grouped_eligible = sum(group["eligible"] for group in groups)
    if counts["qualification_state"] == "observed":
        if grouped_eligible != counts["eligible_questions"]:
            raise Run84Error("group_denominator_conservation_failed")
    elif (
        snapshot["run_mode"] != "registered_local"
        or snapshot["status"] == "completed"
        or groups
        or counts["papers"] != EXPECTED_PAPERS
        or counts["total_questions"] != EXPECTED_QUESTIONS
        or counts["eligible_questions"] != EXPECTED_ELIGIBLE
        or sum(exclusions.values()) != EXPECTED_EXCLUDED
        or counts["observed_papers"] != 0
        or counts["observed_questions"] != 0
    ):
        raise Run84Error("unobserved_qualification_gap_invalid")
    if counts["qualification_state"] == "observed" and (
        counts["observed_papers"] != counts["papers"]
        or counts["observed_questions"] != counts["total_questions"]
    ):
        raise Run84Error("observed_qualification_counts_mismatch")
    if snapshot["status"] == "completed":
        if snapshot["run_mode"] == "registered_local" and (
            counts["papers"] != EXPECTED_PAPERS
            or counts["total_questions"] != EXPECTED_QUESTIONS
            or counts["eligible_questions"] != EXPECTED_ELIGIBLE
            or len(groups) != EXPECTED_GROUPS
            or sum(exclusions.values()) != EXPECTED_EXCLUDED
        ):
            raise Run84Error("registered_denominator_mismatch")
        if counts["shared_candidate_sequences"] != counts["eligible_questions"]:
            raise Run84Error("shared_candidate_accounting_failed")
        if (
            calls["A"] != counts["eligible_questions"]
            or calls["B"] != counts["eligible_questions"]
            or counts["observed_papers"] != counts["papers"]
            or counts["observed_questions"] != counts["total_questions"]
            or counts["qualification_state"] != "observed"
            or (
                snapshot["run_mode"] == "registered_local"
                and snapshot["source"]["verified_from_local_source"] is not True
            )
        ):
            raise Run84Error("completed_retrieval_accounting_failed")
    completed_eligible = sum(group["processed_eligible"] for group in groups)
    if calls["A"] < completed_eligible or calls["B"] < completed_eligible:
        raise Run84Error("physical_call_under_count")
    if calls["A"] > counts["eligible_questions"] or calls["B"] > counts["eligible_questions"]:
        raise Run84Error("physical_call_over_count")
    if counts["shared_candidate_sequences"] != completed_eligible:
        raise Run84Error("shared_candidate_accounting_failed")
    if counts["logical_arm_candidate_uses"] != 3 * completed_eligible:
        raise Run84Error("logical_candidate_accounting_failed")

    expected_summary = build_summary(
        groups,
        counts=counts,
        elapsed_seconds=float(elapsed),
        status=str(snapshot["status"]),
    )
    if snapshot["summary"] != expected_summary:
        raise Run84Error("snapshot_summary_mismatch")
    return snapshot


def load_snapshot(path: Path) -> dict[str, Any]:
    """Load a strictly anonymous archive; this function never opens source data."""
    try:
        value = json.loads(path.read_text(encoding="ascii"), object_pairs_hook=_unique_object)
    except Run84Error:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Run84Error("snapshot_unreadable") from exc
    return _validate_snapshot(value)


def recompute_snapshot(path: Path) -> dict[str, Any]:
    """Verify hashes, group conservation, costs, transitions, and paired intervals."""
    snapshot = load_snapshot(path)
    return cast(dict[str, Any], snapshot["summary"])
