"""历史清单保持原貌，严格比较采用可考证的指标样本量。"""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from scripts.qa_lib.baselines import compare_run_to_baselines, load_baselines
from scripts.qa_lib.parsers import parse_eval_metrics


def _report(bid: str, parser: str, data: dict[str, Any]) -> dict[str, Any]:
    entry = next(e for e in load_baselines()["entries"] if e["id"] == bid)
    step = {
        "kind": "offline_eval",
        "status": "passed",
        "baseline_id": bid,
        "comparability_key": entry["scope"]["comparability_key"],
        "metrics": parse_eval_metrics(parser, data),
    }
    return {"status": "passed", "steps": [step]}


def test_chunking_keeps_all_three_losses() -> None:
    """旧 D 的 2/9、MRR 和 nDCG 都来自同一组 9 道可答题。"""
    metrics = {"answer_question_count": 9, "satisfied_count": 1, "mrr": 0.2222, "ndcg": 0.1703}
    report = _report("stage1-chunking-v1", "chunking", {"strategies": {"D": {"metrics": metrics}}})
    history = load_baselines()
    before = json.dumps([history, report])
    result = compare_run_to_baselines(report, history, strict=True)
    assert result["gate"]["failures"] == [
        f"stage1-chunking-v1/strategy_d_{name}: 指标退步" for name in ("satisfied", "mrr", "ndcg")
    ]
    assert [(m["baseline"], m["denominator"]) for m in result["comparisons"][0]["metrics"]] == [
        (2, 9),
        (0.2778, 9),
        (0.2834, 9),
    ]
    assert json.dumps([history, report]) == before


@pytest.mark.parametrize(
    ("bid", "parser", "payload", "expected"),
    [
        (
            "memory-check-v1",
            "memory_check",
            {
                "questions": 20,
                "memory": {
                    "negative": 4,
                    "false_alarms": 0,
                    "exact_sets": 13,
                    "expected": 18,
                    "recall": 2 / 3,
                },
            },
            (66.67, 18),
        ),
        (
            "rank-replay-holdout-1800",
            "rank_replay",
            {
                "results": {
                    "rrf_rerank": {
                        "holdout/1800/current": {
                            "summary": {
                                "answers": 11,
                                "tool_complete": 5,
                                "complete": 6,
                                "tokens": 1757.7273,
                            }
                        }
                    }
                }
            },
            (1757.7, 11),
        ),
    ],
)
def test_verified_means(
    bid: str, parser: str, payload: dict[str, Any], expected: tuple[float, int]
) -> None:
    """正例召回按目标条数计，均题估算只算可答题。"""
    report = _report(bid, parser, payload)
    history = load_baselines()
    result = compare_run_to_baselines(report, history, strict=True)
    assert result["gate"]["archive_passed"]
    row = result["comparisons"][0]["metrics"][-1]
    assert (row["baseline"], row["denominator"]) == expected
    current = report["steps"][0]["metrics"][-1]
    current["value"] = 101 if bid == "memory-check-v1" else -1
    assert not compare_run_to_baselines(report, history, strict=True)["gate"]["archive_passed"]
    current["value"] = expected[0]
    current["denominator"] = None
    assert not compare_run_to_baselines(report, history, strict=True)["gate"]["archive_passed"]
    old = compare_run_to_baselines(report, history)
    assert old["comparisons"][0]["metrics"][-1]["denominator"] is None


