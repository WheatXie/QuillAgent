"""工作台快照的有限状态表。只读取固定页面中的 JSON 数字，不解释表达式。"""

import json
import math
import re
from typing import Any

from scripts import study_policy

Row = dict[str, Any]
MEMORY = (
    "previous",
    "lexical",
    "bm25",
    "semantic",
    "agree",
    "gated_semantic",
    "memory",
    "llm_or_local",
)
RANK = ("bm25", "vector", "rrf", "rrf_rerank")


def _evidence(html: str) -> Row:
    (marker,) = re.finditer(r"\bconst\s+evidence\s*=\s*(?=\{)", html)
    value, end = json.JSONDecoder().raw_decode(html, marker.end())
    if not isinstance(value, dict) or not html[end:].lstrip().startswith(";"):
        raise ValueError("evidence")
    return value


def _number(value: Any) -> int | float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("number")
    return value


def _count(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("count")
    return value


def _bars(values: dict[str, Any], maximum: int, unit: str = "count") -> Row:
    if maximum <= 0 or any(_number(v) > maximum for v in values.values()):
        raise ValueError("bar")
    if unit == "count":
        values = {k: _count(v) for k, v in values.items()}
    return {"values": values, "max": maximum, "unit": unit}


def _memory(data: Row) -> Row:
    rows, states = [], {}
    blind = data["blind"]
    totals = {"exact": _count(data["count"]), "matched": 33, "noise": 15}
    fields = {"exact": "exact_sets", "matched": "matched", "noise": "false_alarms"}
    for key in MEMORY:
        row = blind[key]
        counts = [_count(row[name]) for name in fields.values()]
        extra = _count(_count(row["selected"]) - counts[1])
        if row["expected"] != totals["matched"] or row["negative"] != totals["noise"]:
            raise ValueError("denominator")
        if any(v > d for v, d in zip(counts, totals.values(), strict=True)):
            raise ValueError("range")
        rows.append([key, counts[0], counts[1], extra, counts[2]])
    for mode, field in fields.items():
        states[mode] = _bars(
            {k: blind[k][field] for k in ("previous", "semantic", "memory", "llm_or_local")},
            totals[mode],
        )
    return {
        "targets": ["memory-table", "memory-bars", "memory-take"],
        "default": "exact",
        "states": states,
        "columns": ["method", "exact", "matched", "selected_minus_matched", "noise"],
        "denominators": totals,
        "rows": rows,
    }


def _rank_row(key: str, score: Row) -> list:
    metrics = [float(_number(score[f])) for f in ("mrr", "ndcg@3", "ndcg@10")]
    counts = [_count(score[f]) for f in ("complete", "tool_complete")]
    if max(metrics) > 1 or max(counts) > _count(score["answers"]):
        raise ValueError("score")
    return [key, *counts, *metrics]


def _budget(sets: Row, budget: str) -> Row:
    prefix = f"holdout/{budget}/"
    old = sets["rrf_rerank"][prefix + "prefix"]
    now = sets["rrf_rerank"][prefix + "current"]
    rows = [_rank_row(key, sets[key][prefix + "current"]) for key in RANK]
    if old["answers"] != now["answers"]:
        raise ValueError("answers")
    return {
        "rows": rows,
        "bars": _bars(
            {"prefix": old["tool_complete"], "current": now["tool_complete"]},
            _count(now["answers"]),
        ),
        "meanTokens": [_number(v["tokens"]) for v in (old, now)],
    }


def _compression(row: Row) -> Row:
    result = {
        key: _count(row[key])
        for key in ("approx_tokens", "visible", "required", "complete", "answerable")
    }
    if result["visible"] > result["required"] or result["complete"] > result["answerable"]:
        raise ValueError("compression")
    return result


def _find(data: Row) -> Row:
    exact, idea = data["exact"], data["paraphrase"]
    return {
        "literal": _bars(
            {k: exact["found"][k] for k in ("direct", "index", "bm25")}, _count(exact["changes"])
        ),
        "idea": _bars(
            {k: idea[k]["hit@3"] for k in ("literal", "keywords", "old_vectors", "new_vectors")}, 20
        ),
        "price": _bars(
            {k: exact["timing"][k]["p50_ms"] for k in ("index", "direct", "bm25")}, 5, "ms"
        ),
    }


def _states(field: str) -> list[str]:
    return sorted(study_policy.ENUMS["data-" + field])


def studio(html: str) -> Row:
    """从已核准的快照提取五组状态。小数保留原值，显示时再舍入。"""
    data = _evidence(html)
    return {
        "mem": _memory(data["memory"]),
        "budget": {
            "targets": ["rank-cap", "rank-table", "budget-bars", "budget-take"],
            "default": "1800",
            "columns": ["method", "complete", "tool_complete", "mrr", "ndcg@3", "ndcg@10"],
            "states": {b: _budget(data["rank"]["sets"], b) for b in _states("budget")},
        },
        "comp": {
            "targets": ["tokens", "seen", "full", "comp-take"],
            "default": "duplicates",
            "states": {k: _compression(data["compression"][k]) for k in _states("comp")},
        },
        "find": {
            "targets": ["find-bars", "find-take"],
            "default": "literal",
            "states": _find(data["edits"]),
        },
        "speed": {
            "targets": ["speed-bars", "speed-take"],
            "default": "repeat",
            "states": {
                m: _bars(
                    {
                        k: data["latency"][k][m + "_median_ms"]
                        for k in ("base-paired", "cache-only", "paired")
                    },
                    500,
                    "ms",
                )
                for m in _states("speed")
            },
        },
    }
