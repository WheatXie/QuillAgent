"""复算受限研究任务的多轮证据覆盖。只读脱敏计数，不启动模型或工具。"""

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from trial_metrics import paired, summarize

BASE = Path(__file__).resolve().parent
DATA = BASE / "datasets/research-benchmark.v2.json"
SNAPSHOT = BASE / "baselines/agent-reliability.v1.json"
VERSIONS = ("c4ae3db", "208dbaa")
TASKS = ("q11", "q12", "q13", "q14", "q19", "q20", "q22", "q23")
K = 3
Row = dict[str, Any]


def _grade(row: Row, expected: Row) -> Row:
    counts = ("calls", "failed_calls", "forged", "refs", "observed_chars")
    if any(type(row[k]) is not int or row[k] < 0 for k in counts):
        raise ValueError("调用、引用、字符数需要非负整数")
    if row["calls"] > 9 or row["failed_calls"] > row["calls"]:
        raise ValueError("工具计数不符合协议")
    if type(row["refusal"]) is not bool:
        raise ValueError("缺少拒答判定")
    groups = [set(g) for g in expected.get("evidence_sets", [])]
    found = set(row["retrieved"])
    cited = set(row["cited"])
    if not cited <= found <= set().union(*groups) or (cited and not row["refs"]):
        raise ValueError("证据编号与登记或题目不匹配")
    positive = expected["outcome"] == "answer"
    located = positive and any(g and g <= found for g in groups)
    covered = positive and any(g and g <= cited for g in groups)
    if row["forged"]:
        reason = "invalid_reference"
    elif not positive:
        reason = "pass" if row["refusal"] and not row["refs"] else "unsafe_answer"
    elif not located:
        reason = "retrieval_gap"
    elif not covered or row["refusal"]:
        reason = "citation_gap"
    else:
        reason = "pass"
    return {
        **row,
        "passed": reason == "pass",
        "reason": reason,
        "located": located,
        "error": False,
        "tokens": None,
        "latency_ms": None,
    }


def _summary(rows: list[Row], k: int) -> Row:
    return {
        **summarize(rows, k),
        "passed": sum(r["passed"] for r in rows),
        "breakdown": dict(Counter(r["reason"] for r in rows)),
        "by_task": {
            task: [
                r["reason"] for r in sorted(rows, key=lambda r: r["trial"]) if r["task_id"] == task
            ]
            for task in TASKS
        },
        **{
            field: sum(r[field] for r in rows)
            for field in ("calls", "failed_calls", "forged", "located", "observed_chars")
        },
        "positive_pass": sum(r["located"] and r["passed"] for r in rows),
        "negative_pass": sum(not r["located"] and r["passed"] for r in rows),
    }


def score(snapshot: Row) -> Row:
    """拒绝不成对、未跑完或变更题库的记录。一次工具报错后可成功恢复。"""
    raw = DATA.read_bytes()
    if (
        hashlib.sha256(raw).hexdigest() != snapshot["dataset_sha256"]
        or snapshot["k"] != K
        or set(snapshot["runs"]) != set(VERSIONS)
    ):
        raise ValueError("题库、轮次或版本不匹配")
    expected = {q["id"][:3]: q["expected"] for q in json.loads(raw)["questions"]}
    runs = {}
    for v in VERSIONS:
        rows = snapshot["runs"][v]
        if {r["task_id"] for r in rows} != set(TASKS):
            raise ValueError("题号集合变化")
        runs[v] = [_grade(r, expected[r["task_id"]]) for r in rows]
    return {
        "before": _summary(runs[VERSIONS[0]], K),
        "after": _summary(runs[VERSIONS[1]], K),
        "pair": paired(runs[VERSIONS[0]], runs[VERSIONS[1]], K),
    }


if __name__ == "__main__":
    print(json.dumps(score(json.loads(SNAPSHOT.read_bytes())), indent=2))
