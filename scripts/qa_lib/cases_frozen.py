"""冻结复算仅核对历史结果。原脚本的确定性输出只作绑定，逐题证据来自锁定快照。"""

import importlib
import json
import sys
from functools import partial
from hashlib import sha256

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.catalog import EVAL_BY_ID, REPO_ROOT

# 对 stdout 经 JSON 解码再规范化，锁定全部字段与数值类型，不含计时或运行 ID。
_REPORTS = {
    "rag-scifact": "6d9b28e518e3ae1a70bca4f5821735223f62e2dd4b4be5c64bcdc83bdd86e7b2",
    "industry": "64f22e43dd1954c85ddbc82a8023b5b9cffce090bac08b045f155eca66bfe7b3",
    "rag-transfer": "bf6fdaabcc2a9e97b2a2f12e6dd91eabee92086134beb0a3f9daa05aa9aa37b9",
    "agent-reliability": "09bf65edf1229eaaa3015cc48c12a788d1806cb305d5553fa1856522d90257df",
}


# 独立锁定脚本登记的题库、协议和快照，避免只凭旧汇总还原明细。
_LOCKS = {
    "eval/datasets/rag-protocol.v1.json": "891490f5b56441e7e3d6b3c6fd7f4d5176c385843ef03fffbc5a28609560d3ca",
    "eval/baselines/rag-scifact.json": "a9dca0ebd4f8e55d49b3cf32a8389acd76dfcb37251edaee30a1bfc0ce96bb65",
    "eval/datasets/industry.v1.json": "b22f8ec6391660fbe809efce48705a514981a8d21236b3335ba6a07d2d277d61",
    "eval/baselines/industry.v1.json": "c39ff2dd53c0bfd463858848b114ded8714dbab94773553c4c5e007f0055b42b",
    "eval/datasets/rag-transfer.v1.json": "a7298e5d2998026defafdd7263f9f102a2b0c549ddcad603f734c7d7542f7f3d",
    "eval/baselines/rag-choice.json": "bae8846855242e8701be0d37a8729e97c931e786fc916690c7fadd7142abb101",
    "eval/baselines/rag-transfer.json": "d569ad3a14313d8bea7809a1bf30df96795e85d22901638bcfa5ccbcaad9c86f",
    "eval/datasets/rag-crop.v1.json": "b839bd6a45fd5f3593d29f83f26557b1ff91d6cf942fd328c98133f485c2ca4e",
    "eval/baselines/rag-crop.json": "7b60adcfc3bd256bb838545b494c99b06b8aa29a06a62798aa74544fc9385917",
    "eval/datasets/research-benchmark.v2.json": "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1",
    "eval/baselines/agent-reliability.v1.json": "a92ea93ad77ca830e75c0a82b735ed1830a9f4c01250c786bc1ee56ba9cd6d41",
}


type Readings = dict[str, dict[tuple[str, int], Row]]


def _paper_clusters(rows: Row) -> dict[str, int]:
    """抽样顺序锁为字典序。以共享文献的连通分量首题编号代替文献 ID。"""
    require(list(rows) == sorted(rows))
    owners: dict[str, list[str]] = {}
    for task, row in rows.items():
        for doc in row[0]:
            owners.setdefault(doc, []).append(task)
    clusters: dict[str, int] = {}
    for index, task in enumerate(rows):
        if task in clusters:
            continue
        queue = [task]
        clusters[task] = index
        for current in queue:
            for doc in rows[current][0]:
                for other in owners[doc]:
                    if other not in clusters:
                        clusters[other] = index
                        queue.append(other)
    return clusters


def _scifact_readings(snapshot: Row) -> Readings:
    rows = snapshot["rows"]
    clusters = _paper_clusters(rows)
    result = {}
    for system in ("rrf", "convex"):
        pos = snapshot["systems"].index(system) + 1
        measurements = {}
        for task, row in rows.items():
            ranks = row[pos]
            values = {"recall_at_40": sum(bool(r) for r in ranks) / len(ranks)}
            if system == "rrf":
                values["paper_cluster"] = clusters[task]
            measurements[task, 1] = values
        result["scifact." + system] = measurements
    return result


def _industry_readings(gold: dict[str, set[str]], cases: list[Row]) -> Readings:
    strict, ranking = {}, {}
    for case in cases:
        task = case["id"]
        expected = gold[task]
        strict[task, 1] = {k: int(case[k]) for k in ("correct", "supported")} if expected else {}
        if expected:
            ranking[task, 1] = {
                "gold_count": len(expected),
                "top3_mask": sum(
                    1 << i for i, doc in enumerate(case["top3"]["rrf"]) if doc in expected
                ),
            }
    return {"industry.strict": strict, "industry.original.rrf": ranking}


def _bound(filename: str) -> bytes:
    path = REPO_ROOT / filename
    if path.is_symlink() or path.resolve() != path:
        raise Gap("fingerprint_mismatch")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != _LOCKS[filename]:
        raise Gap("fingerprint_mismatch")
    return raw


