"""历史脱敏基线读取、展示与同口径新报告对比（禁止跨口径算涨幅）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from qa_lib.archive_gate import archive_verdict, check_keys, check_run, metric_error, scope_error
from qa_lib.catalog import BASELINE_PATH, DEFAULT_QA_OUT_ROOT
from qa_lib.history_metrics import comparison_view
from qa_lib.parsers import format_denominator


def load_baselines(path: Path = BASELINE_PATH) -> dict[str, Any]:
    """读取 Git 归档的脱敏历史基线 JSON。"""
    return json.loads(path.read_text(encoding="utf-8"))


def find_latest_summary(out_root: Path = DEFAULT_QA_OUT_ROOT) -> Path | None:
    """在持久化 QA 输出目录下查找最近一次运行的 summary.json。"""
    if not out_root.is_dir():
        return None
    candidates = sorted(
        (p for p in out_root.glob("*/summary.json") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def _judge_delta(delta: float, direction: str, strict: bool) -> str:
    """按指标方向判定变好、持平、退步或中性变化。"""
    if delta == 0 or (not strict and abs(delta) < 1e-9):
        return "unchanged"
    if direction == "higher_is_better":
        return "improved" if delta > 0 else "regressed"
    if direction == "lower_is_better":
        return "improved" if delta < 0 else "regressed"
    return "changed"


def _compare_metric_lists(
    baseline_entry: dict[str, Any],
    new_metrics: list[dict[str, Any]],
    strict: bool,
) -> list[dict[str, Any]]:
    """逐项比对同口径下的指标值、单位与分母。"""
    by_key = {m["key"]: m for m in new_metrics if "key" in m}
    rows: list[dict[str, Any]] = []
    for base_m in baseline_entry.get("metrics", []):
        key = base_m["key"]
        if key not in by_key:
            continue
        cur = by_key[key]
        if strict and (error := metric_error(baseline_entry, base_m, cur)):
            rows.append(
                {"key": key, "label": base_m["label"], "comparable": False, "reason": error}
            )
            continue
        unit_ok = cur.get("unit") == base_m.get("unit")
        denom_ok = cur.get("denominator") == base_m.get("denominator")
        if not (unit_ok and denom_ok):
            rows.append(
                {
                    "key": key,
                    "label": base_m["label"],
                    "comparable": False,
                    "reason": (
                        f"口径不一致（基线 unit={base_m.get('unit')}/denom={base_m.get('denominator')}"
                        f"，新值 unit={cur.get('unit')}/denom={cur.get('denominator')}），禁止计算涨幅"
                    ),
                }
            )
            continue
        base_val = base_m["current"] if strict else float(base_m["current"])
        new_val = cur["value"] if strict else float(cur["value"])
        delta = new_val - base_val if strict else round(new_val - base_val, 4)
        rows.append(
            {
                "key": key,
                "label": base_m["label"],
                "comparable": True,
                "baseline": base_val,
                "current": new_val,
                "delta": delta,
                "unit": base_m["unit"],
                "denominator": base_m.get("denominator"),
                "direction": base_m["direction"],
                "verdict": _judge_delta(delta, base_m["direction"], strict),
            }
        )
    return rows


def compare_run_to_baselines(
    run_summary: dict[str, Any],
    baselines: dict[str, Any],
    *,
    strict: bool = False,
) -> dict[str, Any]:
    """对比一次 QA 运行报告与归档基线，严格按 comparability_key 拦截跨口径涨幅。"""
    failures = check_run(run_summary, baselines.get("entries", [])) if strict else []
    by_id, run_summary = comparison_view(baselines, run_summary, strict, failures)
    comparisons: list[dict[str, Any]] = []
    skipped_items: list[dict[str, str]] = []

    for step in run_summary.get("steps", []):
        if step.get("kind") != "offline_eval":
            continue
        bid = step.get("baseline_id")
        if not bid or bid not in by_id:
            continue
        if step.get("status") not in ("passed", "failed"):
            skipped_items.append(
                {"target": step["name"], "reason": f"本次状态为 {step.get('status')}，跳过基线比对"}
            )
            continue
        base_entry = by_id[bid]
        if strict:
            failures.extend(check_keys(base_entry, step))
        base_key = base_entry["scope"]["comparability_key"]
        run_key = step.get("comparability_key")
        error = scope_error(base_entry["scope"], step) if strict else None
        if error or run_key != base_key:
            comparisons.append(
                {
                    "baseline_id": bid,
                    "title": base_entry["title"],
                    "comparable": False,
                    "reason": error
                    or (
                        f"范围/数据口径不同（基线 {base_key} vs 新报告 {run_key}），禁止直接计算涨幅"
                    ),
                    "metrics": [],
                }
            )
            continue
        metric_rows = _compare_metric_lists(base_entry, step.get("metrics", []), strict)
        comparisons.append(
            {
                "baseline_id": bid,
                "title": base_entry["title"],
                "comparable": True,
                "comparability_key": base_key,
                "denominator": base_entry["scope"]["denominator"],
                "source": base_entry["source"],
                "metrics": metric_rows,
            }
        )

    result = {
        "run_id": run_summary.get("run_id"),
        "git_commit": run_summary.get("git", {}).get("commit"),
        "comparisons": comparisons,
        "skipped": skipped_items,
    }
    if strict:
        result["gate"] = archive_verdict(comparisons, failures)
    return result


def format_history_text(baselines: dict[str, Any], filter_id: str | None = None) -> str:
    """渲染可读的中文历史指标归档摘要（含前后值、退步说明、分母、口径与来源）。"""
    lines = [
        f"历史评测基线归档（schema v{baselines.get('schema_version', 1)}，更新于 {baselines.get('updated_at', '')}）",
        "说明：仅同 comparability_key + 同单位/分母允许对比，禁止跨口径算涨幅。",
        "",
    ]
    entries = baselines.get("entries", [])
    if filter_id:
        entries = [e for e in entries if e["id"] == filter_id or e.get("eval_target") == filter_id]
    if not entries:
        return f"未找到匹配的历史基线项：{filter_id}"
    for entry in entries:
        scope = entry["scope"]
        eval_hint = (
            f"可复算: --eval {entry['eval_target']}" if entry.get("eval_target") else "仅历史记录"
        )
        lines.append(f"[{entry['id']}] {entry['title']} ({eval_hint})")
        lines.append(
            f"  口径: {scope['comparability_key']} | 样本分母: {scope['denominator']} | 数据: {scope['dataset']}"
        )
        lines.append(f"  来源: {entry['source']}")
        for m in entry.get("metrics", []):
            denom = format_denominator(m)
            before = f"{m['before']} -> " if m.get("before") is not None else ""
            note = f"（{m['note']}）" if m.get("note") else ""
            lines.append(
                f"  - {m['label']}: {before}{m['current']}{denom} {m['unit']} [{m['direction']}]{note}"
            )
        if entry.get("caveat"):
            lines.append(f"  边界/退步提示: {entry['caveat']}")
        lines.append("")
    return "\n".join(lines).rstrip()


def format_comparison_text(result: dict[str, Any]) -> str:
    """将同口径对比结果格式化为简短中文摘要。"""
    lines = [f"基线对比（run_id={result.get('run_id')}, commit={result.get('git_commit')}）"]
    if not result["comparisons"]:
        lines.append("本次报告中没有可与归档基线对比的离线评测结果。")
    for item in result["comparisons"]:
        if not item["comparable"]:
            lines.append(f"- [{item['baseline_id']}] 不可比：{item['reason']}")
            continue
        lines.append(f"- [{item['baseline_id']}] {item['title']}（{item['denominator']}）")
        for m in item["metrics"]:
            if not m["comparable"]:
                lines.append(f"    * {m['label']}: {m['reason']}")
                continue
            denom = format_denominator(m)
            sign = "+" if m["delta"] > 0 else ""
            lines.append(
                f"    * {m['label']}: 基线 {m['baseline']}{denom} -> 本次 {m['current']}{denom} "
                f"{m['unit']} ({sign}{m['delta']}, {m['verdict']})"
            )
    for skip in result["skipped"]:
        lines.append(f"- [跳过] {skip['target']}: {skip['reason']}")
    if gate := result.get("gate"):
        verdict = "通过" if gate["archive_passed"] else "失败"
        lines.append(f"所选归档复算门禁{verdict}，不授予产品准入资格。")
        lines.extend(f"- {reason}" for reason in gate["failures"])
    return "\n".join(lines)
