"""逐题产物只收录登记判据，执行、质量与归档互相独立。"""

import json
import subprocess
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from qa_state_fixture import assert_state_rejections

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib import cases_qasper  # noqa: E402
from qa_lib.case_projection import Adapter, Group, Row  # noqa: E402
from qa_lib.case_registry import ADAPTERS, project_cases  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def test_state_current_trials_are_separate_from_history(tmp_path: Path) -> None:
    """仅本次真实脚本运行有逐题证据，不把负控或归档汇总混入常规题。"""
    plan = build_plan(SelectionRequest(evals=("agent-state",)))
    code, report = execute_plan(plan, out_root=tmp_path)
    assert_state_rejections(code, report)
    step = report["steps"][0]
    assert "candidate_gate" not in report
    assert report["coverage"]["agent-state"]["per_case_available"]
    index = step["case_summary"]
    assert index["history"] == {"baseline_id": "agent-state-v1", "reason": "aggregate_only"}
    directory = Path(report["report_dir"])
    (group,) = json.loads((directory / index["path"]).read_text())["groups"]
    assert sha256((directory / index["path"]).read_bytes()).hexdigest() == index["sha256"]
    assert [o["trial_id"] for o in group["observations"]] == [
        r["trial_id"] for r in group["ledger"]["rows"]
    ]
    summary = group["summary"]
    assert summary == index["groups"][0]["summary"]
    assert summary["unique_cases"] == summary["total_trials"] == summary["eligible"] == 15
    assert summary["regular"]["passed"] == 9
    assert summary["negative_controls"]["passed"] == 4
    assert group["controls"]["neg_forged_citation_leaked"] == "legacy_forged_citation_leak"
    assert group["ledger"]["run"]["source"] == "synthetic"
    assert group["grading_source"] == "local_execution"
    assert len(group["ledger"]["rows"]) == 15
    assert "neg_legacy_note_overwrite" not in json.dumps(report)
    for path in directory.rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert all(
                term not in text for term in ["FlashAttention", "[E99]", "final_answer", "call_id"]
            )


