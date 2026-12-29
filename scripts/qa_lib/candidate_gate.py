"""仅限 research-goal.v1 的合成候选门禁。独立于冻结归档的 compare。"""

from typing import Any

from qa_lib.attribution import (
    CHECKS,
    CONTROLS,
    HEADER,
    RUN,
    Row,
    digest,
    require,
    summarize,
    validate_links,
    validate_trials,
    verify_diagnosis,
)
from qa_lib.catalog import RESEARCH_GOAL
from qa_lib.coverage import inventory
from qa_lib.goal_observations import ACTIONS, NOTE_HASHES, verified, verified_native

_METRICS = {
    "trials_passed": {"unit": "trial", "denominator": 5, "minimum": 5, "tolerance": 0},
    "negative_controls_caught": {"unit": "trial", "denominator": 3, "minimum": 3, "tolerance": 0},
}
PROTOCOL = {
    "expected_metrics": _METRICS,
    "protocol_sha256": digest(
        [
            RUN,
            HEADER,
            CONTROLS,
            {k: sorted(v) for k, v in CHECKS.items()},
            ACTIONS,
            NOTE_HASHES,
            _METRICS,
        ]
    ),
    "config_sha256": digest(["-B", RESEARCH_GOAL.script, *RESEARCH_GOAL.args]),
}
_ERRORS = (KeyError, TypeError, ValueError, AttributeError, RecursionError, OverflowError)


def _selected(summary: Row) -> Row:
    steps = [
        s
        for s in summary["steps"]
        if s["kind"] == "candidate_eval" or s["name"] == "eval:research-goal"
    ]
    require(len(steps) == 1)
    step = steps[0]
    require(step["name"] == "eval:research-goal" and step["kind"] == "candidate_eval")
    return step


def _run_ok(summary: Row) -> bool:
    try:
        require(bool(summary["steps"]))
        counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
        for step in summary["steps"]:
            require(
                step["status"] == "passed"
                and type(step["exit_code"]) is int
                and step["exit_code"] == 0
            )
            require(not step["missing_prerequisites"] and step["error"] is None)
            require(
                step["diagnostics"]["category"] == "ok"
                and step["diagnostics"]["stage"] == "complete"
            )
            n = step["counts"]["passed"]
            require(type(n) is int and n > 0 and (step["kind"] != "candidate_eval" or n == 1))
            require(digest(step["counts"]) == digest(dict.fromkeys(counts, 0) | {"passed": n}))
            counts["passed"] += n
        return summary["status"] == "passed" and digest(counts) == digest(summary["totals"])
    except _ERRORS:
        return False


def _trial_status(goal: Row, task: str, diagnoses: Row) -> str:
    try:
        (row,) = (r for r in goal["ledger"]["rows"] if r["task_id"] == task)
        if "native_trace_version" not in goal or not goal["cases"]:
            return "missing"
        (case,) = (c for c in goal["cases"] if c["id"] == task)
        require(
            case["negative_control"] is (task in CONTROLS)
            and row["negative_control"] is case["negative_control"]
        )
        require(
            case.keys()
            == {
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
                "checks",
                "facts",
                "diagnosis",
                "observation",
                "observation_sha256",
            }
        )
        require(case["defect_type"] == CONTROLS.get(task))
        require(row["attempt"] == 1 and all(case[k] == row[k] for k in ("trial_id", "trace_id")))
        validate_links([case])
        if row["status"] in {"missing_unknown", "failed"}:
            diagnoses[task] = verify_diagnosis(case, row)
            return "missing" if row["status"] == "missing_unknown" else "missed"
        require(case["checks"].keys() == CHECKS[task])
        expected = "abstained_correct" if task == "insufficient" else "passed"
        if (
            row["status"] != expected
            or case["passed"] is not True
            or case["terminal_confirmed"] is not True
            or not all(v is True for v in case["checks"].values())
        ):
            return "missed"
        require(verified(task, case["observation"]))
        require(verified_native(case))
        diagnoses[task] = verify_diagnosis(case, row)
    except _ERRORS:
        return "invalid"
    return "caught" if task in CONTROLS else "passed"


def _quality(summary: Row, step: Row, goal: Row) -> list[str]:
    failures = []
    if "diagnosis_version" not in goal:
        failures.append("legacy_diagnosis_unavailable")
    if (
        "native_trace_version" not in goal
        and goal.get("schema_version") == HEADER["schema_version"]
    ):
        failures.append("legacy_native_evidence_unavailable")
    if (
        digest(step.get("registry")) != digest(PROTOCOL)
        or step.get("comparability_key") != RUN["comparability_key"]
    ):
        failures.append("protocol_or_config_mismatch")
    try:
        require(step["metrics"] == [] and step["baseline_id"] is None)
        require(goal.keys() == HEADER.keys() | {"ledger", "cases", "summary"})
        require(digest(inventory(summary["steps"])) == digest(summary["coverage"]))
        require(digest({k: goal[k] for k in HEADER}) == digest(HEADER))
        require(len(goal["cases"]) == len(CHECKS))
        validate_trials(goal["ledger"])
        validate_links(goal["cases"])
        actual = summarize(goal["ledger"]["rows"])
        require(digest(actual) == digest(goal["summary"]))
        require(actual["eligible"] == len(CHECKS))
        for key, metric in _METRICS.items():
            if actual[key] < metric["minimum"] - metric["tolerance"]:
                failures.append(key)
    except _ERRORS:
        failures.append("invalid_or_incomplete_evidence")
    return failures


def candidate_gate(summary: dict[str, Any]) -> Row:
    """忽略已有结论，基于预登记目标重算，任何异常仅返回固定原因。"""
    run = [] if _run_ok(summary) else ["execution_incomplete"]
    goal = {}
    try:
        step = _selected(summary)
        goal = step["attribution"]
        quality = _quality(summary, step, goal)
    except _ERRORS:
        quality = ["missing_or_invalid_candidate"]
    diagnoses: Row = {}
    statuses = {task: _trial_status(goal, task, diagnoses) for task in CHECKS}
    quality.extend(
        f"{task}.{state}" for task, state in statuses.items() if state not in ("caught", "passed")
    )
    return {
        "intent": "candidate_admission",
        "scope": "research-goal.v1",
        "candidate_passed": not run and not quality,
        "product_eligible": False,
        "run_failures": run,
        "quality_failures": quality,
        "diagnoses": diagnoses,
        "controls": {k: {"defect_type": v, "status": statuses[k]} for k, v in CONTROLS.items()},
    }


def format_gate(gate: Row) -> str:
    """执行、质量、负控与产品边界逐项展示。"""
    verdict = "通过" if gate["candidate_passed"] else "拒绝"
    lines = [
        f"研究目标候选门禁：{verdict}（仅限合成脚本，不授予产品上线资格）",
        "执行问题：" + "、".join(gate["run_failures"] or ["无"]),
        "质量与证据问题：" + "、".join(gate["quality_failures"] or ["无"]),
    ]
    lines.extend(
        f"- {task} · {row['defect_type']} · {row['status']}"
        for task, row in gate["controls"].items()
    )
    return "\n".join(lines)
