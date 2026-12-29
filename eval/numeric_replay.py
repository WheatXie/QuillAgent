"""只读 final_read 的公开论文回放。历史回答和人工对照严格分开，不请求模型。"""

import argparse
import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

from quill_agent.agent.numeric_evidence import Verdict, audit, summarize

_DIRECTORY = Path(__file__).with_name("report") / "context"
_REPORTS = ("final_read.json", "final_read_anchors.json", "compact_pair.v1.json")
_SOURCE_SHA = "e84c693d54b46651e7ef0ae07456458bc71aa244a270eb088a3cff90dc4c0830"
type _Registry = dict[str, dict[str, list[str]]]

# 在原始定位摘录中人工选点。第三列是有意重写的检查句，包含反例，不属于历史模型输出。
_PROBES: tuple[tuple[str, str, str, Verdict], ...] = (
    ("q11", "E2", "基础配置每步约 400 ms，共训练 12 小时", "match"),
    ("q11", "E2", "基础配置每步约 450 ms", "review"),
    ("q11", "E32", "plain-110 的错误率超过 60%", "match"),
    ("q12", "E4", "评估时随机抽取 5 万张图像", "match"),
    ("q12", "E5", "相较传统生成器，FID 改善近 20%", "match"),
    ("q14", "E1", "范例集存储 2,000 个样本，每个类别 20 个样本", "match"),
    ("q14", "E1", "范例集包含 2,100 个样本", "review"),
    ("q14", "E4", "BiC 将范例集的 10% 留作验证", "match"),
    ("q14", "E11", "集成模型错误率为 3.57%", "match"),
    ("q23", "E14", "The inputs are 32×32 images", "skip"),
    ("q23", "E14", "共有 32 张图像", "review"),
)


def _registry(snapshot: bytes) -> _Registry:
    questions = json.loads(snapshot)["questions"]
    return {
        key: {
            entry["evidence_id"]: [loc["quote"] for loc in entry["source_locators"]]
            for entry in case["registry"]["entries"]
        }
        for key, case in questions.items()
    }


def _state(answer: str, quotes: dict[str, list[str]]) -> Verdict:
    counts = summarize(answer, quotes)
    if counts is None:
        return "skip"
    return "review" if counts["missing"] else "match"


def _history(rows: list[dict[str, Any]], registry: _Registry) -> dict[str, object]:
    totals: Counter[str] = Counter()
    flagged: list[str] = []
    for row in rows:
        key, answer = row["question"], row["answer"]
        ids = set(re.findall(r"\[([Ee]\d+)\]", answer.upper()))
        if row["refused"] or row["unverified"]:
            totals["no_answer"] += 1
            continue
        if not ids:
            totals["no_inline_id"] += 1
            continue
        case = registry.get(key, {})
        if row["unknown_ids"] or any(not case.get(eid) for eid in ids):
            totals["incomplete_registry"] += 1
            continue
        excerpts = {eid: case[eid] for eid in ids}
        values = audit(answer, excerpts)
        totals.update(
            restored=1,
            citations=len(ids),
            locators=sum(map(len, excerpts.values())),
            values=len(values),
        )
        result = _state(answer, excerpts)
        totals[result] += 1
        if result == "review":
            flagged.append(key + "/" + row["policy"])
    return {"rows": len(rows), "counts": totals, "review_ids": flagged}


def _controls(registry: _Registry) -> list[dict[str, object]]:
    cases = {key.split("-")[0]: case for key, case in registry.items()}
    rows = []
    for index, (qid, eid, sentence, expected) in enumerate(_PROBES, 1):
        answer = f"{sentence} [{eid}]"
        evidence = {eid: cases[qid][eid]}
        result = _state(answer, evidence)
        checks = audit(answer, evidence)
        rows.append(
            {
                "id": qid + "/" + eid,
                "expected": expected,
                "actual": result,
                "values": len(checks),
            }
        )
        if expected == "review":
            rows[-1]["audit"] = {
                "probe": index,
                "matched": sum(bool(check.matched) for check in checks),
                "missing": sum(not check.matched for check in checks),
            }
    return rows


def main() -> None:
    """使用现有离线快照，缺少时明确报告。快照变化时不套用旧的人工标签。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", action="store_true", help="只输出逐题核验与原指标所需的机器报告")
    args = parser.parse_args()
    path = _DIRECTORY / "tools.json"
    if not path.is_file():
        raise SystemExit("缺少公开工具回放 tools.json，无法按 E 编号还原摘录")
    snapshot = path.read_bytes()
    registry = _registry(snapshot)
    histories = {}
    for name in _REPORTS:
        report = _DIRECTORY / name
        if report.is_file():
            histories[name] = _history(json.loads(report.read_text(encoding="utf-8")), registry)
    if not histories:
        raise SystemExit("缺少 final_read 公开回答回放")
    fingerprint = sha256(snapshot).hexdigest()
    controls = _controls(registry) if fingerprint == _SOURCE_SHA else "快照有变，跳过人工对照"
    summary = {"snapshot": fingerprint, "historical": histories, "synthetic_controls": controls}
    if args.cases:
        summary = {
            "snapshot": fingerprint,
            "probes_sha256": sha256(json.dumps(_PROBES, sort_keys=True).encode()).hexdigest(),
            "synthetic_controls": controls,
            "ungraded_history": [histories[name]["rows"] for name in _REPORTS],
        }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
