"""Pure protocol functions for the long-evidence retrieval comparison."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from importlib import import_module
from typing import Any, Protocol

from quill_agent.retrieval.bm25 import estimate_tokens

RESULT_FIELDS = frozenset(
    {
        "case_code",
        "case_type",
        "answerability",
        "evidence_spans",
        "systems",
        "unknown_judgment",
        "run_status",
        "paper_locator",
    }
)
SAFE_SYSTEM_FIELDS = frozenset(
    {
        "complete",
        "span_hits",
        "union_hits",
        "branch_union_hits",
        "failure_stages",
        "span_failure_stages",
        "ranked_top5",
        "delivered_window_ids",
        "budget_tokens",
        "budget_truncated",
        "budget_truncated_at",
        "retrieved_window_count",
        "retrieval_nonempty_diagnostic_only",
        "relevance_judgment",
        "encoder_span_truncated_count",
    }
)
STRATEGY_TIE_ORDER = ("bm25", "rrf_03_07", "e5_dense")


def strategy_arms_for_phase(
    split: str, frozen_selection: Mapping[str, Any] | None = None
) -> tuple[str, ...]:
    """Return development arms or the frozen two-arm confirmation pair."""
    if split == "dev":
        return STRATEGY_TIE_ORDER
    if split != "holdout" or frozen_selection is None:
        raise ValueError("confirmation requires a frozen development selection")
    challenger = frozen_selection.get("confirmation_strategy")
    if challenger not in {"rrf_03_07", "e5_dense"}:
        raise ValueError("confirmation challenger is not registered")
    return ("bm25", challenger)


@dataclass(frozen=True)
class PageText:
    """Normalized text and page identity used by the synthetic or real runner."""

    paper_id: str
    page: int
    text: str


@dataclass(frozen=True)
class RetrievalWindow:
    """One complete page-local retrieval unit with source offsets."""

    window_id: str
    paper_id: str
    page: int
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class EvidenceSpan:
    """A uniquely mapped normalized locator quote, kept out of the query input."""

    paper_id: str
    page: int
    start: int
    end: int
    mapping_status: str = "mapped"


@dataclass(frozen=True)
class SpanEvaluation:
    """Primary single-window result plus a separate overlap-union diagnostic."""

    single_window_hit: bool
    union_hit: bool
    branch_union_hit: bool
    encoder_span_truncated: bool
    failure_stage: str | None


@dataclass(frozen=True)
class BudgetSelection:
    """Complete ordered evidence windows that fit the per-query token estimate."""

    window_ids: tuple[str, ...]
    truncated_at: str | None
    estimated_tokens: int
    complete_windows: int


class RetrievalIndex(Protocol):
    """Public rank seam shared by the real index and deterministic fake indexes."""

    def retrieve(
        self, query: str, vector: object
    ) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
        """Return lexical and dense lists over the same complete candidate set."""
        ...


class EncodedOffsets(Protocol):
    """Offsets emitted for one encoded input string."""

    offsets: Sequence[tuple[int, int]]


class TokenizerOffsets(Protocol):
    """Small tokenizer surface needed to audit source-character visibility."""

    def encode(self, text: str) -> EncodedOffsets:
        """Encode text and return token source-character offsets."""
        ...


def normalize_page_text(text: str) -> str:
    """Normalize one PDF page using the ticket-04 registered text rules."""
    normalized = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    return " ".join(normalized.split())


def make_windows(
    pages: Iterable[PageText], *, width: int = 900, step: int = 680
) -> list[RetrievalWindow]:
    """Build deterministic page-local windows with no cross-page text."""
    if width <= 0 or step <= 0:
        raise ValueError("window width and step must be positive")
    result: list[RetrievalWindow] = []
    for page in pages:
        if page.page < 1 or not page.paper_id:
            raise ValueError("window source locator is invalid")
        text = normalize_page_text(page.text)
        for start in range(0, len(text), step):
            end = min(len(text), start + width)
            if start >= end:
                break
            window_id = f"{page.paper_id}:{page.page}:{start}"
            result.append(
                RetrievalWindow(window_id, page.paper_id, page.page, start, end, text[start:end])
            )
            if end == len(text):
                break
    return result


def _span_hit(span: EvidenceSpan, windows: Sequence[RetrievalWindow]) -> bool:
    return any(
        window.paper_id == span.paper_id
        and window.page == span.page
        and window.start <= span.start
        and span.end <= window.end
        for window in windows
    )


def encoder_visible_end_offsets(
    tokenizer: TokenizerOffsets, windows: Sequence[RetrievalWindow]
) -> dict[str, int]:
    """Return the last source character represented before each E5 token limit."""
    ends: dict[str, int] = {}
    prefix = "passage: "
    for window in windows:
        encoded = tokenizer.encode(prefix + window.text)
        visible_end = max(
            (end - len(prefix) for _start, end in encoded.offsets if end > len(prefix)),
            default=0,
        )
        ends[window.window_id] = min(len(window.text), max(0, visible_end))
    return ends


def _union_hit(span: EvidenceSpan, windows: Sequence[RetrievalWindow]) -> bool:
    intervals = sorted(
        (window.start, window.end)
        for window in windows
        if window.paper_id == span.paper_id and window.page == span.page
    )
    covered_until = span.start
    for left, right in intervals:
        if right <= covered_until:
            continue
        if left > covered_until:
            return False
        covered_until = max(covered_until, right)
        if covered_until >= span.end:
            return True
    return False


def evaluate_span(
    span: EvidenceSpan,
    all_candidates: Sequence[RetrievalWindow],
    *,
    branch_top40: Sequence[RetrievalWindow],
    strategy_top5: Sequence[RetrievalWindow],
    delivered: Sequence[RetrievalWindow],
    branch_union_top40: Sequence[RetrievalWindow] = (),
    method: str = "bm25",
    encoder_visible_ends: Mapping[str, int] | None = None,
) -> SpanEvaluation:
    """Locate the earliest observable retrieval or delivery failure for one span."""
    if span.mapping_status != "mapped" or span.start < 0 or span.end <= span.start:
        return SpanEvaluation(False, False, False, False, "locator_unresolved")
    single_possible = _span_hit(span, all_candidates)
    union_hit = _union_hit(span, delivered)
    branch_union_hit = _span_hit(span, branch_union_top40)
    span_windows = [
        window
        for window in all_candidates
        if window.paper_id == span.paper_id
        and window.page == span.page
        and window.start <= span.start
        and span.end <= window.end
    ]
    encoder_span_truncated = (
        method in {"e5_dense", "rrf_03_07"}
        and bool(span_windows)
        and not any(
            (encoder_visible_ends or {}).get(window.window_id, window.end - window.start)
            >= span.end - window.start
            for window in span_windows
        )
    )
    if not single_possible:
        failure_stage = "single_window_unreachable"
    elif not _span_hit(span, branch_top40):
        failure_stage = (
            "fusion_below_top40"
            if method == "rrf_03_07" and branch_union_hit
            else "candidate_not_top40"
        )
    elif not _span_hit(span, strategy_top5):
        failure_stage = "ranked_below_top5"
    elif not _span_hit(span, delivered):
        failure_stage = "budget_truncated"
    else:
        failure_stage = None
    return SpanEvaluation(
        failure_stage is None, union_hit, branch_union_hit, encoder_span_truncated, failure_stage
    )


def _evidence_header(window: RetrievalWindow) -> str:
    return f"source={window.paper_id} page={window.page} chars=[{window.start},{window.end})\n"


def select_budgeted_evidence(
    query: str, ranked_windows: Sequence[RetrievalWindow], *, token_limit: int = 5_000
) -> BudgetSelection:
    """Select a prefix of complete ranked windows under a deterministic token estimate."""
    if token_limit < 1:
        raise ValueError("token limit must be positive")
    used = estimate_tokens(query)
    selected: list[str] = []
    truncated_at: str | None = None
    for window in ranked_windows:
        cost = estimate_tokens(_evidence_header(window) + window.text)
        if used + cost > token_limit:
            truncated_at = window.window_id
            break
        used += cost
        selected.append(window.window_id)
    return BudgetSelection(tuple(selected), truncated_at, used, len(selected))


def choose_development_strategy(
    metrics: Mapping[str, tuple[int, int, int, int]],
) -> str:
    """Choose by complete-case rate, span recall, then the frozen deterministic tie order."""
    if set(metrics) != set(STRATEGY_TIE_ORDER):
        raise ValueError("development strategy set does not match registration")
    for complete_cases, complete_spans, eligible_cases, eligible_spans in metrics.values():
        if min(complete_cases, complete_spans, eligible_cases, eligible_spans) < 0:
            raise ValueError("selection metrics cannot be negative")
        if complete_cases > eligible_cases or complete_spans > eligible_spans:
            raise ValueError("selection numerator exceeds its denominator")
        if eligible_cases <= 0 or eligible_spans <= 0:
            raise ValueError("selection requires positive eligible denominators")
    return max(
        STRATEGY_TIE_ORDER,
        key=lambda strategy: (
            Fraction(metrics[strategy][0], max(metrics[strategy][2], 1)),
            Fraction(metrics[strategy][1], max(metrics[strategy][3], 1)),
            -STRATEGY_TIE_ORDER.index(strategy),
        ),
    )


def selected_strategy_or_none(
    run_status: str,
    missing_unknown: int,
    metrics: Mapping[str, tuple[int, int, int, int]],
) -> str | None:
    """Do not choose a winner from incomplete runs or empty eligible denominators."""
    if run_status != "complete" or missing_unknown != 0:
        return None
    if set(metrics) != set(STRATEGY_TIE_ORDER):
        raise ValueError("development strategy set does not match registration")
    if any(values[2] <= 0 or values[3] <= 0 for values in metrics.values()):
        return None
    return choose_development_strategy(metrics)


def choose_confirmation_strategy(
    development_winner: str, metrics: Mapping[str, tuple[int, int, int, int]]
) -> tuple[str, bool]:
    """Freeze one confirmation comparator; true means it is a BM25 challenger diagnostic."""
    if development_winner not in STRATEGY_TIE_ORDER:
        raise ValueError("unknown development winner")
    if development_winner != "bm25":
        return development_winner, False
    challenger_scores = {name: metrics[name] for name in STRATEGY_TIE_ORDER if name != "bm25"}
    challenger = max(
        ("rrf_03_07", "e5_dense"),
        key=lambda strategy: (
            Fraction(challenger_scores[strategy][0], max(challenger_scores[strategy][2], 1)),
            Fraction(challenger_scores[strategy][1], max(challenger_scores[strategy][3], 1)),
            -("rrf_03_07", "e5_dense").index(strategy),
        ),
    )
    return challenger, True


def rank_bundle(
    index: RetrievalIndex,
    query: str,
    vector: object,
    strategies: Sequence[str],
    *,
    branch_depth: int = 40,
) -> dict[str, Any]:
    """Compute the two shared branches once and project only requested strategy ranks."""
    allowed = set(STRATEGY_TIE_ORDER)
    if not strategies or len(set(strategies)) != len(strategies) or set(strategies) - allowed:
        raise ValueError("invalid strategy selection")
    if branch_depth < 1:
        raise ValueError("branch depth must be positive")
    lexical, dense = index.retrieve(query, vector)
    lexical_top = list(lexical[:branch_depth])
    dense_top = list(dense[:branch_depth])
    fused_top: list[tuple[str, float]] = []
    if "rrf_03_07" in strategies:
        rrf = import_module("rag_rank").rrf
        fused_top = rrf(lexical_top, dense_top, 0.3)[:branch_depth]
    ranked_by_strategy: dict[str, list[tuple[str, float]]] = {}
    top40_by_strategy: dict[str, tuple[str, ...]] = {}
    for strategy in strategies:
        if strategy == "bm25":
            ranked = lexical_top
        elif strategy == "e5_dense":
            ranked = dense_top
        else:
            ranked = fused_top
        ranked_by_strategy[strategy] = ranked[:5]
        top40_by_strategy[strategy] = tuple(key for key, _score in ranked[:branch_depth])
    branch_union = tuple(
        dict.fromkeys([key for key, _score in lexical_top] + [key for key, _score in dense_top])
    )
    return {
        "top5": {
            strategy: tuple(key for key, _score in rows)
            for strategy, rows in ranked_by_strategy.items()
        },
        "top40": top40_by_strategy,
        "branch_union_top40": branch_union,
    }


def safe_case_projection(
    case_code: str,
    case_type: str,
    answerability: str,
    spans: Sequence[EvidenceSpan],
    systems: Mapping[str, Mapping[str, Any]],
    *,
    unknown_judgment: bool = False,
    run_status: str = "complete",
    paper_locator: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project only short codes, source offsets, and scalar retrieval diagnostics."""
    if not case_code or case_type not in {
        "single_paper",
        "numeric_condition",
        "cross_paper",
        "abstain",
    }:
        raise ValueError("invalid safe case projection identity")
    if answerability not in {"answerable", "abstain"}:
        raise ValueError("invalid safe case projection answerability")
    if run_status not in {"complete", "missing_unknown"}:
        raise ValueError("invalid safe case projection run status")
    for system in systems.values():
        if set(system) - SAFE_SYSTEM_FIELDS:
            raise ValueError("unregistered system result field")
    local_systems = paper_locator or {}
    for system in local_systems.values():
        if set(system) - SAFE_SYSTEM_FIELDS:
            raise ValueError("unregistered paper-locator result field")
    evidence = [
        {
            "paper": span.paper_id,
            "page": span.page,
            "start": span.start,
            "end": span.end,
            "mapping_status": span.mapping_status,
        }
        for span in spans
    ]
    return {
        "case_code": case_code,
        "case_type": case_type,
        "answerability": answerability,
        "evidence_spans": evidence,
        "systems": {key: dict(value) for key, value in systems.items()},
        "paper_locator": {key: dict(value) for key, value in local_systems.items()},
        "unknown_judgment": unknown_judgment,
        "run_status": run_status,
    }
