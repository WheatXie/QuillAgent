"""历史记录只按各自的原始题次、切分与证据粒度复算。"""

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


@pytest.fixture
def archive(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """只接入仓库内的离线适配器。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "eval"))
    return importlib.import_module("historical_cases")


def test_reliability(archive: ModuleType) -> None:
    """两版共 48 题次，已证定位匹配失败，不可认定为检索遗漏。"""
    result = archive.build_archive()
    for version, passed in [("c4ae3db", 22), ("208dbaa", 21)]:
        name = f"reliability.{version}"
        report = result["ledgers"][name]
        summary = result["summaries"][name]
        assert summary["unique_cases"] == 8
        assert summary["all_attempts_passed"] == 6
        assert summary["eligible"] == report["total_trials"] == 24
        assert report["counts"]["passed"] + report["counts"]["abstained_correct"] == passed
        assert report["counts"]["failed"] == 24 - passed
        for row in report["rows"]:
            if row["status"] == "failed":
                assert row["failure"]["category"] == "UNKNOWN_PENDING"
                assert row["failure"]["earliest_stage"] == "locator"
                assert set(row["failure"]["unknown_items"]) == {"retrieval", "parse", "grading"}


def test_transfer(archive: ModuleType) -> None:
    """H47 属于 H32，原窗、字面裁剪、追加居中和语义探索可逐项查到。"""
    result = archive.build_archive()
    ledgers = result["ledgers"]
    expected = {"full": 9, "prefix": 1, "query": 1, "center": 6, "semantic": 7}
    for strategy, count in expected.items():
        report = ledgers[f"H32.convex.{strategy}"]
        assert report["total_trials"] == 32
        assert report["counts"]["passed"] == count
        row = next(r for r in report["rows"] if r["task_id"] == "H47")
        if strategy in {"full", "center"}:
            assert row["status"] == "passed"
        else:
            assert row["failure"]["category"] == "CROP"
    assert ledgers["D16.rrf.full"]["total_trials"] == 16
    assert ledgers["H32.rrf.full"]["counts"]["passed"] == 6
    assert (
        ledgers["H32.convex.center"]["run"]["scope"] != ledgers["H32.convex.prefix"]["run"]["scope"]
    )
    assert any(
        item["task_id"] == "H47"
        for item in result["pairs"]["H32.convex.center--H32.convex.semantic"]["regressed"]
    )


def test_ranking(archive: ModuleType) -> None:
    """确认集按 nDCG 报主指标，失败只按另列的完整找全诊断计。"""
    result = archive.build_archive()
    for system, ndcg in [("rrf", 0.698050), ("convex", 0.714147)]:
        summary = result["summaries"][f"scifact.{system}"]
        assert summary["unique_cases"] == 300
        assert summary["ndcg_at_10"] == pytest.approx(ndcg, abs=0.000001)
        assert result["ledgers"][f"scifact.{system}"]["run"]["comparability_key"] == "complete.at10"


def test_industry(archive: ModuleType) -> None:
    """摘要核验保留有争议题，32 改写只与原题子集配对。"""
    reports = archive.build_archive()["ledgers"]
    strict = reports["industry.strict"]
    assert strict["counts"]["abstained_correct"] == 16
    assert strict["counts"]["passed"] == 108
    assert {
        row["task_id"]
        for row in strict["rows"]
        if row.get("failure", {}).get("category") == "UNKNOWN_PENDING"
    } == {"Q022", "X013b"}
    assert reports["industry.original.bm25"]["counts"]["passed"] == 106
    assert reports["industry.rewrite.rrf"]["total_trials"] == 32
    assert reports["industry.paired.rrf"]["total_trials"] == 32


def test_compression(archive: ModuleType) -> None:
    """拒答题无关键证据目标，不影响 30 条证据的可见数。"""
    result = archive.build_archive()
    for variant, visible, estimate in [
        ("raw", 28, 469849),
        ("c4ae3db", 19, 217130),
        ("208dbaa_default", 26, 234506),
    ]:
        name = f"compression.{variant}"
        summary = result["summaries"][name]
        assert summary["visible"] == visible
        assert summary["required"] == 30
        assert summary["eligible"] == 11
        assert summary["approx_tokens"] == estimate
        assert summary["billing_equivalent"] is False
        assert result["ledgers"][name]["counts"]["skipped"] == 3
        assert all(row["tokens"] is None for row in result["ledgers"][name]["rows"])


def test_memory(archive: ModuleType) -> None:
    """历史 Git 版本重跑标为本地执行，误带和召回分列。"""
    if any(
        subprocess.run(
            ["git", "rev-parse", "--verify", f"{rev}^{{commit}}"],
            capture_output=True,
            check=False,
            cwd=Path(__file__).resolve().parent,
        ).returncode
        for rev in ("c4ae3db", "208dbaa")
    ):
        pytest.skip("缺历史提交，无法重跑 104+40 记忆策略配对")
    result = archive.build_archive(memory=True)
    for rev, exact, alarms, found in [("c4ae3db", 20, 9, 29), ("208dbaa", 27, 0, 17)]:
        name = f"memory.blind_40.{rev}"
        report = result["ledgers"][name]
        summary = result["summaries"][name]
        assert report["run"]["source"] == "local_execution"
        assert report["counts"]["passed"] == exact
        assert summary["negative_false_alarms"] == alarms
        assert summary["tp"] == found
        assert summary["expected_items"] == 33


def test_coverage(archive: ModuleType) -> None:
    """状态旧汇总不得借用题库或负控定义制造逐题成功证据。"""
    result = archive.build_archive()
    assert result["intent"] == "historical_replay"
    coverage = result["coverage"]
    assert len(coverage) == 29
    assert len(coverage.keys() - {"qasper-evidence-v1"}) == 28
    state = coverage["agent-state-v1"]
    assert state["granularity"] == "aggregate_only"
    assert state["runs"] == []
    assert state["denominator"] == "11+4"
    assert state["historical_metrics"]["trajectory"]["current"] == 11
    assert state["historical_metrics"]["caught"]["denominator"] == 4
    assert state["reason"] == "missing_historical_observations"
    assert (
        state["registered_defects"]["neg_forged_citation_leaked"] == "legacy_forged_citation_leak"
    )
    assert coverage["stage3-agent-holdout"]["category"] is None
    assert coverage["memory-paired-v1"]["runs"] == []
    assert coverage["rag-transfer-v1"]["granularity"] == "per_trial"
    for entry in coverage.values():
        assert entry["category"] is None
        if not entry["runs"]:
            assert entry["granularity"] == "aggregate_only"
            assert entry["reason"]
            assert "failure" not in entry


def test_only_failed_trials_can_have_pending_causes(archive: ModuleType) -> None:
    """冻结报告分母按实际可判题次统计，只有已证失败可挂待核归因。"""
    result = archive.build_archive()
    for name, report in result["ledgers"].items():
        assert report["run"]["source"] == "frozen_replay"
        summary = result["summaries"][name]
        assert summary["total_trials"] == len(report["rows"])
        assert summary["unique_cases"] == len({row["task_id"] for row in report["rows"]})
        assert summary["eligible"] == sum(
            report["counts"][status]
            for status in ("passed", "failed", "abstained_correct", "abstained_wrong")
        )
        for row in report["rows"]:
            if row.get("failure", {}).get("category") == "UNKNOWN_PENDING":
                assert row["status"] in {"failed", "abstained_wrong"}
                assert row["failure"]["unknown_items"]


def test_lookup() -> None:
    """固定失败和未归因项可单查，定位偏移不输出问题或正文。"""
    script = Path(__file__).resolve().parents[2] / "eval" / "historical_cases.py"

    def query(*args: str) -> list[dict[str, Any]]:
        return json.loads(subprocess.check_output([sys.executable, str(script), *args]))

    fixed = query("--fixed")
    assert {item["task_id"] for item in fixed} == {"q11", "H47", "1", "Q022"}
    assert all(item["status"] == "failed" for item in fixed)
    pending = query("--pending")
    assert sum(item["run_id"].startswith("reliability.") for item in pending) == 5
    clips = {row["run_id"]: row for row in query("--task", "H47")}
    assert clips["H32.convex.query"]["target"] == ["P011:7", 3157, 3289]
    assert [2757, 3207] in clips["H32.convex.query"]["ranges"]
    assert [2945, 3395] in clips["H32.convex.center"]["ranges"]
    assert [3170, 3620] in clips["H32.convex.semantic"]["ranges"]
    assert "HCRide" not in json.dumps(clips)


def test_qasper_archive(archive: ModuleType) -> None:
    """历史基线关联两套冻结题次，排除题保留在覆盖分区。"""
    result = archive.build_archive()
    entry = result["coverage"]["qasper-evidence-v1"]
    assert entry["granularity"] == "per_trial"
    assert entry["historical_source"] == "local_execution"
    assert entry["historical_metrics"]["recall_delta"]["current"] == 0.013399
    assert entry["runs"] == ["qasper.body", "qasper.section_context"]
    for name in entry["runs"]:
        ledger = result["ledgers"][name]
        run = ledger["run"]
        assert run["run_id"] == name
        assert run["dataset"] == "qasper-dev-v0.3"
        assert run["comparability_key"] == entry["comparability_key"]
        assert run["version"] == "0.3.0"
        assert run["source"] == "frozen_replay"
        assert ledger["total_trials"] == 1005
        assert ledger["counts"]["skipped"] == 117
        assert result["summaries"][name]["eligible"] == 888
        assert result["summaries"][name]["grading_source"] == "local_execution"
