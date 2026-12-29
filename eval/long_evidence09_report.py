"""Safe aggregation and failure-location projections for ticket 09."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from eval.long_evidence09_protocol import (
    RESULT_FIELDS,
    EvidenceSpan,
    RetrievalWindow,
    evaluate_span,
    select_budgeted_evidence,
)


def _scope_systems(
    query: str,
    targets: Sequence[EvidenceSpan],
    ranked_bundle: Mapping[str, Any],
    all_candidates: Sequence[RetrievalWindow],
    *,
    window_by_id: Mapping[str, RetrievalWindow],
    encoder_visible_ends: Mapping[str, int],
) -> dict[str, dict[str, Any]]:
    output: dict[str, dict[str, Any]] = {}
    branch_union_ids = ranked_bundle["branch_union_top40"]
    branch_union_windows = [window_by_id[key] for key in branch_union_ids]
    for strategy, top5_ids in ranked_bundle["top5"].items():
        top5_windows = [window_by_id[key] for key in top5_ids]
        budget = select_budgeted_evidence(query, top5_windows)
        delivered = [window_by_id[key] for key in budget.window_ids]
        if not targets:
            output[strategy] = {
                "ranked_top5": list(top5_ids),
                "delivered_window_ids": list(budget.window_ids),
                "retrieved_window_count": len(delivered),
                "retrieval_nonempty_diagnostic_only": bool(delivered),
                "relevance_judgment": "not_scored",
                "budget_tokens": budget.estimated_tokens,
                "budget_truncated": budget.truncated_at is not None,
                "budget_truncated_at": budget.truncated_at,
            }
            continue
        strategy_top40 = [window_by_id[key] for key in ranked_bundle["top40"][strategy]]
        evaluations = [
            evaluate_span(
                span,
                all_candidates,
                branch_top40=strategy_top40,
                strategy_top5=top5_windows,
                delivered=delivered,
                branch_union_top40=branch_union_windows,
                method=strategy,
                encoder_visible_ends=encoder_visible_ends,
            )
            for span in targets
        ]
        failure_stages = [evaluation.failure_stage for evaluation in evaluations]
        output[strategy] = {
            "complete": all(evaluation.single_window_hit for evaluation in evaluations),
            "span_hits": [evaluation.single_window_hit for evaluation in evaluations],
            "union_hits": [evaluation.union_hit for evaluation in evaluations],
            "branch_union_hits": [evaluation.branch_union_hit for evaluation in evaluations],
            "encoder_span_truncated_count": sum(
                evaluation.encoder_span_truncated for evaluation in evaluations
            ),
            "span_failure_stages": failure_stages,
            "failure_stages": dict(
                sorted(Counter(stage for stage in failure_stages if stage is not None).items())
            ),
            "ranked_top5": list(top5_ids),
            "delivered_window_ids": list(budget.window_ids),
            "budget_tokens": budget.estimated_tokens,
            "budget_truncated": budget.truncated_at is not None,
            "budget_truncated_at": budget.truncated_at,
        }
    return output


def _shorten_system_window_ids(
    systems: Mapping[str, Mapping[str, Any]],
    window_by_id: Mapping[str, RetrievalWindow],
    paper_codes: Mapping[str, str],
) -> dict[str, dict[str, Any]]:
    """Persist only deterministic per-split paper codes and page-local offsets."""
    shortened: dict[str, dict[str, Any]] = {}
    for strategy, system in systems.items():
        projected = dict(system)
        for field in ("ranked_top5", "delivered_window_ids"):
            ids = system.get(field)
            if isinstance(ids, list):
                projected[field] = [
                    _short_window_coordinate(str(window_id), window_by_id, paper_codes)
                    for window_id in ids
                ]
        truncated_at = system.get("budget_truncated_at")
        if isinstance(truncated_at, str):
            projected["budget_truncated_at"] = _short_window_coordinate(
                truncated_at, window_by_id, paper_codes
            )
        shortened[strategy] = projected
    return shortened


def _short_window_coordinate(
    window_id: str,
    window_by_id: Mapping[str, RetrievalWindow],
    paper_codes: Mapping[str, str],
) -> str:
    window = window_by_id[window_id]
    return f"{paper_codes[window.paper_id]}:{window.page}:{window.start}"


def _system_result(row: Mapping[str, Any], scope: str, strategy: str) -> Mapping[str, Any] | None:
    if row["run_status"] != "complete":
        return None
    systems = row["systems"] if scope == "full_corpus" else row["paper_locator"]
    return systems.get(strategy)


def _metrics_for_system(
    case_results: Sequence[Mapping[str, Any]],
    strategy: str,
    case_type: str | None = None,
    *,
    scope: str = "full_corpus",
) -> dict[str, Any]:
    answerable = [
        row
        for row in case_results
        if row["answerability"] == "answerable"
        and (case_type is None or row["case_type"] == case_type)
    ]
    completed = [row for row in answerable if row["run_status"] == "complete"]
    judged = [row for row in completed if not row["unknown_judgment"]]
    complete_cases = sum(
        bool((_system_result(row, scope, strategy) or {}).get("complete")) for row in judged
    )
    span_trials = eligible_spans = complete_spans = union_spans = union_recovered = 0
    failure_counts: Counter[str] = Counter()
    budget_tokens = budget_truncated = encoder_span_truncated = 0
    for row in completed:
        system = _system_result(row, scope, strategy)
        if system is None:
            continue
        evidence = row["evidence_spans"]
        hits = system.get("span_hits", [])
        union_hits = system.get("union_hits", [])
        stages = system.get("span_failure_stages", [])
        for idx, span in enumerate(evidence):
            if span["mapping_status"] != "mapped":
                continue
            span_trials += 1
            eligible_spans += 1
            hit = bool(hits[idx]) if idx < len(hits) else False
            union_hit = bool(union_hits[idx]) if idx < len(union_hits) else False
            complete_spans += int(hit)
            union_spans += int(union_hit)
            union_recovered += int(union_hit and not hit)
            if idx < len(stages) and stages[idx] is not None:
                failure_counts[str(stages[idx])] += 1
        budget_tokens += int(system.get("budget_tokens", 0))
        budget_truncated += int(bool(system.get("budget_truncated")))
        encoder_span_truncated += int(system.get("encoder_span_truncated_count", 0))
    eligible_cases = len(judged)
    return {
        "unique_cases": len(answerable),
        "trials": len(completed),
        "eligible_cases": eligible_cases,
        "complete_cases": complete_cases,
        "complete_case_rate": complete_cases / eligible_cases if eligible_cases else None,
        "unknown_judgment_cases": sum(bool(row["unknown_judgment"]) for row in completed),
        "missing_unknown_cases": len(answerable) - len(completed),
        "span_trials": span_trials,
        "eligible_spans": eligible_spans,
        "complete_spans": complete_spans,
        "span_recall": complete_spans / eligible_spans if eligible_spans else None,
        "overlap_union_spans": union_spans,
        "overlap_union_only_recovered_spans": union_recovered,
        "failure_stages": dict(sorted(failure_counts.items())),
        "budget_tokens_total": budget_tokens,
        "budget_truncated_trials": budget_truncated,
        "encoder_span_truncated_spans": encoder_span_truncated,
    }


def _pairwise(
    case_results: Sequence[Mapping[str, Any]],
    left: str,
    right: str,
    case_type: str | None = None,
    *,
    scope: str = "full_corpus",
) -> dict[str, int]:
    left_wins = ties = right_wins = unknown = missing = 0
    for row in case_results:
        if row["answerability"] != "answerable" or (
            case_type is not None and row["case_type"] != case_type
        ):
            continue
        if row["run_status"] != "complete":
            missing += 1
            continue
        if row["unknown_judgment"]:
            unknown += 1
            continue
        left_result = _system_result(row, scope, left)
        right_result = _system_result(row, scope, right)
        if left_result is None or right_result is None:
            missing += 1
            continue
        a = bool(left_result.get("complete"))
        b = bool(right_result.get("complete"))
        if a and not b:
            left_wins += 1
        elif b and not a:
            right_wins += 1
        else:
            ties += 1
    return {
        "left_wins": left_wins,
        "ties": ties,
        "right_wins": right_wins,
        "unknown_judgment": unknown,
        "missing_unknown": missing,
    }


def _per_paper_diagnostics(
    case_results: Sequence[Mapping[str, Any]], strategies: Sequence[str], scope: str
) -> dict[str, Any]:
    totals: dict[str, dict[str, dict[str, dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(
            lambda: {
                strategy: {
                    "spans": 0,
                    "single_window_hits": 0,
                    "union_hits": 0,
                    "failure_stages": Counter(),
                }
                for strategy in strategies
            }
        )
    )
    for row in case_results:
        if row["answerability"] != "answerable" or row["run_status"] != "complete":
            continue
        for span_index, span in enumerate(row["evidence_spans"]):
            if span["mapping_status"] != "mapped":
                continue
            for strategy in strategies:
                system = _system_result(row, scope, strategy)
                if system is None or span_index >= len(system.get("span_hits", [])):
                    continue
                aggregate = totals[row["case_type"]][span["paper"]][strategy]
                aggregate["spans"] += 1
                aggregate["single_window_hits"] += int(bool(system["span_hits"][span_index]))
                aggregate["union_hits"] += int(bool(system["union_hits"][span_index]))
                stage = system["span_failure_stages"][span_index]
                if stage is not None:
                    aggregate["failure_stages"][stage] += 1
    return {
        case_type: {
            paper: {
                strategy: {
                    **{key: value for key, value in metrics.items() if key != "failure_stages"},
                    "failure_stages": dict(sorted(metrics["failure_stages"].items())),
                }
                for strategy, metrics in paper_metrics.items()
            }
            for paper, paper_metrics in papers.items()
        }
        for case_type, papers in totals.items()
    }


def _aggregate_scope(
    case_results: Sequence[Mapping[str, Any]], strategies: Sequence[str], scope: str
) -> dict[str, Any]:
    def metrics(case_type: str | None = None) -> dict[str, Any]:
        return {
            strategy: _metrics_for_system(case_results, strategy, case_type, scope=scope)
            for strategy in strategies
        }

    pairwise = {
        f"{left}__{right}": _pairwise(case_results, left, right, scope=scope)
        for left, right in (("bm25", strategy) for strategy in strategies if strategy != "bm25")
    }
    by_group = {
        case_type: {
            "systems": metrics(case_type),
            "pairwise": {
                f"bm25__{strategy}": _pairwise(
                    case_results, "bm25", strategy, case_type, scope=scope
                )
                for strategy in strategies
                if strategy != "bm25"
            },
        }
        for case_type in ("single_paper", "numeric_condition", "cross_paper")
    }
    return {"systems": metrics(), "pairwise": pairwise, "groups": by_group}


def _case_count_view(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return dict(sorted(Counter(str(row["answerability"]) for row in rows).items()))


def _finalize_safe_results(results: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], set[str]]:
    disputed_codes = {row["case_code"] for row in results if row.pop("_disputed_internal", False)}
    for row in results:
        row.pop("_case_id_internal", None)
    if any(set(row) != RESULT_FIELDS for row in results):
        raise ValueError("result projection contains an unregistered case field")
    return results, disputed_codes


def _dispute_sensitivity(
    results: Sequence[Mapping[str, Any]], strategies: Sequence[str], disputed_codes: set[str]
) -> dict[str, Any]:
    def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        filtered = [row for row in rows if row["case_code"] not in disputed_codes]
        result: dict[str, Any] = {}
        for strategy in strategies:
            judged = [
                row
                for row in filtered
                if row["answerability"] == "answerable"
                and row["run_status"] == "complete"
                and not row["unknown_judgment"]
            ]
            denominator = len(judged)
            complete = sum(bool(row["systems"].get(strategy, {}).get("complete")) for row in judged)
            result[strategy] = {
                "unique_cases": sum(row["answerability"] == "answerable" for row in filtered),
                "trials": sum(
                    row["answerability"] == "answerable" and row["run_status"] == "complete"
                    for row in filtered
                ),
                "eligible_cases": denominator,
                "complete_cases": complete,
                "complete_case_rate": complete / denominator if denominator else None,
            }
        return result

    return {
        "overall": summarize(results),
        "groups": {
            case_type: summarize([row for row in results if row["case_type"] == case_type])
            for case_type in ("single_paper", "numeric_condition", "cross_paper")
        },
    }
