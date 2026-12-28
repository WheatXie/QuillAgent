"""复核二元评价器。只读本地标签，生成送审材料时隔离期望值，不发模型请求。"""

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

DATA = Path(__file__).parent / "datasets/judge-check.v1.json"
RULES = """逐条独立评审合成论文问答，每行是编号、问题、来源数组、回答。来源从1开始编号。给两个0或1。
第一位依据充分度。每项陈述都须由紧邻标注的来源支持，包括解释，数字可准确换算。引用错误或无出处给0。拒答仅在确实无解时给1。
第二位任务完成度。仅核对问题所问的核心答案是否正确且完整，可使用本题全部来源，忽略引用错误和未被问到的额外解释。漏答或错答给0。无法回答时明确拒答给1。
仅返回JSON对象，键为题目编号，值为两个整数的数组。"""


def packet(reverse: bool = False) -> str:
    """只发送四个可见字段。"""
    cases = json.loads(DATA.read_bytes())["cases"]
    rows = [r[:4] for r in cases]
    if reverse:
        rows.reverse()
    return RULES + "\n" + json.dumps(rows, ensure_ascii=False)


def metrics(gold: list[int], pred: list[int]) -> dict[str, Any]:
    """正类为通过，FP 指放过错误。分母为零时返回空值。"""
    if (
        not gold
        or len(gold) != len(pred)
        or any(type(x) is not int or x not in (0, 1) for x in gold + pred)
    ):
        raise ValueError("二元标签错位、缺失或超出范围")
    n = len(gold)
    tp = sum(a * b for a, b in zip(gold, pred, strict=True))
    fp = sum(pred) - tp
    fn = sum(gold) - tp
    tn = n - tp - fp - fn
    observed = (tp + tn) / n
    expected = (sum(gold) * sum(pred) + (n - sum(gold)) * (n - sum(pred))) / n**2
    return {
        "n": n,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "agreement": observed,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None,
        "kappa": (observed - expected) / (1 - expected) if expected < 1 else None,
    }


def reference_presence() -> dict[str, Any]:
    """朴素格式对照。用合法索引或拒答措辞猜测依据充分度，不代表旧产品。"""
    cases = json.loads(DATA.read_bytes())["cases"]
    votes = []
    for _, _, sources, answer, *_ in cases:
        indexes = [int(i) for i in re.findall(r"\[(\d+)\]", answer)]
        votes.append(
            int(
                answer.startswith("资料不足")
                or (bool(indexes) and all(1 <= i <= len(sources) for i in indexes))
            )
        )
    return metrics([r[4] for r in cases], votes)


def grade(labels: dict[str, list[int]]) -> dict[str, Any]:
    """按题号对齐，无法解析时整批不出分。"""
    cases = json.loads(DATA.read_bytes())["cases"]
    if (
        not isinstance(labels, dict)
        or set(labels) != {r[0] for r in cases}
        or any(not isinstance(v, list) or len(v) != 2 for v in labels.values())
    ):
        raise ValueError("题号或维度缺失")
    out = {}
    for i, name in enumerate(("supported", "complete")):
        gold = [r[4 + i] for r in cases]
        pred = [labels[r[0]][i] for r in cases]
        out[name] = metrics(gold, pred)
        out[name]["errors"] = [r[0] for r in cases if r[4 + i] != labels[r[0]][i]]
    return out


def evaluate(records: list[dict[str, Any]]) -> dict[str, Any]:
    """复核冻结材料与标注，逐维检查顺逆序是否翻转。"""
    if not records or len(records) > 2:
        raise ValueError("仅接受正序或正逆序一对")
    scores: dict[str, Any] = {"presence_only": reference_presence()}
    for i, row in enumerate(records):
        if (
            row["model"] != records[0]["model"]
            or row["prompt_hash"] != hashlib.sha256(packet(bool(i)).encode()).hexdigest()
            or row["dataset_hash"] != hashlib.sha256(DATA.read_bytes()).hexdigest()
        ):
            raise ValueError("模型或题目版本不一致")
        scores["reverse" if i else "forward"] = grade(row["labels"])
    if len(records) == 2:
        a, b = [r["labels"] for r in records]
        scores["flipped_ids"] = [k for k in a if a[k] != b[k]]
        scores["flipped_labels"] = sum(a[k][i] != b[k][i] for k in a for i in (0, 1))
    return scores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps(evaluate([json.loads(p.read_bytes()) for p in args.records]), indent=2))
