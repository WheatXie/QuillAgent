"""冻结复算仅核对历史结果。原脚本的确定性输出只作绑定，逐题证据来自锁定快照。"""

import importlib
import sys
from functools import partial
from hashlib import sha256

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.catalog import EVAL_BY_ID, REPO_ROOT

# 对 stdout 经 JSON 解码再规范化，锁定全部字段与数值类型，不含计时或运行 ID。
_REPORTS = {
    "agent-reliability": "09bf65edf1229eaaa3015cc48c12a788d1806cb305d5553fa1856522d90257df",
}


# 独立锁定脚本登记的题库、协议和快照，避免只凭旧汇总还原明细。
_LOCKS = {
    "eval/datasets/research-benchmark.v2.json": "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1",
    "eval/baselines/agent-reliability.v1.json": "a92ea93ad77ca830e75c0a82b735ed1830a9f4c01250c786bc1ee56ba9cd6d41",
}


def _archive(suite: str) -> Row:
    for filename in EVAL_BY_ID[suite].required_files:
        path = REPO_ROOT / filename
        if path.is_symlink() or path.resolve() != path:
            raise Gap("fingerprint_mismatch")
        if sha256(path.read_bytes()).hexdigest() != _LOCKS[filename]:
            raise Gap("fingerprint_mismatch")

    # 历史脚本使用 eval/ 下的平级导入，避免将其搜索路径留给后续命令。
    original = sys.path.copy()
    try:
        sys.path.insert(0, str(REPO_ROOT / "eval"))
        history = importlib.import_module("historical_cases")
        return history.build_frozen(suite)
    finally:
        sys.path[:] = original


def _group(name: str, ledger: Row, summary: Row) -> Group:
    run = ledger["run"]
    rows = [
        {k: row[k] for k in ("task_id", "attempt", "status", "failure") if k in row}
        for row in ledger["rows"]
    ]
    attempts = 3 if run["dataset"] == "agent-reliability-v1" else 1
    tasks = dict.fromkeys((r["task_id"] for r in rows), attempts)
    require(len(tasks) == summary["unique_cases"])
    require(len(rows) == summary["total_trials"] == summary["eligible"])
    return Group(
        dataset=run["dataset"],
        dataset_sha256=run["dataset_sha256"],
        version=run["version"],
        variant=name,
        source=run["source"],
        tasks=tasks,
        rows=rows,
        grading_source=summary["grading_source"],
        comparability_key=run["comparability_key"],
        scope=run["scope"],
    )


def _project(suite: str, report: Row) -> list[Group]:
    require(digest(report) == _REPORTS[suite])
    try:
        archive = _archive(suite)
    except FileNotFoundError as exc:
        raise Gap("missing_resource") from exc
    return [
        _group(name, ledger, archive["summaries"][name])
        for name, ledger in archive["ledgers"].items()
    ]


ADAPTERS = {
    "agent-reliability": Adapter(partial(_project, "agent-reliability"), 48, "frozen_replay"),
}
