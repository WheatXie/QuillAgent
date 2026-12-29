"""检索与性能指标的独立逐题复算。"""

import math
import statistics

from qa_lib.attribution import Row, require
from qa_lib.metric_types import Bounds, Groups, Reading
from qa_lib.retrieval_signals import check_removed

RANK_VARIANT = "rrf_rerank.holdout.1800.current"
SCALARS: dict[tuple[str, str], Bounds] = {
    ("rank.v2", "budget_complete"): Bounds(0, 1, integer=True),
    # c6e515e1 冻结候选中单块至多 863，首条保留不会突破本组预算。
    ("rank.v2", "approx_tokens"): Bounds(0, 1800, integer=True),
    ("chunking.v1", "hit_mask"): Bounds(0, (1 << 50) - 1, integer=True),
    ("chunking.v1", "ideal_count"): Bounds(0, 50, integer=True),
}


def _graded(rows: list[Row], stages: tuple[str, ...]) -> list[Row]:
    eligible = []
    for row in rows:
        if row["reason"] is not None:
            continue
        if row["status"] == "failed":
            failure = row["failure"]
            stage = failure["earliest_stage"]
            require(stage in stages and failure["category"] == stage.upper())
        else:
            require(row["status"] == "passed" and "failure" not in row)
        eligible.append(row)
    return sorted(eligible, key=lambda r: r["task_id"])


def _passed(rows: list[Row]) -> int:
    return sum(row["status"] == "passed" for row in rows)


def discounts(mask: int, ideal: int) -> float:
    """每位代表去重后一个上下文块在原榜的位置，不压缩噪声位。"""
    require(mask.bit_count() <= ideal <= 50)
    if not mask:
        return 0.0
    dcg = sum(1 / math.log2(i + 2) for i in range(mask.bit_length()) if mask & (1 << i))
    return min(1.0, dcg / sum(1 / math.log2(i + 2) for i in range(ideal)))


def _strategy_d(groups: Groups) -> list[Row]:
    rows = []
    for (_, variant), trials in groups.items():
        graded = _graded(trials, ("parse", "chunk", "retrieval", "context"))
        for row in trials:
            if variant != "D" or row["reason"] is not None:
                require(row["measurements"].keys() == {"latency_ms"})
        if variant == "D":
            rows = graded
    return rows


def _chunking(groups: Groups) -> dict[str, Reading]:
    rows = _strategy_d(groups)
    n = len(rows)
    out = {"strategy_d_satisfied": Reading(_passed(rows), n, "trial")}
    reciprocal = []
    ndcg = []
    for row in rows:
        m = row["measurements"]
        if "hit_mask" not in m:
            continue
        mask = m["hit_mask"]
        require(mask or row["status"] == "failed")
        reciprocal.append(1 / (mask & -mask).bit_length() if mask else 0.0)
        if "ideal_count" in m:
            ndcg.append(discounts(mask, m["ideal_count"]))
    if len(reciprocal) == n:
        out["strategy_d_mrr"] = Reading(sum(reciprocal) / n, n, "scalar")
    if len(ndcg) == n:
        out["strategy_d_ndcg"] = Reading(sum(ndcg) / n, n, "scalar")
    return out


def _rank(groups: Groups) -> dict[str, Reading]:
    for (_, variant), trials in groups.items():
        for row in trials:
            if variant != RANK_VARIANT or row["reason"] is not None:
                require(not row["measurements"])
    rows = _graded(groups["rank.v2", RANK_VARIANT], ("tool", "retrieval", "context"))
    n = len(rows)
    complete = []
    tokens = []
    for row in rows:
        m = row["measurements"]
        visible = row["status"] == "passed" or row["failure"]["earliest_stage"] == "tool"
        if "budget_complete" in m:
            require(m["budget_complete"] == int(visible))
            complete.append(m["budget_complete"])
        if "approx_tokens" in m:
            require(not visible or m["approx_tokens"] > 0)
            tokens.append(m["approx_tokens"])
    out = {"holdout_1800_tool_complete": Reading(_passed(rows), n, "trial", "frozen_replay")}
    if len(complete) == n:
        out["holdout_1800_complete"] = Reading(sum(complete), n, "scalar", "frozen_replay")
    if len(tokens) == n:
        out["holdout_1800_tokens"] = Reading(
            round(statistics.mean(tokens), 4), n, "scalar", "frozen_replay"
        )
    return out


def _passages(groups: Groups) -> dict[str, Reading]:
    windows = {}
    for (_, variant), rows in groups.items():
        graded = _graded(rows, ("locator",) if variant == "formula" else ("context",))
        windows[variant] = {r["task_id"] for r in graded if r["status"] == "passed"}
    require(windows["first"] <= windows["any_window"])
    return {
        "first_window_hits": Reading(
            len(windows["first"]), len(groups["passages.v2", "first"]), "trial"
        ),
        "any_window_hits": Reading(
            len(windows["any_window"]), len(groups["passages.v2", "any_window"]), "trial"
        ),
    }


def _edit(groups: Groups) -> dict[str, Reading]:
    graded = {variant: _graded(rows, ("retrieval",)) for (_, variant), rows in groups.items()}
    for (dataset, variant), rows in groups.items():
        if dataset != "edit.v1":
            continue
        for row in rows:
            if row["control"]:
                check_removed(variant, row, row["control"], row["measurements"])
            else:
                require(row["measurements"].keys() == {"latency_ms"})
    direct = graded["direct"]
    vectors = graded["new_vectors"]
    samples = [r["measurements"]["latency_ms"] for r in direct]
    # 原基准先将中位数舍入到四位，归档解析器再保留三位。
    return {
        "direct_found": Reading(_passed(direct), len(direct), "trial"),
        "direct_p50_ms": Reading(round(statistics.median(samples), 4), None, "trial"),
        "new_vectors_hit3": Reading(_passed(vectors), len(vectors), "trial", "frozen_replay"),
    }


def _search(groups: Groups) -> dict[str, Reading]:
    # 题次锁已核每轮 22 条，冷查固定是第一轮 q01，不能按附件位置取。
    samples = {
        (r["task_id"], r["attempt"]): r["measurements"]["latency_ms"]
        for r in groups["search.v1", "bm25"]
    }
    cold = samples.pop(("q01", 1))
    warm = sorted(samples.values())
    require(len(warm) == 65 and all(round(ms, 3) == ms for ms in [cold, *warm]))
    return {
        "cold_ms": Reading(cold, None, "trial"),
        "p50_ms": Reading(statistics.median(warm), None, "trial"),
        "p95_ms": Reading(warm[math.ceil(len(warm) * 0.95) - 1], None, "trial"),
    }


def recompute(suite: str, groups: Groups) -> dict[str, Reading]:
    """对已通过题次计划核验的逐题材料复算，缺读数的项不返回。"""
    # 单次本地操作的毫秒读数显然不应超过一天，不以基线速度作上界。
    for trials in groups.values():
        for row in trials:
            if "latency_ms" in row["measurements"]:
                require(0 <= row["measurements"]["latency_ms"] <= 86_400_000)
    return {
        "search-bench": _search,
        "edit-bench": _edit,
        "passages": _passages,
        "rank-replay": _rank,
        "chunking": _chunking,
    }[suite](groups)
