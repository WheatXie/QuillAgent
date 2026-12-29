"""按真实离线机器报告检查独立题、复测、负控与不可用证据。"""

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from scripts.qa_lib.case_registry import project_cases  # noqa: E402
from scripts.qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from scripts.qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def _report(suite: str) -> dict[str, Any]:
    spec = EVAL_BY_ID[suite]
    return json.loads(
        subprocess.check_output(
            [sys.executable, "-B", spec.script, *spec.args],
            cwd=ROOT,
            env={"PATH": os.defpath, "PYTHONPATH": "backend/src", "PYTHON_DOTENV_DISABLED": "1"},
        )
    )


def _project(suite: str, data: dict[str, Any]) -> dict[str, Any]:
    return project_cases(suite, json.dumps(data).encode())


@pytest.mark.parametrize(("suite", "n"), [("numeric-check", 66), ("numeric-challenge", 36)])
def test_numeric_variants(suite: str, n: int) -> None:
    """四种策略应分别覆盖全部独立题，并与旧指标逐一相符。"""
    report = _report(suite)
    groups = _project(suite, report)["groups"]
    assert len(groups) == 4
    for group in groups:
        stats = group["summary"]
        assert stats["unique_cases"] == stats["total_trials"] == stats["eligible"] == n
        expected = report["scores"][group["ledger"]["run"]["variant"]]
        assert stats["counts"]["passed"] == expected["correct"]
        assert all(
            r["failure"]["earliest_stage"] == "numeric"
            for r in group["ledger"]["rows"]
            if "failure" in r
        )
    report["scores"]["units_local"]["correct"] -= 1
    assert _project(suite, report)["reason"] == "invalid_report"


def test_replay_repeated_locator_does_not_merge_probes() -> None:
    """同一引用位置的正反探针有不同任务编号，不能互换。"""
    suite = "numeric-replay"
    cases = []
    for key, target in zip(
        [
            "q11/E2",
            "q11/E2",
            "q11/E32",
            "q12/E4",
            "q12/E5",
            "q14/E1",
            "q14/E1",
            "q14/E4",
            "q14/E11",
            "q23/E14",
            "q23/E14",
        ],
        [
            "match",
            "review",
            "match",
            "match",
            "match",
            "match",
            "review",
            "match",
            "match",
            "skip",
            "review",
        ],
        strict=True,
    ):
        cases.append(
            {"id": key, "expected": target, "actual": target, "values": int(target != "skip")}
        )
    report = {
        "snapshot": "e84c693d54b46651e7ef0ae07456458bc71aa244a270eb088a3cff90dc4c0830",
        "probes_sha256": "e25de91c331e6878f97f726a4f33a2a6945487cec6e97a610ba17ddc42b32b14",
        "synthetic_controls": cases,
        "ungraded_history": [10, 8, 6],
    }
    (group,) = _project(suite, report)["groups"]
    assert group["summary"]["unique_cases"] == group["summary"]["eligible"] == 11
    assert group["summary"]["negative_controls"]["passed"] == 3
    cases[0] = cases[1]
    assert _project(suite, report)["reason"] == "invalid_report"
    report["snapshot"] = "0" * 64
    assert _project(suite, report)["reason"] == "fingerprint_mismatch"


def test_annotation_preserves_actual_rotations() -> None:
    """单次旋转失败不能计成整道题全部失败或全部成功。"""
    data = _report("annotation")
    (group,) = _project("annotation", data)["groups"]
    stats = group["summary"]
    assert stats["unique_cases"] == 32
    assert stats["total_trials"] == stats["eligible"] == 128
    assert stats["counts"]["abstained_correct"] == 68
    assert _project("annotation-papers", data)["reason"] == "missing_resource"
    data["marks"]["simple"][2] = "missed"
    assert _project("annotation", data)["reason"] == "invalid_report"
    data["cases"]["simple"] = "inconsistent"
    data["counts"]["correct"] -= 1
    data["counts"]["inconsistent"] = 1
    (group,) = _project("annotation", data)["groups"]
    (bad,) = [r for r in group["ledger"]["rows"] if "failure" in r]
    assert bad["attempt"] == 3 and bad["status"] == "abstained_wrong"
    assert bad["failure"]["earliest_stage"] == "locator"


def test_team_checks_branches_and_refusal_against_registration() -> None:
    """证据槽与无答案题必须按登记复核，不采信脚本的通过标记。"""
    suite = "team-contrast"
    report = _report(suite)
    groups = _project(suite, report)["groups"]
    assert len(groups) == 4
    for group in groups:
        stats = group["summary"]
        assert stats["unique_cases"] == stats["total_trials"] == stats["eligible"] == 15
        assert stats["regular"]["total"] == 12
        assert stats["negative_controls"]["total"] == 3
        assert (
            stats["regular"]["passed"]
            == report["summary"][group["ledger"]["run"]["variant"]]["complete"][0]
        )
    q = report["questions"]["q22"]["team"]
    q["refused"] = not q["refused"]
    assert _project(suite, report)["reason"] == "invalid_report"
    q["refused"] = not q["refused"]
    q["note"] = "private source"
    assert _project(suite, report)["reason"] == "invalid_report"


