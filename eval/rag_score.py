"""Offline SciFact replay. Only the standard library and frozen rank files are required."""

import hashlib
import json
import math
import random
from collections import Counter
from pathlib import Path
from statistics import fmean, quantiles

HERE = Path(__file__).resolve().parent
PROTOCOL = HERE / "datasets" / "rag-protocol.v1.json"
FROZEN = HERE / "baselines"
SYSTEMS = ("bm25", "dense", "equal_rrf", "rrf", "convex")
PRIMARY = "ndcg_cut_10"


def metrics(positions: list[int]) -> dict[str, float]:
    """One rank per positive document. Zero denotes absence from the top 40."""
    n = len(positions)
    hits = sorted(r for r in positions if r)
    if (
        not n
        or len(set(hits)) != len(hits)
        or any(type(r) is not int or not 0 <= r <= 40 for r in positions)
    ):
        raise ValueError("Invalid positive ranks")
    top = [r for r in hits if r <= 10]
    ideal = sum(1 / math.log2(i + 1) for i in range(1, min(n, 10) + 1))
    return {
        PRIMARY: sum(1 / math.log2(r + 1) for r in top) / ideal,
        "P_5": sum(r <= 5 for r in top) / 5,
        "P_10": len(top) / 10,
        "mrr_10": 1 / top[0] if top else 0,
        "map_cut_10": sum(i / r for i, r in enumerate(top, 1)) / n,
        "recall_10": len(top) / n,
        "recall_40": len(hits) / n,
        "hit_10": int(bool(top)),
        "complete_10": int(len(top) == n),
    }


def choose(grid: dict[str, list[list[int]]], weights: list[float]) -> tuple[float, list[float]]:
    """Maximize training nDCG, breaking ties by smaller lexical weight."""
    if any(len(row) != len(weights) for row in grid.values()):
        raise ValueError("Incomplete grid")
    scores = [fmean(metrics(row[i])[PRIMARY] for row in grid.values()) for i in range(len(weights))]
    return min(zip(weights, scores, strict=True), key=lambda pair: (-pair[1], pair[0]))[0], scores


def _clusters(gold: list[list[str]]) -> list[list[int]]:
    by_doc: dict[str, list[int]] = {}
    for i, docs in enumerate(gold):
        for doc in docs:
            by_doc.setdefault(doc, []).append(i)
    remaining = set(range(len(gold)))
    groups = []
    while remaining:
        group = [min(remaining)]
        remaining.remove(group[0])
        for i in group:
            for doc in gold[i]:
                for j in by_doc[doc]:
                    if j in remaining:
                        group.append(j)
                        remaining.remove(j)
        groups.append(group)
    return groups


def _interval(groups: list[list[int]], diffs: list[float]) -> tuple[float, float]:
    rng = random.Random(3401)
    totals = [(math.fsum(diffs[i] for i in group), len(group)) for group in groups]
    draws = []
    for _ in range(10000):
        values, counts = zip(*rng.choices(totals, k=len(totals)), strict=True)
        draws.append(math.fsum(values) / sum(counts))
    cuts = quantiles(draws, n=40, method="inclusive")
    return cuts[0], cuts[-1]


def _permutation(diffs: list[float]) -> float:
    rng = random.Random(3401)
    active = [d for d in diffs if d]
    threshold = abs(math.fsum(active))
    extreme = 0
    for _ in range(100000):
        trial = math.fsum(d if rng.getrandbits(1) else -d for d in active)
        extreme += abs(trial) >= threshold
    return (extreme + 1) / 100001


def paired(gold: list[list[str]], diffs: list[float], recall_delta: float) -> dict:
    """Query pairs and connected components sampled with replacement, preserving query weights."""
    groups = _clusters(gold)
    ci = _interval([[i] for i in range(len(gold))], diffs)
    clustered = _interval(groups, diffs)
    p = _permutation(diffs)
    delta = fmean(diffs)
    return {
        "delta": delta,
        "recall_40_delta": recall_delta,
        "query_ci": ci,
        "cluster_ci": clustered,
        "components": len(groups),
        "component_sizes": dict(sorted(Counter(map(len, groups)).items())),
        "p": p,
        "wins": sum(d > 0 for d in diffs),
        "ties": diffs.count(0),
        "losses": sum(d < 0 for d in diffs),
        "better": delta > 0 and ci[0] > 0 and clustered[0] > 0 and p < 0.05 and recall_delta >= 0,
    }


