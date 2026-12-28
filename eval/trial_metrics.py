"""纯 Python 离线多轮试验评分与配对对照统计，不依赖第三方库。"""

from __future__ import annotations

import math
import random
from statistics import NormalDist
from typing import Any

_REQUIRED_FIELDS = frozenset({"task_id", "trial", "passed", "error", "latency_ms", "tokens"})
_Z_95 = NormalDist().inv_cdf(0.975)


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_nonneg_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value >= 0
    )


def _percentile(sorted_values: list[float], q: float) -> float:
    """按线性插值（R-7 口径）计算已排序序列的分位数。"""
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def _wilson_95(successes: int, total: int) -> dict[str, float]:
    """计算二项比例的 95% Wilson 置信区间（0-1 区间）。"""
    p = successes / total
    z2 = _Z_95 * _Z_95
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    margin = (_Z_95 * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return {
        "low": max(0.0, center - margin),
        "high": min(1.0, center + margin),
    }


def _mcnemar_exact_two_sided(losses: int, wins: int) -> float:
    """精确 McNemar 双侧检验（基于不一致对的二项分布）。"""
    n = losses + wins
    if n == 0 or losses == wins:
        return 1.0
    m = min(losses, wins)
    term = 1
    tail_sum = 1
    for i in range(1, m + 1):
        term = term * (n - i + 1) // i
        tail_sum += term
    return min(1.0, (2 * tail_sum) / (1 << n))


def _validate_row(row: object, index: int, k: int) -> tuple[str, int]:
    if not isinstance(row, dict):
        raise ValueError(f"第 {index} 行不是字典")
    missing = _REQUIRED_FIELDS - row.keys()
    if missing:
        raise ValueError(f"第 {index} 行缺少字段: {sorted(missing)}")

    task_id = row["task_id"]
    if type(task_id) is not str or not task_id.strip():
        raise ValueError(f"第 {index} 行 task_id 必须为非空字符串")

    trial = row["trial"]
    if not _is_int(trial) or not (1 <= trial <= k):
        raise ValueError(f"第 {index} 行 trial 必须为 1..{k} 的整数")

    passed = row["passed"]
    error = row["error"]
    if type(passed) is not bool or type(error) is not bool:
        raise ValueError(f"第 {index} 行 passed 和 error 必须为 bool")
    if passed and error:
        raise ValueError(
            f"第 {index} 行矛盾值: task_id={task_id!r}, trial={trial} 同时 passed 与 error"
        )

    if row["latency_ms"] is not None and not _is_nonneg_number(row["latency_ms"]):
        raise ValueError(f"第 {index} 行 latency_ms 必须为非负有限数或 None")

    tokens = row["tokens"]
    if tokens is not None and (not _is_int(tokens) or tokens < 0):
        raise ValueError(f"第 {index} 行 tokens 必须为非负整数或 None")

    return task_id, trial


def _validate_and_group(rows: list[dict[str, Any]], k: int) -> dict[str, dict[int, dict[str, Any]]]:
    if not _is_int(k) or k < 1:
        raise ValueError("k 必须为正整数")
    if not isinstance(rows, list) or not rows:
        raise ValueError("rows 必须为非空列表")

    grouped: dict[str, dict[int, dict[str, Any]]] = {}
    for idx, row in enumerate(rows):
        task_id, trial = _validate_row(row, idx, k)
        task_trials = grouped.setdefault(task_id, {})
        if trial in task_trials:
            raise ValueError(f"重复记录: task_id={task_id!r}, trial={trial}")
        task_trials[trial] = row

    expected = set(range(1, k + 1))
    for task_id in sorted(grouped):
        missing_trials = expected - grouped[task_id].keys()
        if missing_trials:
            raise ValueError(f"任务 {task_id!r} 缺少轮次: {sorted(missing_trials)}")

    return {task_id: grouped[task_id] for task_id in sorted(grouped)}


def _cluster_bootstrap_ci_95(
    task_lifts: list[float],
    resamples: int,
    seed: int,
) -> dict[str, float]:
    """按任务簇有放回重抽样，返回均值提升的确定性 95% 百分位区间。"""
    if not _is_int(resamples) or resamples < 1:
        raise ValueError("resamples 必须为正整数")
    if not _is_int(seed):
        raise ValueError("seed 必须为整数")
    n = len(task_lifts)
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(task_lifts, k=n)) / n for _ in range(resamples))
    return {
        "low": max(-1.0, _percentile(means, 0.025)),
        "high": min(1.0, _percentile(means, 0.975)),
    }


