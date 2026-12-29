"""仅从冻结逐题记录核对归档指标。计划、键的数值域与最终舍入由公共层核验。"""

from itertools import combinations
from math import fsum, log2
from random import Random
from statistics import fmean, quantiles

from qa_lib.attribution import Row, require
from qa_lib.metric_types import Bounds, Groups, Reading

SCALARS: dict[tuple[str, str], Bounds] = {
    ("rag-scifact-v1", "recall_at_40"): Bounds(0, 1),
    ("rag-scifact-v1", "paper_cluster"): Bounds(0, 299, integer=True),
    # 锁定的 QASPER dev 单标注最长 19 段。0 表示前五位无命中。
    ("qasper-dev-v0.3", "reference_hits"): Bounds(0, 5, integer=True),
    ("qasper-dev-v0.3", "reference_size"): Bounds(1, 19, integer=True),
    ("qasper-dev-v0.3", "first_hit"): Bounds(0, 5, integer=True),
    ("industry-v1", "gold_count"): Bounds(1, 2, integer=True),
    ("industry-v1", "top3_mask"): Bounds(0, 7, integer=True),
    ("industry-v1", "correct"): Bounds(0, 1, integer=True),
    ("industry-v1", "supported"): Bounds(0, 1, integer=True),
    ("agent-reliability-v1", "calls"): Bounds(0, 9, integer=True),
    ("agent-reliability-v1", "failed_calls"): Bounds(0, 9, integer=True),
}


def _trial(value: int | float, n: int) -> Reading:
    return Reading(value, n, "trial", "frozen_replay")


def _passed(rows: list[Row]) -> Reading:
    return _trial(sum(r["status"] == "passed" for r in rows), len(rows))


def _scalar(value: int | float, n: int | None) -> Reading:
    return Reading(value, n, "scalar", "frozen_replay")


def _reliability(groups: Groups) -> dict[str, Reading]:
    before = groups["agent-reliability-v1", "reliability.c4ae3db"]
    require(all(not r["measurements"] for r in before))
    rows = groups["agent-reliability-v1", "reliability.208dbaa"]
    trials: dict[str, dict[int, bool]] = {}
    calls, errors = [], []
    for row in rows:
        success = "abstained_correct" if row["control"] else "passed"
        trials.setdefault(row["task_id"], {})[row["attempt"]] = row["status"] == success
        obs = row["measurements"]
        if "calls" in obs:
            calls.append(obs["calls"])
            if "failed_calls" in obs:
                require(obs["failed_calls"] <= obs["calls"])
                errors.append(obs["failed_calls"])
    n = len(trials)
    hits = [sum(task.values()) for task in trials.values()]
    result = {
        "first": _trial(sum(task[1] for task in trials.values()), n),
        "any": _trial(sum(h > 0 for h in hits), n),
        "all": _trial(hits.count(3), n),
        "unstable": _trial(sum(0 < h < 3 for h in hits), n),
        "passed": _trial(sum(hits), len(rows)),
    }
    if len(calls) == len(rows):
        result["calls"] = _scalar(sum(calls), None)
        if len(errors) == len(rows):
            result["failed_calls"] = _scalar(sum(errors), sum(calls))
    return result


def _ndcg_at_three(original: list[Row]) -> list[float]:
    ndcg = []
    for row in original:
        m = row["measurements"]
        require(m.keys() <= {"top3_mask", "gold_count"})
        if len(m) == 2:
            mask, n = m["top3_mask"], m["gold_count"]
            require(mask.bit_count() <= n)
            require((mask.bit_count() == n) == (row["status"] == "passed"))
            ideal = sum(1 / log2(i + 2) for i in range(n))
            ndcg.append(sum(1 / log2(i + 2) for i in range(3) if mask & (1 << i)) / ideal)
    return ndcg