def _archive(suite: str) -> tuple[Row, set[str]]:
    archive = {name: _bound(name) for name in EVAL_BY_ID[suite].required_files}
    abstentions: set[str] = set()
    readings: Readings = {}
    # 题型由锁定协议决定，不能根据作答方是否实际拒答来分组。
    if suite == "agent-reliability":
        questions = json.loads(archive["eval/datasets/research-benchmark.v2.json"])["questions"]
        abstentions = {
            q["id"][:3]
            for q in questions
            if q["expected"]["outcome"] == "abstain" and not q["expected"].get("evidence_sets")
        }
        runs = json.loads(archive["eval/baselines/agent-reliability.v1.json"])["runs"]
        readings["reliability.208dbaa"] = {
            (r["task_id"], r["trial"]): {key: r[key] for key in ("calls", "failed_calls")}
            for r in runs["208dbaa"]
        }
    elif suite == "industry":
        questions = json.loads(archive["eval/datasets/industry.v1.json"])["questions"]
        gold = {q["id"]: {p["id"] for p in q["evidence"]} for q in questions}
        abstentions = {q["id"] for q in questions if q["type"] == "abstain" and not q["evidence"]}
        readings = _industry_readings(
            gold, json.loads(archive["eval/baselines/industry.v1.json"])["cases"]
        )
    elif suite == "rag-scifact":
        readings = _scifact_readings(json.loads(archive["eval/baselines/rag-scifact.json"]))

    # 历史脚本使用 eval/ 下的平级导入，避免将其搜索路径留给后续命令。
    original = sys.path.copy()
    try:
        sys.path.insert(0, str(REPO_ROOT / "eval"))
        history = importlib.import_module("historical_cases")
        return history.build_frozen(suite) | {"readings": readings}, abstentions
    finally:
        sys.path[:] = original


def _group(name: str, archive: Row, abstentions: set[str]) -> Group:
    ledger = archive["ledgers"][name]
    summary = archive["summaries"][name]
    run = ledger["run"]
    rows = [
        {k: row[k] for k in ("task_id", "attempt", "status", "failure") if k in row}
        for row in ledger["rows"]
    ]
    if "ndcg_by_task" in archive:
        scores = archive["ndcg_by_task"][name]
        for row in rows:
            row["measurements"] = {"ndcg_at_10": scores[row["task_id"]]}
    if name in archive["readings"]:
        for row in rows:
            row.setdefault("measurements", {}).update(
                archive["readings"][name][row["task_id"], row["attempt"]]
            )
    attempts = 3 if run["dataset"] == "agent-reliability-v1" else 1
    tasks = dict.fromkeys((r["task_id"] for r in rows), attempts)
    controls = {task: "no_evidence" for task in tasks if task in abstentions}
    expected = {"eight-by-three": 2, "abstracts": 16}.get(run["scope"], 0)
    require(len(controls) == expected)
    require(len(tasks) == summary["unique_cases"])
    require(len(rows) == summary["total_trials"] == summary["eligible"])
    return Group(
        dataset=run["dataset"],
        dataset_sha256=run["dataset_sha256"],
        version=run["version"],
        variant=name,
        source=run["source"],
        tasks=tasks,
        controls=controls,
        rows=rows,
        grading_source=summary["grading_source"],
        comparability_key=run["comparability_key"],
        scope=run["scope"],
    )


def frozen_refusal(suite: str, variant: str, task: str, attempt: int) -> Row:
    """从已哈希锁定的基线只读提取拒答所需的最小原始字段。"""
    if suite == "agent-reliability":
        require(variant in {"reliability.208dbaa", "reliability.c4ae3db"} and 1 <= attempt <= 3)
        version = variant.removeprefix("reliability.")
        raw = json.loads(_bound("eval/baselines/agent-reliability.v1.json"))
        row = next(
            r for r in raw["runs"][version] if r["task_id"] == task and r["trial"] == attempt
        )
        return {"forged": row["forged"], "refs": row["refs"], "refusal": int(row["refusal"])}
    require(suite == "industry" and variant == "industry.strict" and attempt == 1)
    raw = json.loads(_bound("eval/baselines/industry.v1.json"))
    row = next(r for r in raw["cases"] if r["id"] == task)
    return {"valid": int(row["valid"]), "refused": int(row["refused"]), "docs": len(row["docs"])}


def _project(suite: str, report: Row) -> list[Group]:
    require(digest(report) == _REPORTS[suite])
    try:
        archive, abstentions = _archive(suite)
    except FileNotFoundError as exc:
        raise Gap("missing_resource") from exc
    return [_group(name, archive, abstentions) for name in archive["ledgers"]]


ADAPTERS = {
    "rag-scifact": Adapter(partial(_project, "rag-scifact"), 8781, "frozen_replay"),
    "industry": Adapter(partial(_project, "industry"), 832, "frozen_replay"),
    "rag-transfer": Adapter(partial(_project, "rag-transfer"), 912, "frozen_replay"),
    "agent-reliability": Adapter(partial(_project, "agent-reliability"), 48, "frozen_replay"),
}
