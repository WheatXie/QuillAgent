"""全量预期核验。输入只能来自 read_attachments，输出仅取登记字段。"""

from collections import defaultdict

from qa_lib.attribution import HEADER, Row, digest, require
from qa_lib.case_projection import v1_measurements
from qa_lib.case_registry import ADAPTERS
from qa_lib.catalog import EVAL_BY_ID
from qa_lib.coverage_v1 import FROZEN, expected_groups

# isort: split
from eval.case_ledger import FAILURE, SUCCESS

_IDENTITY = (
    "dataset",
    "dataset_sha256",
    "scope",
    "version",
    "variant",
    "source",
    "comparability_key",
)


def _verify_group(plan: Row, group: Row) -> None:
    ledger = group["ledger"]
    run = ledger["run"]
    require(all(run[k] == plan[k] for k in _IDENTITY))
    require(run["unit"] == "trial" and run["environment"] == "offline")
    require(group["grading_source"] == plan["grading_source"])
    summary = group["summary"]
    for field in ("unique_cases", "total_trials", "eligible"):
        require(type(summary[field]) is int and summary[field] == plan[field])
    rows = ledger["rows"]
    require(len(rows) == ledger["total_trials"] == plan["total_trials"])
    require(_trial_digest(group) == plan["plan_sha256"])
    _check_denominators(plan, summary, rows)


def _trial_digest(group: Row) -> str:
    rows = group["ledger"]["rows"]
    controls = group["controls"]
    require(controls.keys() == {r["task_id"] for r in rows if r["negative_control"]})
    terms = []
    observations = {o["trial_id"]: o for o in group["observations"]}
    require(len(rows) == len(observations) == len(group["observations"]))
    for row in rows:
        obs = observations[row["trial_id"]]
        task = row["task_id"]
        require(row["negative_control"] is (task in controls))
        reason = obs["reason"]
        if reason is None:
            require(row["status"] in SUCCESS + FAILURE)
        else:
            require(row["status"] == "skipped")
        terms.append(
            (
                task,
                row["attempt"],
                row["paper_group_id"],
                controls.get(task),
                reason,
                v1_measurements(group["ledger"]["run"]["dataset"], obs["measurements"]),
            )
        )
    return digest(sorted(terms))


def _check_denominators(plan: Row, summary: Row, rows: list[Row]) -> None:
    if plan["dataset"] == "research-goal.v1":
        require(
            summary["negative_controls_total"] == plan["negative_controls"]
            and summary["trials_total"] == 5
        )
    else:
        for field, control in (("regular", False), ("negative_controls", True)):
            part = [r for r in rows if r["negative_control"] is control]
            require(summary[field]["total"] == len(part))
            require(
                summary[field]["eligible"] == sum(r["status"] in SUCCESS + FAILURE for r in part)
            )
        require(summary["unknown_judgment"] == plan["unknown_judgment"])


def _goal(detail: Row) -> Row:
    require(all(detail[k] == v for k, v in HEADER.items()))
    require(
        detail["native_trace_version"] == "goal-links.v1"
        and detail["diagnosis_version"] == "goal-diagnosis.v1"
    )
    controls = {c["id"]: c["defect_type"] for c in detail["cases"] if c["negative_control"]}
    observations = [
        {"trial_id": r["trial_id"], "reason": None, "measurements": {}}
        for r in detail["ledger"]["rows"]
    ]
    return {"groups": [detail | {"controls": controls, "observations": observations}]}


def _check_groups(plans: list[Row], detail: Row, errors: set[str]) -> list[Row]:
    expected = {(p["dataset"], p["variant"]) for p in plans}
    index: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for group in detail.get("groups", []):
        run = group["ledger"]["run"]
        key = run["dataset"], run["variant"]
        if key not in expected:
            errors.add("unexpected_group")
        index[key].append(group)
    result = []
    for plan in plans:
        found = index[plan["dataset"], plan["variant"]]
        matches = len(found) == 1
        if not matches:
            errors.add("duplicate_group" if found else "missing_group")
        else:
            try:
                _verify_group(plan, found[0])
            except (KeyError, TypeError, ValueError, AttributeError):
                matches = False
                errors.add("plan_mismatch")
        result.append(plan | {"matches": matches})
    return result


