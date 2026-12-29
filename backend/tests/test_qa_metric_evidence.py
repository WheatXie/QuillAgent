"""#70 解出的材料是唯一输入，期望指标来自历史严格口径。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attribution import Row, digest  # noqa: E402
from qa_lib.baselines import comparison_view, load_baselines  # noqa: E402
from qa_lib.case_projection import Group, project_group  # noqa: E402
from qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from qa_lib.coverage import inventory  # noqa: E402
from qa_lib.metric_evidence import verify_metrics  # noqa: E402
from qa_lib.metric_types import Reading  # noqa: E402


def test_registry_matches_strict_view_even_without_results() -> None:
    """未选择的套件仍逐项列全，不能按报告缩减检查。"""
    steps = [
        {"kind": "offline_eval", "baseline_id": spec.baseline_id}
        for spec in EVAL_BY_ID.values()
        if spec.id != "research-goal"
    ]
    errors = []
    entries, _ = comparison_view(load_baselines(), {"steps": steps}, True, errors)
    assert not errors
    result = verify_metrics({"steps": []}, {})
    suites = result["suites"]
    assert not result["verified"]
    assert len(suites) == 24 and "research-goal" not in suites
    assert sum(len(s["metrics"]) for s in suites.values()) == 110
    for name, suite in suites.items():
        baseline = EVAL_BY_ID[name].baseline_id
        assert baseline is not None
        expected = entries[baseline]["metrics"]
        assert {k: v["denominator"] for k, v in suite["metrics"].items()} == {
            m["key"]: m["denominator"] for m in expected
        }
        assert all(not m["verified"] for m in suite["metrics"].values())


def _chunking() -> tuple[Row, dict[str, Row]]:
    rows: list[Row] = [
        {
            "task_id": f"q{i:02}",
            "status": "failed" if i < 9 else "passed",
            "measurements": {"latency_ms": i},
        }
        for i in range(1, 10)
    ]
    for row in rows[:8]:
        row["failure"] = {
            "category": "RETRIEVAL",
            "earliest_stage": "retrieval",
            "evidence_sha256": digest(row),
            "unknown_items": [],
        }
    rows.append({"task_id": "q10", "status": "unknown_judgment", "measurements": {"latency_ms": 1}})
    groups = [
        project_group(
            Group(
                "chunking.v1",
                "d0b121a2c4f4acd8734c4e329252c98bd11569eb09ea3316345921a77bdf6cb7",
                "workspace.parent1000" if key == "D" else "workspace",
                key,
                "local_execution",
                {r["task_id"]: 1 for r in rows},
                rows,
            )
        )
        for key in "ABCD"
    ]
    spec = EVAL_BY_ID["chunking"]
    detail = {"schema_version": 1, "suite": "chunking", "reason": None, "groups": groups}
    step: Row = {
        "name": "eval:chunking",
        "kind": "offline_eval",
        "status": "passed",
        "baseline_id": spec.baseline_id,
        "comparability_key": spec.comparability_key,
        "case_summary": detail,
        "metrics": [
            {"key": "strategy_d_" + key, "unit": unit, "denominator": 9, "value": score}
            for key, unit, score in (
                ("satisfied", "题", 1),
                ("mrr", "score", 0.2222),
                ("ndcg", "score", 0.1703),
            )
        ],
    }
    return {"steps": [step], "schema_version": 1, "coverage": inventory([step])}, {
        "chunking": detail
    }


def test_reject_consistently_replaced_metrics_without_scores() -> None:
    """同一数值的两份副本已由 #70 合成唯一输入。旧件只可核实通过数。"""
    summary, details = _chunking()
    before = digest([summary, details])
    result = verify_metrics(summary, details)["suites"]["chunking"]
    assert digest([summary, details]) == before
    assert not result["verified"]
    assert result["metrics"]["strategy_d_satisfied"] == {
        "level": "trial",
        "source": "current",
        "denominator": 9,
        "verified": True,
        "issue": None,
    }
    assert result["metrics"]["strategy_d_mrr"]["issue"] == "insufficient_evidence"
    for metric, replacement in zip(
        summary["steps"][0]["metrics"], (2, 0.2778, 0.2834), strict=True
    ):
        metric["value"] = replacement
    result = verify_metrics(summary, details)["suites"]["chunking"]
    assert "metric_mismatch" in result["issues"]
    assert not any(m["verified"] for m in result["metrics"].values())


