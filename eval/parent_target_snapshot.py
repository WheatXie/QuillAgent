"""Archive loading and independent metric recomputation for parent-target snapshots."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from parent_target_protocol import (
    EXPECTED_MEMBER_BYTES,
    EXPECTED_MEMBER_SHA256,
    canonical_registration_sha256,
    load_registration,
)
from parent_target_snapshot_schema import (
    ARM_IDS,
    EXCLUSION_REASONS,
    FAILURE_CODES,
    INTERPRETATION_LIMIT,
    PROTOCOL_ID,
    SCHEMA_ID,
    SnapshotValidationError,
    _bootstrap,
    _exact_keys,
    _fail_if,
    _group_id,
    _integer,
    _number,
    _read_rows_log,
    _sha,
    _unique_object,
    _validate_formal_lock,
    _validate_row,
)


def load_snapshot(path: Path) -> dict[str, Any]:
    """Load a sanitized artifact, reject every undeclared field, and recheck its math."""
    try:
        value = json.loads(path.read_text(encoding="ascii"), object_pairs_hook=_unique_object)
    except SnapshotValidationError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotValidationError("snapshot_unreadable") from exc
    _exact_keys(
        value,
        {
            "schema",
            "protocol_id",
            "status",
            "run_mode",
            "started_at_utc",
            "elapsed_seconds",
            "failure_code",
            "one_shot_lock_sha256",
            "locked_expectations",
            "protocol_sha256",
            "source_member_sha256",
            "source_member_bytes",
            "execution_source_sha256",
            "coverage",
            "metrics",
            "rows",
            "interpretation_limit",
            "decision",
            "regression_examples",
        },
        "snapshot_top_fields_invalid",
    )
    _fail_if(
        value["schema"] != SCHEMA_ID or value["protocol_id"] != PROTOCOL_ID,
        "snapshot_identity_invalid",
    )
    _fail_if(
        value["status"] not in {"completed", "interrupted", "failed"}, "snapshot_status_invalid"
    )
    _fail_if(
        value["run_mode"] not in {"registered_local", "synthetic_fixture"},
        "snapshot_run_mode_invalid",
    )
    _fail_if(
        not isinstance(value["started_at_utc"], str)
        or re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value["started_at_utc"]) is None,
        "snapshot_timestamp_invalid",
    )
    _fail_if(
        not _number(value["elapsed_seconds"])
        or (value["status"] == "completed" and value["elapsed_seconds"] > 300.0),
        "snapshot_elapsed_invalid",
    )
    _fail_if(
        value["failure_code"] is not None and value["failure_code"] not in FAILURE_CODES,
        "snapshot_failure_code_invalid",
    )
    _fail_if(
        value["interpretation_limit"] != INTERPRETATION_LIMIT, "snapshot_interpretation_invalid"
    )
    _fail_if(
        not _sha(value["protocol_sha256"]) or not _sha(value["source_member_sha256"]),
        "snapshot_source_hash_invalid",
    )
    _fail_if(
        value["source_member_sha256"] != EXPECTED_MEMBER_SHA256
        or value["source_member_bytes"] != EXPECTED_MEMBER_BYTES,
        "snapshot_source_lock_mismatch",
    )
    _fail_if(
        value["protocol_sha256"] != canonical_registration_sha256(load_registration()),
        "snapshot_protocol_hash_mismatch",
    )
    _fail_if(
        not isinstance(value["execution_source_sha256"], Mapping)
        or set(value["execution_source_sha256"])
        != {
            "executor",
            "protocol",
            "stage_one",
            "production_chunker",
            "report",
            "snapshot",
            "snapshot_schema",
        }
        or any(not _sha(item) for item in value["execution_source_sha256"].values()),
        "snapshot_execution_hashes_invalid",
    )
    locked = value["locked_expectations"]
    _exact_keys(
        locked,
        {"papers", "questions", "eligible_questions", "paper_groups"},
        "snapshot_expectations_invalid",
    )
    if value["run_mode"] == "registered_local":
        _fail_if(
            locked
            != {"papers": 888, "questions": 2593, "eligible_questions": 2027, "paper_groups": 111},
            "snapshot_expectations_mismatch",
        )
        _fail_if(not _sha(value["one_shot_lock_sha256"]), "snapshot_lock_hash_invalid")
        _validate_formal_lock(path, value)
    else:
        _fail_if(value["one_shot_lock_sha256"] is not None, "snapshot_synthetic_lock_invalid")
        _fail_if(
            not all(_integer(locked[key], minimum=1) for key in locked),
            "snapshot_expectations_invalid",
        )
    coverage = value["coverage"]
    _exact_keys(
        coverage,
        {
            "all_questions_expected",
            "questions_completed_both_arms",
            "questions_missing",
            "questions_with_textual_evidence",
            "eligible_strict_denominator",
            "completed_eligible_questions",
            "registered_paper_groups",
            "completed_paper_groups",
            "mapping_exclusion_counts",
            "group_ids",
        },
        "snapshot_coverage_fields_invalid",
    )
    expected_questions = locked["questions"]
    _fail_if(
        coverage["all_questions_expected"] != expected_questions, "snapshot_question_total_mismatch"
    )
    rows = value["rows"]
    _fail_if(
        not isinstance(rows, list) or not _integer(coverage["questions_completed_both_arms"]),
        "snapshot_rows_invalid",
    )
    _fail_if(
        coverage["questions_completed_both_arms"] != len(rows), "snapshot_completed_count_mismatch"
    )
    _fail_if(
        coverage["questions_missing"] != expected_questions - len(rows),
        "snapshot_missing_count_mismatch",
    )
    groups = coverage["group_ids"]
    _fail_if(
        not isinstance(groups, list)
        or any(not _group_id(group) for group in groups)
        or len(set(groups)) != len(groups),
        "snapshot_group_ids_invalid",
    )
    _fail_if(
        coverage["registered_paper_groups"] != locked["paper_groups"],
        "snapshot_registered_group_count_mismatch",
    )
    _fail_if(
        coverage["completed_paper_groups"]
        != len({row.get("group_id") for row in rows if isinstance(row, Mapping)}),
        "snapshot_completed_group_count_mismatch",
    )
    _fail_if(len(groups) not in {0, locked["paper_groups"]}, "snapshot_group_partition_incomplete")
    if value["status"] == "completed":
        _fail_if(
            len(rows) != expected_questions or len(groups) != locked["paper_groups"],
            "snapshot_completed_run_incomplete",
        )
        _fail_if(
            coverage["eligible_strict_denominator"] != locked["eligible_questions"],
            "snapshot_eligible_lock_mismatch",
        )
    _fail_if(
        coverage["questions_with_textual_evidence"] is not None
        and not _integer(coverage["questions_with_textual_evidence"]),
        "snapshot_text_coverage_invalid",
    )
    denominator = coverage["eligible_strict_denominator"]
    _fail_if(denominator is not None and not _integer(denominator), "snapshot_denominator_invalid")
    _fail_if(
        not _integer(coverage["completed_eligible_questions"]),
        "snapshot_completed_eligible_invalid",
    )
    group_set = set(groups)
    for row in rows:
        _validate_row(row, group_set)
    completed_eligible = sum(row["eligible"] for row in rows)
    _fail_if(
        completed_eligible != coverage["completed_eligible_questions"],
        "snapshot_completed_eligible_mismatch",
    )
    _fail_if(
        denominator is not None and completed_eligible > denominator,
        "snapshot_denominator_exceeded",
    )
    ordinal_map: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        ordinal_map[row["group_id"]].append(row["within_group_question_ordinal"])
    _fail_if(
        any(
            sorted(ordinals) != list(range(max(ordinals) + 1)) for ordinals in ordinal_map.values()
        ),
        "snapshot_question_ordinals_invalid",
    )
    exclusions = coverage["mapping_exclusion_counts"]
    _fail_if(
        not isinstance(exclusions, Mapping) or bool(set(exclusions).difference(EXCLUSION_REASONS)),
        "snapshot_exclusions_invalid",
    )
    _fail_if(
        any(not _integer(count) for count in exclusions.values()), "snapshot_exclusions_invalid"
    )
    if denominator is not None:
        _fail_if(
            denominator + sum(exclusions.values()) != expected_questions,
            "snapshot_denominator_partition_invalid",
        )
        completed_exclusions = Counter(
            row["exclusion_reason"] for row in rows if not row["eligible"]
        )
        if value["status"] == "completed":
            _fail_if(
                dict(completed_exclusions) != dict(exclusions), "snapshot_exclusion_counts_mismatch"
            )
            textual_rows = sum(
                row["mapping_counts"].get("text_evidence_items", 0) > 0 for row in rows
            )
            _fail_if(
                coverage["questions_with_textual_evidence"] != textual_rows,
                "snapshot_text_coverage_mismatch",
            )
        else:
            _fail_if(
                any(
                    completed_exclusions[key] > exclusions.get(key, 0)
                    for key in completed_exclusions
                ),
                "snapshot_exclusion_counts_mismatch",
            )
            completed_textual = sum(
                row["mapping_counts"].get("text_evidence_items", 0) > 0 for row in rows
            )
            _fail_if(
                coverage["questions_with_textual_evidence"] < completed_textual,
                "snapshot_text_coverage_mismatch",
            )
    _read_rows_log(path, rows)
    recompute_snapshot(value, validate=False)
    return value


def recompute_snapshot(
    path_or_snapshot: Path | Mapping[str, Any], *, validate: bool = True
) -> dict[str, Any]:
    """Recompute paired counts, costs, interval, and decision from safe rows only."""
    if isinstance(path_or_snapshot, Path):
        if validate:
            snapshot = load_snapshot(path_or_snapshot)
        else:
            try:
                snapshot = json.loads(
                    path_or_snapshot.read_text(encoding="ascii"), object_pairs_hook=_unique_object
                )
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SnapshotValidationError("snapshot_unreadable") from exc
    else:
        snapshot = dict(path_or_snapshot)
    rows = snapshot["rows"]
    coverage = snapshot["coverage"]
    metrics = snapshot["metrics"]
    eligible = [row for row in rows if row["eligible"]]
    denominator = coverage["eligible_strict_denominator"]
    _exact_keys(
        metrics,
        {
            "arms",
            "paired",
            "paired_cause_counts",
            "strict_rate_delta_1800_minus_1000",
            "secondary",
            "cost_checks",
            "cluster_bootstrap",
        },
        "snapshot_metric_fields_invalid",
    )
    _exact_keys(metrics["arms"], set(ARM_IDS), "snapshot_metric_arm_ids_invalid")
    expected_arm_metrics: dict[str, Any] = {}
    for arm_id in ARM_IDS:
        arm_rows = [row["arms"][arm_id] for row in rows]
        eligible_arm_rows = [row["arms"][arm_id] for row in eligible]
        stored = metrics["arms"][arm_id]
        success = sum(row["strict_complete"] for row in eligible_arm_rows)
        native = sum(row["native_complete"] for row in eligible_arm_rows)
        top50 = sum(row["top50_complete"] for row in eligible_arm_rows)
        top50_partial = sum(row["top50_partial"] for row in eligible_arm_rows)
        strict_partial = sum(row["strict_partial"] for row in eligible_arm_rows)
        overflow = sum(row["overflow_first"] for row in arm_rows)
        extra = sum(row["extra_estimated_tokens"] for row in arm_rows)
        row_query_cpu_ms = round(sum(row["query_cpu_ms"] for row in arm_rows), 6)
        stored_query_cpu_ms = stored.get("total_bm25_query_cpu_ms")
        row_query_elapsed_ms = round(sum(row["query_elapsed_ms"] for row in arm_rows), 6)
        stored_query_elapsed_ms = stored.get("total_bm25_query_elapsed_ms")
        row_arm_work_elapsed_ms = round(sum(row["arm_work_elapsed_ms"] for row in arm_rows), 6)
        stored_arm_work_elapsed_ms = stored.get("total_arm_work_elapsed_ms")
        if snapshot["status"] == "completed":
            _fail_if(
                stored_query_cpu_ms != row_query_cpu_ms
                or stored_query_elapsed_ms != row_query_elapsed_ms
                or stored_arm_work_elapsed_ms != row_arm_work_elapsed_ms,
                "snapshot_query_time_sum_mismatch",
            )
        else:
            _fail_if(
                not _number(stored_query_cpu_ms)
                or not _number(stored_query_elapsed_ms)
                or not _number(stored_arm_work_elapsed_ms)
                or stored_query_cpu_ms + 0.000001 < row_query_cpu_ms
                or stored_query_elapsed_ms + 0.000001 < row_query_elapsed_ms
                or stored_arm_work_elapsed_ms + 0.000001 < row_arm_work_elapsed_ms,
                "snapshot_query_time_sum_mismatch",
            )
        cost = stored.get("costs")
        expected_arm_metrics[arm_id] = {
            "strict_complete": success,
            "strict_denominator": denominator,
            "completed_eligible_questions": len(eligible),
            "strict_rate": success / denominator
            if snapshot["status"] == "completed" and denominator
            else None,
            "native_complete": native,
            "native_rate": native / denominator
            if snapshot["status"] == "completed" and denominator
            else None,
            "top50_complete": top50,
            "top50_partial": top50_partial,
            "strict_partial": strict_partial,
            "overflow_first": overflow,
            "extra_estimated_tokens": extra,
            "root_cause_counts": dict(Counter(row["cause"] for row in arm_rows)),
            "total_bm25_query_cpu_ms": stored_query_cpu_ms,
            "total_bm25_query_elapsed_ms": stored_query_elapsed_ms,
            "total_arm_work_elapsed_ms": stored_arm_work_elapsed_ms,
            "costs": cost,
        }
        _fail_if(stored != expected_arm_metrics[arm_id], "snapshot_arm_metric_mismatch")
        if cost is not None:
            _exact_keys(
                cost,
                {
                    "chunk_count",
                    "parent_count",
                    "aggregate_child_content_chars",
                    "aggregate_search_text_utf8_bytes",
                    "index_build_ms",
                    "chunking_and_adaptation_ms",
                    "arm_setup_elapsed_ms",
                    "end_to_end_elapsed_seconds",
                },
                "snapshot_cost_fields_invalid",
            )
            for key in (
                "chunk_count",
                "parent_count",
                "aggregate_child_content_chars",
                "aggregate_search_text_utf8_bytes",
            ):
                _fail_if(not _integer(cost[key]), "snapshot_cost_value_invalid")
            for key in (
                "index_build_ms",
                "chunking_and_adaptation_ms",
                "arm_setup_elapsed_ms",
                "end_to_end_elapsed_seconds",
            ):
                _fail_if(not _number(cost[key]), "snapshot_cost_value_invalid")
            _fail_if(cost["end_to_end_elapsed_seconds"] > 300.0, "snapshot_cost_elapsed_invalid")
            expected_arm_wall = (cost["arm_setup_elapsed_ms"] + stored_arm_work_elapsed_ms) / 1000.0
            _fail_if(
                abs(cost["end_to_end_elapsed_seconds"] - round(expected_arm_wall, 6)) > 0.000001,
                "snapshot_arm_elapsed_mismatch",
            )
    wins = sum(
        row["arms"][ARM_IDS[1]]["strict_complete"]
        and not row["arms"][ARM_IDS[0]]["strict_complete"]
        for row in eligible
    )
    losses = sum(
        row["arms"][ARM_IDS[0]]["strict_complete"]
        and not row["arms"][ARM_IDS[1]]["strict_complete"]
        for row in eligible
    )
    _fail_if(
        metrics["paired"]
        != {"wins_1800": wins, "ties": len(eligible) - wins - losses, "losses_1800": losses},
        "snapshot_pair_counts_mismatch",
    )
    pair_causes = dict(Counter(row["paired_cause"] for row in eligible))
    _fail_if(metrics["paired_cause_counts"] != pair_causes, "snapshot_pair_cause_counts_mismatch")
    delta = None
    if snapshot["status"] == "completed" and denominator:
        delta = (
            expected_arm_metrics[ARM_IDS[1]]["strict_rate"]
            - expected_arm_metrics[ARM_IDS[0]]["strict_rate"]
        )
    _fail_if(metrics["strict_rate_delta_1800_minus_1000"] != delta, "snapshot_delta_mismatch")
    expected_secondary = {
        arm_id: {
            "retrieved_but_strict_window_unreachable": sum(
                row["arms"][arm_id]["top50_complete"] and not row["arms"][arm_id]["strict_complete"]
                for row in eligible
            ),
            "no_complete_reference_in_top50": sum(
                not row["arms"][arm_id]["top50_complete"] for row in eligible
            ),
        }
        for arm_id in ARM_IDS
    }
    _fail_if(metrics["secondary"] != expected_secondary, "snapshot_secondary_counts_mismatch")
    if snapshot["status"] == "completed":
        interval = _bootstrap(rows, coverage["group_ids"])
        _fail_if(metrics["cluster_bootstrap"] != interval, "snapshot_bootstrap_mismatch")
    else:
        _fail_if(metrics["cluster_bootstrap"] is not None, "snapshot_partial_bootstrap_invalid")
    _validate_cost_checks(
        metrics["cost_checks"], metrics["arms"], snapshot["elapsed_seconds"], snapshot["status"]
    )
    _validate_decision(snapshot, delta, metrics.get("cluster_bootstrap"), metrics["cost_checks"])
    _validate_regression_examples(snapshot, eligible)
    return {
        "status": snapshot["status"],
        "completed_pairs": len(rows),
        "eligible_denominator": denominator,
        "completed_eligible_rows": len(eligible),
        "arms": {
            arm_id: {
                "successes": expected_arm_metrics[arm_id]["strict_complete"],
                "denominator": denominator,
            }
            for arm_id in ARM_IDS
        },
        "protocol_sha256": snapshot["protocol_sha256"],
    }


def _validate_cost_checks(
    cost_checks: Any,  # noqa: ANN401
    arm_metrics: Mapping[str, Any],
    elapsed_seconds: float,
    status: str,
) -> None:
    _exact_keys(
        cost_checks,
        {
            "search_text_utf8_bytes_growth",
            "search_text_utf8_bytes_growth_cap",
            "search_text_utf8_bytes_growth_pass",
            "chunk_count_growth",
            "chunk_count_growth_cap",
            "chunk_count_growth_pass",
            "bm25_query_cpu_ms_ratio_1800_vs_1000",
            "bm25_query_cpu_ms_ratio_cap",
            "bm25_query_cpu_ms_ratio_pass",
            "wall_clock_seconds_cap",
            "wall_clock_pass",
        },
        "snapshot_cost_checks_invalid",
    )
    costs0 = arm_metrics[ARM_IDS[0]]["costs"]
    costs1 = arm_metrics[ARM_IDS[1]]["costs"]
    complete = status == "completed" and costs0 is not None and costs1 is not None
    costs0 = costs0 or {}
    costs1 = costs1 or {}

    def growth(key: str) -> float:
        return max(
            0.0,
            (float(costs1.get(key, 0)) - float(costs0.get(key, 0)))
            / max(float(costs0.get(key, 0)), 1.0),
        )

    ratio = round(
        arm_metrics[ARM_IDS[1]]["total_bm25_query_cpu_ms"]
        / max(arm_metrics[ARM_IDS[0]]["total_bm25_query_cpu_ms"], 1e-9),
        12,
    )
    if complete:
        expected = {
            "search_text_utf8_bytes_growth": growth("aggregate_search_text_utf8_bytes"),
            "search_text_utf8_bytes_growth_cap": 0.25,
            "search_text_utf8_bytes_growth_pass": growth("aggregate_search_text_utf8_bytes")
            <= 0.25,
            "chunk_count_growth": growth("chunk_count"),
            "chunk_count_growth_cap": 0.25,
            "chunk_count_growth_pass": growth("chunk_count") <= 0.25,
            "bm25_query_cpu_ms_ratio_1800_vs_1000": ratio,
            "bm25_query_cpu_ms_ratio_cap": 2.0,
            "bm25_query_cpu_ms_ratio_pass": ratio <= 2.0,
            "wall_clock_seconds_cap": 300.0,
            "wall_clock_pass": elapsed_seconds <= 300.0,
        }
    else:
        expected = {
            "search_text_utf8_bytes_growth": growth("aggregate_search_text_utf8_bytes"),
            "search_text_utf8_bytes_growth_cap": 0.25,
            "search_text_utf8_bytes_growth_pass": None,
            "chunk_count_growth": growth("chunk_count"),
            "chunk_count_growth_cap": 0.25,
            "chunk_count_growth_pass": None,
            "bm25_query_cpu_ms_ratio_1800_vs_1000": None,
            "bm25_query_cpu_ms_ratio_cap": 2.0,
            "bm25_query_cpu_ms_ratio_pass": None,
            "wall_clock_seconds_cap": 300.0,
            "wall_clock_pass": None,
        }
    _fail_if(cost_checks != expected, "snapshot_cost_checks_mismatch")


def _validate_decision(
    snapshot: Mapping[str, Any],
    delta: float | None,
    interval: Mapping[str, Any] | None,
    cost_checks: Mapping[str, Any],
) -> None:
    decision = snapshot["decision"]
    if snapshot["status"] != "completed":
        _fail_if(
            decision != {"classification": "incomplete_no_decision"},
            "snapshot_partial_decision_invalid",
        )
        return
    _exact_keys(
        decision,
        {"classification", "minimum_useful_change", "cost_caps_pass", "interpretation"},
        "snapshot_decision_fields_invalid",
    )
    cap_pass = all(
        cost_checks[key]
        for key in (
            "search_text_utf8_bytes_growth_pass",
            "chunk_count_growth_pass",
            "bm25_query_cpu_ms_ratio_pass",
            "wall_clock_pass",
        )
    )
    if interval is None or delta is None:
        raise SnapshotValidationError("snapshot_completed_interval_missing")
    lower, upper = interval["lower_95"], interval["upper_95"]
    if delta >= 0.02 and lower > 0 and cap_pass:
        expected = "parent_1800_supported_for_proxy_task"
    elif delta <= -0.02 and upper < 0:
        expected = "parent_1000_favored_for_proxy_task"
    elif not cap_pass:
        expected = "inconclusive_cost_cap_exceeded"
    else:
        expected = "inconclusive"
    _fail_if(
        decision
        != {
            "classification": expected,
            "minimum_useful_change": 0.02,
            "cost_caps_pass": cap_pass,
            "interpretation": "applies only to this registered English retrieval/context-retention proxy",
        },
        "snapshot_decision_mismatch",
    )


def _validate_regression_examples(
    snapshot: Mapping[str, Any], eligible: Sequence[Mapping[str, Any]]
) -> None:
    regressions = [
        row
        for row in eligible
        if row["arms"][ARM_IDS[0]]["strict_complete"]
        and not row["arms"][ARM_IDS[1]]["strict_complete"]
    ]
    regressions.sort(
        key=lambda row: (
            row["arms"][ARM_IDS[0]]["top50_complete_rank"] is None,
            row["arms"][ARM_IDS[0]]["top50_complete_rank"] or 10_000,
            row["group_id"],
            row["within_group_question_ordinal"],
        )
    )
    expected = [
        {
            "group_id": row["group_id"],
            "within_group_question_ordinal": row["within_group_question_ordinal"],
            "rank_1000": row["arms"][ARM_IDS[0]]["top50_complete_rank"],
            "rank_1800": row["arms"][ARM_IDS[1]]["top50_complete_rank"],
            "strict_complete_1000": row["arms"][ARM_IDS[0]]["strict_complete"],
            "strict_complete_1800": row["arms"][ARM_IDS[1]]["strict_complete"],
            "paired_cause": row["paired_cause"],
        }
        for row in regressions[:10]
    ]
    _fail_if(snapshot["regression_examples"] != expected, "snapshot_regression_examples_mismatch")
