"""只验收真实合成研究流的可观察记录。"""

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

CLI = Path(__file__).resolve().parents[2] / "eval" / "trace_replay.py"


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """独立命令不得读取调用方的库或写入调用方项目。"""
    root = tmp_path_factory.mktemp("outside")
    result = subprocess.run(
        [sys.executable, str(CLI)],
        cwd=root,
        env={
            **os.environ,
            "QUILL_PROJECTS_DIR": str(root),
            "QUILL_DATABASE_URL": f"sqlite+aiosqlite:///{root / 'canary.db'}",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert not list(root.iterdir())
    assert "样本量" not in result.stdout + result.stderr
    return json.loads(result.stdout)


def test_scripted_replay_links_distinct_runs_to_disk_and_ledger(report: dict[str, Any]) -> None:
    """审批写入与拒绝各独立执行两次，现场、落库、导出及台账指向同一轮。"""
    expected = "甲组：样本量 72 人，训练 24 轮，使用 L2 正则化。[E1]\n乙组：样本量 24 人，训练 72 轮，未使用正则化。[E2]"
    assert report["replay_scope"] == "synthetic_only"
    assert report["ledger"]["counts"]["passed"] == 4
    assert len({c["trace_id"] for c in report["cases"]}) == 4
    for case, row in zip(report["cases"], report["ledger"]["rows"], strict=True):
        assert row["trial_id"] == case["trial_id"]
        assert row["trace_id"] == case["trace_id"]
        assert case["terminal_confirmed"] and case["last_event"] == "done"
        assert case["note_sha256"] == (
            sha256(expected.encode()).hexdigest() if case["id"] == "approve" else None
        )
        for source in ("stream", "detail", "export"):
            assert case[source]["run_id"] == case["trace_id"]
            assert case[source]["event_count"] == 2 * case["span_count"] > 10
    for name in ("approve", "reject"):
        first, second = [c for c in report["cases"] if c["id"] == name]
        assert [first["attempt"], second["attempt"]] == [1, 2]
        assert first["semantic_sha256"] == second["semantic_sha256"]
        assert second["replay_of"] == first["trial_id"]


def test_each_corrupted_capture_is_blocked_for_its_own_reason(report: dict[str, Any]) -> None:
    """从真实现场副本逐项变异；不能用无关故障或少跑负控充抵拒绝。"""
    expected = {
        "lost_frame": "sequence",
        "duplicate_frame": "sequence",
        "lost_tail": "sequence",
        "truncated": "incomplete",
        "dropped_node": "incomplete",
        "write_failure": "incomplete",
        "broken_parent": "tree",
        "duplicate_span": "export",
        "missing_detail": "snapshot",
        "missing_export": "snapshot",
        "wrong_run": "identity",
        "wrong_terminal": "terminal",
        "missing_done": "terminal",
        "duplicate_done": "terminal",
        "unconfirmed": "terminal",
        "lost_read": "business",
        "wrong_call_id": "business",
        "disk_mismatch": "write",
    }
    controls = report["negative_controls"]
    assert {c["defect_type"]: c["observed"] for c in controls} == expected
    assert report["summary"]["negative_controls_caught"] == len(controls) == len(expected)
    assert all(c["caught"] and c["trial_id"] == report["cases"][0]["trial_id"] for c in controls)


def test_paused_snapshot_blocks_cli_even_after_done() -> None:
    """实际污染第二轮的输入，保留逐题归因，完成事件不能让进程成功退出。"""
    result = subprocess.run(
        [sys.executable, str(CLI), "--inject", "wrong_terminal"],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["summary"]["eligible"] == 4
    assert report["ledger"]["counts"]["failed"] == 1
    case = report["cases"][1]
    assert case["last_event"] == "done" and case["terminal_confirmed"] is False
    assert case["issue"] == "terminal" and case["injected"] == "wrong_terminal"
    assert report["ledger"]["rows"][1]["failure"]["earliest_stage"] == "terminal"


def test_wrong_public_call_id_blocks_cli() -> None:
    """改动公开审批关联 ID 必须在业务回执层被识别，不能被重映射后放过。"""
    result = subprocess.run(
        [sys.executable, str(CLI), "--inject", "wrong_call_id"],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["summary"]["eligible"] == 4
    assert report["ledger"]["counts"]["failed"] == 1
    case = report["cases"][1]
    assert case["issue"] == "business" and case["terminal_confirmed"] is False
    assert report["ledger"]["rows"][1]["failure"]["earliest_stage"] == "tool"


def test_unregistered_material_is_never_replayed(tmp_path: Path) -> None:
    """替换内置材料后须在启动研究流之前拒绝，缺测留空且不回显。"""
    copy = tmp_path / CLI.name
    copy.write_bytes(CLI.read_bytes())
    data = tmp_path / "datasets" / "research-goal.v1.json"
    data.parent.mkdir()
    source = json.loads((CLI.parent / "datasets" / data.name).read_bytes())
    source["question"] = "sk-NOT-A-REAL-KEY 原文不得复演"
    data.write_text(json.dumps(source, ensure_ascii=False))
    result = subprocess.run(
        [sys.executable, str(copy)],
        env={**os.environ, "PYTHONPATH": str(CLI.parent)},
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1 and b"NOT-A-REAL-KEY" not in result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["ledger"]["counts"]["missing_unknown"] == 4
    assert report["summary"]["eligible"] == report["summary"]["negative_controls_caught"] == 0
    assert all(c["trace_id"] is None and c["issue"] == "fixture" for c in report["cases"])


def test_redacted_span_receipts_explain_why_done_can_mean_no_write(report: dict[str, Any]) -> None:
    """可从导出的父子关系、首末帧编号及审批状态复核结果，无需业务原文。"""
    for case in report["cases"]:
        spans = case["spans"]
        assert spans[0]["span_id"] == case["trace_id"] and spans[0]["parent_span_id"] is None
        assert {s["parent_span_id"] for s in spans[1:]} <= {s["span_id"] for s in spans}
        changes = [i for s in spans for i in s["frames"]]
        assert sorted(changes) == list(range(1, case["stream"]["event_count"] + 1))
        assert all(s["frames"][0] < s["frames"][1] for s in spans)
        writes = [s for s in spans if s["name"] == "write_note"]
        assert [s["kind"] for s in writes] == ["approval", "tool"]
        assert {s["status"] for s in writes} == (
            {"completed"} if case["id"] == "approve" else {"rejected"}
        )
        assert all("arguments" not in s and "content" not in s for s in spans)