@pytest.mark.parametrize(
    ("index", "field", "bad", "code"),
    [
        (0, "denominator", 10, "denominator_mismatch"),
        (0, "denominator", 9.0, "denominator_mismatch"),
        (0, "value", True, "invalid_metric"),
        (0, "value", 10, "invalid_metric"),
        (0, "value", None, "invalid_metric"),
        (0, "unit", "/private/UNREGISTERED", "invalid_metric"),
        (1, "value", 1.0001, "invalid_metric"),
        (1, "value", 0.22221, "invalid_metric"),
        (1, "value", float("nan"), "invalid_metric"),
        (1, "value", "--key=UNREGISTERED", "invalid_metric"),
        (1, "key", "strategy_d_satisfied", "invalid_registry"),
        (1, "key", "UNREGISTERED", "invalid_registry"),
    ],
)
def test_metric_protocol(index: int, field: str, bad: object, code: str) -> None:
    """即使缺少独立读数也要校验声明值，拒绝越界、错位和额外精度。"""
    summary, details = _chunking()
    summary["steps"][0]["metrics"][index][field] = bad
    result = verify_metrics(summary, details)
    assert "UNREGISTERED" not in json.dumps(result, allow_nan=False)
    assert code in result["suites"]["chunking"]["issues"]


def test_reordering_only_preserves_unique_identities() -> None:
    """按身份关联，不能用顺序、缺组或重复步骤替代。"""
    summary, details = _chunking()
    expected = verify_metrics(summary, details)
    step = summary["steps"][0]
    step["metrics"].reverse()
    groups = details["chunking"]["groups"]
    groups[-1]["ledger"]["rows"].reverse()
    groups.reverse()
    assert verify_metrics(summary, details) == expected
    summary["steps"].append(step)
    assert "invalid_registry" in verify_metrics(summary, details)["issues"]
    summary["steps"].pop()
    groups.pop()
    assert "invalid_plan" in verify_metrics(summary, details)["issues"]


@pytest.mark.parametrize("value", [-1, True, float("inf"), "/private/UNREGISTERED"])
def test_observations_keep_v1_identity_and_range(value: object) -> None:
    """观测值不入锁，仍须遵守投影的值域，旧必需键不能被新增键替代。"""
    summary, details = _chunking()
    measures = details["chunking"]["groups"][0]["observations"][0]["measurements"]
    before = verify_metrics(summary, details)
    measures["latency_ms"] = 3.5
    assert verify_metrics(summary, details) == before
    measures["latency_ms"] = value
    result = verify_metrics(summary, details)
    assert "invalid_plan" in result["issues"] and "UNREGISTERED" not in json.dumps(result)
    measures.clear()
    assert "invalid_plan" in verify_metrics(summary, details)["issues"]
    measures.update(latency_ms=1, UNREGISTERED=1)
    assert "invalid_plan" in verify_metrics(summary, details)["issues"]


def test_mixed_requires_registered_metric_and_both_sources() -> None:
    """返回组与回退组合计的兼容项不能标作纯本地或纯冻结。"""
    name, key = "memory-arena-blind", "llm_or_local_exact_sets"
    both = {"current", "frozen_replay"}
    reading = Reading(36, 40, "trial", "mixed")
    reading.check_source(name, key, both)
    for source in both:
        with pytest.raises(ValueError):
            reading.check_source(name, key, {source})
    with pytest.raises(ValueError):
        reading.check_source(name, "memory_exact_sets", both)
    with pytest.raises(ValueError):
        reading.check_source("memory-arena", key, both)
    with pytest.raises(ValueError):
        Reading(36, 40, "trial").check_source(name, key, both)
    with pytest.raises(ValueError):
        Reading(36, 40, "trial", "frozen_replay").check_source(name, key, both)
    with pytest.raises(ValueError):
        Reading(36, 40, "frozen", "mixed").check_source(name, key, both)
