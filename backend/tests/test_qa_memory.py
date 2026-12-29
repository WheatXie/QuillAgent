"""逐题口径核对。机器报告仅在子进程管道与内存之间传递。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from scripts.qa_lib.case_registry import project_cases  # noqa: E402
from scripts.qa_lib.catalog import EVAL_BY_ID  # noqa: E402


def _report(suite: str) -> dict[str, Any]:
    spec = EVAL_BY_ID[suite]
    return json.loads(
        subprocess.check_output(
            [sys.executable, "-B", spec.script, *spec.args],
            cwd=ROOT,
            env={"PATH": os.defpath, "PYTHONPATH": "backend/src", "PYTHON_DOTENV_DISABLED": "1"},
        )
    )


def _project(suite: str, report: dict[str, Any]) -> dict[str, Any]:
    return project_cases(suite, json.dumps(report).encode())


def test_memory_check() -> None:
    """记忆选择按整组计分，空选集是具体选择结果。"""
    suite = "memory-check"
    report = _report(suite)
    groups = _project(suite, report)["groups"]
    assert len(groups) == 3
    for group in groups:
        run = group["ledger"]["run"]
        assert run["source"] == "local_execution"
        summary = group["summary"]
        assert summary["eligible"] == 20
        assert summary["counts"]["passed"] == report[run["variant"]]["exact_sets"]
        assert summary["negative_controls"]["total"] == 4
        assert summary["negative_controls"]["failed"] == report[run["variant"]]["false_alarms"]
    report["memory"]["exact_sets"] += 1
    assert _project(suite, report)["reason"] == "invalid_report"


def test_paired_revisions() -> None:
    """两个真实历史提交在本机执行，不能冒充新版本。"""
    suite = "memory-paired"
    report = _report(suite)
    groups = _project(suite, report)["groups"]
    assert len(groups) == 6
    scores = {}
    for group in groups:
        run = group["ledger"]["run"]
        assert run["source"] == "local_execution"
        scores[run["variant"], group["summary"]["eligible"]] = group["summary"]["counts"]["passed"]
    assert scores["208dbaa", 40] == 27 and scores["c4ae3db", 40] == 20
    assert (
        scores["208dbaa", 104] == report["datasets"]["dev_104"]["policies"]["208dbaa"]["exact_sets"]
    )
    report["sources"]["208dbaa"]["commit"] = "0" * 40
    assert _project(suite, report)["reason"] == "invalid_report"


@pytest.mark.parametrize(("suite", "n"), [("memory-arena", 104), ("memory-arena-blind", 40)])
def test_arena_partitions(suite: str, n: int) -> None:
    """历史缓存失效的五题仅在本地回退计分，不作为模型预测。"""
    report = _report(suite)
    groups = _project(suite, report)["groups"]
    assert len(groups) == (18 if n == 40 else 8)
    full = [g for g in groups if g["summary"]["eligible"] == n]
    assert len(full) == 8
    for g in full:
        run = g["ledger"]["run"]
        assert g["summary"]["counts"]["passed"] == report["results"][run["variant"]]["exact_sets"]
        if run["variant"] in ("previous", "semantic"):
            assert run["source"] == "frozen_replay"
    if n == 40:
        visible = [g for g in groups if g["summary"]["eligible"] == 35]
        assert len(visible) == 9
        for g in visible:
            assert g["summary"]["counts"]["skipped"] == 5
            assert (
                g["summary"]["counts"]["passed"]
                == report["returned_only"][g["ledger"]["run"]["variant"]]["exact_sets"]
            )
        (fallback,) = [g for g in groups if g["summary"]["eligible"] == 5]
        assert fallback["ledger"]["run"]["source"] == "local_execution"
        assert fallback["summary"]["counts"]["skipped"] == 35
        report["rows"][0]["llm_error"] = not report["rows"][0]["llm_error"]
    else:
        report["rows"][0]["id"] = report["rows"][1]["id"]
    assert _project(suite, report)["reason"] == "invalid_report"


def test_unknown_and_missing_are_not_wrong() -> None:
    """缺明细、冲突和来源不可信不能生成失败题。"""
    suite = "memory-check"
    report = _report(suite)
    report["stress_chars"]["question"] = "sk-injected"
    assert _project(suite, report) == {
        "schema_version": 1,
        "suite": suite,
        "reason": "invalid_report",
        "groups": [],
    }
    del report["stress_chars"]["question"]
    report["details"].pop()
    assert _project(suite, report)["reason"] == "invalid_report"
    del report["details"]
    assert _project(suite, report)["reason"] == "aggregate_only"
    assert project_cases(suite, None)["reason"] == "report_missing"
