"""记忆选择与逐题账共用的无模型计分口径。"""

import random
from collections.abc import Sequence
from typing import Any

POLICIES = [
    "last_five",
    "previous",
    "lexical",
    "bm25",
    "semantic",
    "agree",
    "gated_semantic",
    "memory",
]
RESAMPLES = 2000


def summary(rows: Sequence[dict[str, Any]], policy: str) -> dict[str, Any]:
    """按题与目标条目分别计算分母和命中。"""
    hits = expected_count = picked = complete = exact = empty = false_alarmed = 0
    for row in rows:
        actual, expected = set(row[policy]), set(row["expected"])
        hits += len(actual & expected)
        picked += len(actual)
        expected_count += len(expected)
        complete += int(bool(expected) and expected <= actual)
        exact += int(expected == actual)
        empty += int(not expected)
        false_alarmed += int(not expected and bool(actual))
    return {
        "matched": hits,
        "selected": picked,
        "expected": expected_count,
        "precision": hits / picked if picked else None,
        "recall": hits / expected_count if expected_count else None,
        "exact_sets": exact,
        "complete_positive": complete,
        "positive": len(rows) - empty,
        "false_alarms": false_alarmed,
        "negative": empty,
    }


def paired(rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """按题配对重采样，仅反映此样本内的不确定性。"""

    def exact(r: dict[str, Any], p: str) -> int:
        return int(set(r[p]) == set(r["expected"]))

    delta = [exact(r, name) - exact(r, "previous") for r in rows]
    rng = random.Random(28)
    sims = sorted(sum(rng.choices(delta, k=len(rows))) for _ in range(RESAMPLES))
    return {
        "wins": delta.count(1),
        "losses": delta.count(-1),
        "delta": sum(delta),
        "ci95_count": [sims[RESAMPLES // 40], sims[-RESAMPLES // 40 - 1]],
    }


def table(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """每一栏共享相同的题集，输出原始计数和与上轮相比的变化。"""
    plans = [*POLICIES]
    if all("llm_or_local" in row for row in rows):
        plans.append("llm_or_local")
    return {p: {**summary(rows, p), "pair": paired(rows, p)} for p in plans}
