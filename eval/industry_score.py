"""从已冻结的判分和检索名次复算跨领域论文摘要实验，完全离线。"""

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent
DATA = BASE / "datasets/industry.v1.json"
SNAPSHOT = BASE / "baselines/industry.v1.json"
MODES = ("bm25", "vector", "rrf", "rrf_rerank")


def _index(rows: list[dict[str, Any]], expected: int) -> dict[str, dict[str, Any]]:
    index = {row["id"]: row for row in rows}
    if len(index) != expected or len(rows) != expected:
        raise ValueError(f"记录重复或缺失，应为 {expected} 条")
    return index


def _validate_ranks(row, question, papers):
    for field in ("top3", "rewrite_top3"):
        if field == "rewrite_top3" and "paraphrase" not in question:
            continue
        ranks = row[field]
        if set(ranks) != set(MODES):
            raise ValueError(f"{row['id']} 缺少可比较的检索模式")
        for docs in ranks.values():
            if not isinstance(docs, list) or len(set(docs)) != len(docs) or len(docs) > 3:
                raise ValueError(f"{row['id']} 需要按论文去重的前三名")
            if not set(docs) <= papers.keys():
                raise ValueError(f"{row['id']} 未知文献")


def _strict(row, gold: set[str]) -> bool:
    checks = ["valid", "refused"]
    if gold:
        checks.extend(["correct", "supported"])
    if any(type(row[key]) is not bool for key in checks):
        raise ValueError(f"{row['id']} 缺少明确判定")
    if not row["valid"] or set(row["docs"]) != gold:
        return False
    if not gold:
        return row["refused"]
    return not row["refused"] and row["correct"] and row["supported"]


def _ranking(rows, field: str):
    return {mode: sum(gold <= set(row[field][mode]) for gold, row in rows) for mode in MODES}


def _rank_metrics(gold: set[str], docs: list[str]) -> dict[str, float]:
    """以论文为单位，相关性二值化。缺位算未命中，精度固定除以 3。"""
    ranks = [i for i, doc in enumerate(docs[:3], 1) if doc in gold]
    ideal = sum(1 / math.log2(i + 2) for i in range(min(3, len(gold))))
    return {
        "recall": len(ranks) / len(gold),
        "precision": len(ranks) / 3,
        "rr": 1 / ranks[0] if ranks else 0.0,
        "ndcg": sum(1 / math.log2(i + 1) for i in ranks) / ideal,
        "complete": float(len(ranks) == len(gold)),
    }


def _diagnose(rows, field: str):
    result = {}
    for mode in MODES:
        metrics = [_rank_metrics(gold, row[field][mode]) for gold, row in rows]
        result[mode] = {k: sum(m[k] for m in metrics) / len(metrics) for k in metrics[0]}
    return result


def _changes(rows, original: str, candidate: str, field: str):
    transitions = Counter()
    for gold, row in rows:
        a = gold <= set(row[field][original])
        b = gold <= set(row[field][candidate])
        transitions["tie" if a == b else ("win" if b else "loss")] += 1
    return {key: transitions[key] for key in ("win", "tie", "loss")}


def score(snapshot: dict[str, Any]) -> dict[str, Any]:
    """按完整问题集计数，拒答单列，配对改写只使用固定的 32 道题。"""
    raw = DATA.read_bytes()
    if hashlib.sha256(raw).hexdigest() != snapshot["dataset_sha256"]:
        raise ValueError("题库校验失败，不能跨版本复算")
    data = json.loads(raw)
    papers = _index(data["papers"], 96)
    questions = _index(data["questions"], 128)
    cases = _index(snapshot["cases"], 128)
    if questions.keys() != cases.keys():
        raise ValueError("题号不一致")
    positive, paired = [], []
    passed: Counter[str] = Counter()
    failures = []
    for key, q in questions.items():
        gold = {source["id"] for source in q["evidence"]}
        row = cases[key]
        _validate_ranks(row, q, papers)
        if _strict(row, gold):
            passed[q["type"]] += 1
        else:
            failures.append(key)
        if gold:
            positive.append((gold, row))
            if "paraphrase" in q:
                paired.append((gold, row))
    if len(positive) != 112 or len(paired) != 32:
        raise ValueError("可答或改写分母变化，不能与冻结集比较")
    return {
        "ranking": _diagnose(positive, "top3"),
        "paired_ranking": _diagnose(paired, "top3"),
        "rewrite_ranking": _diagnose(paired, "rewrite_top3"),
        "rrf_vs_keyword": _changes(positive, "bm25", "rrf", "top3"),
        "rewrite_rrf_vs_keyword": _changes(paired, "bm25", "rrf", "rewrite_top3"),
        "right_but_unsupported": sum(r["correct"] and not r["supported"] for _, r in positive),
        "by_type": {
            kind: {"passed": passed[kind], "total": n}
            for kind, n in Counter(q["type"] for q in questions.values()).items()
        },
        "answered_pool": len(positive),
        "answer_pass": sum(passed[k] for k in ("number", "pair", "fact")),
        "correct": sum(row["correct"] for _, row in positive),
        "supported": sum(row["supported"] for _, row in positive),
        "negative_pool": len(cases) - len(positive),
        "refusal_pass": passed["abstain"],
        "failures": failures,
        "complete_at_3": _ranking(positive, "top3"),
        "paired_count": len(paired),
        "paired_original": _ranking(paired, "top3"),
        "paired_rewrite": _ranking(paired, "rewrite_top3"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT)
    print(json.dumps(score(json.loads(parser.parse_args().snapshot.read_text())), indent=2))
