"""全套离线入口使用一次性合成报告和冻结回放，不依赖本机语料或外部服务。"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from qa_state_fixture import assert_state_rejections, passing_package

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]

from eval.early_stop import _Trace, wire  # noqa: E402

from qa_lib.acceptance import _quality  # noqa: E402
from qa_lib.acceptance_report import controls, failure_attribution  # noqa: E402
from qa_lib.assessment import load_assessment_matrix  # noqa: E402
from qa_lib.case_registry import case_index  # noqa: E402
from qa_lib.cli import main  # noqa: E402
from qa_lib.metric_registry import REGISTRY  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402

_GIT = {"commit": "a" * 12, "branch": None, "dirty": False}


@pytest.fixture(scope="module")
def subset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """两套合成任务中状态套件存在真实退化，仍完整产出逐题与指标证据。"""
    plan = build_plan(SelectionRequest(evals=("agent-state", "research-goal")))
    with patch("qa_lib.runner._git_metadata", return_value=_GIT):
        code, summary = execute_plan(plan, out_root=tmp_path_factory.mktemp("subset"))
    assert_state_rejections(code, summary)
    return Path(summary["summary_json"])


@pytest.fixture(scope="module")
def passing_subset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """完整通过的离线子集，用来核实成功指标的防篡改检查。"""
    with patch("qa_lib.runner._git_metadata", return_value=_GIT):
        return passing_package(tmp_path_factory.mktemp("passing"))


def _invoke(capsys: pytest.CaptureFixture[str], *paths: Path, code: int = 1) -> dict:
    assert main(["acceptance", *map(str, paths), "--json"]) == code
    output = capsys.readouterr()
    assert not output.err and "PRIVATE" not in output.out
    assert not any(str(p.parent) in output.out for p in paths)
    assert "aggregate_score" not in output.out
    return json.loads(output.out)


def test_subset(subset: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """状态套件真实退化时，执行完整但归档与总质量必须拒收。"""
    before = {p: p.read_bytes() for p in subset.parent.rglob("*") if p.is_file()}
    report = _invoke(capsys, subset)
    assert len(report["modules"]) == 21 and not report["offline_passed"]
    assert {"#09", "#35", "#64", "#72"} <= report["out_of_scope"].keys()
    (run,) = report["runs"]
    assert not run["archive_passed"] and run["archive_status"] == "archive_regressed"
    assert run["candidate"]["candidate_passed"]
    assert {"regressed", "strict_blocked"} <= set(run["issues"])
    state_metrics = run["metrics"]["agent-state"]
    assert all(row["verified"] for row in state_metrics.values())
    assert {key: row["verdict"] for key, row in state_metrics.items()} == {
        "state": "regressed",
        "trajectory": "regressed",
        "outcome": "regressed",
        "caught": "unchanged",
        "duplicates": "unchanged",
    }
    assert {key: row["current"] for key, row in state_metrics.items()} == {
        "state": 9,
        "trajectory": 9,
        "outcome": 10,
        "caught": 4,
        "duplicates": 0,
    }
    assert not any(
        run[k]
        for k in ("execution_complete", "coverage_complete", "quality_passed", "product_eligible")
    )
    assert len(run["suites"]) == 25 and len(run["metrics"]) == 24
    assert sum(len(item) for item in run["metrics"].values()) == 110
    assert run["suites"]["reproduction"]["status"] == "not_run"
    (goal,) = run["suites"]["research-goal"]["groups"]
    assert goal["unique_cases"] == goal["total_trials"] == goal["eligible"] == 8
    assert goal["human_review"] == 0
    assert goal["source"] == "synthetic" and goal["grading_source"] == "local_execution"
    assert run["controls"]["findings"] == {"detected": 7}
    assert before == {p: p.read_bytes() for p in subset.parent.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "raw", [b'{"steps":[]}', b'{"steps": [{"kind": "PRIVATE"}]}', b"PRIVATE", b"[]"]
)
def test_invalid(raw: bytes, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """全空与结构异常时仅输出短码。"""
    path = tmp_path / "summary.json"
    path.write_bytes(raw)
    report = _invoke(capsys, path, code=2)
    assert not report["offline_passed"] and not report["runs"][0]["product_eligible"]


def test_passing_subset(passing_subset: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """归档与候选通过仍不能放行不完整的子集。"""
    report = _invoke(capsys, passing_subset)
    (run,) = report["runs"]
    assert run["archive_passed"] and run["candidate"]["candidate_passed"]
    assert not report["offline_passed"]
    assert not any(
        run[k]
        for k in ("execution_complete", "coverage_complete", "quality_passed", "product_eligible")
    )


def test_detached(passing_subset: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """补入摘要不能弥补缺失附件，也不能静默丢弃失败包。"""
    path = Path(shutil.copy(passing_subset, tmp_path))
    report = _invoke(capsys, passing_subset, path, code=2)
    assert not report["offline_passed"] and len(report["runs"]) == 2
    assert report["runs"][1]["issues"] == ["missing_attachment"]
    assert report["runs"][0]["archive_passed"]


def test_duplicate(subset: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """同包重复不算作独立观察。"""
    report = _invoke(capsys, subset, subset, code=2)
    assert report["trace_issue"] == "invalid_order" and not report["offline_passed"]


def test_skip_and_stop(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """一次早停与一次外部资源缺失独立呈现。"""
    with patch("qa_lib.runner._check_eval_prereqs", side_effect=[[], ["Docker 或沙箱镜像不可用"]]):
        plan = build_plan(SelectionRequest(evals=("team-contrast", "reproduction")))
    trace = _Trace("team-contrast", ["01.query"], {"01.one3_search": "search_failed"})
    proc = subprocess.CompletedProcess([], 1, wire(trace.payload()), b"PRIVATE")
    with (
        patch("qa_lib.runner._git_metadata", return_value=_GIT),
        patch("qa_lib.runner.subprocess.run", return_value=proc),
    ):
        _, summary = execute_plan(plan, out_root=tmp_path)
    result = _invoke(capsys, Path(summary["summary_json"]))
    run = result["runs"][0]
    stopped = run["suites"]["team-contrast"]
    assert stopped["reason"] == "early_stop" and stopped["early_stop"]["not_run"]
    skipped = run["suites"]["reproduction"]
    assert skipped["status"] == "skipped" and skipped["reason"] == "missing_resource"
    assert skipped["missing_resources"] == ["docker"]
    assert not skipped["groups"] and not run["quality_passed"]


def _tamper(subset: Path, tmp_path: Path, fault: str) -> Path:
    folder = shutil.copytree(subset.parent, tmp_path / "PRIVATE")
    path = folder / "summary.json"
    data = json.loads(path.read_bytes())
    step = data["steps"][0]
    artifacts = folder / "artifacts/1"
    if fault == "schema":
        data["schema_version"] = True
    elif fault == "leak":
        step["diagnostics"]["PRIVATE"] = "PRIVATE"
    elif fault == "identity":
        data["git"]["commit"] = "b" * 12
    elif fault == "signals":
        cases = artifacts / "cases.json"
        detail = json.loads(cases.read_bytes())
        observations = detail["groups"][0]["observations"]
        a, b = [r for r in observations if "control_signals" in r["measurements"]][1:3]
        a["measurements"], b["measurements"] = b["measurements"], a["measurements"]
        cases.write_text(json.dumps(detail))
        step["case_summary"] = case_index(detail, cases.read_bytes(), 1)
    else:
        metric = next(m for m in step["metrics"] if m["key"] == "passed")
        if fault == "metric":
            metric["value"] -= 1
        else:
            metric["denominator"] += 1
        (artifacts / "metrics.json").write_text(
            json.dumps({"name": step["name"], "metrics": step["metrics"]})
        )
    path.write_text(json.dumps(data))
    return path


@pytest.mark.parametrize(
    "fault", ["schema", "leak", "identity", "denominator", "metric", "signals"]
)
def test_corruption(
    subset: Path,
    passing_subset: Path,
    tmp_path: Path,
    fault: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """两处副本同步改动也必须复算，原生告警互换仍由负控层检出。"""
    path = _tamper(subset if fault == "signals" else passing_subset, tmp_path, fault)
    code = 2 if fault in {"schema", "leak", "identity"} else 1
    run = _invoke(capsys, path, code=code)["runs"][0]
    assert not run["quality_passed"]
    if fault == "signals":
        assert run["controls"]["findings"]["contradiction"] == 2
    if fault in {"metric", "denominator"}:
        assert run["metrics"]["agent-reliability"]["passed"]["issue"] == fault + "_mismatch"
        assert (
            "regressed" in run["issues"] if fault == "metric" else "incomparable" in run["issues"]
        )


@pytest.mark.parametrize(
    "finding", ["failed", "missed", "unverified", "missing_result", "contradiction"]
)
def test_control_blocked(finding: str) -> None:
    """单个失败项阻断，合法排除单计。"""
    group = {
        "suite": "industry",
        "purpose": "behavioral_negative",
        "comparison": "historical",
        "source": "frozen_replay",
        "grading_source": "local_execution",
        "defect_type": "no_evidence",
        "evidence": "identity_only",
    }
    records = [group | {"finding": f} for f in ["excluded", finding]]
    review = {"records": records, "blocked": False, "issues": []}
    plan = {"suites": {"industry": {"groups": [{"negative_controls": 2}]}}}
    result = controls(review, plan)
    assert result["blocked"] and result["findings"] == {"excluded": 1, finding: 1}


def test_decision() -> None:
    """孤立测试四个上游闸口，不以普通错题数替代预登记口径。"""
    metrics = {
        s: {k: {"verified": True, "verdict": "unchanged"} for k in spec}
        for s, spec in REGISTRY.items()
    }
    evidence = {"verified": True}
    archive = {"gate": {"archive_passed": True}}
    candidate = {"candidate_passed": True}
    controls_ok = {"blocked": False}
    assert not _quality(metrics, evidence, archive, candidate, controls_ok)
    assert _quality({}, evidence, archive, candidate, controls_ok) == ["incomplete_metrics"]
    assert _quality(metrics, evidence, archive, candidate, {"blocked": True}) == [
        "controls_blocked"
    ]
    assert _quality(metrics, evidence, archive, {"candidate_passed": False}, controls_ok) == [
        "candidate_blocked"
    ]
    metrics["chunking"]["strategy_d_mrr"]["verdict"] = "regressed"
    assert _quality(metrics, evidence, archive, candidate, controls_ok) == ["regressed"]


def test_control_diagnostic_keeps_comparison_and_source_separate() -> None:
    """对照方案、历史来源和当前样本分开计数且核对分母。"""
    records = [
        {
            "suite": "research-goal",
            "comparison": "current",
            "source": "synthetic",
            "grading_source": "local_execution",
            "purpose": "fault_injection",
            "defect_type": "missing_citation",
            "finding": "detected",
            "evidence": "goal_observation",
        },
        {
            "suite": "memory-paired",
            "comparison": "historical",
            "source": "frozen_replay",
            "grading_source": "local_execution",
            "purpose": "behavioral_negative",
            "defect_type": "irrelevant_recall",
            "finding": "failed",
            "evidence": "identity_only",
        },
    ]
    plan = {
        "suites": {
            "research-goal": {"groups": [{"negative_controls": 1}]},
            "memory-paired": {"groups": [{"negative_controls": 1}]},
        }
    }
    result = controls({"records": records, "blocked": True, "issues": ["failed"]}, plan)
    assert result["blocked"]
    assert result["denominator"] == {"expected": 2, "observed": 2, "reconciled": True}
    assert result["comparison_source"] == [
        {
            "comparison": "current",
            "source": "synthetic",
            "trials": 1,
            "findings": {"detected": 1},
            "risk": "当前对比样本：符合 0，检出 1，失败 0，缺返 0，排除 0",
        },
        {
            "comparison": "historical",
            "source": "frozen_replay",
            "trials": 1,
            "findings": {"failed": 1},
            "risk": "历史对照：失败 1、未核 0、缺返 0；不代表当前产品表现",
        },
    ]


def test_failure_attribution_reports_unknown_by_suite_source_and_stage() -> None:
    """待核阶段按来源统计，并明确它只是台账标签。"""

    def group(source: str, task: str, stage: str) -> dict:
        return {
            "ledger": {
                "run": {"source": source, "dataset": "fixture", "variant": "v1"},
                "rows": [
                    {
                        "status": "failed",
                        "task_id": task,
                        "failure": {
                            "category": "UNKNOWN_PENDING",
                            "earliest_stage": stage,
                            "unknown_items": ["grading"],
                        },
                    }
                ],
            }
        }

    result = failure_attribution(
        {
            "fixture-suite": {
                "groups": [
                    group("local_execution", "q1", "context"),
                    group("frozen_replay", "q2", "locator"),
                ]
            }
        }
    )
    assert result == {
        "category": "UNKNOWN_PENDING",
        "total": 2,
        "stage_is_causal": False,
        "by_suite_source_stage": [
            {
                "suite": "fixture-suite",
                "comparison": "current",
                "source": "local_execution",
                "earliest_stage": "context",
                "unknown_items": {"grading": 1},
                "trials": 1,
            },
            {
                "suite": "fixture-suite",
                "comparison": "historical",
                "source": "frozen_replay",
                "earliest_stage": "locator",
                "unknown_items": {"grading": 1},
                "trials": 1,
            },
        ],
    }
    direct = group("local_execution", "q3", "ledger")
    assert failure_attribution({"fixture-suite": direct})["by_suite_source_stage"] == [
        {
            "suite": "fixture-suite",
            "comparison": "current",
            "source": "local_execution",
            "earliest_stage": "ledger",
            "unknown_items": {"grading": 1},
            "trials": 1,
        }
    ]
    assert failure_attribution({"preview": {"status": "not_run"}})["total"] == 0


def test_text(subset: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """纯文本同样显示边界、缺口和复核入口。"""
    assert main(["acceptance", str(subset)]) == 1
    text = capsys.readouterr().out
    assert "8/8/8" in text and "不授予产品资格" in text and "badcases --summary" in text
    assert "no_registered_suite" in text and "not_run" in text and str(subset) not in text


def test_no_threshold(subset: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """受验模块缺门槛时禁止提升结论。"""
    matrix = load_assessment_matrix()
    module = next(m for m in matrix["modules"] if m["id"] == "agent_state_trace")
    module["quality"]["threshold_state"] = "no_threshold"
    with patch("qa_lib.acceptance.load_assessment_matrix", return_value=matrix):
        run = _invoke(capsys, subset)["runs"][0]
    assert "missing_threshold" in run["issues"]


def test_missing_baseline(
    passing_subset: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """没有可比基线时，不得以独立复算成功冒充质量通过。"""
    baseline = tmp_path / "PRIVATE"
    baseline.write_text('{"schema_version":1,"entries":[]}')
    with patch("qa_lib.acceptance.BASELINE_PATH", baseline):
        run = _invoke(capsys, passing_subset)["runs"][0]
    assert "incomparable" in run["issues"] and not run["archive_passed"]
    assert run["metrics"]["agent-reliability"]["passed"]["verified"]
