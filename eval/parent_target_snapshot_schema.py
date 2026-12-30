"""Closed-schema validation and recomputation for sanitized parent-target snapshots."""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from parent_target_protocol import (
    EXPECTED_MEMBER_BYTES,
    EXPECTED_MEMBER_SHA256,
)

PROTOCOL_ID = "parent-target-qasper-train-v0.3.v1"
SCHEMA_ID = "parent-target-run-snapshot.v1"
EXCLUSION_REASONS = {
    "no_answer_or_empty_evidence",
    "unanswerable_only",
    "float_only",
    "unmapped_only",
    "ambiguous_only",
    "mixed_without_usable_set",
}
ARM_IDS = ("parent_1000", "parent_1800")
ARM_CAUSES = {
    "partial_top50_only",
    "not_reachable_top50",
    "native_overflow_only",
    "first_item_overflow",
    "retained_in_strict_window",
    "stopped_before_complete_set",
}
PAIR_CAUSES = {
    "rank_improved_1800",
    "rank_worsened_1800",
    "rank_changed_no_strict_delta",
    "window_only_delta",
    "no_observed_pair_delta",
    "top50_reachability_delta",
    "partial_top50_delta",
    "not_reachable_both_arms",
}
FAILURE_CODES = {
    "answer_annotation_shape_invalid",
    "answer_row_shape_invalid",
    "answers_shape_invalid",
    "duplicate_paper_id",
    "evidence_item_shape_invalid",
    "evidence_shape_invalid",
    "full_text_shape_invalid",
    "group_partition_mismatch",
    "invalid_character_range",
    "invalid_grouping_parameters",
    "invalid_paper_id",
    "paper_count_not_divisible_by_group_size",
    "paper_group_key_collision",
    "paper_shape_invalid",
    "paragraph_range_missing",
    "paragraph_range_not_exact",
    "paragraph_shape_invalid",
    "paragraphs_shape_invalid",
    "parent_range_out_of_bounds",
    "questions_shape_invalid",
    "question_id_uniqueness_mismatch",
    "reading_doc_missing",
    "registration_not_canonical_json",
    "registration_invalid",
    "section_name_shape_invalid",
    "section_shape_invalid",
    "unanswerable_flag_shape_invalid",
    "source_member_size_mismatch",
    "source_member_missing_or_duplicated",
    "source_member_sha256_mismatch",
    "source_member_unreadable",
    "source_json_invalid",
    "duplicate_json_key",
    "paper_count_mismatch",
    "paper_id_invalid",
    "question_count_mismatch",
    "question_id_invalid_or_duplicate",
    "question_list_shape_invalid",
    "question_shape_invalid",
    "question_text_shape_invalid",
    "eligible_denominator_empty",
    "eligible_denominator_mismatch",
    "wall_clock_deadline_exceeded",
    "synthetic_interruption",
    "unexpected_internal_failure",
    "parent_range_missing",
    "parent_content_mismatch",
    "strategy_d_hit_missing_parent",
    "archive_write_failed",
    "measurement_root_already_exists",
    "measurement_root_not_registered",
    "measurement_directory_permissions_failed",
    "wall_clock_watchdog_unavailable",
    "registration_sha256_mismatch",
    "registration_choice_mismatch",
    "registration_unreadable",
    "cli_arguments_invalid",
}
INTERPRETATION_LIMIT = (
    "single local lexical retrieval/context-retention proxy on the registered English train split; "
    "not evidence about answers, citations, PDF parsing, Chinese, or production defaults"
)


