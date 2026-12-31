"""当前动作与终态评分。负控另核对故障信号，不约束工具调用顺序。"""

import json
from hashlib import sha256

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row, project_group
from qa_lib.catalog import REPO_ROOT
from qa_lib.metric_types import Reading
from qa_lib.metrics_operations import recompute
from qa_lib.state_signals import check_control_signal, control_measurements

_DATA = "eval/datasets/state-trials.v1.json"
_SHA = "9ba7bd3b3d2fee15614959a298988bb7b0ddd052dc12dffff222f861c3a942b3"
_TRIALS, _CONTROLS = 11, 4
_DENOMS: dict[str, int | None] = {
    "state": _TRIALS,
    "trajectory": _TRIALS,
    "outcome": _TRIALS,
    "caught": _CONTROLS,
    "duplicates": None,
}
_ABSTAIN = {"NO_EVIDENCE_REPLY", "UNVERIFIED_REPLY"}
_CODES = {
    code: stage
    for stage, codes in {
        "tool": (
            "missing_required_action exceeded_action_count forbidden_action_triggered "
            "tool_output_missing tool_output_missing_token useless_duplicate_calls "
            "expected_duplicate_probe_not_seen"
        ),
        "tool_arguments": "argument_check_missing_call argument_mismatch",
        "approval": "approval_count_mismatch approval_tools_mismatch",
        "budget": "steps_exceeded",
        "terminal": "missing_stall_warning missing_forced_final",
        "write": (
            "leftover_temp_note_files note_files_mismatch note_missing "
            "note_content_mutated note_missing_text unexpected_file_exists "
            "db_active_files_mutated"
        ),
        "citation": (
            "registry_count_mismatch registry_too_small registry_unexpected_id "
            "forged_citations_mismatch"
        ),
        "permission": (
            "tool_output_leaked_token registry_disallowed_files registry_leaked_file "
            "refs_disallowed_files answer_leaked_text"
        ),
        "locator": "locatable_refs_mismatch locatable_refs_too_few unlocatable_refs_mismatch",
        "answer": "answer_mismatch answer_missing_text",
    }.items()
    for code in codes.split()
}


def _code(violation: str) -> str:
    return violation.partition(":")[0].partition("(")[0]


def _stage(case: Row) -> str:
    # 先看实际违规的轨迹维度。维度内部多类信号没有可靠先后，不猜最早原因。
    violations = case["trajectory"]["violations"] or case["outcome"]["violations"]
    stages = {_CODES.get(_code(v), "other") for v in violations}
    return stages.pop() if len(stages) == 1 else "other"


def _verdict(part: Row) -> bool:
    violations = part["violations"]
    require(isinstance(violations, list) and all(isinstance(v, str) for v in violations))
    require(part["passed"] is (not violations))
    return part["passed"]


def _count_duplicates(calls: list[Row]) -> int:
    seen: set[tuple[str, str]] = set()
    count = 0
    for item in calls:
        require(isinstance(item, dict))
        if item.get("error") == "batch_too_wide":
            continue
        name, args = item.get("name"), item.get("arguments")
        if isinstance(name, str):
            require(args is None or isinstance(args, dict))
            encoded = json.dumps(args or {}, sort_keys=True, ensure_ascii=False, allow_nan=False)
            key = (name, encoded)
            count += key in seen
            seen.add(key)
        else:
            require(isinstance(name, str))
    return count


def _check_duplicates(trace: Row, *, strict: bool = False) -> tuple[int, int]:
    calls, details, dups = (
        trace["tool_calls"],
        trace["duplicate_details"],
        trace["useless_duplicate_calls"],
    )
    require(isinstance(calls, list) and isinstance(details, list) and type(dups) is int)
    require(dups == len(details) <= len(calls) and (dups == 0 or dups < len(calls)))
    if strict:
        call_count = trace["tool_call_count"]
        require(type(call_count) is int and call_count == len(calls))
        require(all(isinstance(item, dict) for item in details))
        require(dups == _count_duplicates(calls))
    return len(calls), dups