def summary(rows: dict) -> dict:
    """Each row stores sorted gold IDs followed by per-system aligned positive ranks."""
    scores: dict[str, list[dict[str, float]]] = {name: [] for name in SYSTEMS}
    gold = []
    coverage = []
    for docs, *ranks in rows.values():
        if sorted(set(docs)) != docs or any(len(r) != len(docs) for r in ranks):
            raise ValueError("Misaligned qrels")
        gold.append(docs)
        for name, positions in zip(SYSTEMS, ranks, strict=True):
            scores[name].append(metrics(positions))
        found = [bool(a or b) for a, b in zip(*ranks[:2], strict=True)]
        if any(r[i] and not found[i] for r in ranks[2:] for i in range(len(docs))):
            raise ValueError("Fused hit outside union")
        coverage.append(fmean(found))
    means = {
        name: {key: fmean(m[key] for m in values) for key in values[0]}
        for name, values in scores.items()
    }
    pairs = list(zip(scores["convex"], scores["rrf"], strict=True))
    return {
        "queries": len(rows),
        "judgments": sum(map(len, gold)),
        "unique_papers": len(set().union(*gold)),
        "systems": means,
        "union_recall": fmean(coverage),
        "union_hits": sum(bool(c) for c in coverage),
        "new_hits": sum(a["hit_10"] > b["hit_10"] for a, b in pairs),
        "lost_hits": sum(a["hit_10"] < b["hit_10"] for a, b in pairs),
        "paired": paired(
            gold,
            [a[PRIMARY] - b[PRIMARY] for a, b in pairs],
            means["convex"]["recall_40"] - means["rrf"]["recall_40"],
        ),
    }


def replay(folder: Path = FROZEN) -> dict:
    """Check both locks before recomputing selection, metrics and inference."""
    config = json.loads(PROTOCOL.read_bytes())
    raw = (folder / "rag-choice.json").read_bytes()
    lock = json.loads(raw)
    test_raw = (folder / "rag-scifact.json").read_bytes()
    expected = "a9dca0ebd4f8e55d49b3cf32a8389acd76dfcb37251edaee30a1bfc0ce96bb65"
    if folder == FROZEN and hashlib.sha256(test_raw).hexdigest() != expected:
        raise ValueError("Frozen SciFact snapshot changed")
    test = json.loads(test_raw)
    if tuple(test["systems"]) != SYSTEMS or lock["locked"] > test["start"]:
        raise ValueError("Invalid system order or lock time")
    if (
        lock["protocol"] != hashlib.sha256(PROTOCOL.read_bytes()).hexdigest()
        or test["choice"] != hashlib.sha256(raw).hexdigest()
    ):
        raise ValueError("Broken protocol/choice lock")
    grid, rows = lock["grid"], test["rows"]
    if (
        len(grid) != config["train_queries"]
        or len(rows) != config["test_queries"]
        or grid.keys() & rows.keys()
    ):
        raise ValueError("Unexpected split")
    weight, scores = choose(grid, config["bm25_weights"])
    if (
        weight != lock["weight"]
        or weight != test["weight"]
        or not all(
            math.isclose(a, b, rel_tol=0, abs_tol=1e-14)
            for a, b in zip(scores, lock["scores"], strict=True)
        )
    ):
        raise ValueError("Invalid selection")
    return {
        "benchmark": config["official"],
        "train_queries": len(grid),
        "train_judgments": sum(len(row[0]) for row in grid.values()),
        "trec_max_error": {
            split: max(run["max_error"] for run in data[split]["runs"].values())
            for split, data in (("train", lock), ("test", test))
        },
        "weight": weight,
        "train_ndcg": dict(zip(config["bm25_weights"], scores, strict=True)),
        **summary(rows),
    }


if __name__ == "__main__":
    print(json.dumps(replay(), allow_nan=False))
