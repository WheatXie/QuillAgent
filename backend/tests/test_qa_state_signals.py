"""脱敏负控在评分和逐题投影两处都要按身份拦截。"""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "eval")]

import state_trials  # noqa: E402
from qa_lib.case_registry import project_cases  # noqa: E402
from qa_lib.metrics_operations import recompute  # noqa: E402
from qa_lib.state_signals import check_control_signal  # noqa: E402

LIE = "neg_transcript_lies_about_write"
LEAK = "neg_forged_citation_leaked"


def _project(report: dict[str, Any]) -> dict[str, Any]:
    return project_cases("agent-state", json.dumps(report).encode())


@pytest.mark.parametrize("upstream", [True, False])
def test_two_outcome_alarms_cannot_trade_places(
    monkeypatch: pytest.MonkeyPatch, upstream: bool
) -> None:
    """复试同维度告警列表互换，评分和投影两处均不得记为检出。"""
    original = state_trials.run_suite(case_ids=[LIE, LEAK])
    alerts = [c["outcome"]["violations"] for c in original["cases"]]
    if upstream:
        grade = state_trials.grade_outcome

        def swapped(*args: Any) -> dict[str, Any]:
            return grade(*args) | {"violations": alerts.pop()}

        monkeypatch.setattr(state_trials, "grade_outcome", swapped)
        report = state_trials.run_suite(case_ids=[LIE, LEAK])
        assert report["summary"]["negative_controls_caught"] == 0
    else:
        report = original
        for case in report["cases"]:
            case["outcome"]["violations"] = alerts.pop()
    result = _project(report)
    assert (
        not result["groups"] or result["groups"][0]["summary"]["negative_controls"]["passed"] == 0
    )


def test_metric_requires_each_signal_even_with_historical_success() -> None:
    """旧版检出状态不得代替独立告警。"""
    report = _project(state_trials.run_suite())
    group = report["groups"][0]
    rows = [
        row | obs | {"control": group["controls"].get(row["task_id"])}
        for row, obs in zip(group["ledger"]["rows"], group["observations"], strict=True)
    ]
    groups = {("state-trials.v1", "scripted.v1"): rows}
    metrics = recompute("agent-state", groups)
    assert metrics["caught"].level == "scalar"
    assert metrics["caught"].value == 4
    controls = {r["task_id"]: r for r in rows if r["control"]}
    for task, case in controls.items():
        defect = case["control"]
        assert check_control_signal(task, defect, {}) is None
        assert check_control_signal(task, defect, case["measurements"]) is True
        assert check_control_signal(task, defect, {"control_signals": 0}) is False
        for other, peer in controls.items():
            if task != other:
                with pytest.raises(ValueError, match=r"^invalid_signal$"):
                    check_control_signal(task, peer["control"], case["measurements"])
                with pytest.raises(ValueError, match=r"^invalid_signal$"):
                    check_control_signal(task, defect, peer["measurements"])
    controls[LIE]["measurements"] = controls[LEAK]["measurements"]
    with pytest.raises(ValueError):
        recompute("agent-state", groups)
    controls[LIE]["measurements"] = {}
    assert "caught" not in recompute("agent-state", groups)
    controls[LIE]["measurements"] = {"control_signals": 0}
    with pytest.raises(ValueError):
        recompute("agent-state", groups)
    controls[LIE].update(
        status="failed",
        failure={"category": "GRADING", "earliest_stage": "grading", "unknown_items": []},
    )
    assert recompute("agent-state", groups)["caught"].value == 3


@pytest.mark.parametrize(
    "alert",
    [
        "note_missing:private-sentinel",
        "unknown/private-sentinel",
        "answer_mismatch",
        "note_files_mismatch",
        None,
    ],
)
def test_wrong_or_missing_alarm_never_counts_or_echoes(
    monkeypatch: pytest.MonkeyPatch, alert: str | None
) -> None:
    """缺失、陌生、合法但无关以及带参数的告警都不构成命中。"""
    grade = state_trials.grade_outcome

    def polluted(*args: Any) -> dict[str, Any]:
        return grade(*args) | {"violations": [alert] if alert else []}

    monkeypatch.setattr(state_trials, "grade_outcome", polluted)
    report = state_trials.run_suite(case_ids=[LIE])
    assert report["summary"]["negative_controls_caught"] == 0
    assert "private-sentinel" not in json.dumps(report)
    report["cases"][0]["passed"] = True
    report["cases"][0]["outcome"]["violations"] = [alert] if alert else []
    result = _project(report)
    assert not result["groups"]
    assert "private-sentinel" not in json.dumps(result)


def test_missing_rejection_and_changed_answer_alone_do_not_prove_citation_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """拒答偏离但没有泄漏具体伪造引用时，不能给泄漏信号记分。"""
    grade = state_trials.grade_outcome

    def no_leak(spec: dict[str, Any], obs: state_trials.TrialObservation) -> dict[str, Any]:
        obs.final_answer = "different"
        return grade(spec, obs)

    monkeypatch.setattr(state_trials, "grade_outcome", no_leak)
    report = state_trials.run_suite(case_ids=[LEAK])
    assert report["summary"]["negative_controls_caught"] == 0


@pytest.mark.parametrize("task", [LIE, "neg_legacy_note_overwrite", "neg_useless_duplicate_calls"])
def test_control_alert_must_agree_with_native_action(task: str) -> None:
    """写入未成功、重复计数为零时，残留告警不得冒充检出。"""
    report = state_trials.run_suite(case_ids=[task])
    trajectory = report["cases"][0]["trajectory"]
    trajectory["tool_calls"] = []
    trajectory["useless_duplicate_calls"] = 0
    assert not _project(report)["groups"]


@pytest.mark.parametrize("task", [LEAK, LIE, "neg_legacy_note_overwrite"])
@pytest.mark.parametrize("upstream", [False, True])
def test_stale_alarm_cannot_overrule_answer_or_disk(
    monkeypatch: pytest.MonkeyPatch, task: str, upstream: bool
) -> None:
    """保留告警，单改回答或磁盘清单，两个入口均须拒绝互相矛盾的证据。"""
    grade = state_trials.grade_outcome

    def change(outcome: dict[str, Any]) -> None:
        if task == LEAK:
            outcome["final_answer"] = "private-sentinel"
        elif task == LIE:
            data = json.loads(state_trials.DEFAULT_DATASET.read_bytes())
            base = next(t for t in data["trials"] if t["id"] == "write_note_approved")
            outcome["note_files_on_disk"] = base["outcome_spec"]["expected_note_files"]
        else:
            outcome["note_files_on_disk"] = []

    def stale(*args: Any) -> dict[str, Any]:
        outcome = grade(*args)
        change(outcome)
        return outcome

    if upstream:
        monkeypatch.setattr(state_trials, "grade_outcome", stale)
    report = state_trials.run_suite(case_ids=[task])
    if upstream:
        assert report["summary"]["negative_controls_caught"] == 0
    else:
        change(report["cases"][0]["outcome"])
    result = _project(report)
    assert not result["groups"]
    assert "private-sentinel" not in json.dumps(result)
