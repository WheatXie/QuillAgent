"""严格 v1 词表来自 history.v1.json 加 history_metrics 补登。只登记口径，不含分数。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    """严格分母与展示位数，绝对量的分母为 None。"""

    unit: str
    denominator: int | None
    digits: int | None = None


REGISTRY: dict[str, dict[str, Metric]] = {
    "agent-reliability": {
        "first": Metric("题", 8),
        "any": Metric("题", 8),
        "all": Metric("题", 8),
        "unstable": Metric("题", 8),
        "passed": Metric("次", 24),
        "calls": Metric("次", None),
        "failed_calls": Metric("次", 169),
    },
    "rag-scifact": {
        "rrf": Metric("score", 300, 6),
        "convex": Metric("score", 300, 6),
        "delta": Metric("score", 300, 6),
        "recall_delta": Metric("score", 300, 6),
        "p": Metric("score", 300, 6),
        "better": Metric("标记", 300),
    },
    "rag-transfer": {
        "D_rrf_full": Metric("题", 16),
        "D_rrf_prefix": Metric("题", 16),
        "D_rrf_query": Metric("题", 16),
        "D_rrf_center": Metric("题", 16),
        "D_rrf_semantic": Metric("题", 16),
        "D_convex_full": Metric("题", 16),
        "D_convex_prefix": Metric("题", 16),
        "D_convex_query": Metric("题", 16),
        "D_convex_center": Metric("题", 16),
        "D_convex_semantic": Metric("题", 16),
        "H_rrf_full": Metric("题", 32),
        "H_rrf_prefix": Metric("题", 32),
        "H_rrf_query": Metric("题", 32),
        "H_rrf_center": Metric("题", 32),
        "H_rrf_semantic": Metric("题", 32),
        "H_convex_full": Metric("题", 32),
        "H_convex_prefix": Metric("题", 32),
        "H_convex_query": Metric("题", 32),
        "H_convex_center": Metric("题", 32),
        "H_convex_semantic": Metric("题", 32),
    },
    "qasper-evidence": {
        "body_recall_at_5": Metric("score", 888, 6),
        "section_recall_at_5": Metric("score", 888, 6),
        "recall_delta": Metric("score", 888, 6),
        "body_hit_at_1": Metric("score", 888, 6),
        "section_hit_at_1": Metric("score", 888, 6),
        "hit_delta": Metric("score", 888, 6),
        "body_mrr_at_5": Metric("score", 888, 6),
        "section_mrr_at_5": Metric("score", 888, 6),
        "eligible_questions": Metric("题", 1005),
    },
    "industry": {
        "found": Metric("题", 112),
        "ndcg": Metric("score", 112, 6),
        "strict": Metric("题", 112),
        "unsupported": Metric("题", 112),
        "refusal": Metric("题", 16),
        "rewrite": Metric("题", 32),
    },
    "agent-state": {
        "state": Metric("条", 11),
        "trajectory": Metric("条", 11),
        "outcome": Metric("条", 11),
        "caught": Metric("条", 4),
        "duplicates": Metric("次", None),
    },
    "memory-paired": {
        "dev": Metric("题", 104),
        "exact": Metric("题", 40),
        "fp": Metric("题", 15),
        "recall": Metric("条", 33),
        "f1": Metric("score", 40, 6),
    },
    "compression-paired": {
        "visible": Metric("条", 30),
        "complete": Metric("题", 11),
        "est": Metric("估算 token", 14),
        "density": Metric("条/千 token", 14, 4),
    },
    "memory-check": {
        "memory_exact_sets": Metric("题", 20),
        "memory_false_alarms": Metric("题", 4),
        "memory_recall": Metric("%", 18, 2),
    },
    "memory-arena": {
        "memory_exact_sets": Metric("题", 104),
        "memory_false_alarms": Metric("题", 34),
        "gated_semantic_exact_sets": Metric("题", 104),
    },
    "memory-arena-blind": {
        "memory_exact_sets": Metric("题", 40),
        "memory_false_alarms": Metric("题", 15),
        "llm_or_local_exact_sets": Metric("题", 40),
        "gated_semantic_exact_sets": Metric("题", 40),
    },
    "numeric-check": {
        "units_local_correct": Metric("题", 66),
        "units_local_fp": Metric("题", 66),
        "units_local_fn": Metric("题", 66),
    },
    "numeric-challenge": {
        "units_local_correct": Metric("题", 36),
        "units_local_fp": Metric("题", 36),
        "units_local_fn": Metric("题", 36),
    },
    "numeric-replay": {
        "synthetic_probes_pass": Metric("条", 11),
    },
    "team-contrast": {
        "one3_complete": Metric("题", 12),
        "wide6_complete": Metric("题", 12),
        "pooled_complete": Metric("题", 12),
        "team_complete": Metric("题", 12),
        "team_aligned": Metric("条", 24),
        "team_refusal": Metric("题", 3),
    },
    "annotation": {
        "valid_hits": Metric("题", 15),
        "reject_hits": Metric("题", 17),
    },
    "annotation-papers": {
        "paper_line_exact": Metric("行", 1152),
        "valid_hits": Metric("题", 15),
        "reject_hits": Metric("题", 17),
    },
    "compression": {
        "default_visible": Metric("条", 30),
        "default_approx_tokens": Metric("approx_tokens", None),
        "deep_visible": Metric("条", 30),
        "deep_approx_tokens": Metric("approx_tokens", None),
    },
    "rank-replay": {
        "holdout_1800_tool_complete": Metric("题", 11),
        "holdout_1800_complete": Metric("题", 11),
        "holdout_1800_tokens": Metric("approx_tokens", 11, 1),
    },
    "passages": {
        "first_window_hits": Metric("条", 51),
        "any_window_hits": Metric("条", 51),
    },
    "edit-bench": {
        "direct_found": Metric("次", 144),
        "direct_p50_ms": Metric("ms", None, 3),
        "new_vectors_hit3": Metric("题", 20),
    },
    "search-bench": {
        "p50_ms": Metric("ms", None, 2),
        "p95_ms": Metric("ms", None, 2),
        "cold_ms": Metric("ms", None, 2),
    },
    "chunking": {
        "strategy_d_satisfied": Metric("题", 9),
        "strategy_d_mrr": Metric("score", 9, 4),
        "strategy_d_ndcg": Metric("score", 9, 4),
    },
    "reproduction": {
        "containers_started": Metric("次", 4),
        "variance_ratio": Metric("ratio", 4096),
    },
}
