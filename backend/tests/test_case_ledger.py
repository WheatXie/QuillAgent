"""逐题台账的生成、校验、复测配对与离线命令契约。"""

import importlib
import json
import subprocess
import sys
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


def test_pair_retested_tasks(ledger: ModuleType) -> None:
    """配对按题次，不看输入顺序，工单能追到新试验，未执行不冒充修复。"""
    passed = {"task_id": "Q1", "attempt": 1, "status": "passed"}
    failed = passed | {
        "status": "failed",
        "ticket": "F-1",
        "failure": {"earliest_stage": "crop", "evidence_sha256": "c" * 64},
    }
    before = ledger.build_ledger(
        RUN,
        [
            failed,
            passed | {"attempt": 2},
            failed | {"attempt": 3},
            failed | {"attempt": 4},
            passed | {"attempt": 5},
        ],
        5,
    )
    after = ledger.build_ledger(
        RUN | {"run_id": "r2", "version": "v2", "variant": "new"},
        [
            failed | {"attempt": 2, "ticket": "F-2"},
            passed | {"status": "abstained_correct"},
            failed | {"attempt": 3, "status": "abstained_wrong"},
            passed | {"attempt": 4, "status": "not_run"},
            passed | {"attempt": 5},
        ],
        5,
    )
    pairs = ledger.pair_ledgers(before, after)
    assert {
        k: [r["attempt"] for r in pairs[k]]
        for k in ("improved", "regressed", "persistent_failure", "unscored", "stable_success")
    } == {
        "improved": [1],
        "regressed": [2],
        "persistent_failure": [3],
        "unscored": [4],
        "stable_success": [5],
    }
    assert pairs["improved"][0]["before_ticket"] == "F-1"
    assert pairs["improved"][0]["after_trial_id"] == after["rows"][1]["trial_id"]
    assert pairs["regressed"][0]["after_ticket"] == "F-2"


def test_incomparable(ledger: ModuleType) -> None:
    """来源、口径或实际样本不一致时，即使分母数字相同也禁止配对。"""
    row = {"task_id": "Q1", "attempt": 1, "status": "passed", "negative_control": True}
    before = ledger.build_ledger(RUN, [row], 1)
    run = RUN | {"run_id": "r2"}
    for change in [
        RUN,
        {"scope": "test"},
        {"comparability_key": "v2"},
        {"unit": "case"},
        {"dataset_sha256": "c" * 64},
        {"environment": "gpu"},
        {"source": "local_execution"},
    ]:
        with pytest.raises(ValueError):
            ledger.pair_ledgers(before, ledger.build_ledger(run | change, [row], 1))
    for change in [{"task_id": "Q2"}, {"paper_group_id": "g1"}, {"negative_control": False}]:
        with pytest.raises(ValueError):
            ledger.pair_ledgers(before, ledger.build_ledger(run, [row | change], 1))
    with pytest.raises(ValueError):
        ledger.pair_ledgers(before, ledger.build_ledger(run, [row, row | {"attempt": 2}], 2))
    with pytest.raises(ValueError):
        ledger.pair_ledgers(before, ledger.build_ledger(run, [row], 1) | {"counts": {}})
    with pytest.raises(ValueError):
        ledger.build_ledger(run, [row, row | {"attempt": 2, "negative_control": False}], 2)


def _cli(command: str, *paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, ROOT / "eval" / "case_ledger.py", command, *paths],
        cwd=paths[0].parent,
        capture_output=True,
        text=True,
        check=False,
    )


def test_offline_roundtrip(tmp_path: Path) -> None:
    """命令行生成和校验的 JSON 可以直接用于基线复测。"""
    raw = tmp_path / "raw.json"
    old, new = tmp_path / "before.json", tmp_path / "after.json"
    for path in [old, new]:
        raw.write_text(
            json.dumps(
                {
                    "run": RUN | {"run_id": path.stem},
                    "total_trials": 1,
                    "rows": [{"task_id": "T1", "attempt": 1, "status": "skipped"}],
                }
            )
        )
        built = _cli("build", raw)
        assert built.returncode == 0
        path.write_text(built.stdout)
        assert json.loads(_cli("validate", path).stdout) == {"valid": True}
    result = _cli("pair", old, new)
    assert result.returncode == 0
    assert json.loads(result.stdout)["unscored"][0]["task_id"] == "T1"


def test_reject_without_echo(tmp_path: Path) -> None:
    """非法输入不回显、不产出文件，拒绝重复键掩盖原数据。"""
    path = tmp_path / "input.json"
    row = {"task_id": "Q1", "attempt": 1, "status": "passed"}
    raw = {"run": RUN, "rows": [row], "total_trials": 1}
    for text in [
        json.dumps(raw | {"sk-private-key": 1}),
        json.dumps(raw | {"rows": [{"attempt": 1, "status": "passed"}]}),
        json.dumps(raw | {"rows": [row | {"full_text": "private" * 200}]}),
        json.dumps(raw | {"rows": [row | {"task_id": "sk-private-key"}]}),
        json.dumps(raw).replace('"Q1"', '"sk-private-key","task_id":"Q1"'),
    ]:
        path.write_text(text)
        result = _cli("build", path)
        assert result.returncode != 0
        assert (
            not result.stdout
            and "private" not in result.stderr
            and "Traceback" not in result.stderr
        )
    assert list(tmp_path.iterdir()) == [path]