@pytest.mark.parametrize(
    ("bid", "parser", "payload", "expected"),
    [
        (
            "memory-arena-blind",
            "memory_arena_blind",
            {
                "size": 40,
                "results": {
                    "memory": {"negative": 15, "false_alarms": 0, "exact_sets": 27},
                    "gated_semantic": {"exact_sets": 27},
                    "llm_or_local": {"exact_sets": 36},
                },
            },
            {"gated_semantic_exact_sets": (27, 40)},
        ),
        (
            "annotation-papers",
            "annotation_papers",
            {"counts": {"correct": 15, "rejected": 17}, "paper_totals": {"exact": 1152}},
            {"valid_hits": (15, 15), "reject_hits": (17, 17)},
        ),
        (
            "reproduction-docker",
            "reproduction",
            {
                "containers": {"started": 4},
                "variance_ratio": 64.0,
                "runs": {
                    name: {
                        "snapshot": {
                            "plan": {
                                "input_json": json.dumps(
                                    {"dimension": 64, "pairs": 4096, "levels": [-1, 1]}
                                )
                            }
                        }
                    }
                    for name in ("scaled", "unscaled_control")
                },
            },
            {"variance_ratio": (64, 4096)},
        ),
    ],
)
def test_supplemented_metrics(
    bid: str, parser: str, payload: dict[str, Any], expected: dict[str, tuple[int, int]]
) -> None:
    """新登记项不能漏报、重复、冒名或退化，旧档删除指标也不能绕过。"""
    report = _report(bid, parser, payload)
    history = load_baselines()
    result = compare_run_to_baselines(report, history, strict=True)
    assert result["gate"]["archive_passed"]
    rows = result["comparisons"][0]["metrics"]
    assert {
        m["key"]: (m["baseline"], m["denominator"]) for m in rows if m["key"] in expected
    } == expected
    step = report["steps"][0]
    for key in expected:
        m = next(m for m in step["metrics"] if m["key"] == key)
        rest = [item for item in step["metrics"] if item is not m]
        for edits in (
            [],
            [m, m],
            [m, dict(m, key="other")],
            [dict(m, value=m["value"] - 1)],
            [dict(m, denominator=1)],
        ):
            changed = dict(report, steps=[dict(step, metrics=rest + edits)])
            assert not compare_run_to_baselines(changed, history, strict=True)["gate"][
                "archive_passed"
            ]
    next(e for e in history["entries"] if e["id"] == bid)["metrics"].clear()
    assert not compare_run_to_baselines(report, history, strict=True)["gate"]["archive_passed"]


def test_legacy_null_is_only_recovered_for_verified_input() -> None:
    """脱敏预跑的指标组及机器报告指纹要同时吻合，不能只借用提交号。"""
    report = _report("stage1-chunking-v1", "chunking", {})
    report["git"] = {"commit": "fd64d560988b", "dirty": False}
    step = report["steps"][0]
    step["diagnostics"] = {
        "machine_report": {
            "sha256": "7891ca0bcbff7e68d53d2bc89a10e09a6fba088fcf3ca0f0c9e43e382f907db4"
        }
    }
    step["metrics"] = [
        {
            "key": "strategy_d_satisfied",
            "label": "策略 D 完整找齐",
            "value": 1,
            "unit": "题",
            "denominator": 9,
        },
        {
            "key": "strategy_d_mrr",
            "label": "策略 D MRR",
            "value": 0.2222,
            "unit": "score",
            "denominator": None,
        },
        {
            "key": "strategy_d_ndcg",
            "label": "策略 D NDCG",
            "value": 0.1703,
            "unit": "score",
            "denominator": None,
        },
    ]
    history = load_baselines()
    result = compare_run_to_baselines(report, history, strict=True)
    assert [m.get("verdict") for m in result["comparisons"][0]["metrics"]] == ["regressed"] * 3
    assert step["metrics"][1]["denominator"] is None
    step["metrics"][1]["value"] = 0.2778
    result = compare_run_to_baselines(report, history, strict=True)
    assert not result["comparisons"][0]["metrics"][1]["comparable"]
    step["metrics"][1]["value"] = 0.2222
    step.pop("diagnostics")
    result = compare_run_to_baselines(report, history, strict=True)
    assert not result["comparisons"][0]["metrics"][1]["comparable"]


@pytest.mark.parametrize(
    ("ratio", "plan"),
    [
        (63.99999, '{"dimension":64,"pairs":4096,"levels":[-1,1]}'),
        (64, '{"dimension":64,"pairs":1,"pairs":4096,"levels":[-1,1]}'),
        (64, "[]"),
        (64, '{"dimension":64,"pairs":4096,"levels":[1,2]}'),
    ],
)
def test_variance_control_rejects_invalid_evidence(ratio: float, plan: str) -> None:
    """不能用展示舍入、重复字段或异构计划绕过原始方差约束。"""
    runs = {
        key: {"snapshot": {"plan": {"input_json": plan}}} for key in ("scaled", "unscaled_control")
    }
    data = {"containers": {"started": 4}, "variance_ratio": ratio, "runs": runs}
    report = _report("reproduction-docker", "reproduction", data)
    assert not compare_run_to_baselines(report, load_baselines(), strict=True)["gate"][
        "archive_passed"
    ]
