"""四套记忆负控的归因、计数边界与旧包兼容。"""

import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attachments import read_attachments  # noqa: E402
from qa_lib.attribution import Row, digest  # noqa: E402
from qa_lib.control_evidence import verify_controls  # noqa: E402
from qa_lib.metric_evidence import verify_metrics  # noqa: E402

SUITES = ("memory-check", "memory-paired", "memory-arena", "memory-arena-blind")


@pytest.fixture(scope="module")
def archive(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """只经白名单命令运行离线套件。"""
    root = tmp_path_factory.mktemp("memory-controls")
    subprocess.run(
        [
            "./scripts/qa",
            "run",
            "--eval",
            ",".join(SUITES),
            "--max-tokens",
            "0",
            "--out-dir",
            str(root),
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
        timeout=60,
    )
    return next(root.glob("*/summary.json"))


def test_all_negative_trials_once(archive: Path) -> None:
    """旧有两组单列，真实误选保留原归因，缺返与跳过不计入。"""
    summary, details = read_attachments(archive)
    result = verify_controls(summary, details)
    records = result["records"]
    assert len({r["trial_id"] for r in records}) == len(records) == 701
    assert {r["defect_type"] for r in records} == {"irrelevant_recall"}
    assert Counter((r["evidence"], r["finding"]) for r in records) == {
        ("memory_counts", "satisfied"): 19,
        ("memory_selection", "satisfied"): 359,
        ("memory_selection", "failed"): 284,
        ("plan", "excluded"): 36,
        ("plan", "missing_result"): 3,
    }
    assert result["blocked"]
    metrics = verify_metrics(summary, details)["suites"]
    assert all(metrics[s]["verified"] for s in SUITES)


def _sample(details: Row, dataset: str, variant: str, status: str) -> tuple[Row, Row, Row]:
    group = next(
        g
        for g in details["memory-arena-blind"]["groups"]
        if g["ledger"]["run"]["dataset"] == "memory.blind_40.v1" + dataset
        and g["ledger"]["run"]["variant"] == variant
    )
    row = next(
        r for r in group["ledger"]["rows"] if r["negative_control"] and r["status"] == status
    )
    obs = next(o for o in group["observations"] if o["trial_id"] == row["trial_id"])
    return group, row, obs


@pytest.mark.parametrize(
    "change",
    [
        {"targets": 1},
        {"hits": 1},
        {"picked": 1},
        {"picked": False},
        {"picked": -1},
        {"picked": 0.0},
        {"candidates": 10000},
        {"latency_ms": 0},
    ],
)
def test_invalid_counts(archive: Path, change: Row) -> None:
    """错误类型、上界、标签与矛盾均阻断。"""
    summary, details = read_attachments(archive)
    _, row, obs = _sample(details, "", "memory", "passed")
    obs["measurements"].update(change)
    result = verify_controls(summary, details)
    assert result["blocked"]
    assert not any(
        r["trial_id"] == row["trial_id"] and r["finding"] == "satisfied" for r in result["records"]
    )
    assert not verify_metrics(summary, details)["suites"]["memory-arena-blind"]["verified"]


def test_fallback_cannot_supply_missing_return(archive: Path) -> None:
    """原模型未返回时即使本地有读数也不能移入。"""
    summary, details = read_attachments(archive)
    group, row, obs = _sample(details, ".returned", "llm_or_local", "skipped")
    _, _, local = _sample(details, ".fallback", "llm_or_local", "passed")
    assert not obs["measurements"] and local["measurements"]
    obs["measurements"] = local["measurements"]
    assert "contradiction" in verify_controls(summary, details)["issues"]
    obs["measurements"] = {}
    group["controls"][row["task_id"]] = "no_evidence"
    assert not any(
        r["suite"] == "memory-arena-blind" for r in verify_controls(summary, details)["records"]
    )


def test_legacy_read_only(archive: Path) -> None:
    """移除追加读数后只核旧有 19 条，未核失败仍是失败声明。"""
    summary, details = read_attachments(archive)
    for detail in details.values():
        for group in detail["groups"]:
            run = group["ledger"]["run"]
            for obs in group["observations"]:
                if "candidates" in obs["measurements"]:
                    if (run["variant"] == "208dbaa" and run["dataset"] == "memory.blind_40.v1") or (
                        run["variant"] == "memory" and run["dataset"] == "memory.check.v1"
                    ):
                        del obs["measurements"]["candidates"]
                    else:
                        obs["measurements"] = {}
    before = digest(details)
    result = verify_controls(summary, details)
    assert digest(details) == before
    assert Counter((r["evidence"], r["finding"]) for r in result["records"]) == {
        ("memory_counts", "satisfied"): 19,
        ("identity_only", "unverified"): 359,
        ("identity_only", "failed"): 284,
        ("plan", "excluded"): 36,
        ("plan", "missing_result"): 3,
    }


def test_wrong_size_and_false_failure(archive: Path) -> None:
    """候选数虽合法但和题不符，或失败记录实际零选择，均为矛盾。"""
    summary, details = read_attachments(archive)
    _, row, obs = _sample(details, "", "lexical", "failed")
    m = obs["measurements"]
    size = m["candidates"]
    for values in (
        {"candidates": 6 if size != 6 else 7},
        {"candidates": size, "picked": 0},
        {"picked": 3},
    ):
        m.update(values)
        records = verify_controls(summary, details)["records"]
        assert (
            next(r for r in records if r["trial_id"] == row["trial_id"])["finding"]
            == "contradiction"
        )
        assert not verify_metrics(summary, details)["suites"]["memory-arena-blind"]["verified"]


def test_returned_subset_must_match_full_observation(archive: Path) -> None:
    """同一失败在全组和已返回组必须拥有相同的选择数。"""
    summary, details = read_attachments(archive)
    _, _, obs = _sample(details, ".returned", "lexical", "failed")
    m = obs["measurements"]
    m["picked"] = 3 - m["picked"]
    assert "contradiction" in verify_controls(summary, details)["issues"]


def test_excluded_and_missing_counts(archive: Path) -> None:
    """不得以同题已返回的读数补全缺测，也不得向排除行填入零值。"""
    summary, details = read_attachments(archive)
    _, row, obs = _sample(details, ".returned", "memory", "passed")
    _, excluded, skipped = _sample(details, ".returned", "memory", "skipped")
    skipped["measurements"] = obs["measurements"]
    obs["measurements"] = {}
    records = {r["trial_id"]: r for r in verify_controls(summary, details)["records"]}
    assert records[row["trial_id"]]["finding"] == "unverified"
    assert records[excluded["trial_id"]]["finding"] == "contradiction"