class SnapshotValidationError(ValueError):
    """Stable content-free snapshot validation failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _fail_if(condition: bool, code: str) -> None:
    if condition:
        raise SnapshotValidationError(code)


def _exact_keys(value: Any, expected: set[str], code: str) -> None:  # noqa: ANN401
    _fail_if(not isinstance(value, Mapping) or set(value) != expected, code)


def _integer(value: Any, *, minimum: int = 0) -> bool:  # noqa: ANN401
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _number(value: Any, *, minimum: float = 0.0) -> bool:  # noqa: ANN401
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) >= minimum
    )


def _sha(value: Any) -> bool:  # noqa: ANN401
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _group_id(value: Any) -> bool:  # noqa: ANN401
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{16}", value) is not None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SnapshotValidationError("snapshot_duplicate_json_key")
        result[key] = value
    return result


def _pair_cause(left: Mapping[str, Any], right: Mapping[str, Any]) -> str:  # noqa: PLR0911
    left_rank = left["top50_complete_rank"]
    right_rank = right["top50_complete_rank"]
    if left["top50_complete"] and right["top50_complete"]:
        strict_delta = left["strict_complete"] != right["strict_complete"]
        if strict_delta and left_rank is not None and right_rank is not None:
            if not left["strict_complete"] and right["strict_complete"] and right_rank < left_rank:
                return "rank_improved_1800"
            if left["strict_complete"] and not right["strict_complete"] and right_rank > left_rank:
                return "rank_worsened_1800"
        if strict_delta:
            return "window_only_delta"
        if left_rank != right_rank:
            return "rank_changed_no_strict_delta"
        return "no_observed_pair_delta"
    if left["top50_complete"] != right["top50_complete"]:
        return "top50_reachability_delta"
    if left["top50_partial"] != right["top50_partial"]:
        return "partial_top50_delta"
    return "not_reachable_both_arms"


def _arm_cause(arm: Mapping[str, Any]) -> str:
    if not arm["top50_complete"]:
        return "partial_top50_only" if arm["top50_partial"] else "not_reachable_top50"
    if arm["overflow_first"] and arm["native_complete"] and not arm["strict_complete"]:
        return "native_overflow_only"
    if arm["overflow_first"]:
        return "first_item_overflow"
    if arm["strict_complete"]:
        return "retained_in_strict_window"
    return "stopped_before_complete_set"


def _percentile(values: Sequence[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise SnapshotValidationError("snapshot_bootstrap_empty")
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _bootstrap(rows: Sequence[Mapping[str, Any]], group_ids: Sequence[str]) -> dict[str, Any]:
    by_group: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["eligible"]:
            by_group[row["group_id"]].append(row)
    totals = {
        group_id: (
            len(by_group[group_id]),
            sum(row["arms"][ARM_IDS[0]]["strict_complete"] for row in by_group[group_id]),
            sum(row["arms"][ARM_IDS[1]]["strict_complete"] for row in by_group[group_id]),
        )
        for group_id in group_ids
    }
    rng = random.Random(630063)
    deltas: list[float] = []
    for _ in range(10_000):
        denominator = successes_1000 = successes_1800 = 0
        for _ in group_ids:
            n, s0, s1 = totals[rng.choice(group_ids)]
            denominator += n
            successes_1000 += s0
            successes_1800 += s1
        if denominator:
            deltas.append((successes_1800 - successes_1000) / denominator)
    _fail_if(not deltas, "snapshot_bootstrap_empty")
    return {
        "method": "paired_paper_group_cluster_percentile",
        "samples_requested": 10_000,
        "valid_replicates": len(deltas),
        "seed": 630063,
        "lower_95": round(_percentile(deltas, 0.025), 8),
        "upper_95": round(_percentile(deltas, 0.975), 8),
    }


def _validate_row(row: Any, group_ids: set[str]) -> None:  # noqa: ANN401
    _exact_keys(
        row,
        {
            "group_id",
            "within_group_question_ordinal",
            "eligible",
            "exclusion_reason",
            "mapping_counts",
            "arms",
            "paired_cause",
        },
        "snapshot_row_fields_invalid",
    )
    _fail_if(
        not _group_id(row["group_id"]) or row["group_id"] not in group_ids, "snapshot_group_invalid"
    )
    _fail_if(
        not _integer(row["within_group_question_ordinal"]), "snapshot_question_ordinal_invalid"
    )
    _fail_if(not isinstance(row["eligible"], bool), "snapshot_eligible_shape_invalid")
    reason = row["exclusion_reason"]
    _fail_if(
        (row["eligible"] and reason is not None)
        or (not row["eligible"] and reason not in EXCLUSION_REASONS),
        "snapshot_exclusion_reason_invalid",
    )
    _fail_if(not isinstance(row["mapping_counts"], Mapping), "snapshot_mapping_counts_invalid")
    allowed_count_keys = {
        "text_evidence_items",
        "float_evidence_items",
        "mixed_text_float_annotations",
        "partial_alignment_sets",
        "unmapped_evidence_items",
        "ambiguous_evidence_items",
    }
    _fail_if(
        not set(row["mapping_counts"]).issubset(allowed_count_keys)
        or any(not _integer(value) for value in row["mapping_counts"].values()),
        "snapshot_mapping_counts_invalid",
    )
    _exact_keys(row["arms"], set(ARM_IDS), "snapshot_arm_ids_invalid")
    for arm_id in ARM_IDS:
        arm = row["arms"][arm_id]
        _exact_keys(
            arm,
            {
                "top50_complete",
                "top50_partial",
                "top50_complete_rank",
                "strict_complete",
                "strict_partial",
                "native_complete",
                "overflow_first",
                "used_tokens",
                "extra_estimated_tokens",
                "cause",
                "query_cpu_ms",
                "query_elapsed_ms",
                "arm_work_elapsed_ms",
            },
            "snapshot_arm_fields_invalid",
        )
        for field in (
            "top50_complete",
            "top50_partial",
            "strict_complete",
            "strict_partial",
            "native_complete",
            "overflow_first",
        ):
            _fail_if(not isinstance(arm[field], bool), "snapshot_arm_boolean_invalid")
        rank = arm["top50_complete_rank"]
        _fail_if(
            (arm["top50_complete"] and not _integer(rank, minimum=1))
            or (arm["top50_complete"] and rank > 50)
            or (not arm["top50_complete"] and rank is not None),
            "snapshot_rank_invalid",
        )
        _fail_if(
            not _integer(arm["used_tokens"])
            or not _integer(arm["extra_estimated_tokens"])
            or not _number(arm["query_cpu_ms"]),
            "snapshot_budget_values_invalid",
        )
        _fail_if(not _number(arm["query_elapsed_ms"]), "snapshot_query_elapsed_invalid")
        _fail_if(not _number(arm["arm_work_elapsed_ms"]), "snapshot_arm_elapsed_invalid")
        overflow = arm["used_tokens"] > 1500
        _fail_if(
            arm["overflow_first"] != overflow
            or arm["extra_estimated_tokens"] != max(0, arm["used_tokens"] - 1500),
            "snapshot_budget_accounting_invalid",
        )
        _fail_if(
            arm["strict_complete"] and (not arm["top50_complete"] or arm["overflow_first"]),
            "snapshot_strict_coverage_invalid",
        )
        _fail_if(
            arm["overflow_first"] and (arm["strict_complete"] or arm["strict_partial"]),
            "snapshot_overflow_strict_context_not_empty",
        )
        _fail_if(
            arm["native_complete"] and not arm["top50_complete"],
            "snapshot_native_coverage_invalid",
        )
        _fail_if(
            (arm["top50_complete"] and arm["top50_partial"])
            or (arm["strict_complete"] and arm["strict_partial"]),
            "snapshot_partial_coverage_invalid",
        )
        _fail_if(arm["cause"] != _arm_cause(arm), "snapshot_arm_cause_mismatch")
    _fail_if(row["paired_cause"] not in PAIR_CAUSES, "snapshot_pair_cause_invalid")
    _fail_if(
        row["paired_cause"] != _pair_cause(row["arms"][ARM_IDS[0]], row["arms"][ARM_IDS[1]]),
        "snapshot_pair_cause_mismatch",
    )


def _read_rows_log(path: Path, rows: list[Any]) -> None:
    row_log = path.with_name("rows.jsonl")
    if not rows:
        if row_log.exists():
            try:
                content = row_log.read_bytes()
            except OSError as exc:
                raise SnapshotValidationError("snapshot_rows_log_unreadable") from exc
            _fail_if(bool(content), "snapshot_rows_log_mismatch")
        return
    try:
        lines = row_log.read_text(encoding="ascii").splitlines()
        parsed = [json.loads(line, object_pairs_hook=_unique_object) for line in lines]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotValidationError("snapshot_rows_log_unreadable") from exc
    _fail_if(parsed != rows, "snapshot_rows_log_mismatch")


def _validate_formal_lock(path: Path, snapshot: Mapping[str, Any]) -> None:
    lock_path = path.with_name("run.lock")
    try:
        lock_bytes = lock_path.read_bytes()
        lock = json.loads(lock_bytes, object_pairs_hook=_unique_object)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotValidationError("snapshot_lock_unreadable") from exc
    _fail_if(
        hashlib.sha256(lock_bytes).hexdigest() != snapshot["one_shot_lock_sha256"],
        "snapshot_lock_hash_mismatch",
    )
    _exact_keys(
        lock,
        {
            "protocol_id",
            "registered_protocol_sha256",
            "source_member_sha256",
            "source_member_bytes",
            "locked_counts",
            "execution_source_sha256",
            "started_at_utc",
        },
        "snapshot_lock_fields_invalid",
    )
    _fail_if(
        lock["protocol_id"] != PROTOCOL_ID
        or lock["registered_protocol_sha256"] != snapshot["protocol_sha256"]
        or lock["source_member_sha256"] != EXPECTED_MEMBER_SHA256
        or lock["source_member_bytes"] != EXPECTED_MEMBER_BYTES
        or lock["execution_source_sha256"] != snapshot["execution_source_sha256"],
        "snapshot_lock_contents_mismatch",
    )
    _fail_if(
        lock["locked_counts"]
        != {"papers": 888, "questions": 2593, "eligible_questions": 2027, "paper_groups": 111},
        "snapshot_locked_counts_mismatch",
    )
