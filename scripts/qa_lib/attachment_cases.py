"""按原试次重建明细。仅复核包内关系，外部题次计划另验。"""

import re
from collections import Counter

from qa_lib.attribution import (
    HEADER,
    Row,
    checked_case,
    digest,
    missing_goal,
    require,
    summarize,
    validate_links,
    validate_trials,
)
from qa_lib.candidate_gate import PROTOCOL
from qa_lib.case_projection import Group, project_group
from qa_lib.case_registry import ADAPTERS, case_index
from qa_lib.chunk_stages import check_stage_audit
from qa_lib.evidence_annotation import _REJECT
from qa_lib.goal_observations import ACTIONS

# 只检查标签词表，逐题与标签的预期对应关系由外部清单负责。
_DEFECTS = {
    *_REJECT,
    "legacy_forged_citation_leak",
    "legacy_note_overwrite_pre_47f8d0f",
    "redundant_duplicate_tool_calls",
    "transcript_outcome_divergence",
    "irrelevant_recall",
    "no_evidence",
    "numeric_mismatch",
    "removed_literal",
    "repeat_old_revision",
    "unscaled_control",
    "changed_file",
    "wrong_fingerprint",
}
_SIGNALS = {s for actions in ACTIONS.values() for s in actions} | {
    "read",
    "empty",
    "hit",
    "invalid",
    "citation_conflict",
}


def _rebuild(group: Row) -> Row:
    run = group["ledger"]["run"]
    require(bool(re.fullmatch("[0-9a-f]{32}", run["run_id"])))
    require(set(group["controls"].values()) <= _DEFECTS)
    records = group["ledger"]["rows"]
    rows = []
    for row, observation in zip(records, group["observations"], strict=True):
        item = {key: row[key] for key in ("task_id", "attempt", "status", "failure") if key in row}
        reason = observation["reason"]
        if reason in ("unknown_judgment", "excluded", "measurement_only"):
            require(row["status"] == "skipped")
        rows.append(item | {"reason": reason, "measurements": observation["measurements"]})
    plan = Group(
        dataset=run["dataset"],
        dataset_sha256=run["dataset_sha256"],
        scope=run["scope"],
        version=run["version"],
        variant=run["variant"],
        source=run["source"],
        comparability_key=run["comparability_key"],
        grading_source=group["grading_source"],
        tasks=Counter(r["task_id"] for r in records),
        rows=rows,
        controls=group["controls"],
    )
    return project_group(plan, run_id=run["run_id"])


def _check_gap(step: Row, detail: Row, expected: Row) -> None:
    suite = expected["suite"]
    groups = detail["groups"]
    category = step["diagnostics"]["category"]
    if category in ("missing_prerequisite", "launch_error"):
        require(
            not groups
            and detail["reason"]
            == ("launch_error" if category == "launch_error" else "missing_resource")
        )
    if suite in {"team-contrast", "reproduction"} and category == "nonzero_exit":
        require(
            not groups
            and (step["diagnostics"]["stdout"]["bytes"] == 0 or "early_stop" in step["diagnostics"])
        )
    if "early_stop" in step["diagnostics"]:
        require(not groups)
        expected.update(reason="early_stop", early_stop=step["diagnostics"]["early_stop"])
    elif not groups:
        require(
            suite not in {"team-contrast", "reproduction"} or detail["reason"] != "invalid_report"
        )
        require(
            detail["reason"]
            in {
                "aggregate_only",
                "no_details",
                "measurement_only",
                "missing_resource",
                "launch_error",
                "invalid_report",
                "report_missing",
                "fingerprint_mismatch",
            }
        )
        expected["reason"] = detail["reason"]


def check_cases(step: Row, detail: Row, raw: bytes, index: int) -> None:
    """逐行重放判分、归因与控制组统计，校验索引和原始字节哈希。"""
    suite = step["name"].removeprefix("eval:")
    groups = detail["groups"]
    adapter = ADAPTERS[suite]
    require(isinstance(groups, list))
    require(sum(len(g["ledger"]["rows"]) for g in groups) <= adapter.max_trials)
    expected: Row = {"suite": suite, "schema_version": 1, "groups": groups, "reason": None}
    if suite == "chunking" and (
        "stage_audit" in detail or "stage_audit_sha256" in step["case_summary"]
    ):
        check_stage_audit(detail, source=step["diagnostics"]["machine_report"]["sha256"])
        expected["stage_audit"] = detail["stage_audit"]
    require(digest(step["case_summary"]) == digest(case_index(detail, raw, index)))
    if suite == "agent-state":
        expected["history"] = {"baseline_id": step["baseline_id"], "reason": "aggregate_only"}
    _check_gap(step, detail, expected)
    seen = set()
    for group in groups:
        require(adapter.capable and digest(group) == digest(_rebuild(group)))
        run = group["ledger"]["run"]
        key = (
            run["dataset"],
            run["scope"],
            run["version"],
            run["variant"],
            run["source"],
            group["grading_source"],
            run["comparability_key"],
        )
        require(key not in seen)
        seen.add(key)
        counts = group["ledger"]["counts"]
        if counts["missing_unknown"] or counts["not_run"]:
            expected["reason"] = "incomplete_trials"
    require(digest(detail) == digest(expected))


def _observation(case: Row) -> Row:
    obs = case["observation"]
    require(obs.keys() == {"signals", "citations", "last_event", "note_sha256"})
    require(isinstance(obs["signals"], list) and set(obs["signals"]) <= _SIGNALS)
    require(obs["last_event"] in (None, "done", "error"))
    require(
        obs["citations"] in (None, {}, {"alpha": "E1", "beta": "E2"}, {"alpha": "E2", "beta": "E1"})
    )
    note = obs["note_sha256"]
    require(note in (None, "invalid") or bool(re.fullmatch("[0-9a-f]{64}", note)))
    return obs


def check_goal(step: Row, goal: Row) -> None:
    """核对归档和原生试次。明确失败的题次也可有完整诊断。"""
    require(digest(goal) == digest(step["attribution"]))
    require(digest(step["registry"]) == digest(PROTOCOL))
    ledger = goal["ledger"]
    cases = goal["cases"]
    require(isinstance(cases, list))
    require(bool(cases) == (step["diagnostics"]["category"] in ("ok", "nonzero_exit")))
    if not cases:
        run_id = ledger["run"]["run_id"]
        require(bool(re.fullmatch("[0-9a-f]{32}", run_id)))
        require(
            digest(goal) == digest(missing_goal(step["diagnostics"]["category"], run_id=run_id))
        )
        return
    require(goal.keys() == HEADER.keys() | {"ledger", "cases", "summary"})
    require(digest({k: goal[k] for k in HEADER}) == digest(HEADER))
    validate_trials(ledger)
    validate_links(cases)
    for case, row in zip(cases, ledger["rows"], strict=True):
        require(isinstance(case["facts"], dict))
        require(digest(case) == digest(checked_case(case, row, _observation(case))))
    require(digest(goal["summary"]) == digest(summarize(ledger["rows"])))
