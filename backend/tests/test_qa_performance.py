"""真实 QA 管道及公开逐题接缝，所有报告只留内存。"""

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from scripts.qa_lib.case_projection import Row  # noqa: E402
from scripts.qa_lib.case_registry import project_cases  # noqa: E402
from scripts.qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from scripts.qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def _run(suite: str) -> Row:
    spec = EVAL_BY_ID[suite]
    if not all((ROOT / path).is_file() for path in spec.required_files):
        pytest.skip("missing local snapshots")
    output = subprocess.check_output(
        [sys.executable, "-B", spec.script, *spec.args],
        cwd=ROOT,
        env={
            "PATH": os.environ["PATH"],
            "PYTHON_DOTENV_DISABLED": "1",
            "PYTHONPATH": "backend/src:eval",
        },
    )
    return json.loads(output)


def _project(suite: str, d: Row) -> Row:
    return project_cases(suite, json.dumps(d).encode())


def _reject(suite: str, d: Row, reason: str = "invalid_report") -> None:
    result = _project(suite, d)
    assert not result["groups"] and result["reason"] == reason
    assert "sk-injected" not in json.dumps(result)


def test_search_measurements_are_not_quality_trials() -> None:
    """重复计时必须齐全，禁止记作成功。"""
    suite = "search-bench"
    data = _run(suite)
    (group,) = _project(suite, data)["groups"]
    assert group["summary"]["eligible"] == 0
    assert group["summary"]["counts"]["skipped"] == 66
    assert group["summary"]["unique_cases"] == 22
    assert all(r["reason"] == "measurement_only" for r in group["observations"])
    assert [r["measurements"]["latency_ms"] for r in group["observations"]] == data["times_ms"]
    _reject(suite, data | {"times_ms": data["times_ms"][:-1]})
    _reject(suite, data | {"p95_ms": True})
    _reject(suite, data | {"note": "sk-injected"})
    _reject(suite, data | {"dataset_sha256": "0" * 64}, "fingerprint_mismatch")
    data["times_ms"][12] = False
    _reject(suite, data)


def test_passages_formula_has_its_own_denominator() -> None:
    """公式只计有公式号的三条。"""
    suite = "passages"
    data = _run(suite)
    groups = {g["ledger"]["run"]["variant"]: g for g in _project(suite, data)["groups"]}
    assert groups["formula"]["summary"]["eligible"] == 3
    assert groups["first"]["summary"]["eligible"] == 51
    assert groups["any_window"]["summary"]["regular"]["passed"] == data["summary"]["any_window"]
    _reject(suite, {"summary": data["summary"]}, "aggregate_only")
    _reject(suite, data | {"snapshots_sha256": "0" * 64}, "fingerprint_mismatch")
    data["rows"][0]["first"] = 1
    _reject(suite, data)


def test_rank_tool_coverage_excludes_near_misses() -> None:
    """工具可见性与干扰项分开判定。"""
    suite = "rank-replay"
    data = _run(suite)
    groups = {g["ledger"]["run"]["variant"]: g for g in _project(suite, data)["groups"]}
    assert len(groups) == 120
    group = groups["rrf_rerank.holdout.1800.current"]
    assert group["summary"]["eligible"] == 11
    assert group["summary"]["regular"]["passed"] == 5
    assert group["summary"]["unknown_judgment"] == 3
    assert group["summary"]["categories"].get("TOOL", 0) == 1
    _reject(suite, data | {"candidates_sha256": "1" * 64}, "fingerprint_mismatch")
    row = data["results"]["bm25"]["dev/1500/prefix"]["rows"][0]
    row["complete"] = not row["complete"]
    _reject(suite, data)


def test_chunking_window_and_unjudged_abstention() -> None:
    """默认父块目标下 q07 是窗口丢证，不能伪造召回失败。"""
    suite = "chunking"
    data = _run(suite)
    groups = {g["ledger"]["run"]["variant"]: g for g in _project(suite, data)["groups"]}
    group = groups["D"]
    assert group["summary"]["eligible"] == 9
    assert group["summary"]["regular"]["passed"] == 1
    assert group["summary"]["unknown_judgment"] == 1
    rows = {r["task_id"]: r for r in group["ledger"]["rows"]}
    assert rows["q07"]["failure"]["earliest_stage"] == "context"
    assert rows["q09"]["status"] == "passed"
    _reject(suite, data | {"parent_target_chars": 1800}, "fingerprint_mismatch")
    _reject(suite, data | {"token_budget": True})
    answers = data["strategies"]["D"]["answer_questions"]
    for index, mutation in (
        (6, {"overflow_first": True}),
        (6, {"overflow_first": True, "used_tokens": 1501, "truncated_count": 2}),
        (8, {"used_tokens": 0, "truncated_count": 0}),
        (8, {"retrieved_count": 0, "truncated_count": 0}),
        (8, {"ndcg": 1.5}),
        (8, {"evidence_density": 2}),
    ):
        original = answers[index]
        answers[index] = original | mutation
        _reject(suite, data)
        answers[index] = original
    row = answers[6]
    row["badcase_bucket"] = "召回漏检"
    _reject(suite, data)


def test_edit_measures_separate_from_hit_at_three() -> None:
    """编辑命中、删除负控与索引维护计时分别登记。"""
    suite = "edit-bench"
    data = _run(suite)
    groups = {g["ledger"]["run"]["variant"]: g for g in _project(suite, data)["groups"]}
    assert groups["direct"]["summary"]["regular"]["passed"] == 144
    assert groups["direct_miss"]["summary"]["negative_controls"]["passed"] == 72
    assert groups["patch"]["summary"]["eligible"] == 0
    assert groups["new_vectors"]["summary"]["regular"]["passed"] == 14
    assert groups["new_vectors"]["ledger"]["run"]["source"] == "frozen_replay"
    assert groups["keywords"]["ledger"]["run"]["source"] == "local_execution"
    _reject(suite, data | {"scores_sha256": "0" * 64}, "fingerprint_mismatch")
    detail = data["changes"]["details"]["01"]
    detail["samples"]["direct"].pop()
    _reject(suite, data)


def test_missing_snapshot_is_distinct_from_failed_execution(tmp_path: Path) -> None:
    """缺件跳过与子进程失败分列，异常原文不得出现在任何落盘出口。"""
    plan = build_plan(SelectionRequest(evals=("search-bench", "passages")))
    first, second = plan.steps
    missing = replace(
        first, missing_prerequisites=("eval/runs/hybrid/attention-is-all-you-need.json",)
    )
    script = "import sys;print('sk-injected 原文');print('sk-injected',file=sys.stderr);sys.exit(2)"
    failed = replace(second, missing_prerequisites=(), command=(sys.executable, "-B", "-c", script))
    code, report = execute_plan(replace(plan, steps=(missing, failed)), out_root=tmp_path)
    assert code == 1
    a, b = report["steps"]
    assert a["status"] == "skipped" and a["case_summary"]["reason"] == "missing_resource"
    assert b["status"] == "failed" and b["case_summary"]["reason"] == "invalid_report"
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert b"sk-injected" not in file.read_bytes()
