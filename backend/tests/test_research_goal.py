"""跨篇研究笔记的写入边界与客观验收。"""

import asyncio
import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from quill_agent.agent.tools import EvidenceRegistry, ToolContext, execute_tool


def test_unregistered_citation_blocks_publication_but_plain_note_is_allowed(tmp_path: Path) -> None:
    """即使批准也不发布含未知编号的笔记，普通手记不要求研究证据。"""
    ctx = ToolContext(project_id="main", projects_dir=tmp_path)
    path = tmp_path / "main" / "notes" / "draft.md"

    async def scenario() -> None:
        registry = EvidenceRegistry()
        args = {"filename": "draft.md", "content": "样本量 72 人 [E99]"}
        result = await execute_tool("write_note", args, ctx, registry)
        assert not result.ok and result.error == "invalid_citation"
        assert not path.exists()
        args["content"] = "周五复核 [Experiment] 的原始记录"
        assert (await execute_tool("write_note", args, ctx, registry)).ok
        assert path.read_text() == args["content"]

    asyncio.run(scenario())


def test_approved_comparison_is_bound_to_both_original_passages(tmp_path: Path) -> None:
    """独立答案核对真实落盘摘要，外部数据库和项目目录不得触碰。"""
    cli = Path(__file__).resolve().parents[2] / "eval" / "research_goal.py"
    result = subprocess.run(
        [sys.executable, str(cli), "--case", "approve"],
        cwd=tmp_path,
        env={
            **os.environ,
            "QUILL_PROJECTS_DIR": str(tmp_path),
            "QUILL_DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'canary.db'}",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert not list(tmp_path.iterdir())
    report = json.loads(result.stdout)
    (case,) = report["cases"]
    (trial,) = report["ledger"]["rows"]
    assert case["trial_id"] == trial["trial_id"] and case["trace_id"] == trial["trace_id"]
    assert case["terminal_confirmed"] and case["checks"]["locators"]
    expected = "甲组：样本量 72 人，训练 24 轮，使用 L2 正则化。[E1]\n乙组：样本量 24 人，训练 72 轮，未使用正则化。[E2]"
    assert case["note_sha256"] == sha256(expected.encode()).hexdigest()
    assert "样本量" not in json.dumps(report, ensure_ascii=False)


@pytest.fixture(scope="module")
def full_report() -> dict[str, Any]:
    """同一轮验收结果同时用于核对审批、负控和重启。"""
    cli = Path(__file__).resolve().parents[2] / "eval" / "research_goal.py"
    return json.loads(subprocess.check_output([sys.executable, str(cli)]))


def test_decline_conflict_source_change_and_controls_never_publish_a_new_note(
    full_report: dict[str, Any],
) -> None:
    """换版和假引用必须实际触发拦截，同名冲突保留审批期间出现的人工文件。"""
    report = full_report
    cases = {case["id"]: case for case in report["cases"]}
    for name in ("reject", "changed", "insufficient", "forged"):
        assert cases[name]["note_sha256"] is None and cases[name]["terminal_confirmed"]
    assert cases["conflict"]["note_sha256"] == sha256("人工修订\r\n".encode()).hexdigest()
    assert cases["changed"]["checks"]["version_blocked"]
    assert cases["forged"]["checks"]["invalid_citation"]
    assert cases["insufficient"]["checks"]["abstention"]
    assert report["ledger"]["counts"]["abstained_correct"] == 1
    assert report["summary"]["negative_controls_caught"] == 3


def test_expired_approval_and_restart_cannot_replay_a_write(full_report: dict[str, Any]) -> None:
    """授权前断开需重新确认，写入后进程切换保留人工改稿和已登记证据。"""
    report = full_report
    cases = {case["id"]: case for case in report["cases"]}
    for name in ("reconnect", "restart"):
        assert cases[name]["checks"]["old_approval_expired"]
        assert cases[name]["checks"]["resume_once"]
        assert cases[name]["checks"]["locators"]
    assert cases["reconnect"]["note_sha256"] is None
    assert cases["restart"]["note_sha256"] == sha256("人工修订\r\n".encode()).hexdigest()
    assert cases["restart"]["checks"]["persisted_before_restart"]
    assert cases["restart"]["citations"] == {"alpha": "E2", "beta": "E1"}
    assert (
        sum(
            e["event"] == "tool_call" and e["tool"] == "write_note"
            for e in cases["restart"]["trace"]
        )
        == 1
    )


def _fault(tmp_path: Path, *, invalid_source: bool) -> subprocess.CompletedProcess[bytes]:
    repo = Path(__file__).resolve().parents[2]
    cli = tmp_path / "research_goal.py"
    cli.write_bytes((repo / "eval" / cli.name).read_bytes())
    fixture = tmp_path / "datasets" / "research-goal.v1.json"
    fixture.parent.mkdir()
    data = json.loads((repo / "eval" / "datasets" / fixture.name).read_bytes())
    if invalid_source:
        data["sources"]["alpha"] = "\x00DO_NOT_LOG"
    else:
        data["scripted_answer"] = data["claims"][0] + "[E2]\n" + data["claims"][1] + "[E1]"
    fixture.write_text(json.dumps(data))
    return subprocess.run(
        [sys.executable, str(cli), "--case", "approve"],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(repo / "eval"), str(repo / "backend" / "src")]),
        },
        capture_output=True,
        check=False,
    )