def test_qasper_frozen_replay_projects_two_complete_variant_groups() -> None:
    """Project only pinned QASPER case statuses, coverage exclusions, and retrieval failures."""
    raw = subprocess.run(
        [sys.executable, "-S", str(ROOT / "eval/qasper_evidence.py")],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout
    detail = project_cases("qasper-evidence", raw)

    assert detail["reason"] is None
    assert len(detail["groups"]) == 2
    for group in detail["groups"]:
        summary = group["summary"]
        assert group["ledger"]["run"]["source"] == "frozen_replay"
        assert group["grading_source"] == "local_execution"
        assert summary["unique_cases"] == summary["total_trials"] == 1005
        assert summary["eligible"] == summary["regular"]["eligible"] == 888
        assert summary["counts"]["skipped"] == 117
        assert summary["negative_controls"]["total"] == 0
        assert summary["categories"]["RETRIEVAL"] == summary["regular"]["failed"]
        assert len(group["observations"]) == 1005
        assert [obs["trial_id"] for obs in group["observations"]] == [
            row["trial_id"] for row in group["ledger"]["rows"]
        ]
        assert all(obs["reason"] == "excluded" for obs in group["observations"] if obs["reason"])
        assert all(
            row["failure"]["earliest_stage"] == "retrieval"
            for row in group["ledger"]["rows"]
            if row["status"] == "failed"
        )


def test_qasper_adapter_refuses_missing_and_mismatched_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No snapshot and wrong fingerprint yield an explicit gap with no fabricated rows."""
    raw = subprocess.run(
        [sys.executable, "-S", str(ROOT / "eval/qasper_evidence.py")],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout
    payload = json.loads(raw)
    payload["snapshot_sha256"] = "0" * 64
    mismatch = project_cases("qasper-evidence", json.dumps(payload).encode())
    assert mismatch["reason"] == "fingerprint_mismatch"
    assert mismatch["groups"] == []

    monkeypatch.setattr(cases_qasper, "_SNAPSHOT_PATH", tmp_path / "missing.json.gz")
    missing = project_cases("qasper-evidence", raw)
    assert missing["reason"] == "missing_resource"
    assert missing["groups"] == []


def _case(task: str, *violations: str) -> Row:
    return {
        "id": task,
        "kind": "trial",
        "negative_control": False,
        "grade_passed": not violations,
        "passed": not violations,
        "expected_grade_pass": True,
        "trajectory": {"passed": True, "violations": [], "tool_calls": ["sk-private-call"]},
        "outcome": {"passed": not violations, "violations": list(violations)},
    }


def _report(*cases: Row) -> bytes:
    return json.dumps(
        {
            "schema_version": "state-trials.v1",
            "execution_mode": "offline_scripted_model",
            "dataset": "eval/datasets/state-trials.v1.json",
            "cases": cases,
        }
    ).encode()


def _execute(tmp_path: Path, raw: bytes, exit_code: int) -> Row:
    plan = build_plan(SelectionRequest(evals=("agent-state",)))
    script = f"import sys;sys.stdout.buffer.write({raw!r});sys.exit({exit_code})"
    step = replace(plan.steps[0], command=(sys.executable, "-B", "-c", script))
    code, report = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path)
    assert code == 1
    assert report["steps"][0]["exit_code"] == exit_code
    assert "candidate_gate" not in report
    return report


def test_partial_nonzero_keeps_known_failures_and_reserves_missing(tmp_path: Path) -> None:
    """有证可归因、根因待核和缺证分列，工具调用、自由标签及异常原文不得落盘。"""
    raw = _report(
        _case("write_note_approved", "note_missing:sk-private-body"),
        _case("single_paper_scope_guard", "sk-private-reason"),
        _case("grounded_search_and_read"),
    )
    report = _execute(tmp_path, raw, 7)
    step = report["steps"][0]
    assert step["status"] == "failed" and not step["metrics"]
    assert step["case_summary"]["reason"] == "incomplete_trials"
    root = Path(report["report_dir"])
    (group,) = json.loads((root / step["case_summary"]["path"]).read_text())["groups"]
    assert group["summary"]["eligible"] == 3
    assert group["summary"]["categories"] == {"WRITE": 1, "UNKNOWN_PENDING": 1}
    assert group["summary"]["counts"]["missing_unknown"] == 12
    assert group["summary"]["negative_controls"]["eligible"] == 0
    assert all("sk-private" not in path.read_text() for path in root.rglob("*") if path.is_file())


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"", "report_missing"),
        (b"sk-private-secret", "invalid_report"),
        (b'{"a":1,"a":2}', "invalid_report"),
        (_report(), "no_details"),
        (_report(_case("ordinary_looking_id")), "invalid_report"),
        (_report(*[_case("write_note_approved")] * 16), "invalid_report"),
        (_report(_case("write_note_approved"), _case("write_note_approved")), "invalid_report"),
        (
            _report(_case("write_note_approved")).replace(b"state-trials.v1", b"state-trials.v2"),
            "invalid_report",
        ),
        (
            _report(_case("write_note_approved")).replace(b"offline_scripted_model", b"live_model"),
            "invalid_report",
        ),
    ],
)
def test_invalid_or_missing_reports_never_score(tmp_path: Path, raw: bytes, reason: str) -> None:
    """无报告、越界、重复、非法来源和解析异常均不冒充执行质量。"""
    report = _execute(tmp_path, raw, 0)
    assert not report["coverage"]["agent-state"]["per_case_available"]
    index = report["steps"][0]["case_summary"]
    assert (index["reason"], index["groups"]) == (reason, [])
    assert "sk-private" not in json.dumps(report)


def test_control_miss_on_metric_failure(tmp_path: Path) -> None:
    """即使旧聚合解析失败，也单独保留负控漏检及其原登记缺陷。"""
    case = _case("neg_useless_duplicate_calls")
    case.update(
        kind="negative_control",
        negative_control=True,
        expected_grade_pass=False,
        defect_type="redundant_duplicate_tool_calls",
        passed=False,
    )
    report = _execute(tmp_path, _report(case), 0)
    step = report["steps"][0]
    assert step["diagnostics"]["category"] == "invalid_metrics"
    summary = step["case_summary"]["groups"][0]["summary"]
    assert summary["categories"] == {"GRADING": 1}
    assert summary["negative_controls"] == {"total": 4, "passed": 0, "failed": 1, "eligible": 1}
    assert summary["regular"]["eligible"] == 0


@pytest.mark.parametrize(
    "mode",
    [
        "duplicate",
        "empty",
        "overflow",
        "raw",
        "negative",
        "unknown",
        "secret",
        "invalid_stage",
        "invalid_digest",
    ],
)
def test_adapter_output_must_match_registered_plan(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """新适配器不得重复同口径、扩大上限或通过扩展字段绕过脱敏。"""
    row: Row = {"task_id": "q1", "status": "passed"}
    group = Group("fixture.v1", "a" * 64, "v1", "base", "synthetic", {"q1": 1}, [row])
    groups = [group]
    if mode == "duplicate":
        groups.append(group)
    if mode == "empty":
        groups = []
    if mode == "raw":
        row["trace_id"] = "arbitrary-text"
    if mode == "negative":
        row["measurements"] = {"latency_ms": -1}
    if mode == "unknown":
        row["task_id"] = "unregistered"
    if mode == "secret":
        row.update(status="skipped", reason="arbitrary-text")
    if mode.startswith("invalid"):
        row.update(
            status="failed",
            failure={
                "earliest_stage": "write" if mode == "invalid_digest" else "arbitrary-text",
                "evidence_sha256": "arbitrary-text" if mode == "invalid_digest" else "a" * 64,
            },
        )
    monkeypatch.setitem(
        ADAPTERS,
        "agent-state",
        Adapter(lambda _: groups, 0 if mode == "overflow" else 2, "synthetic"),
    )
    result = project_cases("agent-state", b"{}")
    assert (result["reason"], result["groups"]) == ("invalid_report", [])


def test_broken_verdict_is_local_to_registered_trial() -> None:
    """个别题次判分矛盾不能污染同一报告内其余可核查的题次。"""
    bad = _case("write_note_approved")
    bad["trajectory"]["passed"] = "true"
    result = project_cases("agent-state", _report(bad, _case("batch_limit_exceeded")))
    assert result["reason"] == "incomplete_trials"
    (group,) = result["groups"]
    assert group["summary"]["eligible"] == 1
    assert group["summary"]["counts"]["missing_unknown"] == 14
    assert sum(o["reason"] == "invalid_result" for o in group["observations"]) == 1
