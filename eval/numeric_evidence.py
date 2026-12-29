"""只读合成 JSON 比较数字、检索、引文集合和逐句四种核对口径。"""

import argparse
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import TypedDict

from quill_agent.agent.numeric_evidence import Verdict, audit, check

_DEFAULT = Path(__file__).with_name("datasets") / "numeric-check.v1.json"
_DIGITS = re.compile(r"\d+(?:\.\d+)?")
_REFS = re.compile(r"\[\s*[Ee]\d+(?:\s*[,、]\s*[Ee]\d+)*\s*\]")


class Case(TypedDict):
    """单条合成问答、可检索摘录与独立标签。"""

    id: str
    answer: str
    evidence: dict[str, str]
    expected: Verdict
    why: str


def _digits(answer: str, evidence: dict[str, str], cited: set[str]) -> Verdict:
    """简单基线，仅去掉引用编号，再查整篇回答引用过的摘录是否含各个数字串。"""
    numbers = set(_DIGITS.findall(_REFS.sub("", answer)))
    if not cited or not numbers:
        return "skip"
    found = {
        n
        for ref in cited
        for n in _DIGITS.findall(unicodedata.normalize("NFKC", evidence.get(ref, "")))
    }
    return "match" if numbers <= found else "review"


def _all(hits: int, count: int) -> Verdict:
    if not count:
        return "skip"
    return "match" if hits == count else "review"


def _predict(case: Case, coverage: Counter[str]) -> dict[str, Verdict]:
    answer, excerpts = case["answer"], case["evidence"]
    folded = unicodedata.normalize("NFKC", answer)
    refs = {r for mark in _REFS.findall(folded) for r in re.findall(r"E\d+", mark.upper())}
    rows = audit(answer, excerpts)
    retrieved = sum(bool(row.retrieved) for row in rows)
    cited = sum(not refs.isdisjoint(row.retrieved) for row in rows)
    coverage.update(
        checked=len(rows),
        retrieved=retrieved,
        cited_anywhere=cited,
        cited_locally=sum(bool(row.matched) for row in rows),
    )
    return {
        "digits_in_citations": _digits(folded, excerpts, refs),
        "units_in_retrieval": _all(retrieved, len(rows)),
        "units_in_citations": _all(cited, len(rows)),
        "units_local": check(answer, excerpts),
    }


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _score(rows: list[Case], predictions: list[Verdict]) -> dict[str, object]:
    errors = {"false_review": [], "missed_review": [], "match_skip_mixup": []}
    tp = 0
    for row, result in zip(rows, predictions, strict=True):
        target = row["expected"]
        if target == result:
            tp += result == "review"
        elif result == "review":
            errors["false_review"].append(row["id"])
        elif target == "review":
            errors["missed_review"].append(row["id"])
        else:
            errors["match_skip_mixup"].append(row["id"])
    fp, fn = len(errors["false_review"]), len(errors["missed_review"])
    correct = len(rows) - sum(map(len, errors.values()))
    return {
        "correct": correct,
        "accuracy": _ratio(correct, len(rows)),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "review_precision": _ratio(tp, tp + fp),
        "review_recall": _ratio(tp, tp + fn),
        "errors": errors,
    }


def evaluate(rows: list[Case]) -> dict[str, object]:
    """输出各口径的复核误报、漏报和错题 ID，不打印回答及摘录。"""
    if not rows or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("数据集为空或 ID 有重复")
    counts = Counter(row["expected"] for row in rows)
    if counts.keys() - {"skip", "match", "review"}:
        raise ValueError("无效的预期标签")
    coverage: Counter[str] = Counter()
    predictions = [_predict(row, coverage) for row in rows]
    return {
        "cases": len(rows),
        "predictions": {r["id"]: p for r, p in zip(rows, predictions, strict=True)},
        "labels": counts,
        "values": coverage,
        "scores": {
            mode: _score(rows, [row[mode] for row in predictions]) for mode in predictions[0]
        },
    }


def main() -> None:
    """默认运行公开开发集，显式指定路径时仅运行指定数据集。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, nargs="?", default=_DEFAULT)
    args = parser.parse_args()
    rows = json.loads(args.dataset.read_text(encoding="utf-8"))
    print(json.dumps(evaluate(rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