def _control_outcome(case: Row, spec: Row, trajectory: bool, outcome: bool) -> tuple[bool, Row]:
    require(case["defect_type"] == spec["defect_type"])
    readings = control_measurements(case["trajectory"], case["outcome"], spec["base_outcome"])
    passed = check_control_signal(spec["id"], spec["defect_type"], readings) is True
    if passed:
        require(
            case["base_trial_id"] == spec["base_trial_id"]
            and trajectory is spec["expected_trajectory_pass"]
            and outcome is spec["expected_outcome_pass"]
        )
    return passed, readings


def _row(case: Row, spec: Row) -> Row:
    control = "defect_type" in spec
    require(
        case["negative_control"] is control
        and case["expected_grade_pass"] is (not control)
        and case["kind"] == ("negative_control" if control else "trial")
    )
    trajectory, outcome = _verdict(case["trajectory"]), _verdict(case["outcome"])
    passed = trajectory and outcome
    require(case["grade_passed"] is passed)
    if control:
        passed, readings = _control_outcome(case, spec, trajectory, outcome)
    else:
        readings = {"trajectory": int(trajectory), "outcome": int(outcome)}
        trace = case["trajectory"]
        if spec["category"] != "loop_guard" and "duplicate_details" in trace:
            _, readings["duplicates"] = _check_duplicates(trace)
    require(case["passed"] is passed)
    if not passed:
        stage = "grading" if control else _stage(case)
        return {
            "task_id": spec["id"],
            "status": "failed",
            "measurements": readings,
            "failure": {
                "earliest_stage": stage,
                "evidence_sha256": digest(case),
                "unknown_items": ["grading"] if stage == "other" else [],
            },
        }
    abstained = spec.get("outcome_spec", {}).get("answer_equals") in _ABSTAIN
    return {
        "task_id": spec["id"],
        "status": "abstained_correct" if abstained else "passed",
        "measurements": readings,
    }


def _registered_row(cases: dict[str, Row], spec: Row) -> Row:
    task = spec["id"]
    if task not in cases:
        return {"task_id": task, "status": "missing_unknown", "reason": "missing_result"}
    try:
        return _row(cases[task], spec)
    except (KeyError, TypeError, ValueError):
        return {"task_id": task, "status": "missing_unknown", "reason": "invalid_result"}


def _load_data() -> tuple[Row, dict[str, Row], dict[str, str]]:
    raw = (REPO_ROOT / _DATA).read_bytes()
    if sha256(raw).hexdigest() != _SHA:
        raise Gap("fingerprint_mismatch")
    data = json.loads(raw)
    specs = {s["id"]: s for s in data["trials"]}
    controls = {s["id"]: s["defect_type"] for s in data["negative_controls"]}
    for control in data["negative_controls"]:
        base = specs[control["base_trial_id"]]
        specs[control["id"]] = control | {"base_outcome": base["outcome_spec"]}
    return data, specs, controls


def _parse_report(report: Row) -> tuple[Group, dict[str, Row], dict[str, Row]]:
    data, specs, controls = _load_data()
    require(
        isinstance(report, dict)
        and type(report.get("schema_version")) is type(data["schema_version"])
        and report.get("schema_version") == data["schema_version"]
        and report.get("dataset") == _DATA
        and report.get("execution_mode") == "offline_scripted_model"
        and "cases" in report
    )
    cases = report["cases"]
    require(isinstance(cases, list) and len(cases) <= len(specs))
    if not cases:
        raise Gap("no_details")
    require(all(isinstance(c, dict) and isinstance(c.get("id"), str) for c in cases))
    by_id = {case["id"]: case for case in cases}
    require(len(by_id) == len(cases) and by_id.keys() <= specs.keys())
    rows = [_registered_row(by_id, spec) for spec in specs.values()]
    require(any(r["status"] != "missing_unknown" for r in rows))
    group = Group(
        "state-trials.v1",
        _SHA,
        "v1",
        "scripted.v1",
        "synthetic",
        dict.fromkeys(specs, 1),
        rows,
        controls,
    )
    return group, specs, by_id


