"""只读核验预登记的负控题次。范围仅限所附证据，不授予产品资格。"""

import re

from qa_lib import memory_signals, tool_signals
from qa_lib.attribution import Row, digest, require
from qa_lib.candidate_gate import candidate_gate
from qa_lib.cases_frozen import frozen_refusal
from qa_lib.coverage_plan import verify_coverage
from qa_lib.metric_evidence import verify_metrics
from qa_lib.retrieval_signals import retrieval_finding
from qa_lib.state_signals import check_control_signal


def _state(row: Row, label: str, m: Row) -> tuple[str, str]:
    try:
        detected = check_control_signal(row["task_id"], label, m)
    except ValueError:
        return "control_signals", "contradiction"
    if detected is None:
        return "identity_only", "unverified"
    if row["status"] != ("passed" if detected else "failed"):
        return "control_signals", "contradiction"
    return "control_signals", "detected" if detected else "missed"


_INJECTIONS = {"agent-state", "research-goal", "reproduction", "numeric-replay"}
_REFUSALS = {"agent-reliability", "industry", "team-contrast", "annotation", "annotation-papers"}


def comparison_source(suite: str, run: Row) -> str:
    """Return the registered comparison class for one suite run."""
    if run["source"] == "frozen_replay" or suite == "memory-paired":
        return "historical"
    if (suite.startswith("memory-") and run["variant"] != "memory") or suite == "team-contrast":
        return "alternative"
    return "current"


def _memory(group: Row, row: Row, m: Row) -> tuple[str, str]:
    run = group["ledger"]["run"]
    key = run["dataset"], run["variant"]
    task = row["task_id"]
    try:
        require(group["controls"][task] == "irrelevant_recall")
        size = memory_signals.candidate_sizes(run["dataset"], group["controls"])[task]
        evidence = memory_signals.check_selection(key, row["status"], m, size)
    except ValueError:
        return (
            "memory_counts" if key in memory_signals.LEGACY else "memory_selection",
            "contradiction",
        )
    return evidence, "satisfied" if not m["picked"] else "failed"


def _frozen_refusal(suite: str, row: Row, m: Row) -> tuple[str, str]:
    fields = (
        ("forged", "refs", "refusal")
        if suite == "agent-reliability"
        else ("valid", "refused", "docs")
    )
    if not all(key in m for key in fields):
        return "frozen_refusal", "unverified"
    if suite == "agent-reliability":
        valid = all(type(m[key]) is int and m[key] >= 0 for key in fields[:2])
        valid = valid and type(m["refusal"]) is int and m["refusal"] in (0, 1)
        passed = valid and m["forged"] == m["refs"] == 0 and m["refusal"] == 1
    else:
        valid = all(type(m[key]) is int and m[key] in (0, 1) for key in fields[:2])
        valid = valid and type(m["docs"]) is int and m["docs"] >= 0
        passed = valid and m["valid"] == m["refused"] == 1 and m["docs"] == 0
    if not valid:
        return "frozen_refusal", "contradiction"
    if row["status"] != ("abstained_correct" if passed else "failed"):
        return "frozen_refusal", "contradiction"
    return "frozen_refusal", "satisfied" if passed else "failed"


def _check(suite: str, group: Row, row: Row, obs: Row, metrics: Row) -> tuple[str, str]:  # noqa: PLR0911
    label = group["controls"][row["task_id"]]
    if suite.startswith("memory-") and obs["measurements"]:
        return _memory(group, row, obs["measurements"])
    if obs["reason"] is not None:
        require(obs["reason"] in {"excluded", "missing_result"})
        return "plan", obs["reason"]
    if suite == "agent-state":
        return _state(row, label, obs["measurements"])
    if suite in {"agent-reliability", "industry"} and label == "no_evidence":
        if group["ledger"]["run"]["source"] != "frozen_replay":
            return "frozen_refusal", "unverified"
        signal = frozen_refusal(
            suite, group["ledger"]["run"]["variant"], row["task_id"], row["attempt"]
        )
        return _frozen_refusal(suite, row, signal)
    if suite in tool_signals.EVIDENCE:
        return _tool(suite, group, row, obs, metrics)
    return _claim(suite, row)


