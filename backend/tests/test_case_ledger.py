"""逐题台账的生成、校验、复测配对与离线命令契约。"""

import importlib
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUN = {
    "dataset": "papers.v1",
    "dataset_sha256": "a" * 64,
    "scope": "dev",
    "comparability_key": "metric.v1",
    "unit": "trial",
    "environment": "local",
    "source": "frozen_replay",
    "version": "v1",
    "variant": "base",
    "run_id": "r1",
}


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """允许在仓库根和 backend 两处运行。"""
    monkeypatch.syspath_prepend(str(ROOT / "eval"))
    return importlib.import_module("case_ledger")


def test_repeat_missing(ledger: ModuleType) -> None:
    """同一题的缺测轮占分母、不计错也不补零成本。"""
    rows = [
        {"task_id": "Q1", "attempt": 1, "status": "passed"},
        {"task_id": "Q1", "attempt": 2, "status": "missing_unknown"},
    ]
    report = ledger.build_ledger(RUN, rows, total_trials=2)
    assert report["offline_recomputable"] is True
    assert report["counts"] == {
        "passed": 1,
        "failed": 0,
        "abstained_correct": 0,
        "abstained_wrong": 0,
        "missing_unknown": 1,
        "skipped": 0,
        "not_run": 0,
    }
    assert report["shares"]["passed"] == 0.5
    first, second = report["rows"]
    assert first["trial_id"] != second["trial_id"]
    assert second["latency_ms"] is second["tokens"] is second["cost_usd"] is None
    ledger.validate_ledger(report)


def test_invalid_denominator(ledger: ModuleType) -> None:
    """样本重复、跳轮、空集、漏题、伪造计数和比例都拒绝。"""
    row = {"task_id": "Q1", "attempt": 1, "status": "passed"}
    for rows, n in [
        ([], 0),
        ([row], 2),
        ([row], True),
        ([row, row], 2),
        ([row | {"attempt": 2}], 1),
        ([row | {"status": "ok"}], 1),
    ]:
        with pytest.raises(ValueError):
            ledger.build_ledger(RUN, rows, n)
    report = ledger.build_ledger(RUN, [row], 1)
    for key, value in [("counts", True), ("shares", 0.5)]:
        with pytest.raises(ValueError):
            ledger.validate_ledger(report | {key: report[key] | {"passed": value}})


def test_whitelist(ledger: ModuleType) -> None:
    """只接受有完整标识的脱敏数据，拒绝非法计量及混入其他来源。"""
    row = {"task_id": "Q1", "attempt": 1, "status": "passed"}
    for change in [
        {"source": "live_model"},
        {"task_id": ""},
        {"trace_id": "sk-fake-key"},
        {"task_id": "a" * 200},
        {"ticket": "secret.key"},
        {"reasoning": "private"},
        {"latency_ms": float("inf")},
        {"cost_usd": -1},
        {"tokens": True},
        {"negative_control": 1},
        {"status": "skipped", "tokens": 0},
    ]:
        with pytest.raises(ValueError):
            ledger.build_ledger(RUN, [row | change], 1)
    for change in [
        {"dataset_sha256": "abc"},
        {"source": "online"},
        {"version": "user/key"},
        {"config": {}},
        {"run_id": "AKIAIOSFODNN7EXAMPLE"},
    ]:
        with pytest.raises(ValueError):
            ledger.build_ledger(RUN | change, [row], 1)
    for source in ["live_model", "local_execution", "human_review", "synthetic"]:
        report = ledger.build_ledger(RUN | {"source": source}, [row], 1)
        assert not report["offline_recomputable"]
    for malformed in [{}, {"rows": [None]}, None]:
        with pytest.raises(ValueError):
            ledger.validate_ledger(malformed)


def test_earliest_evidence(ledger: ModuleType) -> None:
    """已证定位器不匹配不足以归因检索，未知原因需显式列出待核项。"""
    evidence = {"earliest_stage": "locator", "evidence_sha256": "b" * 64}
    pending = evidence | {"unknown_items": ["retrieval", "parse", "grading"]}
    row = {"task_id": "Q1", "attempt": 1, "status": "failed"}
    report = ledger.build_ledger(
        RUN,
        [
            row | {"failure": pending},
            row
            | {
                "attempt": 2,
                "status": "abstained_wrong",
                "failure": evidence | {"earliest_stage": "abstention"},
            },
        ],
        2,
    )
    ledger.validate_ledger(report)
    first, second = report["rows"]
    assert first["failure"] == pending | {"category": "UNKNOWN_PENDING"}
    assert second["failure"]["category"] == "ABSTENTION"
    first["failure"]["category"] = "RETRIEVAL"
    with pytest.raises(ValueError):
        ledger.validate_ledger(report)
    for failure in [
        None,
        {},
        pending | {"category": "RETRIEVAL"},
        evidence | {"earliest_stage": "other"},
        evidence | {"evidence_sha256": "x"},
        evidence | {"unknown_items": ["guess"]},
    ]:
        with pytest.raises(ValueError):
            ledger.build_ledger(RUN, [row | {"failure": failure}], 1)
    with pytest.raises(ValueError):
        ledger.build_ledger(RUN, [row], 1)
    with pytest.raises(ValueError):
        ledger.build_ledger(RUN, [row | {"status": "passed", "failure": evidence}], 1)
