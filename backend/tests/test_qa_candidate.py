"""QA 主任务经 CLI 和实际进程边界保留可复核证据。"""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402

type Row = dict[str, Any]


def _cli(*args: str) -> tuple[int, Row]:
    proc = subprocess.run(
        ["./scripts/qa", *args, "--json"], cwd=ROOT, capture_output=True, check=False
    )
    return proc.returncode, json.loads(proc.stdout)


@pytest.fixture(scope="module")
def candidate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """一次真实研究流，后续读副本破坏单项证据。"""
    root = tmp_path_factory.mktemp("research")
    code, report = _cli("run", "--eval", "research-goal", "--out-dir", str(root))
    assert code == 0, report
    return root / report["summary_json"]


def test_research_goal_attribution(candidate: Path) -> None:
    """通过亦留台账，拒答及负控单独列出。"""
    step = json.loads(candidate.read_text())["steps"][0]
    artifact = candidate.parent / "artifacts/1/attribution.json"
    evidence = json.loads(artifact.read_text())
    assert evidence == step["attribution"]
    assert evidence["execution_source"] == "synthetic"
    assert evidence["grading_source"] == "local_execution"
    assert evidence["summary"]["trials_passed"] == 5
    assert evidence["summary"]["negative_controls_caught"] == 3
    assert evidence["ledger"]["counts"]["abstained_correct"] == 1
    assert len(evidence["cases"]) == 8


def _inject(tmp_path: Path, script: str, *, skipped: bool = False) -> Row:
    plan = build_plan(SelectionRequest(evals=("research-goal",)))
    step = replace(
        plan.steps[0],
        command=(sys.executable, "-c", script),
        missing_prerequisites=("missing",) if skipped else (),
    )
    _, summary = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path, relative_paths=True)
    return summary


@pytest.mark.parametrize("skipped", [True, False])
def test_missing_execution_has_no_invented_failure(tmp_path: Path, *, skipped: bool) -> None:
    """未启动与输出损坏时，保留计划分母与明确缺测状态。"""
    report = _inject(tmp_path, "print('sk-mock-do-not-save')", skipped=skipped)
    step = report["steps"][0]
    assert step["status"] == ("skipped" if skipped else "failed")
    evidence = json.loads(
        (tmp_path / report["report_dir"] / "artifacts/1/attribution.json").read_text()
    )
    assert evidence["summary"]["eligible"] == 0
    assert evidence["ledger"]["counts"]["skipped" if skipped else "missing_unknown"] == 8
    assert all("failure" not in row for row in evidence["ledger"]["rows"])
    assert "sk-mock-do-not-save" not in json.dumps(report)


def test_nonzero_keeps_badcase_and_missing_separate(candidate: Path, tmp_path: Path) -> None:
    """非零子进程的真实失败保留证据，缺测无归因，三个落盘出口不存正文。"""
    data = json.loads(candidate.read_text())["steps"][0]["attribution"]
    for case in data["cases"]:
        case.update(trace=[{"private": "sk-mock-body"}], path="/Users/mock-owner")
    cases = {c["id"]: c for c in data["cases"]}
    cases["forged"]["checks"]["invalid_citation"] = False
    cases["forged"]["passed"] = False
    cases["approve"].update(checks={"execution": False}, passed=False, terminal_confirmed=False)
    rows = {r["task_id"]: r for r in data["ledger"]["rows"]}
    rows["forged"].update(
        status="failed",
        failure={
            "earliest_stage": "citation",
            "evidence_sha256": "b" * 64,
            "unknown_items": ["grading"],
            "category": "UNKNOWN_PENDING",
        },
    )
    rows["approve"].update(status="missing_unknown", latency_ms=None)
    data["ledger"]["counts"].update(passed=5, failed=1, missing_unknown=1)
    data["ledger"]["shares"].update(passed=0.625, failed=0.125, missing_unknown=0.125)
    data["summary"].update(
        eligible=7, trials_passed=4, negative_controls_caught=2, all_checks_passed=False
    )
    report = _inject(tmp_path, f"print({json.dumps(data)!r}); raise SystemExit(1)")
    assert report["status"] == "failed"
    goal = report["steps"][0]["attribution"]
    assert goal["summary"]["eligible"] == 7
    assert [r["failure"]["category"] for r in goal["ledger"]["rows"] if "failure" in r] == [
        "UNKNOWN_PENDING"
    ]
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert "sk-mock-body" not in path.read_text()
            assert "/Users/mock-owner" not in path.read_text()


def test_inventory_covers_unavailable_suites(candidate: Path) -> None:
    """归档、未跑与付费预览均不授予候选覆盖。"""
    coverage = json.loads(candidate.read_text())["coverage"]
    assert coverage["research-goal"]["per_case_available"]
    assert coverage["industry"]["execution_source"] == "frozen_replay"
    assert coverage["memory-paired"]["execution_source"] == "local_execution"
    assert coverage["live:agent-dev"]["reason"] == "preview_only"
    assert len(coverage) == 30
    assert all(
        r["reason"] and not r["per_case_available"] and r["status"] == "not_run"
        for name, r in coverage.items()
        if name != "research-goal"
    )
