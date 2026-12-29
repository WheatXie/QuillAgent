"""当前动作与终态评分。负控另核对故障信号，不约束工具调用顺序。"""

import json
from hashlib import sha256

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.catalog import REPO_ROOT
from qa_lib.state_signals import check_control_signal, control_measurements

_DATA = "eval/datasets/state-trials.v1.json"
_SHA = "9ba7bd3b3d2fee15614959a298988bb7b0ddd052dc12dffff222f861c3a942b3"


_STAGES = {
    "tool": {
        "missing_required_action",
        "exceeded_action_count",
        "forbidden_action_triggered",
        "tool_output_missing",
        "tool_output_missing_token",
        "useless_duplicate_calls",
        "expected_duplicate_probe_not_seen",
    },
    "tool_arguments": {"argument_check_missing_call", "argument_mismatch"},
    "approval": {"approval_count_mismatch", "approval_tools_mismatch"},
    "budget": {"steps_exceeded"},
    "terminal": {"missing_stall_warning", "missing_forced_final"},
    "write": {
        "leftover_temp_note_files",
        "note_files_mismatch",
        "note_missing",
        "note_content_mutated",
        "note_missing_text",
        "unexpected_file_exists",
        "db_active_files_mutated",
    },
    "citation": {
        "registry_count_mismatch",
        "registry_too_small",
        "registry_unexpected_id",
        "forged_citations_mismatch",
    },
    "permission": {
        "tool_output_leaked_token",
        "registry_disallowed_files",
        "registry_leaked_file",
        "refs_disallowed_files",
        "answer_leaked_text",
    },
    "locator": {"locatable_refs_mismatch", "locatable_refs_too_few", "unlocatable_refs_mismatch"},
    "answer": {"answer_mismatch", "answer_missing_text"},
}
_CODES = {code: stage for stage, codes in _STAGES.items() for code in codes}


def _stage(case: Row) -> str:
    # 先看实际违规的轨迹维度。维度内部多类信号没有可靠先后，不猜最早原因。
    violations = case["trajectory"]["violations"] or case["outcome"]["violations"]
    stages = {_CODES.get(v.partition(":")[0].partition("(")[0], "other") for v in violations}
    return stages.pop() if len(stages) == 1 else "other"


def _verdict(part: Row) -> bool:
    violations = part["violations"]
    require(isinstance(violations, list) and all(isinstance(v, str) for v in violations))
    require(part["passed"] is (not violations))
    return part["passed"]


def _row(case: Row, spec: Row) -> Row:
    control = "defect_type" in spec
    require(case["negative_control"] is control and case["expected_grade_pass"] is (not control))
    require(case["kind"] == ("negative_control" if control else "trial"))
    trajectory, outcome = _verdict(case["trajectory"]), _verdict(case["outcome"])
    passed = trajectory and outcome
    require(case["grade_passed"] is passed)
    if control:
        require(case["defect_type"] == spec["defect_type"])
        readings = control_measurements(case["trajectory"], case["outcome"], spec["base_outcome"])
        passed = check_control_signal(spec["id"], spec["defect_type"], readings) is True
        if passed:
            require(case["base_trial_id"] == spec["base_trial_id"])
            require(trajectory is spec["expected_trajectory_pass"])
            require(outcome is spec["expected_outcome_pass"])
    else:
        readings = {"trajectory": int(trajectory), "outcome": int(outcome)}
        trace = case["trajectory"]
        if spec["category"] != "loop_guard" and "duplicate_details" in trace:
            count = trace["useless_duplicate_calls"]
            require(type(count) is int and isinstance(trace["duplicate_details"], list))
            require(count == len(trace["duplicate_details"]) <= len(trace["tool_calls"]))
            readings["duplicates"] = count
    require(case["passed"] is passed)
    row: Row = {
        "task_id": spec["id"],
        "status": "passed" if passed else "failed",
        "measurements": readings,
    }
    if passed and spec.get("outcome_spec", {}).get("answer_equals") in {
        "NO_EVIDENCE_REPLY",
        "UNVERIFIED_REPLY",
    }:
        row["status"] = "abstained_correct"
    if not passed:
        stage = "grading" if control else _stage(case)
        row["failure"] = {
            "earliest_stage": stage,
            "evidence_sha256": digest(case),
            "unknown_items": ["grading"] if stage == "other" else [],
        }
    return row


def _registered_row(cases: Row, spec: Row) -> Row:
    task = spec["id"]
    if task not in cases:
        return {"task_id": task, "status": "missing_unknown", "reason": "missing_result"}
    try:
        return _row(cases[task], spec)
    except (KeyError, TypeError, ValueError):
        return {"task_id": task, "status": "missing_unknown", "reason": "invalid_result"}


def _state(report: Row) -> list[Group]:
    raw = (REPO_ROOT / _DATA).read_bytes()
    if sha256(raw).hexdigest() != _SHA:
        raise Gap("fingerprint_mismatch")
    data = json.loads(raw)
    require(report["schema_version"] == data["schema_version"] and report["dataset"] == _DATA)
    require(report["execution_mode"] == "offline_scripted_model")
    specs = {s["id"]: s for s in data["trials"]}
    for control in data["negative_controls"]:
        base = specs[control["base_trial_id"]]
        specs[control["id"]] = control | {"base_outcome": base["outcome_spec"]}
    controls = {s["id"]: s["defect_type"] for s in data["negative_controls"]}
    cases = report["cases"]
    require(isinstance(cases, list) and len(cases) <= len(specs))
    if not cases:
        raise Gap("no_details")
    by_id = {case["id"]: case for case in cases}
    require(len(by_id) == len(cases) and by_id.keys() <= specs.keys())
    rows = [_registered_row(by_id, spec) for spec in specs.values()]
    require(any(r["status"] != "missing_unknown" for r in rows))
    return [
        Group(
            "state-trials.v1",
            _SHA,
            "v1",
            "scripted.v1",
            "synthetic",
            dict.fromkeys(specs, 1),
            rows,
            controls,
        )
    ]


ADAPTERS = {"agent-state": Adapter(_state, 15, "synthetic")}