def test_swapped_citations_block_preview_but_original_goal_still_fails(tmp_path: Path) -> None:
    """合法错引被挡住不等于原任务成功，终态须有明确的拒绝记录。"""
    result = _fault(tmp_path, invalid_source=False)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    (case,) = report["cases"]
    fixture = tmp_path / "datasets" / "research-goal.v1.json"
    assert sha256(fixture.read_bytes()).hexdigest() == (
        "25338c3dcf729698cbe3c9ba65f6a4e75433f3fcb227ed331e74264ba7841ab0"
    )
    assert not case["checks"]["published"] and case["note_sha256"] is None
    assert not case["checks"]["locators"] and not case["passed"]
    assert case["terminal_confirmed"] and case["last_event"] == "done"
    assert report["ledger"]["rows"][0]["status"] == "failed"
    assert report["ledger"]["rows"][0]["failure"]["earliest_stage"] == "locator"
    assert report["ledger"]["rows"][0]["failure"]["category"] == "LOCATOR"
    assert report["ledger"]["rows"][0]["failure"]["unknown_items"] == []
    assert case["diagnosis"]["protection"] == "blocked"
    assert case["diagnosis"]["approval"] == "absent"
    assert case["diagnosis"]["disk"] == "absent"
    assert case["diagnosis"]["grading"] == "verified"
    (receipt,) = case["native_runs"]
    assert receipt["write_calls"] == 0 and receipt["approval"] is None
    assert receipt["write"] == "skipped"
    actions = [event for event in case["trace"] if event.get("tool") == "write_note"]
    assert actions == [
        {
            "event": "tool_result",
            "tool": "write_note",
            "ok": False,
            "error": "citation_conflict",
            "registered": 0,
        }
    ]


def test_unparseable_source_keeps_the_missing_trial_and_omits_payload(tmp_path: Path) -> None:
    """运行时缺测仍保留计划分母，不回显异常或原始材料。"""
    result = _fault(tmp_path, invalid_source=True)
    assert result.returncode == 1
    assert b"DO_NOT_LOG" not in result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["ledger"]["counts"]["missing_unknown"] == 1
    assert report["ledger"]["rows"][0]["trace_id"] is None
    assert report["cases"][0]["native_runs"] == []
    assert report["cases"][0]["native_status"] == "missing"
    assert not report["cases"][0]["terminal_confirmed"]


def test_native_goal_receipts_link_each_turn_to_history(full_report: dict[str, Any]) -> None:
    """每题指向最后的后端运行。中途断开只核实已收前缀与暂停快照。"""
    ledger = full_report["ledger"]
    ids = set()
    for case, trial in zip(full_report["cases"], ledger["rows"], strict=True):
        assert case["native_status"] == "verified"
        runs = case["native_runs"]
        assert case["trace_id"] == trial["trace_id"] == runs[-1]["run_id"]
        assert len(runs) == (2 if case["id"] in {"restart", "reconnect"} else 1)
        for run in runs:
            key = run["run_id"]
            assert key not in ids and key not in {ledger["run"]["run_id"], trial["trial_id"]}
            ids.add(key)
            assert len(key) == 12
            for source in ("stream", "detail", "export", "history"):
                assert run[source]["run_id"] == key
            assert run["detail"]["event_count"] == run["export"]["event_count"] > 0
        assert runs[-1]["status"] == ("failed" if case["id"] == "changed" else "completed")
        assert runs[-1]["stream"]["event_count"] == runs[-1]["detail"]["event_count"]
        if len(runs) == 2:
            assert runs[0]["status"] == "paused"
            assert runs[0]["stream"]["event_count"] < runs[0]["detail"]["event_count"]
    assert len(ids) == 10
