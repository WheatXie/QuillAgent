"""离线多轮试验评分与配对对照统计的单元测试。"""

from __future__ import annotations

import copy
import math
import random
import sys
from pathlib import Path
from typing import Any

import pytest

_EVAL_DIR = str(Path(__file__).resolve().parent)
if _EVAL_DIR not in sys.path:
    sys.path.insert(0, _EVAL_DIR)

from trial_metrics import _mcnemar_exact_two_sided, paired, summarize  # noqa: E402


def _row(
    task_id: str,
    trial: int,
    passed: bool,
    *,
    error: bool = False,
    latency_ms: int | float = 100,
    tokens: int | None = 50,
) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "trial": trial,
        "passed": passed,
        "error": error,
        "latency_ms": latency_ms,
        "tokens": tokens,
    }


def _build_grid(
    matrix: dict[str, list[bool]],
    *,
    latency_ms: int | float = 100,
    tokens: int | None = 50,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for task_id, outcomes in matrix.items():
        for trial, passed in enumerate(outcomes, start=1):
            rows.append(_row(task_id, trial, passed, latency_ms=latency_ms, tokens=tokens))
    return rows


def test_summarize_basic_and_exact_keys():
    """验证基础汇总字段集合、口径计算、分位数与输入不变性。"""
    rows = [
        _row("t1", 1, True, latency_ms=10, tokens=100),
        _row("t1", 2, True, latency_ms=20, tokens=200),
        _row("t2", 1, False, error=True, latency_ms=30, tokens=300),
        _row("t2", 2, True, latency_ms=40, tokens=400),
        _row("t3", 1, False, error=False, latency_ms=50, tokens=500),
        _row("t3", 2, False, error=True, latency_ms=60, tokens=600),
    ]
    snapshot = copy.deepcopy(rows)
    res = summarize(rows, k=2)

    assert rows == snapshot
    assert set(res.keys()) == {
        "tasks",
        "trials",
        "pass_at_1",
        "pass_at_k",
        "pass_all_k",
        "success_rate",
        "unstable_tasks",
        "errors",
        "p50_ms",
        "p95_ms",
        "known_tokens",
        "known_usage_trials",
        "tokens_per_success",
        "wilson_at_1",
    }
    assert res["tasks"] == 3
    assert res["trials"] == 6
    assert res["pass_at_1"] == pytest.approx(1 / 3)
    assert res["pass_at_k"] == pytest.approx(2 / 3)
    assert res["pass_all_k"] == pytest.approx(1 / 3)
    assert res["success_rate"] == pytest.approx(3 / 6)
    assert res["unstable_tasks"] == 1
    assert res["errors"] == 2
    assert res["p50_ms"] == pytest.approx(35.0)
    assert res["p95_ms"] == pytest.approx(57.5)
    assert res["known_tokens"] == 2100
    assert res["known_usage_trials"] == 6
    assert res["tokens_per_success"] == pytest.approx(700.0)
    assert set(res["wilson_at_1"].keys()) == {"low", "high"}
    assert 0.0 < res["wilson_at_1"]["low"] < res["pass_at_1"] < res["wilson_at_1"]["high"] < 1.0

    # 行顺序打乱后结果完全一致
    shuffled = list(reversed(rows))
    assert summarize(shuffled, k=2) == res


def test_summarize_extreme_all_zero_and_all_pass_zero_tokens():
    """验证极端全零输入与零 token 成功场景。"""
    all_zero = [
        _row("t1", 1, False, error=False, latency_ms=0, tokens=0),
        _row("t1", 2, False, error=False, latency_ms=0, tokens=0),
        _row("t2", 1, False, error=False, latency_ms=0, tokens=0),
        _row("t2", 2, False, error=False, latency_ms=0, tokens=0),
    ]
    res = summarize(all_zero, k=2)
    assert res["tasks"] == 2
    assert res["trials"] == 4
    assert res["pass_at_1"] == 0.0
    assert res["pass_at_k"] == 0.0
    assert res["pass_all_k"] == 0.0
    assert res["success_rate"] == 0.0
    assert res["unstable_tasks"] == 0
    assert res["errors"] == 0
    assert res["p50_ms"] == 0.0
    assert res["p95_ms"] == 0.0
    assert res["known_tokens"] == 0
    assert res["known_usage_trials"] == 4
    assert res["tokens_per_success"] is None
    assert res["wilson_at_1"]["low"] == 0.0
    # s=0, n=2 的精确 Wilson 上界：z^2 / (n + z^2)
    z2 = 1.959963984540054**2
    assert res["wilson_at_1"]["high"] == pytest.approx(z2 / (2 + z2), rel=1e-6)

    # 全成功且 tokens 已知为 0：tokens_per_success 应为 0.0 而非 None
    all_pass_zero_tok = [_row("t1", 1, True, latency_ms=0, tokens=0)]
    res_zero_tok = summarize(all_pass_zero_tok, k=1)
    assert res_zero_tok["tokens_per_success"] == 0.0
    assert res_zero_tok["wilson_at_1"]["high"] == 1.0
    assert res_zero_tok["wilson_at_1"]["low"] == pytest.approx(1 / (1 + z2), rel=1e-6)


def test_summarize_missing_tokens_values():
    """验证 tokens 全缺或部分缺失时 tokens_per_success 返回 None，不混合口径。"""
    partial = [
        _row("t1", 1, True, tokens=100),
        _row("t1", 2, True, tokens=None),
        _row("t2", 1, True, tokens=200),
        _row("t2", 2, False, tokens=300),
    ]
    res_partial = summarize(partial, k=2)
    assert res_partial["known_tokens"] == 600
    assert res_partial["known_usage_trials"] == 3
    assert res_partial["tokens_per_success"] is None

    all_missing = [
        _row("t1", 1, True, tokens=None),
        _row("t2", 1, False, tokens=None),
    ]
    res_all = summarize(all_missing, k=1)
    assert res_all["known_tokens"] == 0
    assert res_all["known_usage_trials"] == 0
    assert res_all["tokens_per_success"] is None


def test_summarize_non_independent_counterexamples():
    """非独立反例：任务异质与轮次漂移下，必须按真实分组观察而非 iid 幂公式。"""
    # 反例 1：完全任务内相关（一题全过、一题全挂），success_rate=0.5
    # 若错误使用 iid 公式会算出 pass@3=0.875、pass^3=0.125；真实观察均为 0.5
    heterogeneous = _build_grid(
        {
            "easy": [True, True, True],
            "hard": [False, False, False],
        }
    )
    res1 = summarize(heterogeneous, k=3)
    assert res1["success_rate"] == pytest.approx(0.5)
    assert res1["pass_at_1"] == pytest.approx(0.5)
    assert res1["pass_at_k"] == pytest.approx(0.5)
    assert res1["pass_all_k"] == pytest.approx(0.5)
    assert res1["unstable_tasks"] == 0

    # 反例 2：跨轮次漂移（首轮全挂，第 2、3 轮全过）
    # 首轮 pass_at_1=0.0，与 success_rate=2/3、pass_at_k=1.0、pass_all_k=0.0 均显著不同
    drift = _build_grid(
        {
            "t1": [False, True, True],
            "t2": [False, True, True],
            "t3": [False, True, True],
            "t4": [False, True, True],
        }
    )
    res2 = summarize(drift, k=3)
    assert res2["pass_at_1"] == 0.0
    assert res2["success_rate"] == pytest.approx(2 / 3)
    assert res2["pass_at_k"] == 1.0
    assert res2["pass_all_k"] == 0.0
    assert res2["unstable_tasks"] == 4


def test_summarize_validation_errors():
    """验证空、重复、缺轮、类型错误与矛盾值检查。"""
    with pytest.raises(ValueError):
        summarize([], k=1)
    with pytest.raises(ValueError):
        summarize([_row("t1", 1, True)], k=0)
    with pytest.raises(ValueError):
        summarize([_row("t1", 1, True)], k=True)
    bad_float_k: Any = 1.5
    with pytest.raises(ValueError):
        summarize([_row("t1", 1, True)], k=bad_float_k)
    bad_rows_container: Any = "not_a_list"
    with pytest.raises(ValueError):
        summarize(bad_rows_container, k=1)

    # 重复轮次
    with pytest.raises(ValueError):
        summarize([_row("t1", 1, True), _row("t1", 1, False)], k=2)

    # 缺轮
    with pytest.raises(ValueError):
        summarize([_row("t1", 1, True), _row("t1", 3, True)], k=3)

    # 缺字段
    incomplete = _row("t1", 1, True)
    del incomplete["tokens"]
    with pytest.raises(ValueError):
        summarize([incomplete], k=1)

    # 矛盾值：passed=True 且 error=True
    with pytest.raises(ValueError):
        summarize([_row("t1", 1, True, error=True)], k=1)

    # 类型与范围错误
    bad_rows: list[Any] = [
        "not_a_dict",
        _row("", 1, True),
        _row("   ", 1, True),
        {**_row("t1", 1, True), "task_id": 123},
        {**_row("t1", 1, True), "trial": True},
        {**_row("t1", 1, True), "trial": 1.0},
        {**_row("t1", 1, True), "trial": 2},
        {**_row("t1", 1, True), "passed": 1},
        {**_row("t1", 1, True), "error": 0},
        {**_row("t1", 1, True), "latency_ms": -0.1},
        {**_row("t1", 1, True), "latency_ms": True},
        {**_row("t1", 1, True), "latency_ms": math.nan},
        {**_row("t1", 1, True), "latency_ms": math.inf},
        {**_row("t1", 1, True), "tokens": -1},
        {**_row("t1", 1, True), "tokens": True},
        {**_row("t1", 1, True), "tokens": 12.0},
    ]
    for bad in bad_rows:
        with pytest.raises(ValueError):
            summarize([bad], k=1)


def test_paired_basic_exact_mcnemar_and_determinism():
    """验证 paired 返回键、首轮胜平负、百分点差、精确 McNemar 与确定性。"""
    # 10 个任务：6 胜、0 负、2 同过、2 同败 -> 首轮 +60pp，McNemar=2/64=0.03125
    before_mat = {
        "t01": [False, False],
        "t02": [False, False],
        "t03": [False, True],
        "t04": [False, False],
        "t05": [False, False],
        "t06": [False, False],
        "t07": [True, True],
        "t08": [True, True],
        "t09": [False, False],
        "t10": [False, False],
    }
    after_mat = {
        "t01": [True, True],
        "t02": [True, True],
        "t03": [True, True],
        "t04": [True, True],
        "t05": [True, True],
        "t06": [True, False],
        "t07": [True, True],
        "t08": [True, False],
        "t09": [False, False],
        "t10": [False, False],
    }
    before = _build_grid(before_mat)
    after = _build_grid(after_mat)
    res = paired(before, after, k=2)

    assert set(res.keys()) == {
        "tasks",
        "trials",
        "k",
        "before_pass_at_1",
        "after_pass_at_1",
        "pass_at_1_pp_diff",
        "wins_at_1",
        "ties_at_1",
        "losses_at_1",
        "both_pass_at_1",
        "both_fail_at_1",
        "mcnemar_p_value",
        "before_success_rate",
        "after_success_rate",
        "mean_lift",
        "mean_lift_pp",
        "mean_lift_ci_95",
        "trial_wins",
        "trial_ties",
        "trial_losses",
        "resamples",
        "seed",
    }
    assert res["tasks"] == 10
    assert res["trials"] == 20
    assert res["k"] == 2
    assert res["before_pass_at_1"] == pytest.approx(0.2)
    assert res["after_pass_at_1"] == pytest.approx(0.8)
    assert res["pass_at_1_pp_diff"] == pytest.approx(60.0)
    assert res["wins_at_1"] == 6
    assert res["losses_at_1"] == 0
    assert res["both_pass_at_1"] == 2
    assert res["both_fail_at_1"] == 2
    assert res["ties_at_1"] == 4
    assert res["mcnemar_p_value"] == pytest.approx(2 / 64)
    assert res["trial_wins"] == 10
    assert res["trial_losses"] == 1
    assert res["trial_ties"] == 9
    assert res["mean_lift"] == pytest.approx(9 / 20)
    assert res["mean_lift_pp"] == pytest.approx(45.0)
    assert res["mean_lift_ci_95"]["low"] <= res["mean_lift"] <= res["mean_lift_ci_95"]["high"]

    # 确定性：行序打乱后结果完全一致
    rng = random.Random(42)
    before_shuffled = list(before)
    after_shuffled = list(after)
    rng.shuffle(before_shuffled)
    rng.shuffle(after_shuffled)
    assert paired(before_shuffled, after_shuffled, k=2) == res


def test_paired_extreme_all_zero_and_mcnemar_edge_cases():
    """验证极端全零配对与精确 McNemar 边界值（含大样本无溢出）。"""
    zeros = _build_grid({"t1": [False, False], "t2": [False, False]}, latency_ms=0, tokens=0)
    res = paired(zeros, zeros, k=2)
    assert res["wins_at_1"] == 0
    assert res["losses_at_1"] == 0
    assert res["ties_at_1"] == 2
    assert res["both_fail_at_1"] == 2
    assert res["pass_at_1_pp_diff"] == 0.0
    assert res["mcnemar_p_value"] == 1.0
    assert res["mean_lift"] == 0.0
    assert res["mean_lift_ci_95"] == {"low": 0.0, "high": 0.0}

    # 精确 McNemar 对称性与大样本不溢出
    assert _mcnemar_exact_two_sided(0, 0) == 1.0
    assert _mcnemar_exact_two_sided(4, 4) == 1.0
    assert _mcnemar_exact_two_sided(1, 9) == pytest.approx(22 / 1024)
    assert _mcnemar_exact_two_sided(9, 1) == pytest.approx(22 / 1024)
    big_p = _mcnemar_exact_two_sided(580, 620)
    assert 0.0 < big_p < 1.0


def test_paired_cluster_bootstrap_non_independent_counterexample():
    """非独立反例：同任务重复轮次不应缩窄按任务簇重抽样的 95% 区间。"""
    # 10 个任务：7 题稳定提升 (+1)、3 题稳定退步 (-1)
    before_k1 = _build_grid({f"t{i:02d}": [i >= 7] for i in range(10)})
    after_k1 = _build_grid({f"t{i:02d}": [i < 7] for i in range(10)})
    res_k1 = paired(before_k1, after_k1, k=1, resamples=2000, seed=7)

    # 将每题结果完全复制 5 轮（高度任务内相关，共 50 对试验）
    before_k5 = _build_grid({f"t{i:02d}": [i >= 7] * 5 for i in range(10)})
    after_k5 = _build_grid({f"t{i:02d}": [i < 7] * 5 for i in range(10)})
    res_k5 = paired(before_k5, after_k5, k=5, resamples=2000, seed=7)

    # 按任务簇重抽样下，k=5 与 k=1 的均值提升和 95% 区间完全一致，且仍包含 0
    assert res_k5["mean_lift"] == pytest.approx(0.4)
    assert res_k5["mean_lift_ci_95"] == res_k1["mean_lift_ci_95"]
    assert res_k5["mean_lift_ci_95"]["low"] <= 0.0 < res_k5["mean_lift_ci_95"]["high"]

    # 对照验证：若错误按 50 个独立试验重抽样，区间下界会被虚高拉到 > 0
    rng = random.Random(7)
    flat_diffs = [1.0] * 35 + [-1.0] * 15
    naive_means = sorted(sum(rng.choices(flat_diffs, k=50)) / 50 for _ in range(2000))
    naive_low = naive_means[int(0.025 * (len(naive_means) - 1))]
    assert naive_low > 0.0

    # 首轮与后续轮方向相反的反例：首轮显著上升，全轮均值反而下降
    b_opp = _build_grid({f"t{i}": [False, True, True] for i in range(6)})
    a_opp = _build_grid({f"t{i}": [True, False, False] for i in range(6)})
    res_opp = paired(b_opp, a_opp, k=3)
    assert res_opp["pass_at_1_pp_diff"] == pytest.approx(100.0)
    assert res_opp["mcnemar_p_value"] == pytest.approx(2 / 64)
    assert res_opp["mean_lift"] == pytest.approx(-1 / 3)
    assert res_opp["mean_lift_ci_95"]["low"] == pytest.approx(-1 / 3)
    assert res_opp["mean_lift_ci_95"]["high"] == pytest.approx(-1 / 3)


def test_paired_validation_errors():
    """验证配对任务集合不一致或重抽样参数非法的报错。"""
    b = _build_grid({"t1": [True], "t2": [False]})
    a_mismatch = _build_grid({"t1": [True], "t3": [True]})
    with pytest.raises(ValueError):
        paired(b, a_mismatch, k=1)

    a_ok = _build_grid({"t1": [True], "t2": [True]})
    with pytest.raises(ValueError):
        paired(b, a_ok, k=1, resamples=0)
    with pytest.raises(ValueError):
        paired(b, a_ok, k=1, seed=True)
    # 任一侧存在矛盾值或缺失轮次也应报错
    a_contradict = [_row("t1", 1, True, error=True), _row("t2", 1, True)]
    with pytest.raises(ValueError):
        paired(b, a_contradict, k=1)
    # tokens 缺失不影响 paired 正确性比对
    b_none_tok = _build_grid({"t1": [False], "t2": [True]}, tokens=None)
    a_none_tok = _build_grid({"t1": [True], "t2": [True]}, tokens=None)
    res_none_tok = paired(b_none_tok, a_none_tok, k=1)
    assert res_none_tok["wins_at_1"] == 1
    assert res_none_tok["pass_at_1_pp_diff"] == pytest.approx(50.0)


def test_missing_latency_disables_percentiles() -> None:
    """不把缺失的单题耗时填成零。"""
    rows = [_row("batch", 1, True), {**_row("batch", 2, False), "latency_ms": None}]
    result = summarize(rows, 2)
    assert result["p50_ms"] is None and result["p95_ms"] is None
    assert result["pass_all_k"] == 0 and result["pass_at_k"] == 1
