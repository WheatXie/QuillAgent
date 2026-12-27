"""离线测“问到以前的话题，哪些旧提问应该再出现”。只评选择，独立于模型写答案的水平。

backend/.venv/bin/python eval/memory_eval.py eval/datasets/memory-check.v1.json
每题在 older 之后补同样的两轮近期对话。两种策略都能看到它们，因此仅给旧问题计命中。
"""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from quill_agent.agent.memory import (
    HISTORY_ROUNDS,
    RECALL_CHARS,
    RECENT_ROUNDS,
    PastTurn,
    _excerpt,
    _recall,
    plan_memory,
)

RECENT = ("列一下论文的章节。", "给第二节换个通俗的标题。")
DEFAULT_CASES = Path(__file__).parent / "datasets" / "memory-check.v1.json"


def _turns(questions: Sequence[str]) -> list[PastTurn]:
    return [
        PastTurn(str(idx), question, f"第 {idx + 1} 轮的候选答案 [E1]。")
        for idx, question in reversed(list(enumerate(questions)))
    ]


def _compare(case: dict[str, Any]) -> dict[str, Any]:
    older = case["older"]
    expected = set(case["expected"])
    if not expected.issubset(range(len(older))):
        raise ValueError(f"{case['id']} 含不存在的标注位置")
    recent = _turns([*older, *RECENT])
    memory = plan_memory(case["query"], recent, {"enabled": True, "brief": ""})
    # 对照组只去掉是否需要回指的判断，沿用相同的候选、截断与排序。
    candidates = [
        PastTurn(t.message_id, _excerpt(t.question, RECALL_CHARS), "")
        for t in recent[RECENT_ROUNDS:HISTORY_ROUNDS]
    ]
    raw = _recall(candidates, case["query"])
    chosen = [int(turn.message_id) for turn in memory.recalled]
    return {
        "id": case["id"],
        "expected": sorted(expected),
        "last_five": [int(turn.message_id) for turn in recent[len(RECENT) : 5]],
        "lexical": [int(t.message_id) for t in raw],
        "memory": chosen,
    }


def _summary(rows: Sequence[dict[str, Any]], policy: str) -> dict[str, Any]:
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


def measure(cases: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """报告问题级、逐条指标和一个固定长度的窗口压力探针。"""
    if not cases or len({case["id"] for case in cases}) != len(cases):
        raise ValueError("需要非空数据和唯一题号")
    rows = [_compare(case) for case in cases]
    stress = [PastTurn(str(i), "甲" * 8000, "乙" * 4000) for i in range(40)]
    plan = plan_memory("新问题", stress, {"enabled": True, "brief": ""})
    return {
        "questions": len(rows),
        "last_five": _summary(rows, "last_five"),
        "lexical": _summary(rows, "lexical"),
        "memory": _summary(rows, "memory"),
        "stress_chars": {
            "last_five": sum(len(t.question) + len(t.answer) for t in stress[:5]),
            "memory": plan.receipt()["history_chars"],
        },
        "details": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, nargs="?", default=DEFAULT_CASES)
    args = parser.parse_args()
    print(json.dumps(measure(json.loads(args.cases.read_text(encoding="utf-8"))), indent=2))
