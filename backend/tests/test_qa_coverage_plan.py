"""预期独立于运行结果。只在 #70 已解出的报告边界改动计划。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attribution import CHECKS, CONTROLS, HEADER, RUN  # noqa: E402
from qa_lib.case_projection import Group, Row, project_group  # noqa: E402
from qa_lib.case_registry import ADAPTERS  # noqa: E402
from qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from qa_lib.coverage import inventory  # noqa: E402
from qa_lib.coverage_plan import verify_coverage  # noqa: E402


def test_no_self_selected_denominator() -> None:
    """全表必须由预期清单定义。"""
    result = verify_coverage({"schema_version": 1, "steps": [], "coverage": {}}, {})
    assert (
        not result["complete"] and not result["current_complete"] and not result["frozen_complete"]
    )
    assert len(result["suites"]) == 25
    assert not any(s["complete"] for s in result["suites"].values())
    assert result["suites"]["agent-state"]["history"] == "aggregate_only"
    assert result["suites"]["search-bench"]["groups"][0]["measurement_only"] == 66
    assert len(result["suites"]["rank-replay"]["groups"]) == 120
    extra = verify_coverage({}, {"UNREGISTERED": {}})
    assert "unexpected_suite" in extra["issues"] and "UNREGISTERED" not in json.dumps(extra)


BENCHMARK = "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1"


def _report(name: str, groups: list[Row]) -> tuple[Row, dict[str, Row]]:
    registration = EVAL_BY_ID[name]
    detail = {"schema_version": 1, "reason": None, "suite": name, "groups": groups}
    step: Row = {
        "name": "eval:" + name,
        "kind": "offline_eval",
        "status": "passed",
        "baseline_id": registration.baseline_id,
        "comparability_key": registration.comparability_key,
        "case_summary": detail,
    }
    return {"schema_version": 1, "steps": [step], "coverage": inventory([step])}, {name: detail}


def _reliability(version: str) -> Row:
    tasks = {f"q{i}": 3 for i in (11, 12, 13, 14, 19, 20, 22, 23)}
    rows = [{"task_id": t, "attempt": i, "status": "passed"} for t in tasks for i in (1, 2, 3)]
    return project_group(
        Group(
            "agent-reliability-v1",
            BENCHMARK,
            version,
            "reliability." + version,
            "frozen_replay",
            tasks,
            rows,
            {"q22": "no_evidence", "q23": "no_evidence"},
            scope="eight-by-three",
            comparability_key="locator-or-abstain.v1",
        )
    )


def test_frozen_plan_is_independent_of_correctness_and_group_order() -> None:
    """组序、实际分数可变，策略不可缺省或复制。"""
    name = "agent-reliability"
    pair = [_reliability("208dbaa"), _reliability("c4ae3db")]
    result = verify_coverage(*_report(name, pair))
    assert not result["complete"]
    suite = result["suites"][name]
    assert suite["complete"] and all(g["matches"] for g in suite["groups"])
    assert [g["eligible"] for g in suite["groups"]] == [24, 24]
    pair[1]["ledger"]["rows"].reverse()
    pair[1]["controls"] = dict(reversed(pair[1]["controls"].items()))
    assert verify_coverage(*_report(name, pair))["suites"][name]["complete"]
    pair[1]["controls"].clear()
    for row in pair[1]["ledger"]["rows"]:
        row["negative_control"] = False
    assert not verify_coverage(*_report(name, pair))["suites"][name]["complete"]
    assert not verify_coverage(*_report(name, pair[:1]))["suites"][name]["complete"]
    assert not verify_coverage(*_report(name, [pair[0], pair[0]]))["suites"][name]["complete"]


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("run", "source", "local_execution"),
        ("run", "version", "v2"),
        ("run", "dataset_sha256", "a" * 64),
        ("run", "scope", "offline"),
        ("run", "comparability_key", "v2"),
        ("group", "grading_source", "human_review"),
        ("row", "paper_group_id", "UNREGISTERED"),
        ("row", "task_id", "UNREGISTERED"),
        ("row", "attempt", 4),
        ("row", "negative_control", True),
        ("row", "status", "skipped"),
        ("row", "status", "missing_unknown"),
        ("summary", "eligible", 0),
        ("summary", "unique_cases", None),
        ("summary", "total_trials", 25),
    ],
)
def test_plan_drift_rejected(section: str, field: str, value: object) -> None:
    """身份和分母逐项核对，拒绝的字段不回显。"""
    name = "agent-reliability"
    b = _reliability("208dbaa")
    obj = {
        "group": b,
        "summary": b["summary"],
        "run": b["ledger"]["run"],
        "row": b["ledger"]["rows"][0],
    }[section]
    obj[field] = value
    result = verify_coverage(*_report(name, [b, _reliability("c4ae3db")]))
    assert not result["suites"][name]["complete"]
    assert "UNREGISTERED" not in json.dumps(result)


def test_goal_control_labels_cannot_trade_places() -> None:
    """控制项按任务绑定，不允许标签互换。"""

    name = "research-goal"
    cases = [
        {"id": k, "defect_type": CONTROLS.get(k), "negative_control": k in CONTROLS} for k in CHECKS
    ]
    rows = [
        {
            "task_id": k,
            "trial_id": k,
            "negative_control": k in CONTROLS,
            "attempt": 1,
            "paper_group_id": "alpha-beta",
            "status": "passed",
        }
        for k in CHECKS
    ]
    detail = HEADER | {
        "ledger": {"run": RUN, "rows": rows, "total_trials": 8},
        "cases": cases,
        "summary": {
            "eligible": 8,
            "total_trials": 8,
            "unique_cases": 8,
            "negative_controls_total": 3,
            "trials_total": 5,
        },
    }
    step = {
        "name": "eval:research-goal",
        "kind": "candidate_eval",
        "status": "passed",
        "baseline_id": None,
        "comparability_key": "note.v1",
        "attribution": detail,
    }
    summary = {"schema_version": 1, "steps": [step], "coverage": inventory([step])}
    assert verify_coverage(summary, {name: detail})["suites"][name]["complete"]
    a, b, _ = [c for c in cases if c["negative_control"]]
    a["defect_type"], b["defect_type"] = b["defect_type"], a["defect_type"]
    assert not verify_coverage(summary, {name: detail})["suites"][name]["complete"]


@pytest.mark.parametrize(
    "change",
    [
        "not_selected",
        "missing_index",
        "wrong_baseline",
        "wrong_source",
        "next_schema",
        "skipped",
        "not_run",
        "empty_summary",
    ],
)
def test_only_registered_coverage(change: str) -> None:
    """分母、来源、登记版本和选择范围均不能由报告自行改写。"""
    name = "agent-reliability"
    summary, details = _report(name, [_reliability("208dbaa"), _reliability("c4ae3db")])
    if change == "not_selected":
        summary["steps"] = []
    elif change == "missing_index":
        del summary["coverage"][name]
    elif change == "wrong_baseline":
        summary["steps"][0]["baseline_id"] = "unknown-v2"
    elif change == "wrong_source":
        summary["coverage"][name]["execution_source"] = "local_execution"
    elif change == "next_schema":
        details[name]["schema_version"] = 2
    elif change == "empty_summary":
        details[name]["groups"][0]["summary"]["regular"]["eligible"] = 0
    else:
        summary["coverage"][name]["status"] = change
    result = verify_coverage(summary, details)
    assert not result["suites"][name]["complete"]


def test_measurement_slots_require_measurements_and_never_success() -> None:
    """搜索耗时可以浮动，不能删测量、填得分或换未判类别。"""
    name = "search-bench"
    tasks = {f"q{i:02}": 3 for i in (*range(1, 9), *range(11, 25))}
    rows = [
        {
            "task_id": task,
            "attempt": i,
            "status": "skipped",
            "reason": "measurement_only",
            "measurements": {"latency_ms": i * 7},
        }
        for task in tasks
        for i in (1, 2, 3)
    ]
    group = project_group(
        Group("search.v1", BENCHMARK, "workspace", "bm25", "local_execution", tasks, rows)
    )
    group["ledger"]["rows"].reverse()
    summary, details = _report(name, [group])
    assert verify_coverage(summary, details)["suites"][name]["complete"]
    obs = group["observations"][0]
    obs["measurements"]["latency_ms"] = 70
    assert verify_coverage(summary, details)["suites"][name]["complete"]
    obs["measurements"].clear()
    assert not verify_coverage(summary, details)["suites"][name]["complete"]
    obs["measurements"]["latency_ms"] = 80
    obs["reason"] = "unknown_judgment"
    assert not verify_coverage(summary, details)["suites"][name]["complete"]
    details[name]["groups"] = []
    details[name]["reason"] = "measurement_only"
    result = verify_coverage(summary, details)["suites"][name]
    assert not result["complete"] and "missing_evidence" in result["issues"]


def test_missing_registry_and_history_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    """独立白名单丢失不能缩小计划，历史空白、未判、排除和无人工判分独立展示。"""
    monkeypatch.delitem(ADAPTERS, "industry")
    result = verify_coverage({"schema_version": 1, "steps": [], "coverage": {}}, {})
    assert "registry_mismatch" in result["issues"]
    groups = [g for s in result["suites"].values() for g in s["groups"]]
    assert len(groups) == 284
    assert sum(g["total_trials"] for g in groups) == 19834
    assert sum(g["measurement_only"] for g in groups) == 517
    assert sum(g["unknown_judgment"] for g in groups) == 316
    assert sum(g["excluded"] for g in groups) == 309
    assert sum(g["human_review"] for g in groups) == 0
    assert [
        (g["dataset"], g["version"], g["missing_result"], g["eligible"])
        for g in groups
        if g["missing_result"]
    ] == [("memory.blind_40.v1.returned", "choice.v1", 5, 35)]
