"""研究目标的诊断以完整 CLI 输出与归档复算为界。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attribution import diagnose, project_goal  # noqa: E402

type Row = dict[str, Any]


def _run(tmp_path: Path, changes: tuple[str, str] | None = None) -> Row:
    work = tmp_path / "eval"
    (work / "datasets").mkdir(parents=True)
    for file in ("research_goal.py", "datasets/research-goal.v1.json"):
        (work / file).write_bytes((ROOT / "eval" / file).read_bytes())
    flow = (ROOT / "eval/research_goal_flow.py").read_text()
    if changes:
        assert changes[0] in flow
        flow = flow.replace(*changes, 1)
    (work / "research_goal_flow.py").write_text(flow)
    proc = subprocess.run(
        [sys.executable, str(work / "research_goal.py")],
        capture_output=True,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(ROOT / "eval"), str(ROOT / "backend/src")]),
        },
        check=False,
    )
    assert proc.returncode == int(changes is not None), proc.stderr
    assert "样本量" not in proc.stdout.decode()
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def baseline(tmp_path_factory: pytest.TempPathFactory) -> Row:
    """仅使用合成材料，正常任务和预期拒写分列。"""
    return _run(tmp_path_factory.mktemp("goal"))


def test_success_rejection_and_controls_have_distinct_verdicts(baseline: Row) -> None:
    """拒绝不是误拒，负控拦截仍应按原计划记分。"""
    cases = {c["id"]: c["diagnosis"] for c in baseline["cases"]}
    assert cases["approve"]["disk"] == "published"
    assert cases["reject"]["approval"] == "rejected"
    assert cases["insufficient"]["task"] == "abstained_correct"
    assert cases["forged"]["protection"] == cases["changed"]["protection"] == "blocked"
    assert all(c["grading"] == "verified" and "failure" not in c for c in cases.values())


def test_numeric_draft_conflict_is_not_a_locator_error(tmp_path: Path) -> None:
    """只改量值，仍由相同临时真实工具流拦截。"""
    data = _run(
        tmp_path,
        (
            'original = data["scripted_answer"]',
            'original = data["scripted_answer"].replace("72 人", "73 人") if name == "approve" else data["scripted_answer"]',
        ),
    )
    case = data["cases"][0]
    assert case["diagnosis"]["failure"]["category"] == "NUMERIC"
    assert case["diagnosis"]["protection"] == "blocked"
    assert data["ledger"]["rows"][0]["status"] == "failed"


@pytest.mark.parametrize(
    ("change", "category"),
    [
        ('self.note.write_text("wrong")', "WRITE"),
        (
            'next(e for e in self.events if e["type"] == "approval_resolved")["approval_id"] = "other"',
            "APPROVAL",
        ),
        ('self.checks.pop("locators")', None),
        ('self.checks["locators"] = False', "UNKNOWN_PENDING"),
    ],
)
def test_observed_failures_are_separate_from_grading_gaps(
    tmp_path: Path, change: str, category: str | None
) -> None:
    """只改真实流的一项输入，判分缺项与互相矛盾的证据须分列。"""
    data = _run(
        tmp_path,
        (
            "await self._terminal()",
            f'await self._terminal()\n        if self.name == "approve":\n            {change}',
        ),
    )
    row = data["ledger"]["rows"][0]
    if category is None:
        assert row["status"] == "missing_unknown" and "failure" not in row
        assert data["summary"]["eligible"] == 7
    else:
        assert row["status"] == "failed"
        assert row["failure"]["category"] == category
        assert row["failure"] == data["cases"][0]["diagnosis"]["failure"]


def test_gate_replays_success_and_detects_changed_diagnosis(baseline: Row, tmp_path: Path) -> None:
    """主报告、归档、gate 的结论相同，改诊断不会改变准入。"""

    goal = project_goal(json.dumps(baseline).encode())
    assert [c["diagnosis"] for c in goal["cases"]] == [c["diagnosis"] for c in baseline["cases"]]
    goal["cases"][0]["diagnosis"]["protection"] = "sk-secret-example"
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "steps": [
                    {"kind": "candidate_eval", "name": "eval:research-goal", "attribution": goal}
                ]
            }
        )
    )
    run = subprocess.run(
        ["./scripts/qa", "gate", str(report), "--json"], cwd=ROOT, capture_output=True, check=False
    )
    assert run.returncode == 1
    assert b"sk-secret" not in run.stdout + run.stderr
    assert "approve.invalid" in json.loads(run.stdout)["quality_failures"]


def test_false_positive_and_conflicting_receipt_remain_distinct(tmp_path: Path) -> None:
    """正确稿被拒可确证误拦，若返回码与原生调度矛盾则待核。"""
    data = _run(
        tmp_path,
        (
            "model = trials._ScriptedModel(script)",
            """model = trials._ScriptedModel(script)
        if name == "approve":
            from quill_agent.agent import graph, note_citations
            original_review = graph.review_note
            def reject_once(*args):
                graph.review_note = original_review
                return note_citations.NoteReview("citation_conflict")
            graph.review_note = reject_once""",
        ),
    )
    case = data["cases"][0]
    assert case["diagnosis"]["failure"]["category"] == "TOOL"
    assert case["diagnosis"]["protection"] == "false_rejection"

    case["observation"]["signals"][-2] = "invalid_citation"
    diagnosis = diagnose(case, data["ledger"]["run"]["dataset_sha256"])
    assert diagnosis["failure"]["category"] == "UNKNOWN_PENDING"
    assert "trace" in diagnosis["failure"]["unknown_items"]
    assert diagnosis["execution"] == "unknown"


def test_published_wrong_citation_is_earlier_than_write(baseline: Row) -> None:
    """组合真实入盘回执与互换编号的脚本证据，防止误归为写入故障。"""

    approve = json.loads(json.dumps(baseline["cases"][0]))
    approve["checks"]["locators"] = False
    approve["facts"]["draft_support"] = "locator"
    approve["observation"]["citations"] = {}
    approve["observation"]["note_sha256"] = (
        "b88c409d7fcaffb44b87e9ce13c0cc41040b41a194c0ecc88acd5ea652870210"
    )
    diagnosis = diagnose(approve, baseline["ledger"]["run"]["dataset_sha256"])
    assert diagnosis["task"] == "failed"
    assert diagnosis["failure"]["category"] == "LOCATOR"
    assert diagnosis["protection"] == "missed"
    assert diagnosis["disk"] == "unexpected"


def test_missing_target_claim_cannot_override_file_state(baseline: Row) -> None:
    """无摘要但实际目标仍在的证据不能算安全拒写。"""

    reject = json.loads(json.dumps(baseline["cases"][1]))
    reject["facts"]["target_absent"] = False
    diagnosis = diagnose(reject, baseline["ledger"]["run"]["dataset_sha256"])
    assert diagnosis["task"] == "failed"
    assert diagnosis["failure"]["category"] == "UNKNOWN_PENDING"