def _industry(groups: Groups) -> dict[str, Reading]:
    strict = groups["industry-v1", "industry.strict"]
    positive = [r for r in strict if not r["control"]]
    negative = [r for r in strict if r["control"]]
    original = groups["industry-v1", "industry.original.rrf"]
    rewrite = groups["industry-v1", "industry.rewrite.rrf"]
    result = {
        "found": _passed(original),
        "rewrite": _passed(rewrite),
        "strict": _passed(positive),
        "refusal": _trial(sum(r["status"] == "abstained_correct" for r in negative), len(negative)),
    }
    for (_, variant), rows in groups.items():
        if variant not in {"industry.strict", "industry.original.rrf"}:
            require(all(not r["measurements"] for r in rows))
    require(all(not r["measurements"] for r in negative))
    unsupported = []
    for row in positive:
        m = row["measurements"]
        require(m.keys() <= {"correct", "supported"})
        if row["status"] == "passed":
            require(all(m.values()))
        if len(m) == 2:
            unsupported.append(m["correct"] and not m["supported"])
    if len(unsupported) == len(positive):
        result["unsupported"] = _scalar(sum(unsupported), len(positive))
    ndcg = _ndcg_at_three(original)
    if len(ndcg) == len(original):
        result["ndcg"] = _scalar(sum(ndcg) / len(original), len(original))
    return result


def _paragraph_arm(rows: list[Row]) -> dict[str, float]:
    recalls = []
    ranks = []
    for row in rows:
        obs = row["measurements"]
        if row["reason"] == "excluded":
            require(obs.keys() == {"latency_ms"})
            continue
        require(row["status"] in {"passed", "failed"})
        passed = row["status"] == "passed"
        if "first_hit" in obs:
            first = obs["first_hit"]
            require(first or not passed)
            ranks.append(first)
            if "reference_hits" in obs:
                hits = obs["reference_hits"]
                require(bool(first) == bool(hits) and hits <= 6 - first)
        if "reference_hits" in obs and "reference_size" in obs:
            hits, n = obs["reference_hits"], obs["reference_size"]
            require(hits <= n and (hits == n) == passed)
            recalls.append(hits / n)
    size = sum(r["reason"] is None for r in rows)
    scores = {}
    if len(recalls) == size:
        scores["recall_at_5"] = sum(recalls) / size
    if len(ranks) == size:
        scores["hit_at_1"] = ranks.count(1) / size
        scores["mrr_at_5"] = sum(1 / r if r else 0 for r in ranks) / size
    return scores


def _qasper(groups: Groups) -> dict[str, Reading]:
    body = groups["qasper-dev-v0.3", "body"]
    section = groups["qasper-dev-v0.3", "section_context"]
    eligible = {r["task_id"] for r in body if r["reason"] is None}
    require(eligible == {r["task_id"] for r in section if r["reason"] is None})
    n = len(eligible)
    result = {"eligible_questions": _trial(n, len(body))}
    for arm, rows in (("body", body), ("section", section)):
        for key, value in _paragraph_arm(rows).items():
            result[f"{arm}_{key}"] = _scalar(value, n)
    for name, key in (("recall_delta", "recall_at_5"), ("hit_delta", "hit_at_1")):
        if f"section_{key}" in result and f"body_{key}" in result:
            result[name] = _scalar(result[f"section_{key}"].value - result[f"body_{key}"].value, n)
    return result


def _permutation(diffs: list[float]) -> float:
    """与预登记的双侧检验一致。平局不消耗随机位，含初始观测。"""
    rng = Random(3401)
    active = [d for d in diffs if d]
    threshold = abs(fsum(active))
    count = 1
    for _ in range(100_000):
        draw = fsum(d if rng.getrandbits(1) else -d for d in active)
        count += abs(draw) >= threshold
    return count / 100_001


def _positive_lower(groups: list[list[float]]) -> bool:
    rng = Random(3401)
    totals = [(fsum(group), len(group)) for group in groups]
    draws = []
    for _ in range(10_000):
        sums, sizes = zip(*rng.choices(totals, k=len(totals)), strict=True)
        draws.append(fsum(sums) / sum(sizes))
    return quantiles(draws, n=40, method="inclusive")[0] > 0


def _rank_domain() -> set[tuple[bool, float, float | None]]:
    """两份锁定题库各题均有 1–5 篇正例。枚举合法名次组合，不锁实际分数。"""
    domain = set()
    discounts = [1 / log2(i + 2) for i in range(10)]
    for n in range(1, 6):
        ideal = sum(discounts[:n])
        for hits in range(n + 1):
            for positions in combinations(discounts, hits):
                ndcg = sum(positions) / ideal
                domain.add((hits == n, ndcg, None))
                for found in range(hits, n + 1):
                    domain.add((hits == n, ndcg, found / n))
    return domain


