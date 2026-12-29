"""冻结逐题附件经 #70、#71、#74。独立预期来自原套件的离线评测器。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attachments import read_attachments  # noqa: E402
from qa_lib.attribution import Row  # noqa: E402
from qa_lib.cases_qasper import paragraph_readings  # noqa: E402
from qa_lib.metric_evidence import verify_metrics  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def _run(name: str, directory: Path) -> tuple[Row, Row]:
    code, result = execute_plan(build_plan(SelectionRequest(evals=(name,))), out_root=directory)
    assert code == 0
    summary, details = read_attachments(Path(result["report_dir"]) / "summary.json")
    return summary, details[name]


def _verify(summary: Row, detail: Row) -> Row:
    name = detail["suite"]
    result = verify_metrics(summary, {name: detail})
    assert not result["verified"]
    assert "/private/leak" not in json.dumps(result)
    return result["suites"][name]


def _check(summary: Row, detail: Row, count: int) -> None:
    detail["groups"].reverse()
    for group in detail["groups"]:
        group["ledger"]["rows"].reverse()
    result = _verify(summary, detail)
    assert result["issues"] == []
    assert len(result["metrics"]) == count
    assert all(m["verified"] and m["source"] == "frozen_replay" for m in result["metrics"].values())


def test_transfer_keeps_original_and_posthoc_windows_separate(tmp_path: Path) -> None:
    """按版本和窗口配对，拒绝改分、错分母、删组。"""
    summary, detail = _run("rag-transfer", tmp_path)
    _check(summary, detail, 20)
    rows = _group(detail, "D16.rrf.center")["ledger"]["rows"]
    failure = next(r["failure"] for r in rows if r["status"] == "failed")
    previous = failure.copy()
    failure.update(earliest_stage="answer", category="ANSWER")
    assert _verify(summary, detail)["issues"] == ["invalid_evidence"]
    failure.update(previous)
    item = next(m for m in summary["steps"][0]["metrics"] if m["key"] == "D_rrf_center")
    item["value"] += 1
    assert _verify(summary, detail)["issues"] == ["metric_mismatch"]
    item["denominator"] = 32
    assert _verify(summary, detail)["issues"] == ["denominator_mismatch"]
    detail["groups"].pop()
    assert _verify(summary, detail)["issues"] == ["invalid_plan"]


def _group(detail: Row, variant: str) -> Row:
    return next(g for g in detail["groups"] if g["ledger"]["run"]["variant"] == variant)


def test_reliability_keeps_after_only_and_counts_all_three_attempts(tmp_path: Path) -> None:
    """三轮完整保留，旧组和缺读数不能补调用计数。"""
    summary, detail = _run("agent-reliability", tmp_path)
    _check(summary, detail, 7)
    group = _group(detail, "reliability.208dbaa")
    neg = next(r for r in group["ledger"]["rows"] if r["negative_control"])
    neg["status"] = "passed"
    assert _verify(summary, detail)["issues"] == ["invalid_evidence"]
    neg["status"] = "abstained_correct"
    obs = group["observations"][0]["measurements"]
    obs.pop("failed_calls")
    result = _verify(summary, detail)["metrics"]
    assert {k for k, v in result.items() if not v["verified"]} == {"failed_calls"}
    obs.update(calls=1, failed_calls=2)
    assert _verify(summary, detail)["issues"] == ["invalid_evidence"]
    obs["failed_calls"] = 10
    assert _verify(summary, detail)["issues"] == ["invalid_plan"]
    obs.clear()
    group["ledger"]["run"]["source"] = "local_execution"
    assert _verify(summary, detail)["issues"] == ["invalid_plan"]
    group["ledger"]["run"]["source"] = "frozen_replay"
    group["controls"]["q22"] = "/private/leak"
    assert _verify(summary, detail)["issues"] == ["invalid_plan"]


def test_industry_separates_rewrite_ranking_and_answer_judgments(tmp_path: Path) -> None:
    """拒答不应含正例读数，缺值仅影响对应项。"""
    summary, detail = _run("industry", tmp_path)
    _check(summary, detail, 6)
    strict = _group(detail, "industry.strict")["observations"]
    answer = next(o["measurements"] for o in strict if o["measurements"])
    answer.pop("supported")
    mask = _group(detail, "industry.original.rrf")["observations"][0]["measurements"]
    mask.pop("top3_mask")
    result = _verify(summary, detail)["metrics"]
    assert {k for k, v in result.items() if not v["verified"]} == {"unsupported", "ndcg"}
    next(o["measurements"] for o in strict if not o["measurements"])["correct"] = 1
    assert _verify(summary, detail)["issues"] == ["invalid_evidence"]


def test_qasper_keeps_coverage_and_independent_arm_when_readings_are_missing(
    tmp_path: Path,
) -> None:
    """段落命中数量和首次命中位置各自约束单臂及差值。"""
    summary, detail = _run("qasper-evidence", tmp_path)
    _check(summary, detail, 9)
    body = _group(detail, "body")["observations"]
    obs = next(o["measurements"] for o in body if not o["reason"])
    obs.pop("reference_size")
    metrics = _verify(summary, detail)["metrics"]
    assert {k for k, v in metrics.items() if not v["verified"]} == {
        "body_recall_at_5",
        "recall_delta",
    }
    obs.pop("first_hit")
    metrics = _verify(summary, detail)["metrics"]
    assert {k for k, v in metrics.items() if not v["verified"]} == {
        "body_recall_at_5",
        "recall_delta",
        "body_hit_at_1",
        "body_mrr_at_5",
        "hit_delta",
    }
    next(o["measurements"] for o in body if o["reason"])["first_hit"] = 1
    assert _verify(summary, detail)["issues"] == ["invalid_evidence"]


@pytest.mark.parametrize(
    ("ranks", "references", "expected"),
    [
        ([1, 2, 2, 3], [[2, 3], [1, 2, 4]], (2, 2, 1)),
        ([1, 2, 3], [[1, 4], [1, 2, 4, 5]], (1, 2, 1)),
        ([1, 2, 3, 4, 5, 6], [[6]], (0, 1, 0)),
    ],
)
def test_qasper_ties_first_hit_and_no_match(
    ranks: list[int], references: list[list[int]], expected: tuple[int, int, int]
) -> None:
    """多个标注不合并，前五位去重，缺证不能视为无命中。"""
    obs = paragraph_readings(ranks, references)
    assert (obs["reference_hits"], obs["reference_size"], obs["first_hit"]) == expected
    with pytest.raises(ValueError):
        paragraph_readings(ranks, [])


def test_scifact_replays_the_registered_permutation_in_task_order(tmp_path: Path) -> None:
    """确认组独立重做置换，读数不得落入其他组。"""
    summary, detail = _run("rag-scifact", tmp_path)
    _check(summary, detail, 6)
    group = _group(detail, "scifact.rrf")
    obs = {o["trial_id"]: o["measurements"] for o in group["observations"]}
    complete = next(
        r
        for r in group["ledger"]["rows"]
        if r["status"] == "passed" and obs[r["trial_id"]]["ndcg_at_10"] < 1
    )
    partial = next(
        r
        for r in group["ledger"]["rows"]
        if r["status"] == "failed" and obs[r["trial_id"]]["ndcg_at_10"] > 0
    )
    for trial, key, bad in (
        (complete, "recall_at_40", 0.5),
        (partial, "recall_at_40", 0),
        (partial, "ndcg_at_10", 1),
    ):
        m = obs[trial["trial_id"]]
        previous = m[key]
        m[key] = bad
        assert _verify(summary, detail)["issues"] == ["invalid_evidence"]
        m[key] = previous
    group["observations"][0]["measurements"].pop("recall_at_40")
    metrics = _verify(summary, detail)["metrics"]
    assert {k for k, v in metrics.items() if not v["verified"]} == {"recall_delta", "better"}
    _group(detail, "scifact.bm25")["observations"][0]["measurements"]["recall_at_40"] = 0
    assert _verify(summary, detail)["issues"] == ["invalid_evidence"]
