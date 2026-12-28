"""安全解析测试输出与离线评测 JSON（严禁动态执行报告内容）。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

PYTEST_COUNT_RE = re.compile(
    r"(\d+)\s+(passed|failed|skipped|errors?|xfailed|xpassed)",
    re.IGNORECASE,
)
NODE_TAP_COUNT_RE = re.compile(
    r"^#\s+(tests|pass|fail|cancelled|skipped)\s+(\d+)\s*$", re.MULTILINE
)


def parse_pytest_counts(output: str) -> dict[str, int]:
    """从 pytest 汇总行提取 passed / failed / skipped / errors 计数。"""
    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    summary_line = ""
    for line in reversed(output.splitlines()):
        if PYTEST_COUNT_RE.search(line):
            summary_line = line
            break
    if not summary_line:
        return counts
    for raw_num, label in PYTEST_COUNT_RE.findall(summary_line):
        num = int(raw_num)
        key = label.lower()
        if key == "passed":
            counts["passed"] = num
        elif key == "failed":
            counts["failed"] = num
        elif key == "skipped":
            counts["skipped"] = num
        elif key.startswith("error"):
            counts["errors"] = num
    return counts


def parse_node_tap_counts(output: str) -> dict[str, int]:
    """从 node --test --test-reporter=tap 输出提取通过/失败/跳过计数。"""
    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    for key, raw_num in NODE_TAP_COUNT_RE.findall(output):
        num = int(raw_num)
        if key == "pass":
            counts["passed"] = num
        elif key == "fail":
            counts["failed"] += num
        elif key == "cancelled":
            counts["errors"] += num
        elif key == "skipped":
            counts["skipped"] = num
    return counts


def safe_load_json(text: str) -> dict[str, Any] | None:
    """安全解析 JSON 文本，兼容脚本前置输出行，失败时返回 None。"""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(stripped[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def _metric(
    key: str,
    label: str,
    value: float | int,
    unit: str,
    denominator: int | None = None,
) -> dict[str, Any]:
    """构造单条结构化质量指标，便于人类阅读与同口径基线比对。"""
    return {
        "key": key,
        "label": label,
        "value": value,
        "unit": unit,
        "denominator": denominator,
    }


def _parse_memory_check(data: dict[str, Any]) -> list[dict[str, Any]]:
    q = int(data["questions"])
    mem = data["memory"]
    neg = int(mem["negative"])
    return [
        _metric("memory_exact_sets", "memory 整组全对", int(mem["exact_sets"]), "题", q),
        _metric("memory_false_alarms", "无关题误带", int(mem["false_alarms"]), "题", neg),
        _metric("memory_recall", "正例召回率", round(float(mem["recall"]) * 100, 2), "%", None),
    ]


def _parse_memory_arena(data: dict[str, Any]) -> list[dict[str, Any]]:
    size = int(data["size"])
    res = data["results"]
    mem = res["memory"]
    neg = int(mem["negative"])
    items = [
        _metric("memory_exact_sets", "本地 memory 整组全对", int(mem["exact_sets"]), "题", size),
        _metric("memory_false_alarms", "本地无关题误带", int(mem["false_alarms"]), "题", neg),
    ]
    if "gated_semantic" in res:
        items.append(
            _metric(
                "gated_semantic_exact_sets",
                "门控语义整组全对",
                int(res["gated_semantic"]["exact_sets"]),
                "题",
                size,
            )
        )
    if "llm_or_local" in res:
        items.append(
            _metric(
                "llm_or_local_exact_sets",
                "模型+回退整组全对（冻结重放）",
                int(res["llm_or_local"]["exact_sets"]),
                "题",
                size,
            )
        )
    return items


def _parse_numeric_evidence(data: dict[str, Any]) -> list[dict[str, Any]]:
    cases = int(data["cases"])
    local = data["scores"]["units_local"]
    correct = (
        int(local["correct"]) if "correct" in local else round(float(local["accuracy"]) * cases)
    )
    return [
        _metric("units_local_correct", "逐句量值核对答对", correct, "题", cases),
        _metric("units_local_fp", "复核误报", int(local["fp"]), "题", cases),
        _metric("units_local_fn", "复核漏报", int(local["fn"]), "题", cases),
    ]


def _parse_numeric_replay(data: dict[str, Any]) -> list[dict[str, Any]]:
    controls = data.get("synthetic_controls")
    if not isinstance(controls, list):
        return []
    total = len(controls)
    passed = sum(1 for row in controls if row.get("expected") == row.get("actual"))
    return [_metric("synthetic_probes_pass", "人工探针命中", passed, "条", total)]


def _parse_team_contrast(data: dict[str, Any]) -> list[dict[str, Any]]:
    summary = data["summary"] if isinstance(data.get("summary"), dict) else data
    items: list[dict[str, Any]] = []
    for mode, label in (
        ("one3", "单查(one3)"),
        ("wide6", "加宽(wide6)"),
        ("pooled", "双查询(pooled)"),
        ("team", "双助手(team)"),
    ):
        row = summary[mode]
        items.append(
            _metric(
                f"{mode}_complete",
                f"{label} 完整题数",
                int(row["complete"][0]),
                "题",
                int(row["complete"][1]),
            )
        )
    team = summary["team"]
    items.append(
        _metric(
            "team_aligned",
            "双助手证据对齐",
            int(team["aligned"][0]),
            "条",
            int(team["aligned"][1]),
        )
    )
    items.append(
        _metric(
            "team_refusal",
            "双助手无答案拒答",
            int(team["refusal"][0]),
            "题",
            int(team["refusal"][1]),
        )
    )
    return items


def _parse_annotation(data: dict[str, Any], *, with_papers: bool) -> list[dict[str, Any]]:
    counts = data["counts"]
    items = [
        _metric("valid_hits", "合成可标命中", int(counts.get("correct", 0)), "题", 15),
        _metric("reject_hits", "合成歧义正确拒绝", int(counts.get("rejected", 0)), "题", 17),
    ]
    if with_papers:
        pt = data.get("paper_totals", {})
        total = int(pt.get("exact", 0)) + int(pt.get("wrong", 0)) + int(pt.get("missed", 0))
        items.append(
            _metric("paper_line_exact", "8 篇论文整行命中", int(pt.get("exact", 0)), "行", total)
        )
    return items


def _parse_compression(data: dict[str, Any]) -> list[dict[str, Any]]:
    dup = data["duplicates"]["aggregate"]
    cur = data["current"]["aggregate"]
    req = int(cur["required"])
    return [
        _metric("default_visible", "默认压缩可见关键证据", int(dup["visible"]), "条", req),
        _metric(
            "default_approx_tokens", "默认压缩回放估算", int(dup["approx_tokens"]), "approx_tokens"
        ),
        _metric("deep_visible", "深入模式可见关键证据", int(cur["visible"]), "条", req),
        _metric(
            "deep_approx_tokens", "深入模式回放估算", int(cur["approx_tokens"]), "approx_tokens"
        ),
    ]


def _parse_rank_replay(data: dict[str, Any]) -> list[dict[str, Any]]:
    rerank = data["results"]["rrf_rerank"]
    cur = rerank["holdout/1800/current"]["summary"]
    ans = int(cur["answers"])
    return [
        _metric(
            "holdout_1800_tool_complete",
            "holdout/1800 工具可见完整",
            int(cur["tool_complete"]),
            "题",
            ans,
        ),
        _metric("holdout_1800_complete", "holdout/1800 检索完整", int(cur["complete"]), "题", ans),
        _metric(
            "holdout_1800_tokens",
            "holdout/1800 均题估算",
            round(float(cur["tokens"]), 1),
            "approx_tokens",
        ),
    ]


def _parse_passages(data: dict[str, Any]) -> list[dict[str, Any]]:
    s = data["summary"]
    labels = int(s["labels"])
    return [
        _metric("first_window_hits", "首窗精读覆盖", int(s["first"]), "条", labels),
        _metric("any_window_hits", "连续精读覆盖", int(s["any_window"]), "条", labels),
    ]


def _parse_edit_bench(data: dict[str, Any]) -> list[dict[str, Any]]:
    ch = data["changes"]
    mn = data["meaning"]
    return [
        _metric(
            "direct_found",
            "改动后原句直查命中",
            int(ch["found"]["direct"]),
            "次",
            int(ch["changes"]),
        ),
        _metric(
            "direct_p50_ms",
            "原句直查 P50 耗时",
            round(float(ch["timing"]["direct"]["p50_ms"]), 3),
            "ms",
        ),
        _metric(
            "new_vectors_hit3",
            "换说法语义 Hit@3",
            int(mn["metrics"]["new_vectors"]["hit@3"]),
            "题",
            int(mn["total"]),
        ),
    ]


def _parse_search_bench(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        _metric("cold_ms", "冷启动检索耗时", round(float(data["cold_ms"]), 2), "ms"),
        _metric("p50_ms", "热查询 P50 耗时", round(float(data["p50_ms"]), 2), "ms"),
        _metric("p95_ms", "热查询 P95 耗时", round(float(data["p95_ms"]), 2), "ms"),
    ]


def _parse_chunking(data: dict[str, Any]) -> list[dict[str, Any]]:
    strat_d = data["strategies"]["D"]["metrics"]
    ans = int(strat_d["answer_question_count"])
    return [
        _metric(
            "strategy_d_satisfied", "策略 D 完整找齐", int(strat_d["satisfied_count"]), "题", ans
        ),
        _metric("strategy_d_mrr", "策略 D MRR", round(float(strat_d["mrr"]), 4), "score"),
        _metric("strategy_d_ndcg", "策略 D NDCG", round(float(strat_d["ndcg"]), 4), "score"),
    ]


def _parse_reproduction(data: dict[str, Any]) -> list[dict[str, Any]]:
    ratio = data.get("variance_ratio")
    containers = data.get("containers", {})
    items: list[dict[str, Any]] = []
    if isinstance(ratio, (int, float)):
        items.append(
            _metric("variance_ratio", "未缩放/缩放方差比", round(float(ratio), 4), "ratio")
        )
    if isinstance(containers, dict) and "started" in containers:
        items.append(
            _metric("containers_started", "批准容器执行次数", int(containers["started"]), "次", 4)
        )
    return items


EVAL_PARSERS: dict[str, Callable[[dict[str, Any]], list[dict[str, Any]]]] = {
    "memory_check": _parse_memory_check,
    "memory_arena_dev": _parse_memory_arena,
    "memory_arena_blind": _parse_memory_arena,
    "numeric_evidence": _parse_numeric_evidence,
    "numeric_replay": _parse_numeric_replay,
    "team_contrast": _parse_team_contrast,
    "annotation_synthetic": lambda d: _parse_annotation(d, with_papers=False),
    "annotation_papers": lambda d: _parse_annotation(d, with_papers=True),
    "compression": _parse_compression,
    "rank_replay": _parse_rank_replay,
    "passages": _parse_passages,
    "edit_bench": _parse_edit_bench,
    "search_bench": _parse_search_bench,
    "chunking": _parse_chunking,
    "reproduction": _parse_reproduction,
}


def parse_eval_metrics(parser_key: str, payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    """按白名单 parser_key 安全提取结构化质量指标，缺字段时不崩溃。"""
    if payload is None or parser_key not in EVAL_PARSERS:
        return []
    try:
        return EVAL_PARSERS[parser_key](payload)
    except (KeyError, TypeError, ValueError, IndexError):
        return []
