"""Safe projection and decision construction for parent-target runs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from parent_target_protocol import EXPECTED_MEMBER_BYTES, EXPECTED_MEMBER_SHA256
from parent_target_snapshot_schema import PROTOCOL_ID

WALL_SECONDS = 300.0
BOOTSTRAP_SEED = 630063
BOOTSTRAP_SAMPLES = 10_000


def build_safe_snapshot(
    *,
    status: str,
    rows: Sequence[Mapping[str, Any]],
    total_questions: int,
    exclusion_counts: Mapping[str, int],
    costs: Mapping[str, Mapping[str, Any]],
    query_cpu_ms: Mapping[str, float],
    query_elapsed_ms: Mapping[str, float],
    arm_work_elapsed_ms: Mapping[str, float],
    started_utc: str,
    elapsed_seconds: float,
    fixed_eligible_denominator: int | None = None,
    fixed_textual_question_count: int | None = None,
    expected_papers: int | None = None,
    expected_eligible_questions: int | None = None,
    expected_groups: int | None = None,
    run_mode: str = "synthetic_fixture",
    lock_sha256: str | None = None,
    group_ids: Sequence[str] = (),
    failure_code: str | None = None,
    bootstrap: Mapping[str, Any] | None = None,
    protocol_sha256: str,
    execution_source_sha256: Mapping[str, str],
) -> dict[str, Any]:
    """Build the fixed-denominator, privacy-safe aggregate projection."""
    eligible = [row for row in rows if row["eligible"]]
    arm_metrics: dict[str, Any] = {}
    for arm_id in ("parent_1000", "parent_1800"):
        succeeded = sum(bool(row["arms"][arm_id]["strict_complete"]) for row in eligible)
        native = sum(bool(row["arms"][arm_id]["native_complete"]) for row in eligible)
        top50 = sum(bool(row["arms"][arm_id]["top50_complete"]) for row in eligible)
        partial = sum(bool(row["arms"][arm_id]["strict_partial"]) for row in eligible)
        overflow = sum(bool(row["arms"][arm_id]["overflow_first"]) for row in rows)
        arm_metrics[arm_id] = {
            "strict_complete": succeeded,
            "strict_denominator": fixed_eligible_denominator,
            "completed_eligible_questions": len(eligible),
            "strict_rate": (
                succeeded / fixed_eligible_denominator
                if status == "completed"
                and fixed_eligible_denominator
                and len(eligible) == fixed_eligible_denominator
                else None
            ),
            "native_complete": native,
            "native_rate": (
                native / fixed_eligible_denominator
                if status == "completed"
                and fixed_eligible_denominator
                and len(eligible) == fixed_eligible_denominator
                else None
            ),
            "top50_complete": top50,
            "top50_partial": sum(bool(row["arms"][arm_id]["top50_partial"]) for row in eligible),
            "strict_partial": partial,
            "overflow_first": overflow,
            "extra_estimated_tokens": sum(
                int(row["arms"][arm_id]["extra_estimated_tokens"]) for row in rows
            ),
            "root_cause_counts": dict(Counter(str(row["arms"][arm_id]["cause"]) for row in rows)),
            "total_bm25_query_cpu_ms": round(float(query_cpu_ms.get(arm_id, 0.0)), 6),
            "total_bm25_query_elapsed_ms": round(float(query_elapsed_ms.get(arm_id, 0.0)), 6),
            "total_arm_work_elapsed_ms": round(float(arm_work_elapsed_ms.get(arm_id, 0.0)), 6),
            "costs": dict(costs[arm_id]) if arm_id in costs else None,
        }
    paired = Counter(str(row["paired_cause"]) for row in eligible)
    wins = sum(
        bool(row["arms"]["parent_1800"]["strict_complete"])
        and not bool(row["arms"]["parent_1000"]["strict_complete"])
        for row in eligible
    )
    losses = sum(
        bool(row["arms"]["parent_1000"]["strict_complete"])
        and not bool(row["arms"]["parent_1800"]["strict_complete"])
        for row in eligible
    )
    ties = len(eligible) - wins - losses
    difference = (
        (arm_metrics["parent_1800"]["strict_rate"] - arm_metrics["parent_1000"]["strict_rate"])
        if status == "completed" and fixed_eligible_denominator == len(eligible) and eligible
        else None
    )
    expected = total_questions
    costs_1000 = costs.get("parent_1000", {})
    costs_1800 = costs.get("parent_1800", {})

    def growth(key: str) -> float:
        return max(
            0.0,
            (float(costs_1800.get(key, 0)) - float(costs_1000.get(key, 0)))
            / max(float(costs_1000.get(key, 0)), 1.0),
        )

    query_ms_1000 = round(float(query_cpu_ms.get("parent_1000", 0.0)), 6)
    query_ms_1800 = round(float(query_cpu_ms.get("parent_1800", 0.0)), 6)
    query_ratio = round(query_ms_1800 / max(query_ms_1000, 1e-9), 12)
    costs_complete = status == "completed"
    cost_checks = {
        "search_text_utf8_bytes_growth": growth("aggregate_search_text_utf8_bytes"),
        "search_text_utf8_bytes_growth_cap": 0.25,
        "search_text_utf8_bytes_growth_pass": (
            growth("aggregate_search_text_utf8_bytes") <= 0.25 if costs_complete else None
        ),
        "chunk_count_growth": growth("chunk_count"),
        "chunk_count_growth_cap": 0.25,
        "chunk_count_growth_pass": growth("chunk_count") <= 0.25 if costs_complete else None,
        "bm25_query_cpu_ms_ratio_1800_vs_1000": query_ratio if costs_complete else None,
        "bm25_query_cpu_ms_ratio_cap": 2.0,
        "bm25_query_cpu_ms_ratio_pass": query_ratio <= 2.0 if costs_complete else None,
        "wall_clock_seconds_cap": WALL_SECONDS,
        "wall_clock_pass": elapsed_seconds <= WALL_SECONDS if costs_complete else None,
    }
    snapshot = {
        "schema": "parent-target-run-snapshot.v1",
        "protocol_id": PROTOCOL_ID,
        "status": status,
        "run_mode": run_mode,
        "started_at_utc": started_utc,
        "elapsed_seconds": round(elapsed_seconds, 6),
        "failure_code": failure_code,
        "one_shot_lock_sha256": lock_sha256,
        "locked_expectations": {
            "papers": expected_papers,
            "questions": expected,
            "eligible_questions": expected_eligible_questions,
            "paper_groups": expected_groups,
        },
        "protocol_sha256": protocol_sha256,
        "source_member_sha256": EXPECTED_MEMBER_SHA256,
        "source_member_bytes": EXPECTED_MEMBER_BYTES,
        "execution_source_sha256": dict(execution_source_sha256),
        "coverage": {
            "all_questions_expected": expected,
            "questions_completed_both_arms": len(rows),
            "questions_missing": max(0, expected - len(rows)),
            "questions_with_textual_evidence": fixed_textual_question_count,
            "eligible_strict_denominator": fixed_eligible_denominator,
            "completed_eligible_questions": len(eligible),
            "registered_paper_groups": expected_groups,
            "completed_paper_groups": len({row["group_id"] for row in rows}),
            "mapping_exclusion_counts": dict(exclusion_counts),
            "group_ids": list(group_ids),
        },
        "metrics": {
            "arms": arm_metrics,
            "paired": {"wins_1800": wins, "ties": ties, "losses_1800": losses},
            "paired_cause_counts": dict(paired),
            "strict_rate_delta_1800_minus_1000": difference,
            "secondary": {
                arm_id: {
                    "retrieved_but_strict_window_unreachable": sum(
                        bool(row["arms"][arm_id]["top50_complete"])
                        and not bool(row["arms"][arm_id]["strict_complete"])
                        for row in eligible
                    ),
                    "no_complete_reference_in_top50": sum(
                        not bool(row["arms"][arm_id]["top50_complete"]) for row in eligible
                    ),
                }
                for arm_id in ("parent_1000", "parent_1800")
            },
            "cost_checks": cost_checks,
            "cluster_bootstrap": dict(bootstrap) if bootstrap is not None else None,
        },
        "rows": list(rows),
        "interpretation_limit": (
            "single local lexical retrieval/context-retention proxy on the registered English train split; "
            "not evidence about answers, citations, PDF parsing, Chinese, or production defaults"
        ),
    }
    if status == "completed" and bootstrap is not None and difference is not None:
        caps_pass = all(
            cost_checks[key]
            for key in (
                "search_text_utf8_bytes_growth_pass",
                "chunk_count_growth_pass",
                "bm25_query_cpu_ms_ratio_pass",
                "wall_clock_pass",
            )
        )
        lower = float(bootstrap["lower_95"])
        upper = float(bootstrap["upper_95"])
        if difference >= 0.02 and lower > 0 and caps_pass:
            decision = "parent_1800_supported_for_proxy_task"
        elif difference <= -0.02 and upper < 0:
            decision = "parent_1000_favored_for_proxy_task"
        elif not caps_pass:
            decision = "inconclusive_cost_cap_exceeded"
        else:
            decision = "inconclusive"
        snapshot["decision"] = {
            "classification": decision,
            "minimum_useful_change": 0.02,
            "cost_caps_pass": caps_pass,
            "interpretation": "applies only to this registered English retrieval/context-retention proxy",
        }
    else:
        snapshot["decision"] = {"classification": "incomplete_no_decision"}
    regressions = [
        row
        for row in eligible
        if row["arms"]["parent_1000"]["strict_complete"]
        and not row["arms"]["parent_1800"]["strict_complete"]
    ]
    regressions.sort(
        key=lambda row: (
            row["arms"]["parent_1000"]["top50_complete_rank"] is None,
            row["arms"]["parent_1000"]["top50_complete_rank"] or 10_000,
            row["group_id"],
            row["within_group_question_ordinal"],
        )
    )
    snapshot["regression_examples"] = [
        {
            "group_id": row["group_id"],
            "within_group_question_ordinal": row["within_group_question_ordinal"],
            "rank_1000": row["arms"]["parent_1000"]["top50_complete_rank"],
            "rank_1800": row["arms"]["parent_1800"]["top50_complete_rank"],
            "strict_complete_1000": row["arms"]["parent_1000"]["strict_complete"],
            "strict_complete_1800": row["arms"]["parent_1800"]["strict_complete"],
            "paired_cause": row["paired_cause"],
        }
        for row in regressions[:10]
    ]
    return snapshot