def _scifact(groups: Groups) -> dict[str, Reading]:
    arms = {}
    domain = _rank_domain()
    for (_, variant), rows in groups.items():
        allowed = {"ndcg_at_10"}
        if variant in ("scifact.rrf", "scifact.convex"):
            allowed.add("recall_at_40")
            if variant == "scifact.rrf":
                allowed.add("paper_cluster")
            arms[variant] = {r["task_id"]: r["measurements"] for r in rows}
        for row in rows:
            obs = row["measurements"]
            require(obs.keys() <= allowed)
            require(
                (row["status"] == "passed", obs["ndcg_at_10"], obs.get("recall_at_40")) in domain
            )
    a, b = arms["scifact.rrf"], arms["scifact.convex"]
    require(a.keys() == b.keys())
    tasks = sorted(a)
    n = len(tasks)
    diffs = [b[t]["ndcg_at_10"] - a[t]["ndcg_at_10"] for t in tasks]
    delta = fmean(diffs)
    p = _permutation(diffs)
    result = {
        "rrf": _trial(fmean(a[t]["ndcg_at_10"] for t in tasks), n),
        "convex": _trial(fmean(b[t]["ndcg_at_10"] for t in tasks), n),
        "delta": _trial(delta, n),
        "p": _trial(p, n),
    }
    if all("recall_at_40" in row for arm in (a, b) for row in arm.values()):
        recall = fmean(b[t]["recall_at_40"] for t in tasks) - fmean(
            a[t]["recall_at_40"] for t in tasks
        )
        result["recall_delta"] = _scalar(recall, n)
        clusters: dict[int, list[float]] = {}
        for i, t in enumerate(tasks):
            if "paper_cluster" not in a[t]:
                return result
            cluster = a[t]["paper_cluster"]
            require(cluster == i or cluster in clusters)
            clusters.setdefault(cluster, []).append(diffs[i])
        better = (
            delta > 0
            and p < 0.05
            and recall >= 0
            and _positive_lower([[d] for d in diffs])
            and _positive_lower(list(clusters.values()))
        )
        result["better"] = _scalar(int(better), n)
    return result


def _transfer(groups: Groups) -> dict[str, Reading]:
    results = {}
    for (_, variant), rows in groups.items():
        split, system, window = variant.split(".")
        if system in {"rrf", "convex"}:
            results[f"{split[0]}_{system}_{window}"] = _passed(rows)
    return results


def _validate_trial(suite: str, variant: str, row: Row) -> None:
    require(row["source"] == "frozen_replay")
    if row["status"] == "skipped":
        require(suite == "qasper-evidence" and row["reason"] == "excluded")
        return
    if row["status"] != "failed":
        require(row["status"] == ("abstained_correct" if row["control"] else "passed"))
        return
    failure = row["failure"]
    stage = failure["earliest_stage"]
    pending = ()
    if suite == "agent-reliability":
        require(stage == "locator")
        pending = ("retrieval", "parse", "grading")
    elif variant == "industry.strict":
        require(stage in ("answer", "citation"))
        pending = ("grading",) if stage == "answer" else ()
    elif suite == "rag-transfer":
        require(stage in ("retrieval", "locator", "crop"))
        require(stage != "crop" or not variant.endswith(".full"))
    else:
        require(stage == "retrieval")
    require(tuple(failure["unknown_items"]) == pending)
    require(failure["category"] == ("UNKNOWN_PENDING" if pending else stage.upper()))


def recompute(suite: str, groups: Groups) -> dict[str, Reading]:
    """只接收逐题计划通过的历史组，缺读数仅留缺对应指标。"""
    for (_, variant), rows in groups.items():
        for row in rows:
            _validate_trial(suite, variant, row)
    return {
        "agent-reliability": _reliability,
        "industry": _industry,
        "qasper-evidence": _qasper,
        "rag-scifact": _scifact,
        "rag-transfer": _transfer,
    }[suite](groups)
