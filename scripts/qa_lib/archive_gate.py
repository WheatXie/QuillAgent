"""仅检查本次所选归档项；不推断缺失的逐题证据或产品资格。"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, TypeGuard


def _present(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check_run(summary: dict[str, Any], entries: list[dict[str, Any]]) -> list[str]:
    """检查执行状态、计数和所选离线基线的唯一性。"""
    failures = _check_counts(summary)
    if summary.get("status") != "passed":
        failures.append(f"运行未通过: {summary.get('status')}")
    ids = Counter(entry["id"] for entry in entries)
    selected = set()
    for step in summary.get("steps", []):
        name = step.get("name", "?")
        if step.get("status") != "passed" or step.get("exit_code", 0) != 0 or step.get("error"):
            failures.append(f"{name}: 步骤未通过 ({step.get('status')})")
        if step.get("kind") != "offline_eval":
            if step.get("baseline_id") or step.get("metrics") or not step.get("kind"):
                failures.append(f"{name}: 步骤类型与归档不符")
            continue
        bid = step.get("baseline_id")
        if not _present(bid) or ids[bid] != 1:
            failures.append(f"{name}: 基线缺失、未知或重复")
        if bid in selected:
            failures.append(f"{bid}: 重复评测")
        selected.add(bid)
    return failures


def _check_counts(summary: dict[str, Any]) -> list[str]:
    failures = []
    passed = 0
    for step in summary.get("steps", []):
        name = step.get("name", "?")
        if "counts" in step:
            counts = step["counts"]
            if not _clean_counts(counts):
                failures.append(f"{name}: 步骤计数缺失或存在未通过项")
            else:
                passed += counts["passed"]
    if "totals" in summary:
        totals = summary["totals"]
        if not _clean_counts(totals) or totals["passed"] != passed:
            failures.append("报告总数与步骤不符或存在未通过项")
    return failures


def _clean_counts(counts: dict[str, Any]) -> bool:
    return (
        isinstance(counts, dict)
        and type(counts.get("passed")) is int
        and counts["passed"] > 0
        and all(
            type(counts.get(k)) is int and counts[k] == 0 for k in ("failed", "errors", "skipped")
        )
    )


def scope_error(scope: dict[str, Any], step: dict[str, Any]) -> str | None:
    """旧报告仅携带口径键，额外声明的来源与范围也必须一致。"""
    if not _present(scope.get("comparability_key")) or not _present(scope.get("denominator")):
        return "缺少口径或样本范围，禁止计算涨幅"
    for field in ("dataset", "data_version", "denominator"):
        if field in step and step[field] != scope.get(field):
            return f"{field} 与归档不符，禁止计算涨幅"
    return None


def check_keys(base: dict[str, Any], step: dict[str, Any]) -> list[str]:
    """校验基线要求的全部指标，禁止以重复项覆盖。"""
    failures = []
    bid = base["id"]
    expected = Counter(m.get("key") for m in base.get("metrics", []))
    actual = Counter(m.get("key") for m in step.get("metrics", []))
    if not expected:
        failures.append(f"{bid}: 基线指标为空")
    if bid == "agent-state-v1" and not {"caught", "duplicates"} <= expected.keys():
        failures.append(f"{bid}: 缺少负控检出数或重复调用数")
    for key in dict.fromkeys((*expected, *actual)):
        if not _present(key) or expected[key] != 1 or actual[key] != 1:
            failures.append(f"{bid}/{key}: 指标缺失、未知或重复")
    return failures


def _finite(value: Any) -> TypeGuard[int | float]:
    return type(value) is int or (type(value) is float and math.isfinite(value))


# 仅允许已登记的原始总量和耗时显式使用 null。百分比、均值、评分不得套用。
_ABSOLUTE = {
    ("agent-state-v1", "agent-state:v1:11+4", "duplicates", "次"),
    ("agent-reliability-v1", "agent-reliability:v1:8x3", "calls", "次"),
    ("edit-bench-v1", "edit-bench:v1:144+20", "direct_p50_ms", "ms"),
    ("search-bench-bm25", "search-bench:v1:8docs-22q", "p50_ms", "ms"),
    ("search-bench-bm25", "search-bench:v1:8docs-22q", "p95_ms", "ms"),
    ("search-bench-bm25", "search-bench:v1:8docs-22q", "cold_ms", "ms"),
    ("compression-holdout", "compression:holdout:v2:14", "default_approx_tokens", "approx_tokens"),
    ("compression-holdout", "compression:holdout:v2:14", "deep_approx_tokens", "approx_tokens"),
}


def _valid_denominators(
    entry: dict[str, Any], base: dict[str, Any], current: dict[str, Any]
) -> bool:
    identity = (entry["id"], entry["scope"]["comparability_key"], base["key"], base["unit"])
    if identity in _ABSOLUTE:
        return all("denominator" in m and m["denominator"] is None for m in (base, current))
    return all(type(m.get("denominator")) is int and m["denominator"] > 0 for m in (base, current))


def _value_error(base: dict[str, Any], current: dict[str, Any]) -> str | None:
    before, after = base.get("current"), current.get("value")
    if not _finite(before) or not _finite(after):
        return "缺少有限指标值"
    if base["unit"] in ("题", "条", "次", "行"):
        for n, metric in ((before, base), (after, current)):
            total = metric["denominator"]
            if n < 0 or n % 1 or (total is not None and n > total):
                return "计数不是有效整数或超出分母"
    return None if _finite(after - before) else "差值溢出"


def metric_error(
    entry: dict[str, Any], base: dict[str, Any], current: dict[str, Any]
) -> str | None:
    """在计算严格差值前排除无效分母、方向及数值。"""
    if not _present(base.get("unit")):
        return "缺少指标单位"
    if not _valid_denominators(entry, base, current):
        return "缺少正整数分母或原始总量口径错误"
    if base.get("direction") not in ("higher_is_better", "lower_is_better", "neutral"):
        return "未知指标方向"
    if error := _value_error(base, current):
        return error
    limit = {
        ("memory-check-v1", "memory_recall"): 100,
        ("stage1-chunking-v1", "strategy_d_mrr"): 1,
        ("stage1-chunking-v1", "strategy_d_ndcg"): 1,
        ("rank-replay-holdout-1800", "holdout_1800_tokens"): math.inf,
    }.get((entry["id"], base["key"]))
    return "指标超出登记范围" if limit is not None and not 0 <= current["value"] <= limit else None


def _metric_failure(bid: str, metric: dict[str, Any]) -> str | None:
    key, actual, total = metric["key"], metric["current"], metric["denominator"]
    if (
        bid == "reproduction-docker"
        and key == "variance_ratio"
        and not math.isclose(actual, 64, rel_tol=1e-12)
    ):
        return "同一批样本去除缩放后，方差比必须为 64"
    if bid == "agent-state-v1":
        if key == "caught" and (actual != 4 or total != 4):
            return f"负控检出 {actual}/{total}，要求 4/4"
        if key == "duplicates" and actual != 0:
            return f"非预期重复调用 {actual} 次"
    return "指标退步" if metric["verdict"] == "regressed" else None


def archive_verdict(comparisons: list[dict[str, Any]], failures: list[str]) -> dict[str, Any]:
    """归档门禁的通过状态不代表当前产品已可准入。"""
    comparable = 0
    for item in comparisons:
        bid = item["baseline_id"]
        if not item["comparable"]:
            failures.append(f"{bid}: {item['reason']}")
        for metric in item["metrics"]:
            target = f"{bid}/{metric['key']}"
            if not metric["comparable"]:
                failures.append(f"{target}: {metric['reason']}")
                continue
            comparable += 1
            if reason := _metric_failure(bid, metric):
                failures.append(f"{target}: {reason}")
    if not comparable:
        failures.append("没有可比指标")
    return {"archive_passed": not failures, "product_eligible": False, "failures": failures}
