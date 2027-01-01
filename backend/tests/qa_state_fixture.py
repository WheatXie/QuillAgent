"""核对动态路由下的真实失败包，避免把其他准备错误当成预期拒绝。"""

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from qa_lib.runner import SelectionRequest, build_plan, execute_plan

BLOCKED_NOTES = {"write_note_conflict_preserved", "write_note_path_traversal"}
EXPECTED_STATE_METRICS = {
    "state": (9, 11),
    "trajectory": (9, 11),
    "outcome": (10, 11),
    "caught": (4, 4),
    "duplicates": (0, None),
}


def assert_state_rejections(code: int, report: dict[str, Any]) -> None:
    """只允许两条缺写入意图的常规题失败，执行与真实 5 项退化指标须完整采集。"""
    assert code == 0 and report["status"] == "passed"
    state, *others = report["steps"]
    assert state["name"] == "eval:agent-state" and state["status"] == "passed"
    assert state["exit_code"] == 0
    assert state["diagnostics"]["category"] == "ok"
    metrics = {m["key"]: (m["value"], m["denominator"]) for m in state["metrics"]}
    assert metrics == EXPECTED_STATE_METRICS
    assert all(step["status"] == "passed" for step in others)
    path = Path(report["report_dir"]) / state["case_summary"]["path"]
    (group,) = json.loads(path.read_bytes())["groups"]
    summary = group["summary"]
    assert summary["regular"]["passed"] == 9 and summary["regular"]["total"] == 11
    assert summary["negative_controls"]["passed"] == summary["negative_controls"]["total"] == 4
    failed = [row for row in group["ledger"]["rows"] if row["status"] == "failed"]
    assert {row["task_id"] for row in failed} == BLOCKED_NOTES
    assert all(row["failure"]["category"] == "UNKNOWN_PENDING" for row in failed)


def passing_package(out_root: Path) -> Path:
    """冻结回放提供可复算的归档指标，研究目标提供候选门禁。"""
    plan = build_plan(SelectionRequest(evals=("agent-reliability", "research-goal")))
    code, summary = execute_plan(plan, out_root=out_root)
    assert code == 0
    assert summary["steps"][0]["metrics"]
    return Path(summary["summary_json"])
