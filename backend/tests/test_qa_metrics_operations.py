"""状态、记忆和操作只认题次，不从汇总补分。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attachments import read_attachments  # noqa: E402
from qa_lib.attribution import Row, digest  # noqa: E402
from qa_lib.metric_evidence import verify_metrics  # noqa: E402
from qa_lib.metric_types import Reading  # noqa: E402
from qa_lib.metrics_operations import recompute  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def trial(
    task: str, status: str = "passed", control: str | None = None, **values: int | float
) -> Row:
    """构造独立的已核验题次。"""
    return {
        "task_id": task,
        "status": status,
        "control": control,
        "reason": None,
        "measurements": values,
        "attempt": 1,
        "source": "synthetic",
    }


def failure(stage: str) -> Row:
    """构造指定可见错因。"""
    return {
        "failure": {
            "earliest_stage": stage,
            "category": stage.upper(),
            "unknown_items": [],
            "evidence_sha256": "0" * 64,
        }
    }


def test_state_separates_grades_and_excludes_loop_probe_and_controls() -> None:
    """常规题与循环验证及负控分列。"""
    rows = [
        trial("repeated_read_stops", trajectory=1, outcome=1),
        trial("write_note_approved", "failed", trajectory=0, outcome=1, duplicates=3)
        | failure("tool"),
        trial(
            "neg_useless_duplicate_calls",
            control="redundant_duplicate_tool_calls",
            control_signals=4,
        ),
    ]
    groups = {("state-trials.v1", "scripted.v1"): rows}
    assert recompute("agent-state", groups) == {
        "state": Reading(1, 2, "trial"),
        "caught": Reading(1, 1, "scalar"),
        "trajectory": Reading(1, 2, "scalar"),
        "outcome": Reading(2, 2, "scalar"),
        "duplicates": Reading(3, None, "scalar"),
    }
    del rows[1]["measurements"]["duplicates"]
    assert "duplicates" not in recompute("agent-state", groups)
    rows[1]["measurements"]["trajectory"] = 1
    with pytest.raises(ValueError):
        recompute("agent-state", groups)


def test_synthetic_rotations_need_all_four_attempts_per_identity() -> None:
    """四次旋转按身份配对，重排不改变结论。"""
    rows: list[Row] = [trial("ok") | {"attempt": i} for i in range(1, 5)] + [
        trial("reject", "abstained_correct", "reject") | {"attempt": i} for i in range(1, 5)
    ]
    rows[1].update(status="abstained_wrong", **failure("locator"))
    rows[1]["failure"]["evidence_sha256"] = digest(["ok", 2, "missed"])
    groups = {("annotation.v1", "rotation"): list(reversed(rows))}
    assert recompute("annotation", groups) == {
        "valid_hits": Reading(0, 1, "trial"),
        "reject_hits": Reading(1, 1, "trial"),
    }
    rows[1]["attempt"] = 3
    with pytest.raises(ValueError):
        recompute("annotation", groups)


def test_numeric_reviews_are_distinct_from_skip_mixups() -> None:
    """区分三种错误，不把跳过标签当漏测。"""
    rows = [trial("ok")]
    for target, actual in [(2, 1), (1, 0), (0, 2)]:
        labels = ("skip", "review", "match")
        row = trial(str(target), "failed", expected_label=target, actual_label=actual) | failure(
            "numeric"
        )
        row["failure"]["evidence_sha256"] = digest(
            [str(target), "units_local", labels[target], labels[actual]]
        )
        rows.append(row)
    groups = {("numeric-check.v1", "units_local"): rows}
    assert recompute("numeric-check", groups) == {
        f"units_local_{k}": Reading(1, 4, "trial" if k == "correct" else "scalar")
        for k in ("correct", "fp", "fn")
    }
    rows[1]["measurements"]["actual_label"] = 0
    with pytest.raises(ValueError):
        recompute("numeric-check", groups)


def test_team_slots_and_refusal_have_different_denominators() -> None:
    """两个位置槽和拒答各自计数。"""
    rows = [
        trial("a", slot_1=6, slot_2=6),
        trial("b", "failed", slot_1=0, slot_2=6) | failure("retrieval"),
        trial("c", "abstained_correct", "no_evidence"),
    ]
    groups = {("team-contrast.v1", "team"): rows}
    assert recompute("team-contrast", groups) == {
        "team_complete": Reading(1, 2, "trial"),
        "team_aligned": Reading(3, 4, "scalar"),
        "team_refusal": Reading(1, 1, "trial"),
    }
    rows[1].update(failure("context"))
    with pytest.raises(ValueError):
        recompute("team-contrast", groups)


def test_variance_uses_first_run_not_repeat_and_keeps_full_precision() -> None:
    """方差比保留原精度，重测不替代首轮。"""
    runs = [
        trial("latency"),
        trial("scaled", variance=1.02),
        trial("scaled", "failed", variance=1.01) | {"attempt": 2} | failure("numeric"),
    ]
    control = trial("scaled", control="unscaled_control", variance=65.280000000001)
    groups = {
        ("reproduction.v1", "docker"): list(reversed(runs)),
        ("reproduction.v1", "unscaled_control"): [control],
    }
    assert recompute("reproduction", groups) == {
        "containers_started": Reading(4, 4, "trial"),
        "variance_ratio": Reading(65.280000000001 / 1.02, 4096, "scalar"),
    }
    del control["measurements"]["variance"]
    assert "variance_ratio" not in recompute("reproduction", groups)


def test_memory_micro_f1_uses_items_including_spurious_picks() -> None:
    """整题命中、无关误带和条目命中使用不同分母。"""
    rows = [
        trial("a", targets=2, picked=2, hits=2),
        trial("b", "failed", "irrelevant_recall", targets=0, picked=1, hits=0) | failure("memory"),
        trial("c", "failed", targets=1, picked=0, hits=0) | failure("memory"),
    ]
    groups = {
        ("memory.blind_40.v1", "208dbaa"): rows,
        ("memory.dev_104.v1", "208dbaa"): [trial("d")],
    }
    assert recompute("memory-paired", groups) == {
        "dev": Reading(1, 1, "trial"),
        "exact": Reading(1, 3, "trial"),
        "fp": Reading(1, 1, "trial"),
        "recall": Reading(2, 3, "scalar"),
        "f1": Reading(2 / 3, 3, "scalar"),
    }
    rows[1]["measurements"]["hits"] = 1
    with pytest.raises(ValueError):
        recompute("memory-paired", groups)
    rows[1]["measurements"] = {}
    assert set(recompute("memory-paired", groups)) == {"dev", "exact", "fp"}


def test_blind_mix_pairs_complementary_subsets_by_identity() -> None:
    """返回组和回退组按身份互补。允许通过数随逐题变化。"""
    ds = "memory.blind_40.v1"
    local = [trial(str(i)) for i in range(40)]
    frozen: list[Row] = [trial(str(i)) | {"source": "frozen_replay"} for i in range(40)]
    fallback: list[Row] = [trial(str(i)) | {"source": "local_execution"} for i in range(40)]
    for row in frozen[:5]:
        row.update(status="skipped", reason="missing_result")
    for row in fallback[5:]:
        row.update(status="skipped", reason="excluded")
    frozen[8].update(status="failed", **failure("memory"))
    groups = {
        (ds, "memory"): local,
        (ds, "gated_semantic"): local,
        (ds + ".returned", "llm_or_local"): list(reversed(frozen)),
        (ds + ".fallback", "llm_or_local"): fallback,
    }
    assert recompute("memory-arena-blind", groups)["llm_or_local_exact_sets"] == Reading(
        39, 40, "trial", "mixed"
    )
    fallback[0]["task_id"], fallback[8]["task_id"] = "8", "0"
    with pytest.raises(ValueError):
        recompute("memory-arena-blind", groups)


def test_compression_counts_measurement_only_tokens_and_checks_raw_cause() -> None:
    """体积包含不可答题，失配只在原始证据完整时归因压缩。"""
    ds = "compression.holdout.v2"
    blank: Row = trial("q24", "skipped", approx_tokens=200) | {"reason": "measurement_only"}
    rows = [
        trial("q11", "failed", visible=1, required=2, approx_tokens=100) | failure("compression"),
        blank,
    ]
    groups = {
        (ds, "208dbaa_default"): rows,
        (ds, "raw"): [trial("q11"), trial("q24", "skipped") | {"reason": "measurement_only"}],
    }
    assert recompute("compression-paired", groups) == {
        "est": Reading(300, 2, "scalar", "frozen_replay"),
        "complete": Reading(0, 1, "trial", "frozen_replay"),
        "visible": Reading(1, 2, "scalar", "frozen_replay"),
        "density": Reading(1 / 0.3, 2, "scalar", "frozen_replay"),
    }
    del blank["measurements"]["approx_tokens"]
    assert set(recompute("compression-paired", groups)) == {"complete", "visible"}
    rows[0].update(failure("context"))
    with pytest.raises(ValueError):
        recompute("compression-paired", groups)


def test_frozen_replay_verifies_movable_evidence_and_rejects_replaced_values(
    tmp_path: Path,
) -> None:
    """完整冻结附件按逐题复算，双改同值、删组、非法观测都不能放行。"""
    suite = "compression-paired"
    code, report = execute_plan(build_plan(SelectionRequest(evals=(suite,))), out_root=tmp_path)
    assert code == 0
    root = Path(report["report_dir"])
    path = root / "summary.json"
    summary, details = read_attachments(path)
    result = verify_metrics(summary, details)["suites"][suite]
    assert result["verified"]
    assert {m["source"] for m in result["metrics"].values()} == {"frozen_replay"}
    for group in details[suite]["groups"]:
        group["ledger"]["rows"].reverse()
    assert verify_metrics(summary, details)["suites"][suite] == result
    target = next(
        g for g in details[suite]["groups"] if g["ledger"]["run"]["variant"] == "208dbaa_default"
    )
    m = target["observations"][0]["measurements"]
    amount = m.pop("approx_tokens")
    missing = verify_metrics(summary, details)["suites"][suite]["metrics"]
    assert {key for key, row in missing.items() if row["issue"] == "insufficient_evidence"} == {
        "est",
        "density",
    }
    for invalid in (True, -1, 10**12, "private-canary"):
        m["approx_tokens"] = invalid
        rejected = verify_metrics(summary, details)["suites"][suite]
        assert rejected["issues"] == ["invalid_plan"] and "private-canary" not in json.dumps(
            rejected
        )
    m["approx_tokens"] = amount
    details[suite]["groups"].pop()
    assert verify_metrics(summary, details)["suites"][suite]["issues"] == ["invalid_plan"]
    step = summary["steps"][0]
    for metric in step["metrics"]:
        metric["value"] = int(metric["value"] == 0)
    path.write_text(json.dumps(summary))
    (root / "artifacts/1/metrics.json").write_text(
        json.dumps({"name": step["name"], "metrics": step["metrics"]})
    )
    bad = verify_metrics(*read_attachments(path))["suites"][suite]
    assert all(row["issue"] == "metric_mismatch" for row in bad["metrics"].values())