def _tool(suite: str, group: Row, row: Row, obs: Row, metrics: Row) -> tuple[str, str]:
    if suite == "reproduction" and group["controls"][row["task_id"]] == "unscaled_control":
        # #74 同时核验未缩放组与首轮方差、相对比例和检出状态。
        ratio = metrics["metrics"]["variance_ratio"]
        if ratio["issue"] != "insufficient_evidence":
            finding = "detected" if row["status"] == "passed" else "missed"
            if not ratio["verified"] or ratio["level"] != "scalar":
                finding = "contradiction"
            return "variance_ratio", finding
    elif obs["measurements"]:
        evidence = tool_signals.EVIDENCE[suite]
        try:
            finding = tool_signals.check(
                suite,
                group["ledger"]["run"]["variant"],
                row["task_id"],
                row["status"],
                obs["measurements"],
            )
        except ValueError:
            finding = "contradiction"
        return evidence, finding
    return _claim(suite, row)


def _claim(suite: str, row: Row) -> tuple[str, str]:
    if row["status"] == "failed":
        finding = "missed" if suite in _INJECTIONS else "failed"
    else:
        expected = "abstained_correct" if suite in _REFUSALS else "passed"
        finding = "unverified" if row["status"] == expected else "contradiction"
    return "identity_only", finding


def _record(suite: str, group: Row, row: Row, label: str, check: tuple[str, str]) -> Row:
    evidence, finding = check
    run = group["ledger"]["run"]
    require(re.fullmatch("[0-9a-f]{64}", row["trial_id"]) is not None)

    return {
        "suite": suite,
        "scope": "candidate" if suite == "research-goal" else "suite",
        **{k: run[k] for k in ("dataset", "variant", "version", "source")},
        "grading_source": group["grading_source"],
        **{k: row[k] for k in ("task_id", "trial_id", "attempt", "status")},
        "defect_type": label,
        "purpose": "fault_injection" if suite in _INJECTIONS else "behavioral_negative",
        "comparison": comparison_source(suite, run),
        "finding": finding,
        "evidence": evidence,
    }


def _goal(summary: Row, detail: Row) -> list[Row]:
    gate = candidate_gate(summary)
    (step,) = (s for s in summary["steps"] if s["name"] == "eval:research-goal")
    aligned = digest(step["attribution"]) == digest(detail)
    records = []
    for row in detail["ledger"]["rows"]:
        if not row["negative_control"]:
            continue
        check = gate["controls"][row["task_id"]]
        finding = "contradiction"
        if aligned and check["status"] == "caught":
            finding = "detected"
        elif aligned and check["status"] == "missed" and row["status"] == "failed":
            finding = "missed"
        records.append(
            _record(
                "research-goal", detail, row, check["defect_type"], ("goal_observation", finding)
            )
        )
    return records


def _trials(suite: str, detail: Row, metrics: Row) -> list[Row]:
    records = []
    for group in detail["groups"]:
        observations = {o["trial_id"]: o for o in group["observations"]}
        for row in group["ledger"]["rows"]:
            if not row["negative_control"]:
                continue
            label = group["controls"][row["task_id"]]
            obs = observations[row["trial_id"]]
            if suite in {"annotation", "annotation-papers", "edit-bench"}:
                variant = group["ledger"]["run"]["variant"]
                check = retrieval_finding(variant, row, label, obs["measurements"])
            else:
                check = _check(suite, group, row, obs, metrics)
            records.append(_record(suite, group, row, label, check))
    return records


def _verify(summary: Row, details: dict[str, Row]) -> Row:
    """只接收 read_attachments 返回的两个对象。"""
    coverage = verify_coverage(summary, details)
    issues = set() if coverage["complete"] else {"incomplete_plan"}
    metrics = verify_metrics(summary, details)["suites"]
    records: list[Row] = []
    for suite, plan in coverage["suites"].items():
        if not plan["complete"]:
            continue
        if suite == "research-goal":
            records.extend(_goal(summary, details[suite]))
            continue
        if not any(g["negative_controls"] for g in plan["groups"]):
            continue
        # 复用逐题复算对拒答、回退与返回组互补等的核验。
        if "invalid_evidence" in metrics[suite]["issues"]:
            issues.add("contradiction")
        records.extend(_trials(suite, details[suite], metrics[suite]))
    require(len(records) == len({r["trial_id"] for r in records}))
    issues.update(
        r["finding"] for r in records if r["finding"] not in {"detected", "satisfied", "excluded"}
    )
    records.sort(
        key=lambda r: tuple(r[k] for k in ("suite", "dataset", "variant", "task_id", "attempt"))
    )
    return {"blocked": bool(issues), "issues": sorted(issues), "records": records}


def verify_controls(summary: Row, details: dict[str, Row]) -> Row:
    """只接收 read_attachments 结果。blocked 仅代表负控阻断，不作产品裁定。"""
    try:
        return _verify(summary, details)
    except (LookupError, ValueError, TypeError, AttributeError, ArithmeticError, RecursionError):
        return {"blocked": True, "issues": ["invalid_evidence"], "records": []}
