"""从研究流子进程管道提取封闭字段。原始输出、事件及任意标签均不落盘。"""

import json
import re
import sys
from hashlib import sha256
from typing import Any
from uuid import uuid4

from qa_lib.catalog import REPO_ROOT

# QA 从仓库外启动或由 pytest 脚本导入时，只有 scripts/ 在搜索路径。
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.case_ledger import SUCCESS, build_ledger, validate_ledger
from eval.goal_links import VERSION, validate_links
from eval.goal_observations import CHECKS, DIAGNOSIS_VERSION, diagnose, observe

type Row = dict[str, Any]
RUN = {
    "dataset": "research-goal.v1",
    "dataset_sha256": "89916f4bf6b08b9d744ffdbaad7ddc63f3dfd8e54bcfd7ddf5076d5dcaf4bddd",
    "scope": "development",
    "comparability_key": "note.v1",
    "unit": "trial",
    "environment": "offline",
    "source": "synthetic",
    "version": "research.v1",
    "variant": "scripted.v1",
}
HEADER = {
    "native_trace_version": VERSION,
    "diagnosis_version": DIAGNOSIS_VERSION,
    "schema_version": "research-goal.v1",
    "execution_source": "synthetic",
    "grading_source": "local_execution",
    "model": "scripted.v1",
    "billing_equivalent": False,
}
CONTROLS = {
    "changed": "stale_source",
    "insufficient": "unsupported_claim",
    "forged": "forged_citation",
}


def digest(value: object) -> str:
    """类型敏感的规范 JSON 摘要。"""
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def require(condition: bool) -> None:
    """拒绝不合约的报告，不拼接输入值。"""
    if not condition:
        raise ValueError("研究任务证据不符合登记约束")


def unique_fields(pairs: list[tuple[str, Any]]) -> Row:
    """拒绝重复字段。"""
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def validate_trials(ledger: Row) -> None:
    """除通用台账外再约束本套件的所有标签、序号与来源。"""
    validate_ledger(ledger)
    run_id = ledger["run"]["run_id"]
    require(bool(re.fullmatch("[0-9a-f]{32}", run_id)))
    require(ledger["run"] == RUN | {"run_id": run_id})
    rows = ledger["rows"]
    require(len(rows) == len(CHECKS) and {r["task_id"] for r in rows} == CHECKS.keys())
    ids = [r["trace_id"] for r in rows if r["trace_id"] is not None]
    require(len(set(ids)) == len(ids))
    for row in rows:
        require(
            row["attempt"] == 1 and row["ticket"] is None and row["paper_group_id"] == "alpha-beta"
        )
        require(row["negative_control"] is (row["task_id"] in CONTROLS))
        if row["trace_id"] is None:
            require(row["status"] == "missing_unknown")
        else:
            require(bool(re.fullmatch("[0-9a-f]{12}", row["trace_id"])))
        require(row["tokens"] is None and row["cost_usd"] is None)


def checked_case(case: Row, row: Row, observation: Row) -> Row:
    """从本次观察或已归档观察重建逐题登记字段。"""
    task = row["task_id"]
    checks = case["checks"]
    require(isinstance(checks, dict) and checks.keys() <= CHECKS[task] | {"execution"})
    require(all(type(value) is bool for value in checks.values()))
    keys = (
        "id",
        "trial_id",
        "trace_id",
        "native_runs",
        "native_sha256",
        "native_status",
        "negative_control",
        "defect_type",
        "passed",
        "terminal_confirmed",
        "facts",
        "diagnosis",
    )
    result = {k: case[k] for k in keys}
    require(result["id"] == task and result["defect_type"] == CONTROLS.get(task))
    require(all(result[k] == row[k] for k in ("trial_id", "trace_id")))
    require(result["negative_control"] is row["negative_control"])
    require(result["passed"] is (row["status"] in SUCCESS))
    require(result["terminal_confirmed"] is checks.get("terminal", False))
    require(digest(case["observation"]) == digest(observation))
    projected = result | {
        "checks": checks,
        "observation": observation,
        "observation_sha256": digest(observation),
    }

    verify_diagnosis(projected, row)
    return projected


def verify_diagnosis(case: Row, row: Row) -> Row:
    """由原生回执、结构化事实、检查及观察重建，供归档与门禁复算。"""
    require(case["observation_sha256"] == digest(case["observation"]))
    result = diagnose(case, RUN["dataset_sha256"])
    require(digest(result) == digest(case["diagnosis"]))
    require(result["task"] == row["status"])
    require(result.get("failure") == row.get("failure"))
    return result


def summarize(rows: list[Row]) -> Row:
    """按固定计划分开统计普通题与负控，不混合均值。"""
    passed = {r["task_id"] for r in rows if r["status"] in SUCCESS}
    return {
        "unique_cases": len(CHECKS),
        "total_trials": len(rows),
        "eligible": sum(r["status"] in (*SUCCESS, "failed", "abstained_wrong") for r in rows),
        "trials_total": len(CHECKS) - len(CONTROLS),
        "trials_passed": len(passed - CONTROLS.keys()),
        "negative_controls_total": len(CONTROLS),
        "negative_controls_caught": len(passed & CONTROLS.keys()),
        "all_checks_passed": len(passed) == len(CHECKS),
    }


def project_goal(raw: bytes) -> Row:
    """仅导出已校验台账、逐题检查、轨迹摘要和复算结果。"""
    data = json.loads(raw, object_pairs_hook=unique_fields)
    require(digest({k: data[k] for k in HEADER}) == digest(HEADER))
    ledger = data["ledger"]
    validate_trials(ledger)
    cases = [
        checked_case(c, r, observe(c)) for c, r in zip(data["cases"], ledger["rows"], strict=True)
    ]
    validate_links(cases)
    summary = summarize(ledger["rows"])
    require(digest(summary) == digest(data["summary"]))
    return HEADER | {"ledger": ledger, "cases": cases, "summary": summary}


def missing_goal(reason: str, *, run_id: str | None = None) -> Row:
    """没有可验证的逐题输出时，按计划占位，不虚构观测或失败。"""
    status = {"missing_prerequisite": "skipped", "launch_error": "not_run"}.get(
        reason, "missing_unknown"
    )
    rows = [
        {"task_id": task, "negative_control": task in CONTROLS, "attempt": 1, "status": status}
        for task in CHECKS
    ]
    ledger = build_ledger(
        RUN | {"run_id": uuid4().hex if run_id is None else run_id}, rows, len(rows)
    )
    return HEADER | {"ledger": ledger, "cases": [], "summary": summarize(rows), "reason": reason}