def test_reproduction_counts_repeat_and_guard_variants_separately() -> None:
    """复算同一题重测与负控分支不能扩充独立题数。"""
    suite = "reproduction"
    sample = '{"dimension": 64, "pairs": 4096, "levels": [-1, 1]}'
    scaled = "a53542de2a39728cec96815dcd3e1004d587d37260158243fc81ae1d2b09a1ee"
    note = "0ffd64f8efed09805fbaf7a7b90d08d27f67f236dd88df161b0a830d023cde42"

    def run(
        value: float, sha: str = scaled, source: str = note, plan: str = sample
    ) -> dict[str, Any]:
        return {
            "snapshot": {"plan": {"input_json": plan}, "plan_sha256": sha, "source_sha256": source},
            "state": "mismatch" if value == 64 else "passed",
            "approved": True,
            "measured": value,
            "backend": "docker",
        }

    latency = run(
        (0.322235 / 0.261365 - 1) * 100,
        "9c19e07db0427ec41227e5b9ec7ae0e618aede871fe581ee0944e25c1ac6ff33",
        "537fdf869a334fbdf01065061bd0d43c77490436ce56e325283a6def7e24b8b3",
        '{"heads_1_ms": 0.261365, "heads_8_ms": 0.322235}',
    )
    data = {
        "runs": {
            "latency": latency,
            "scaled": run(1),
            "repeat": run(1),
            "unscaled_control": run(
                64, "bd291fba78e9bcf1168099ec6e05a671d9e6165c89e424772182a27233b1f2f5"
            ),
        },
        "blocked": {
            "wrong_fingerprint": 40917,
            "changed_file": 40918,
            "repeat_old_revision": 40918,
        },
        "containers": {"started": 4, "remaining": 0, "forced_cleanup": 0},
        "temporary_directory_removed": True,
        "retained_old_result": True,
        "repeat_stdout_identical": True,
        "variance_ratio": 64,
    }
    main, *controls = _project(suite, data)["groups"]
    assert main["summary"]["unique_cases"] == 2
    assert main["summary"]["eligible"] == 3
    assert sum(c["summary"]["negative_controls"]["passed"] for c in controls) == 4
    assert all(c["ledger"]["run"]["source"] == "local_execution" for c in [main, *controls])
    data["blocked"]["changed_file"] = 40917
    latency.update(measured=25, state="mismatch")
    groups = _project(suite, data)["groups"]
    assert [
        r["failure"]["earliest_stage"]
        for g in groups
        for r in g["ledger"]["rows"]
        if "failure" in r
    ] == ["numeric", "approval"]
    data["runs"]["repeat"]["measured"] = None
    assert _project(suite, data)["reason"] == "invalid_report"


@pytest.mark.parametrize(
    ("suite", "missing"),
    [("annotation-papers", "本机缺少公开 PDF 样本"), ("reproduction", "Docker 或沙箱镜像不可用")],
)
def test_missing_prerequisite_has_no_scored_trials(
    tmp_path: Path, suite: str, missing: str
) -> None:
    """预检缺少资源时，执行层与逐题产物同时明确缺测。"""
    plan = build_plan(SelectionRequest(evals=("numeric-check",)))
    step = replace(plan.steps[0], eval_spec=EVAL_BY_ID[suite], missing_prerequisites=(missing,))
    _, report = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path)
    (step_report,) = report["steps"]
    assert step_report["status"] == "skipped"
    assert not step_report["metrics"]
    assert step_report["case_summary"]["reason"] == "missing_resource"
    assert not step_report["case_summary"]["groups"]


def test_evidence_injection_stays_out_of_artifacts(tmp_path: Path) -> None:
    """不合法明细不能把自定义字段带进日志、摘要、逐题产物。"""
    suite = "numeric-check"
    report = _report(suite)
    plan = build_plan(SelectionRequest(evals=(suite,)))
    report["predictions"]["pct-exact"]["raw"] = "sk-private-evidence"
    script = f"print({json.dumps(report)!r})"
    step = replace(plan.steps[0], command=(sys.executable, "-B", "-c", script))
    _, result = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path)
    summary = result["steps"][0]["case_summary"]
    assert summary["reason"] == "invalid_report" and not summary["groups"]
    assert all(
        "sk-private-evidence" not in p.read_text() for p in tmp_path.rglob("*") if p.is_file()
    )
    del report["predictions"]
    assert _project(suite, report)["reason"] == "aggregate_only"