def summarize(rows: list[dict[str, Any]], k: int) -> dict[str, Any]:
    """按任务分组汇总 k 轮试验的真实观测通过率、稳定性、延迟与 token 成本。"""
    grouped = _validate_and_group(rows, k)
    n_tasks = len(grouped)
    n_trials = len(rows)

    pass1_count = 0
    pass_any_count = 0
    pass_all_count = 0
    unstable_tasks = 0
    total_passed = 0

    for task_trials in grouped.values():
        if task_trials[1]["passed"]:
            pass1_count += 1
        hits = sum(task_trials[t]["passed"] for t in range(1, k + 1))
        total_passed += hits
        if hits > 0:
            pass_any_count += 1
        if hits == k:
            pass_all_count += 1
        if 0 < hits < k:
            unstable_tasks += 1

    latencies = sorted(float(row["latency_ms"]) for row in rows if row["latency_ms"] is not None)
    usage = [row["tokens"] for row in rows if row["tokens"] is not None]
    known_tokens = sum(usage)
    known_usage_trials = len(usage)
    tokens_per_success = (
        known_tokens / total_passed if known_usage_trials == n_trials and total_passed > 0 else None
    )

    return {
        "tasks": n_tasks,
        "trials": n_trials,
        "pass_at_1": pass1_count / n_tasks,
        "pass_at_k": pass_any_count / n_tasks,
        "pass_all_k": pass_all_count / n_tasks,
        "success_rate": total_passed / n_trials,
        "unstable_tasks": unstable_tasks,
        "errors": sum(row["error"] for row in rows),
        "p50_ms": _percentile(latencies, 0.50) if len(latencies) == n_trials else None,
        "p95_ms": _percentile(latencies, 0.95) if len(latencies) == n_trials else None,
        "known_tokens": known_tokens,
        "known_usage_trials": known_usage_trials,
        "tokens_per_success": tokens_per_success,
        "wilson_at_1": _wilson_95(pass1_count, n_tasks),
    }


def paired(
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    k: int,
    *,
    resamples: int = 2000,
    seed: int = 0,
) -> dict[str, Any]:
    """同一任务同轮配对比较，输出首轮胜平负、精确 McNemar 与任务簇重抽样 95% 区间。"""
    before_grouped = _validate_and_group(before, k)
    after_grouped = _validate_and_group(after, k)
    if before_grouped.keys() != after_grouped.keys():
        only_before = sorted(before_grouped.keys() - after_grouped.keys())
        only_after = sorted(after_grouped.keys() - before_grouped.keys())
        raise ValueError(f"任务集合不一致: 仅 before={only_before}, 仅 after={only_after}")

    task_ids = list(before_grouped.keys())
    n_tasks = len(task_ids)
    n_trials = n_tasks * k

    wins_1 = losses_1 = both_pass_1 = both_fail_1 = 0
    trial_wins = trial_losses = trial_ties = 0
    before_hits = after_hits = 0
    task_lifts: list[float] = []

    for task_id in task_ids:
        b_trials = before_grouped[task_id]
        a_trials = after_grouped[task_id]
        b1, a1 = b_trials[1]["passed"], a_trials[1]["passed"]
        if a1 and not b1:
            wins_1 += 1
        elif b1 and not a1:
            losses_1 += 1
        elif a1 and b1:
            both_pass_1 += 1
        else:
            both_fail_1 += 1

        task_delta = 0
        for t in range(1, k + 1):
            bt, at = b_trials[t]["passed"], a_trials[t]["passed"]
            before_hits += int(bt)
            after_hits += int(at)
            if at and not bt:
                trial_wins += 1
                task_delta += 1
            elif bt and not at:
                trial_losses += 1
                task_delta -= 1
            else:
                trial_ties += 1
        task_lifts.append(task_delta / k)

    before_p1 = (both_pass_1 + losses_1) / n_tasks
    after_p1 = (both_pass_1 + wins_1) / n_tasks
    before_sr = before_hits / n_trials
    after_sr = after_hits / n_trials
    mean_lift = sum(task_lifts) / n_tasks

    return {
        "tasks": n_tasks,
        "trials": n_trials,
        "k": k,
        "before_pass_at_1": before_p1,
        "after_pass_at_1": after_p1,
        "pass_at_1_pp_diff": (after_p1 - before_p1) * 100.0,
        "wins_at_1": wins_1,
        "ties_at_1": both_pass_1 + both_fail_1,
        "losses_at_1": losses_1,
        "both_pass_at_1": both_pass_1,
        "both_fail_at_1": both_fail_1,
        "mcnemar_p_value": _mcnemar_exact_two_sided(losses_1, wins_1),
        "before_success_rate": before_sr,
        "after_success_rate": after_sr,
        "mean_lift": mean_lift,
        "mean_lift_pp": mean_lift * 100.0,
        "mean_lift_ci_95": _cluster_bootstrap_ci_95(task_lifts, resamples, seed),
        "trial_wins": trial_wins,
        "trial_ties": trial_ties,
        "trial_losses": trial_losses,
        "resamples": resamples,
        "seed": seed,
    }