def _check_registration(name: str, plans: list[Row], summary: Row, step: Row, detail: Row) -> None:
    spec = EVAL_BY_ID[name]
    goal = name == "research-goal"
    require(step["kind"] == ("candidate_eval" if goal else "offline_eval"))
    require(
        step["baseline_id"] == spec.baseline_id
        and step["comparability_key"] == spec.comparability_key
    )
    coverage = summary["coverage"][name]
    require(coverage["status"] == step["status"] and step["status"] not in {"skipped", "not_run"})
    require(coverage["per_case_available"] is True and coverage["per_case_capable"] is True)
    require(coverage["reason"] is None)
    sources = {plan["source"] for plan in plans}
    graders = {plan["grading_source"] for plan in plans}
    require(
        coverage["execution_source"]
        == (next(iter(sources)) if len(sources) == 1 else "local_execution")
    )
    require(coverage["grading_source"] == (next(iter(graders)) if len(graders) == 1 else None))
    if not goal:
        require(
            detail["suite"] == name
            and type(detail["schema_version"]) is int
            and detail["schema_version"] == 1
        )
        require(detail["reason"] is None)
        if name == "agent-state":
            require(
                detail["history"] == {"baseline_id": "agent-state-v1", "reason": "aggregate_only"}
            )


def _selection(
    summary: Row, details: dict[str, Row], registered: dict[str, list[Row]], issues: set[str]
) -> Row:
    # 固定 v1 全套目录和归档可比键。新增版本须显式登记。
    if (
        registered.keys() != EVAL_BY_ID.keys()
        or registered.keys() != ADAPTERS.keys() | {"research-goal"}
        or digest({k: [s.baseline_id, s.comparability_key] for k, s in EVAL_BY_ID.items()})
        != "e95eda4ab6a27ea63666d422ab5bd0d7e01aa42bb0bd2405a7971825df23f5b0"
    ):
        issues.add("registry_mismatch")
    if type(summary.get("schema_version")) is not int or summary["schema_version"] != 1:
        issues.add("schema_mismatch")
    steps = {
        step["name"].removeprefix("eval:"): step
        for step in summary.get("steps", [])
        if step["name"].startswith("eval:")
    }
    if (details.keys() | steps.keys()) - registered.keys():
        issues.add("unexpected_suite")
    return steps


def _suite_groups(
    name: str, plans: list[Row], summary: Row, step: Row, detail: Row
) -> tuple[list[Row], set[str]]:
    errors: set[str] = set()
    try:
        if not detail.get("cases" if name == "research-goal" else "groups"):
            errors.add("missing_evidence")
        else:
            _check_registration(name, plans, summary, step, detail)
            if name == "research-goal":
                detail = _goal(detail)
            return _check_groups(plans, detail, errors), errors
    except (KeyError, TypeError, ValueError, AttributeError):
        errors.add("invalid_plan")
    return [plan | {"matches": False} for plan in plans], errors


def verify_coverage(summary: Row, details: dict[str, Row]) -> Row:
    """核验全部离线套件的预期覆盖。执行、质量和准入另判。"""
    suites: Row = {}
    issues = set()
    registered = expected_groups()
    steps = _selection(summary, details, registered, issues)
    complete = {True: not issues, False: not issues}
    for name, plans in registered.items():
        groups, errors = _suite_groups(
            name, plans, summary, steps.get(name, {}), details.get(name, {})
        )
        for group in groups:
            if not group["matches"] or "unexpected_group" in errors:
                complete[group["source"] == FROZEN] = False
        issues.update(errors)
        suites[name] = {
            "complete": not errors,
            "issues": sorted(errors),
            "groups": groups,
            "history": "aggregate_only" if name == "agent-state" else None,
        }
    return {
        "complete": not issues,
        "issues": sorted(issues),
        "suites": suites,
        "current_complete": complete[False],
        "frozen_complete": complete[True],
    }
