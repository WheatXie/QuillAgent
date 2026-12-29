"""状态、记忆和操作只认题次，不从汇总补分。"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attribution import Row, digest  # noqa: E402
from qa_lib.metric_types import Reading  # noqa: E402
from qa_lib.metrics_operations import recompute  # noqa: E402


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
        trial("probe", control="defect"),
    ]
    groups = {("state-trials.v1", "scripted.v1"): rows}
    assert recompute("agent-state", groups) == {
        "state": Reading(1, 2, "trial"),
        "caught": Reading(1, 1, "trial"),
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