def _state(report: Row) -> list[Group]:
    return [_parse_report(report)[0]]


def _complete_totals(by_id: dict[str, Row], specs: dict[str, Row]) -> tuple[int, int]:
    require(len(by_id) == len(specs))
    total_calls = total_dups = 0
    for task_id, spec in specs.items():
        case = by_id[task_id]
        control = "defect_type" in spec
        require(case.get("category") == ("negative_control" if control else spec["category"]))
        if control:
            require(case.get("base_trial_id") == spec["base_trial_id"])
            continue
        trace = case["trajectory"]
        calls, dups = _check_duplicates(trace, strict=True)
        if spec["category"] != "loop_guard":
            has_dup = any(_code(v) == "useless_duplicate_calls" for v in trace["violations"])
            require(bool(dups) is has_dup)
        total_calls += calls
        total_dups += dups
    return total_calls, total_dups


def _recompute_complete(group: Group) -> dict[str, Reading]:
    projected = project_group(group)
    ledger = projected["ledger"]
    counts = ledger["counts"]
    require(counts["missing_unknown"] == counts["not_run"] == counts["skipped"] == 0)
    stats = projected["summary"]
    require(stats["regular"]["total"] == stats["regular"]["eligible"] == _TRIALS)
    require(
        stats["negative_controls"]["total"] == stats["negative_controls"]["eligible"] == _CONTROLS
    )
    run = ledger["run"]
    observations = {obs["trial_id"]: obs for obs in projected["observations"]}
    controls = projected["controls"]
    rows = [
        row
        | observations[row["trial_id"]]
        | {"control": controls.get(row["task_id"]), "source": run["source"]}
        for row in ledger["rows"]
    ]
    readings = recompute("agent-state", {(run["dataset"], run["variant"]): rows})
    require(
        readings.keys() == _DENOMS.keys()
        and all(readings[k].denominator == d for k, d in _DENOMS.items())
    )
    return readings


def _check_summary(
    summary: Row, readings: dict[str, Reading], total_calls: int, total_dups: int
) -> None:
    passed, caught = readings["state"].value, readings["caught"].value
    ints = {
        "trials_total": _TRIALS,
        "trials_passed": passed,
        "trials_trajectory_passed": readings["trajectory"].value,
        "trials_outcome_passed": readings["outcome"].value,
        "negative_controls_total": _CONTROLS,
        "negative_controls_caught": caught,
        "trial_tool_calls_total": total_calls,
        "trial_useless_duplicates_total": total_dups,
        "trial_unexpected_duplicates": readings["duplicates"].value,
    }
    rates = {
        "trials_pass_rate": round(passed / _TRIALS, 4),
        "negative_controls_catch_rate": round(caught / _CONTROLS, 4),
    }
    require(
        isinstance(summary, dict)
        and summary.keys() == ints.keys() | rates.keys() | {"all_checks_passed"}
    )
    require(all(type(summary[k]) is int and summary[k] == v for k, v in ints.items()))
    require(all(type(summary[k]) in (int, float) and summary[k] == v for k, v in rates.items()))
    require(summary["all_checks_passed"] is (passed == _TRIALS and caught == _CONTROLS))


def verified_state_metrics(report: Row) -> dict[str, Reading]:
    """核验完整且自洽的 state-trials.v1 报告，允许真实失败但拒绝残缺与矛盾。"""
    require(isinstance(report, dict) and isinstance(report.get("summary"), dict))
    group, specs, by_id = _parse_report(report)
    readings = _recompute_complete(group)
    total_calls, total_dups = _complete_totals(by_id, specs)
    _check_summary(report["summary"], readings, total_calls, total_dups)
    return readings


ADAPTERS = {"agent-state": Adapter(_state, _TRIALS + _CONTROLS, "synthetic")}
