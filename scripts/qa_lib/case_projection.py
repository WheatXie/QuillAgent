"""逐题投影。适配器登记分组与计划，公共层只允许台账字段和封闭的观测值。"""

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from qa_lib import metrics_history, metrics_operations, metrics_performance, retrieval_signals
from qa_lib.attribution import Row, require

# attribution 为只含 scripts/ 的启动环境定位仓库根目录。
# isort: split
from eval.case_ledger import FAILURE, LABEL, SECRET, SUCCESS, UNSCORED, build_ledger

OFFLINE = {"synthetic", "local_execution", "frozen_replay"}
_REASONS = {
    "missing_resource",
    "no_details",
    "not_visible",
    "excluded",
    "missing_result",
    "measurement_only",
    "unknown_judgment",
    "not_run",
    "invalid_result",
}
_MEASUREMENTS = {"latency_ms", "duration_ms", "throughput", "ndcg_at_10"}


class GapError(ValueError):
    """只存在汇总或缺少可核验资料。"""


Gap = GapError


@dataclass(frozen=True)
class Group:
    """同数据、版本、策略与口径。除 rows，所有字段只能来自代码或固定指纹清单。"""

    dataset: str
    dataset_sha256: str
    version: str
    variant: str
    source: str
    tasks: dict[str, int]
    rows: list[Row]
    controls: dict[str, str] = field(default_factory=dict)
    grading_source: str = "local_execution"
    comparability_key: str | None = None
    scope: str = "offline"


@dataclass(frozen=True)
class Adapter:
    """一个登记入口与全部分组共用的题次上限。"""

    project: Callable[[Row], list[Group]]
    max_trials: int
    source: str
    capable: bool = True


_SCALARS = {
    **metrics_history.SCALARS,
    **metrics_operations.SCALARS,
    **metrics_performance.SCALARS,
    **retrieval_signals.SCALARS,
}


def v1_measurements(dataset: str, measurements: Row) -> list[str]:
    """先校验全部读数，只将已登记的新增键排除在旧题次指纹之外。"""
    for key, n in measurements.items():
        require(type(n) in (int, float) and math.isfinite(n))
        if key in _MEASUREMENTS:
            require(n >= 0 and (key != "ndcg_at_10" or n <= 1))
        else:
            require((dataset, key) in _SCALARS)
            bounds = _SCALARS[dataset, key]
            require(not bounds.integer or type(n) is int)
            require(bounds.lower <= n <= bounds.upper)
    return sorted(measurements.keys() & _MEASUREMENTS)


def _trial(group: Group, item: Row) -> tuple[Row, Row]:
    require(item.keys() <= {"task_id", "attempt", "status", "failure", "measurements", "reason"})
    task = item["task_id"]
    require(task in group.tasks)
    status = item["status"]
    reason = item.get("reason")
    if status == "unknown_judgment":
        status, reason = "skipped", "unknown_judgment"
    require(reason is None or (status in UNSCORED and reason in _REASONS))
    measurements = item.get("measurements", {})
    v1_measurements(group.dataset, measurements)
    row: Row = {
        "task_id": task,
        "attempt": item.get("attempt", 1),
        "status": status,
        "negative_control": task in group.controls,
    }
    if "failure" in item:
        row["failure"] = item["failure"]
    return row, {"reason": reason, "measurements": measurements}


def _counts(rows: list[Row], *, control: bool) -> Row:
    statuses = [r["status"] for r in rows if r["negative_control"] is control]
    passed = sum(s in SUCCESS for s in statuses)
    failed = sum(s in FAILURE for s in statuses)
    return {"total": len(statuses), "eligible": passed + failed, "passed": passed, "failed": failed}


def project_group(group: Group, *, run_id: str | None = None) -> Row:
    """先核对计划与来源，再交给台账核验尝试序号、判分与失败证据。"""
    require(
        group.scope
        in {
            "offline",
            "D16.original",
            "D16.posthoc",
            "H32.original",
            "H32.posthoc",
            "abstracts",
            "positive.112",
            "positive.32",
            "selection",
            "confirmation",
            "eight-by-three",
        }
    )
    require(group.source in OFFLINE and group.grading_source in OFFLINE)
    require(group.controls.keys() <= group.tasks.keys())
    require(all(LABEL.fullmatch(d) and not SECRET.search(d) for d in group.controls.values()))
    require(all(type(n) is int and n > 0 for n in group.tasks.values()))
    require(Counter(r["task_id"] for r in group.rows) == group.tasks)
    run = {
        "dataset": group.dataset,
        "dataset_sha256": group.dataset_sha256,
        "version": group.version,
        "variant": group.variant,
        "source": group.source,
        "scope": group.scope,
        "environment": "offline",
        "unit": "trial",
        "comparability_key": group.comparability_key or group.dataset,
        "run_id": uuid4().hex if run_id is None else run_id,
    }
    rows, observations = zip(*(_trial(group, r) for r in group.rows), strict=True)
    ledger = build_ledger(run, list(rows), total_trials=sum(group.tasks.values()))
    trials = ledger["rows"]
    regular = _counts(trials, control=False)
    controls = _counts(trials, control=True)
    summary = {
        "unique_cases": len(group.tasks),
        "total_trials": len(trials),
        "eligible": regular["eligible"] + controls["eligible"],
        "counts": ledger["counts"],
        "categories": dict(Counter(r["failure"]["category"] for r in trials if "failure" in r)),
        "unknown_judgment": sum(o["reason"] == "unknown_judgment" for o in observations),
        "regular": regular,
        "negative_controls": controls,
    }
    return {
        "ledger": ledger,
        "grading_source": group.grading_source,
        "controls": group.controls,
        "summary": summary,
        "observations": [
            obs | {"trial_id": row["trial_id"]}
            for obs, row in zip(observations, trials, strict=True)
        ],
    }
