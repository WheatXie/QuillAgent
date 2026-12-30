"""从已投影的逐题读数复核五套归档指标。"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attribution import Row, digest  # noqa: E402
from qa_lib.case_projection import Group, project_group  # noqa: E402
from qa_lib.case_registry import project_cases  # noqa: E402
from qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from qa_lib.coverage import inventory  # noqa: E402
from qa_lib.metric_evidence import verify_metrics  # noqa: E402
from qa_lib.parsers import parse_eval_metrics  # noqa: E402


def _verify(name: str, groups: list[Row], metrics: list[Row]) -> Row:
    spec = EVAL_BY_ID[name]
    detail = {"schema_version": 1, "suite": name, "reason": None, "groups": groups}
    step: Row = {
        "name": "eval:" + name,
        "kind": "offline_eval",
        "status": "passed",
        "baseline_id": spec.baseline_id,
        "comparability_key": spec.comparability_key,
        "case_summary": detail,
        "metrics": metrics,
    }
    summary = {"steps": [step], "schema_version": 1, "coverage": inventory([step])}
    result = verify_metrics(summary, {name: detail})
    assert "UNREGISTERED" not in json.dumps(result, allow_nan=False)
    return result["suites"][name]


def _chunking() -> list[Row]:
    rows: list[Row] = [
        {
            "task_id": f"q{i:02}",
            "status": "failed",
            "failure": {"earliest_stage": "retrieval", "evidence_sha256": digest(i)},
            "measurements": {"latency_ms": i},
        }
        for i in range(1, 9)
    ]
    rows.append({"task_id": "q09", "status": "passed", "measurements": {"latency_ms": 1}})
    rows.append({"task_id": "q10", "status": "unknown_judgment", "measurements": {"latency_ms": 1}})
    groups = []
    for key in "ABCD":
        if key == "D":
            for i, row in enumerate(rows[:9]):
                # 第九题原榜第 2、4 位命中，第八题仅第 1 位部分命中。
                row["measurements"] = {
                    "latency_ms": 1,
                    "hit_mask": {8: 10, 7: 1}.get(i, 0),
                    "ideal_count": 2,
                }
        groups.append(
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
        )
    return groups


def test_chunking_recomputes_original_positions_before_comparison() -> None:
    """按原榜位置算分，三项副本同时替换必须逐项拒绝。"""
    groups = _chunking()
    metrics = [
        {"key": "strategy_d_" + key, "unit": unit, "denominator": 9, "value": value}
        for key, unit, value in (
            ("satisfied", "题", 1),
            ("mrr", "score", 0.1667),
            ("ndcg", "score", 0.1405),
        )
    ]
    groups[-1]["observations"].reverse()
    assert _verify("chunking", groups, metrics)["verified"]
    for metric, value in zip(metrics, (2, 0.2778, 0.2834), strict=True):
        metric["value"] = value
    result = _verify("chunking", groups, metrics)
    assert all(m["issue"] == "metric_mismatch" for m in result["metrics"].values())


def _raw(name: str) -> bytes:
    spec = EVAL_BY_ID[name]
    if not all((ROOT / path).is_file() for path in spec.required_files):
        pytest.skip("missing local snapshots")
    return subprocess.check_output(
        [sys.executable, "-B", spec.script, *spec.args],
        cwd=ROOT,
        env={
            "PATH": os.environ["PATH"],
            "PYTHON_DOTENV_DISABLED": "1",
            "PYTHONPATH": "backend/src:eval",
        },
        stderr=subprocess.DEVNULL,
    )


def _project(name: str, raw: bytes) -> tuple[list[Row], list[Row]]:
    return project_cases(name, raw)["groups"], parse_eval_metrics(
        EVAL_BY_ID[name].parser_key, json.loads(raw)
    )


def test_chunking_observations_are_independently_optional() -> None:
    """缺理想数不妨碍复算 MRR，超出候选池的位置必须拒绝。"""
    raw = _raw("chunking")
    report = json.loads(raw)
    answers = report["strategies"]["D"]["answer_questions"]
    assert all(type(row.get("hit_mask")) is int for row in answers)
    answers[0]["hit_mask"] = 1 << answers[0]["retrieved_count"]
    assert project_cases("chunking", json.dumps(report).encode())["reason"] == "invalid_report"
    groups, metrics = _project("chunking", raw)
    assert _verify("chunking", groups, metrics)["verified"]
    d = next(g for g in groups if g["ledger"]["run"]["variant"] == "D")
    m = d["observations"][0]["measurements"]
    del m["ideal_count"]
    result = _verify("chunking", groups, metrics)["metrics"]
    assert result["strategy_d_mrr"]["verified"]
    assert result["strategy_d_ndcg"]["issue"] == "insufficient_evidence"
    m["hit_mask"] = 1 << 50
    assert _verify("chunking", groups, metrics)["issues"] == ["invalid_plan"]


def test_rank_excludes_unknown_and_requires_consistent_tool_loss() -> None:
    """预算内已找齐的工具漏证不可改成上下文失败。"""
    name = "rank-replay"
    groups, metrics = _project(name, _raw(name))
    result = _verify(name, groups, metrics)
    assert result["verified"] and all(
        m["source"] == "frozen_replay" for m in result["metrics"].values()
    )
    g = next(
        g for g in groups if g["ledger"]["run"]["variant"] == "rrf_rerank.holdout.1800.current"
    )
    observations = {o["trial_id"]: o["measurements"] for o in g["observations"]}
    lost = next(r for r in g["ledger"]["rows"] if r.get("failure", {}).get("category") == "TOOL")
    measures = observations[lost["trial_id"]]
    del measures["approx_tokens"]
    partial = _verify(name, groups, metrics)["metrics"]
    assert partial["holdout_1800_tokens"]["issue"] == "insufficient_evidence"
    assert partial["holdout_1800_complete"]["verified"]
    lost["failure"].update(category="CONTEXT", earliest_stage="context")
    assert _verify(name, groups, metrics)["issues"] == ["invalid_evidence"]


def test_cold_identity_and_warm_nearest_rank() -> None:
    """单位为毫秒，65 个热样本的第 62 位决定 P95。"""
    tasks = {f"q{i:02}": 3 for i in range(1, 25) if i not in (9, 10)}
    rows: list[Row] = []
    for attempt in range(1, 4):
        for task in tasks:
            rows.append(
                {
                    "task_id": task,
                    "attempt": attempt,
                    "status": "skipped",
                    "reason": "measurement_only",
                    "measurements": {"latency_ms": len(rows) or 800},
                }
            )
    group = project_group(
        Group(
            "search.v1",
            "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1",
            "workspace",
            "bm25",
            "local_execution",
            tasks,
            rows,
        )
    )
    metrics = [
        {"key": k, "unit": "ms", "denominator": None, "value": v}
        for k, v in (("cold_ms", 800), ("p50_ms", 33), ("p95_ms", 62))
    ]
    group["observations"].reverse()

    def verify() -> Row:
        return _verify("search-bench", [group], metrics)

    assert verify()["verified"]
    obs = group["observations"]
    obs[0]["measurements"], obs[-1]["measurements"] = (
        obs[-1]["measurements"],
        obs[0]["measurements"],
    )
    assert verify()["metrics"]["cold_ms"]["issue"] == "metric_mismatch"
    metrics[0]["value"] = 65
    assert verify()["verified"]
    obs[0]["measurements"]["latency_ms"] = 1e100
    assert verify()["issues"] == ["invalid_evidence"]


def test_edit_median_preserves_intermediate_rounding_and_controls() -> None:
    """偶数样本取中间两项均值，不并入删除负控的读数。"""
    name = "edit-bench"
    groups, metrics = _project(name, _raw(name))
    by_variant = {g["ledger"]["run"]["variant"]: g for g in groups}
    observations = by_variant["direct"]["observations"]
    samples = [1.0] * 71 + [1.2, 1.26902] + [100.0] * 71
    for obs, ms in zip(observations, samples, strict=True):
        obs["measurements"]["latency_ms"] = ms
    timing = next(m for m in metrics if m["key"] == "direct_p50_ms")
    timing["value"] = 1.234
    result = _verify(name, groups, metrics)
    assert result["verified"]
    assert result["metrics"]["new_vectors_hit3"]["source"] == "frozen_replay"
    timing["value"] = 1.235
    assert _verify(name, groups, metrics)["issues"] == ["metric_mismatch"]
    timing["value"] = 1.234
    controls = by_variant["index_miss"]["controls"]
    controls[next(iter(controls))] = "UNREGISTERED"
    assert _verify(name, groups, metrics)["issues"] == ["invalid_plan"]


def test_passages_only_counts_window_trials_and_checks_inclusion() -> None:
    """首窗命中须属于连续窗命中，公式另列。"""
    name = "passages"
    groups, metrics = _project(name, _raw(name))
    by_variant = {g["ledger"]["run"]["variant"]: g for g in groups}
    by_variant["first"]["ledger"]["rows"].reverse()
    assert _verify(name, groups, metrics)["verified"]
    metrics[0]["denominator"] = 3
    assert _verify(name, groups, metrics)["issues"] == ["denominator_mismatch"]
    metrics[0]["denominator"] = 51
    passed = next(
        r["task_id"] for r in by_variant["first"]["ledger"]["rows"] if r["status"] == "passed"
    )
    row = next(r for r in by_variant["any_window"]["ledger"]["rows"] if r["task_id"] == passed)
    row.update(status="failed", failure={"earliest_stage": "context", "category": "CONTEXT"})
    assert _verify(name, groups, metrics)["issues"] == ["invalid_evidence"]
    groups.remove(by_variant["formula"])
    assert _verify(name, groups, metrics)["issues"] == ["invalid_plan"]
