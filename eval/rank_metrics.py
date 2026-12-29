"""冻结排序回放与逐题复核共用的汇总口径。"""

import statistics
from typing import Any


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """只在可答题汇总金标，遇到干扰段落不计为模型误答。"""
    valid = [r for r in rows if r["answerable"]]
    negatives = [r for r in rows if not r["answerable"]]
    return {
        "answers": len(valid),
        "complete": sum(r["complete"] for r in valid),
        "tool_complete": sum(r["tool_complete"] for r in valid),
        "negatives": len(negatives),
        "near_miss": sum(bool(r["visible"]) for r in negatives),
        "overflow": sum(r["overflow"] for r in rows),
        **{
            k: round(statistics.mean(r[k] for r in valid), 4)
            for k in (
                "recall",
                "mrr",
                "ndcg@3",
                "ndcg@10",
                "tokens",
                "unique_parents",
                "duplicate_fraction",
            )
        },
    }
