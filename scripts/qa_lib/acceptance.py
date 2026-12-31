"""#49 全套离线验收。每包独立裁定，跨包只追踪，绝不拼接补齐。"""

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from qa_lib import acceptance_report as report
from qa_lib.assessment import load_assessment_matrix, review_assessment
from qa_lib.attachments import read_attachments
from qa_lib.attribution import Row, require, unique_fields
from qa_lib.baselines import compare_run_to_baselines
from qa_lib.candidate_gate import candidate_gate
from qa_lib.catalog import BASELINE_PATH, EVAL_BY_ID, PAID_BY_ID
from qa_lib.control_evidence import verify_controls
from qa_lib.coverage_plan import verify_coverage
from qa_lib.metric_evidence import verify_metrics
from qa_lib.metric_registry import REGISTRY
from qa_lib.recurrence import Package, trace_cases

_INVALID = (
    OSError,
    ValueError,
    LookupError,
    ArithmeticError,
    TypeError,
    AttributeError,
    RecursionError,
)
_CODES = {
    "unsafe_path",
    "legacy_missing",
    "missing_attachment",
    "empty_selection",
    "missing_identity",
    "invalid_order",
    "duplicate_case",
    "duplicate_run",
    "unregistered_group",
}
_SCOPE = {
    "#09": "长文检索同预算对照",
    "#35": "真实模型隔离对照试点",
    "#64": "父块目标本地对照",
    "#72": "公式评测故障与原文隔离",
    "other": "其余未注册专项、线上模型、人审及产品准入均未验收",
}
_HINTS = {
    "plan": "./scripts/qa plan --eval <suite> --max-tokens 0",
    "modules": "./scripts/qa assessment",
    "attachments": "./scripts/qa attachments <summary.json>",
    "archive": "./scripts/qa compare <summary.json> --strict",
    "candidate": "./scripts/qa gate <summary.json>",
    "controls": "backend/.venv/bin/python -B scripts/qa_controls.py <summary.json>",
    "history": "./scripts/qa badcases --summary <older> --summary <newer> --case <case> --json",
    "trace": "./scripts/qa badcases --summary <summary.json> --case <case> --json",
}


def _code(exc: Exception) -> str:
    return str(exc) if str(exc) in _CODES else "invalid_evidence"


def _index(package: Package) -> tuple[Row, str | None]:
    try:
        cases = trace_cases([package])["cases"]
    except ValueError as exc:
        return {}, _code(exc)
    index = defaultdict(list)
    for row in cases:
        index[row["suite"]].append(row["case"])
    return dict(index), None


def _identity(summary: Row) -> bool:
    start = datetime.strptime(summary["run_id"][:15], "%Y%m%d-%H%M%S")
    end = datetime.fromisoformat(summary["timestamp_utc"]).replace(tzinfo=None)
    return summary["git"]["dirty"] is False and start <= end


def _quality(
    metrics: Row, evidence: Row, comparison: Row, candidate: Row, controls: Row
) -> list[str]:
    rows = [m for suite in metrics.values() for m in suite.values()]
    checks = {
        "incomplete_metrics": len(metrics) == 24
        and len(rows) == 110
        and evidence["verified"]
        and all(m["verified"] for m in rows),
        "incomparable": all(m["verdict"] not in {"no_comparison", "incomparable"} for m in rows),
        "regressed": not any(m["verdict"] == "regressed" for m in rows),
        "strict_blocked": comparison["gate"]["archive_passed"],
        "candidate_blocked": candidate["candidate_passed"],
        "controls_blocked": not controls["blocked"],
    }
    return [code for code, ok in checks.items() if not ok]


def _review(package: Package, matrix: Row, baseline: Row) -> Row:
    summary, details = package
    coverage = verify_coverage(*package)
    evidence = verify_metrics(*package)
    controls = report.controls(verify_controls(*package), coverage)
    index, trace_issue = _index(package)
    comparison = compare_run_to_baselines(summary, baseline, strict=True)
    candidate = candidate_gate(summary)
    assessment = review_assessment(matrix, attached=package, archive_comparison=comparison)
    suites = report.suites(summary, details, coverage)
    metrics = report.metrics(comparison, evidence)
    issues = _quality(metrics, evidence, comparison, candidate, controls)
    executed = summary["status"] == "passed" and set(details) == EVAL_BY_ID.keys()
    complete = coverage["complete"] and assessment["matrix_complete"]
    if not executed:
        issues.append("incomplete_execution")
    if not complete:
        issues.append("incomplete_coverage")
    if any(
        m["local_run"]["eval_ids"] and m["quality"]["threshold_state"] != "module_specific"
        for m in matrix["modules"]
    ):
        issues.append("missing_threshold")
    if not _identity(summary):
        issues.append("unconfirmed_identity")
    if trace_issue:
        issues.append(trace_issue)
    return {
        "run_id": summary["run_id"],
        "execution_complete": executed,
        "coverage_complete": complete,
        "quality_passed": not issues,
        "product_eligible": False,
        "issues": issues,
        "suites": suites,
        "current_complete": coverage["current_complete"],
        "frozen_complete": coverage["frozen_complete"],
        "archive_passed": comparison["gate"]["archive_passed"],
        "archive_status": assessment["quality_status"],
        "metrics": metrics,
        "candidate": {
            k: candidate[k]
            for k in ("scope", "candidate_passed", "run_failures", "quality_failures", "controls")
        },
        "controls": controls,
        "failure_attribution": report.failure_attribution(details),
        "badcases": index if not trace_issue else None,
    }


def _failure(issue: str) -> Row:
    return {
        "execution_complete": None,
        "coverage_complete": False,
        "quality_passed": False,
        "product_eligible": False,
        "issues": [issue],
    }


def acceptance(paths: list[Path]) -> tuple[int, Row]:
    """0 仅限离线全套通过。1 证据可读但阻断，2 材料不可读或时序无效。"""
    runs: list[Row] = []
    packages: list[Package] = []
    result: Row = {
        "schema_version": "folio.acceptance.v1",
        "scope": "registered_offline_only",
        "offline_passed": False,
        "product_eligible": False,
        "out_of_scope": _SCOPE,
        "live_model_not_run": sorted(PAID_BY_ID),
        "human_review": "not_performed",
        "commands": _HINTS,
        "runs": runs,
        "trace_issue": None,
    }
    try:
        require(bool(paths))
        matrix = load_assessment_matrix()
        result["modules"] = report.modules(matrix)
        baseline = json.loads(BASELINE_PATH.read_bytes(), object_pairs_hook=unique_fields)
        require(type(baseline["schema_version"]) is int and baseline["schema_version"] == 1)
        require(REGISTRY.keys() | {"research-goal"} == EVAL_BY_ID.keys())
    except _INVALID:
        return 2, result | {"issues": ["invalid_registry" if paths else "empty_selection"]}
    for path in paths:
        try:
            package = read_attachments(path)
            runs.append(_review(package, matrix, baseline))
            packages.append(package)
        except _INVALID as exc:
            runs.append(_failure(_code(exc)))
    if len(packages) != len(paths):
        return 2, result | {"trace_issue": "incomplete_input"}
    if len(packages) > 1:
        try:
            history = trace_cases(packages)
            result["transitions"] = {r["case"]: r["transition"] for r in history["cases"]}
        except ValueError as exc:
            return 2, result | {"trace_issue": _code(exc)}
    result["offline_passed"] = all(run["quality_passed"] for run in runs)
    return int(not result["offline_passed"]), result
