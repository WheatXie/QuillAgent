"""从已核验的逐题附件独立复算，只输出登记字段和固定短码。"""

from qa_lib import metrics_history, metrics_operations, metrics_performance
from qa_lib.attachment_summary import check_metric_domain
from qa_lib.attribution import Row, require
from qa_lib.catalog import EVAL_BY_ID
from qa_lib.coverage_plan import verify_coverage
from qa_lib.metric_registry import REGISTRY, Metric
from qa_lib.metric_types import Groups, Reading

_PERFORMANCE = {"rank-replay", "passages", "edit-bench", "search-bench", "chunking"}
_HISTORY = {"agent-reliability", "rag-scifact", "rag-transfer", "industry", "qasper-evidence"}
_INVALID = (LookupError, TypeError, ValueError, AttributeError, ArithmeticError)


def _groups(detail: Row) -> Groups:
    groups: Groups = {}
    for group in detail["groups"]:
        ledger = group["ledger"]
        run = ledger["run"]
        observations = {o["trial_id"]: o for o in group["observations"]}
        groups[run["dataset"], run["variant"]] = [
            row
            | observations[row["trial_id"]]
            | {
                "control": group["controls"].get(row["task_id"]),
                "source": run["source"],
            }
            for row in ledger["rows"]
        ]
    return groups


def _recompute(name: str, detail: Row) -> dict[str, Reading]:
    groups = _groups(detail)
    if name in _PERFORMANCE:
        return metrics_performance.recompute(name, groups)
    if name in _HISTORY:
        return metrics_history.recompute(name, groups)
    return metrics_operations.recompute(name, groups)


def _denominator(spec: Metric, n: object) -> bool:
    return n is None if spec.denominator is None else type(n) is int and n == spec.denominator


def _check(name: str, key: str, metric: Row, reading: Reading | None) -> str | None:
    spec = REGISTRY[name][key]
    if "denominator" not in metric or not _denominator(spec, metric["denominator"]):
        return "denominator_mismatch"
    try:
        require(metric["unit"] == spec.unit)
        check_metric_domain(metric, EVAL_BY_ID[name])
        value = metric["value"]
        if spec.digits is not None:
            require(round(value, spec.digits) == value)
        elif spec.unit in {"approx_tokens", "估算 token"}:
            require(type(value) is int)
    except _INVALID:
        return "invalid_metric"
    if reading is None:
        return "insufficient_evidence"
    if not _denominator(spec, reading.denominator):
        return "denominator_mismatch"
    check_metric_domain(metric | {"value": reading.value}, EVAL_BY_ID[name])
    expected = reading.value if spec.digits is None else round(reading.value, spec.digits)
    return None if value == expected else "metric_mismatch"


def _result(name: str, issue: str | None, actual: Row, readings: dict[str, Reading]) -> Row:
    metrics: Row = {}
    for key, spec in REGISTRY[name].items():
        reading = readings.get(key)
        error = issue or _check(name, key, actual[key], reading)
        metrics[key] = {
            "denominator": spec.denominator,
            "level": reading.level if reading else "insufficient",
            "source": reading.source if reading else None,
            "verified": error is None,
            "issue": error,
        }
    issues = sorted({m["issue"] for m in metrics.values() if m["issue"]})
    return {"verified": not issues, "issues": issues, "metrics": metrics}


def _suite(name: str, step: Row, detail: Row, complete: bool) -> Row:
    if not step or not detail or not step.get("metrics"):
        return _result(name, "missing_evidence", {}, {})
    if not complete:
        return _result(name, "invalid_plan", {}, {})
    try:
        actual = {m["key"]: m for m in step["metrics"]}
        if len(actual) != len(step["metrics"]) or actual.keys() != REGISTRY[name].keys():
            return _result(name, "invalid_registry", {}, {})
        readings = _recompute(name, detail)
        require(readings.keys() <= actual.keys())
        sources = {
            "frozen_replay" if g["ledger"]["run"]["source"] == "frozen_replay" else "current"
            for g in detail["groups"]
        }
        for reading in readings.values():
            require(reading.level in ("trial", "scalar", "frozen") and reading.source in sources)
            require(reading.level != "frozen" or reading.source == "frozen_replay")
        return _result(name, None, actual, readings)
    except _INVALID:
        return _result(name, "invalid_evidence", {}, {})


def _reject(code: str) -> Row:
    suites = {name: _result(name, code, {}, {}) for name in REGISTRY}
    return {"verified": False, "issues": [code], "suites": suites}


def verify_metrics(summary: Row, details: dict[str, Row]) -> Row:
    """只核对 #70 材料中 24 套归档项的独立依据。候选门禁另判。"""
    try:
        steps = {s["name"]: s for s in summary["steps"]}
        coverage = verify_coverage(summary, details)
        if len(steps) != len(summary["steps"]) or set(coverage["issues"]) & {
            "unexpected_suite",
            "registry_mismatch",
            "schema_mismatch",
        }:
            return _reject("invalid_registry")
        suites = {
            name: _suite(
                name,
                steps.get("eval:" + name, {}),
                details.get(name, {}),
                coverage["suites"][name]["complete"],
            )
            for name in REGISTRY
        }
    except _INVALID:
        return _reject("invalid_evidence")
    issues = sorted({code for suite in suites.values() for code in suite["issues"]})
    return {"verified": not issues, "issues": issues, "suites": suites}
