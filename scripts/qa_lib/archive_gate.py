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
    for key in expected.keys() | actual.keys():
        if not _present(key) or expected[key] != 1 or actual[key] != 1:
            failures.append(f"{bid}/{key}: 指标缺失、未知或重复")
    return failures


def _finite(value: Any) -> TypeGuard[int | float]:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def metric_error(base: dict[str, Any], current: dict[str, Any]) -> str | None:
    """在计算严格差值前排除无效分母、方向及数值。"""
    if not _present(base.get("unit")):
        return "缺少指标单位"
    for metric in (base, current):
        denominator = metric.get("denominator")
        if type(denominator) is not int or denominator <= 0:
            return "缺少正整数分母"
    if base.get("direction") not in ("higher_is_better", "lower_is_better", "neutral"):
        return "未知指标方向"
    before, after = base.get("current"), current.get("value")
    if not _finite(before) or not _finite(after):
        return "缺少有限指标值"
    return None if _finite(after - before) else "差值溢出"


# 现有离线解析器暴露的负控计数。判定不依赖历史分数是否已达标。
_ALL_REQUIRED = {"caught", "reject_hits", "team_refusal", "refusal", "synthetic_probes_pass"}
_ZERO_REQUIRED = {"fp", "units_local_fp", "memory_false_alarms", "duplicates"}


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
            key, actual, total = metric["key"], metric["current"], metric["denominator"]
            if key in _ALL_REQUIRED and actual != total:
                failures.append(f"{target}: 负控未全部检出 ({actual}/{total})")
            elif key in _ZERO_REQUIRED and actual != 0:
                failures.append(f"{target}: 负控误放 ({actual}/{total})")
            elif metric["verdict"] == "regressed":
                failures.append(f"{target}: 指标退步")
    if not comparable:
        failures.append("没有可比指标")
    return {"archive_passed": not failures, "product_eligible": False, "failures": failures}
