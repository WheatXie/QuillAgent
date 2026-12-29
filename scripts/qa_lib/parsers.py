"""安全解析测试输出与离线评测 JSON（严禁动态执行报告内容）。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from qa_lib.attribution import unique_fields
from qa_lib.catalog import registered_test_files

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


def format_denominator(metric: dict[str, Any]) -> str:
    """计数显示命中数/总数。分值和总量只标注样本量，避免二次相除。"""
    n = metric.get("denominator")
    if n is None:
        return ""
    if metric["unit"] in {"题", "行", "次", "条"}:
        return f"/{n}"
    return f"（样本量 {n}）"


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
        _metric(
            "memory_recall",
            "正例召回率",
            round(float(mem["recall"]) * 100, 2),
            "%",
            mem.get("expected"),
        ),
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
            ans,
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
        _metric("strategy_d_mrr", "策略 D MRR", round(float(strat_d["mrr"]), 4), "score", ans),
        _metric("strategy_d_ndcg", "策略 D NDCG", round(float(strat_d["ndcg"]), 4), "score", ans),
    ]


def _parse_reproduction(data: dict[str, Any]) -> list[dict[str, Any]]:
    ratio = data.get("variance_ratio")
    containers = data.get("containers", {})
    items: list[dict[str, Any]] = []
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
        plans = [
            json.loads(
                data["runs"][name]["snapshot"]["plan"]["input_json"],
                object_pairs_hook=unique_fields,
            )
            for name in ("scaled", "unscaled_control")
        ]
        expected = {"dimension": 64, "pairs": 4096, "levels": [-1, 1]}
        if any(
            json.dumps(p, sort_keys=True) != json.dumps(expected, sort_keys=True) for p in plans
        ):
            return []
        items.append(
            _metric(
                "variance_ratio",
                "未缩放/缩放方差比",
                ratio,
                "ratio",
                plans[0]["pairs"],
            )
        )
    if isinstance(containers, dict) and "started" in containers:
        items.append(
            _metric("containers_started", "批准容器执行次数", int(containers["started"]), "次", 4)
        )
    return items


def _parse_rag_scifact(d: dict[str, Any]) -> list[dict[str, Any]]:
    n = d["queries"]
    pair = d["paired"]
    if d["train_queries"] != 809 or n != 300 or type(pair["better"]) is not bool:
        return []
    systems = d["systems"]
    return [
        _metric("rrf", "加权 RRF nDCG@10", round(systems["rrf"]["ndcg_cut_10"], 6), "score", n),
        _metric(
            "convex", "分数融合 nDCG@10", round(systems["convex"]["ndcg_cut_10"], 6), "score", n
        ),
        _metric("delta", "配对 nDCG@10 差值", round(pair["delta"], 6), "score", n),
        _metric("recall_delta", "Recall@40 差值", round(pair["recall_40_delta"], 6), "score", n),
        _metric("p", "双侧置换 p 值", round(pair["p"], 6), "score", n),
        _metric("better", "达到预登记优胜标准（1 是，0 否）", int(pair["better"]), "标记", n),
    ]


def _parse_qasper_evidence(d: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract only the registered local paragraph retrieval metrics from QASPER replay."""
    dataset = d["dataset"]
    coverage = d["coverage"]
    metrics = d["metrics"]
    if dataset["name"] != "QASPER" or dataset["version"] != "0.3.0" or dataset["split"] != "dev":
        return []
    if dataset["questions"] != 1005 or coverage["eligible_retrieval_denominator"] != 888:
        return []
    body = metrics["body"]
    section = metrics["section_context"]
    delta = metrics["section_minus_body"]
    n = coverage["eligible_retrieval_denominator"]
    return [
        _metric(
            "body_recall_at_5",
            "正文 BM25 best-reference Recall@5",
            round(body["recall_at_5"], 6),
            "score",
            n,
        ),
        _metric(
            "section_recall_at_5",
            "加章节名 best-reference Recall@5",
            round(section["recall_at_5"], 6),
            "score",
            n,
        ),
        _metric(
            "recall_delta", "章节名 Recall@5 配对差值", round(delta["recall_at_5"], 6), "score", n
        ),
        _metric("body_hit_at_1", "正文 BM25 Hit@1", round(body["hit_at_1"], 6), "score", n),
        _metric("section_hit_at_1", "加章节名 Hit@1", round(section["hit_at_1"], 6), "score", n),
        _metric("hit_delta", "章节名 Hit@1 配对差值", round(delta["hit_at_1"], 6), "score", n),
        _metric(
            "body_mrr_at_5",
            "正文 BM25 best-reference MRR@5",
            round(body["mrr_at_5"], 6),
            "score",
            n,
        ),
        _metric(
            "section_mrr_at_5",
            "加章节名 best-reference MRR@5",
            round(section["mrr_at_5"], 6),
            "score",
            n,
        ),
        _metric("eligible_questions", "可唯一对齐文本证据题数", n, "题", dataset["questions"]),
    ]


def _parse_rag_transfer(d: dict[str, Any]) -> list[dict[str, Any]]:
    metrics = []
    for split, n in (("D", 16), ("H", 32)):
        if d[split]["queries"] != n:
            return []
        systems = d[split]["systems"]
        for name, label in (("rrf", "加权 RRF"), ("convex", "分数融合")):
            scores = {**systems[name], **d["crop_followup"][split][name]}
            for key, scope in (
                ("full", "原窗"),
                ("prefix", "前缀"),
                ("query", "字面切片"),
                ("center", "追加居中切片"),
                ("semantic", "追加语义切片"),
            ):
                metrics.append(
                    _metric(
                        f"{split}_{name}_{key}",
                        f"{split} {label} {scope}完整引文",
                        scores[key],
                        "题",
                        n,
                    )
                )
    return metrics


def _parse_industry(d: dict[str, Any]) -> list[dict[str, Any]]:
    n = d["answered_pool"]
    rank = d["ranking"]["rrf"]
    return [
        _metric("found", "前三篇证据齐全", d["complete_at_3"]["rrf"], "题", n),
        _metric("ndcg", "融合排序 nDCG@3", round(rank["ndcg"], 6), "score", n),
        _metric("strict", "回答与出处均通过", d["answer_pass"], "题", n),
        _metric("unsupported", "结论正确但依据不足", d["right_but_unsupported"], "题", n),
        _metric("refusal", "正确拒答", d["refusal_pass"], "题", d["negative_pool"]),
        _metric("rewrite", "纯中文改写找齐", d["paired_rewrite"]["rrf"], "题", d["paired_count"]),
    ]


def _parse_state(d: dict[str, Any]) -> list[dict[str, Any]]:
    s = d["summary"]
    n = s["trials_total"]
    if n != 11 or s["negative_controls_total"] != 4 or not s["all_checks_passed"]:
        return []
    return [
        _metric("state", "轨迹与终态同时通过", s["trials_passed"], "条", n),
        _metric("trajectory", "轨迹合规", s["trials_trajectory_passed"], "条", n),
        _metric("outcome", "终态正确", s["trials_outcome_passed"], "条", n),
        _metric("caught", "检出故意引入的错误", s["negative_controls_caught"], "条", 4),
        _metric("duplicates", "非预期重复工具调用", s["trial_unexpected_duplicates"], "次"),
    ]


def _parse_memory_pair(d: dict[str, Any]) -> list[dict[str, Any]]:
    m = d["datasets"]["blind_40"]["policies"]["208dbaa"]
    return [
        _metric(
            "dev",
            "开发集整组全对",
            d["datasets"]["dev_104"]["policies"]["208dbaa"]["exact_sets"],
            "题",
            104,
        ),
        _metric("exact", "盲题整组全对", m["exact_sets"], "题", m["questions"]),
        _metric("fp", "无关记忆误带", m["negative_false_alarms"], "题", m["negative_questions"]),
        _metric("recall", "找回的目标条目", m["tp"], "条", m["expected_items"]),
        _metric("f1", "盲题条目微平均 F1", m["micro_f1"], "score", m["questions"]),
    ]


def _parse_compression_pair(d: dict[str, Any]) -> list[dict[str, Any]]:
    if d["verified"] is not True:
        return []
    a = d["strategies"]["208dbaa_default"]
    return [
        _metric("visible", "仍可见的证据", a["visible"], "条", a["required"]),
        _metric("complete", "可答题证据齐全", a["complete"], "题", a["answerable"]),
        _metric("est", "工具上下文估算量", a["approx_tokens"], "估算 token", a["questions"]),
        _metric(
            "density",
            "每千估算 token 的可见证据",
            a["evidence_per_1k_tokens"],
            "条/千 token",
            a["questions"],
        ),
    ]


def _parse_reliability(d: dict[str, Any]) -> list[dict[str, Any]]:
    a = d["after"]
    if a["tasks"] != 8 or a["trials"] != 24:
        return []
    return [
        _metric("first", "首轮通过", round(a["pass_at_1"] * 8), "题", 8),
        _metric("any", "至少一轮通过", round(a["pass_at_k"] * 8), "题", 8),
        _metric("all", "三轮都通过", round(a["pass_all_k"] * 8), "题", 8),
        _metric("unstable", "表现不一致", a["unstable_tasks"], "题", 8),
        _metric("passed", "证据齐全或严格拒答", a["passed"], "次", 24),
        _metric("calls", "工具调用总数", a["calls"], "次"),
        _metric("failed_calls", "工具返回错误", a["failed_calls"], "次", a["calls"]),
    ]


EVAL_PARSERS: dict[str, Callable[[dict[str, Any]], list[dict[str, Any]]]] = {
    "qasper_evidence": _parse_qasper_evidence,
    "rag_scifact": _parse_rag_scifact,
    "rag_transfer": _parse_rag_transfer,
    "industry": _parse_industry,
    "agent_reliability": _parse_reliability,
    "state": _parse_state,
    "memory_pair": _parse_memory_pair,
    "compression_pair": _parse_compression_pair,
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


def _pytest_locations(rows: list[Any], files: tuple[str, ...], root: Path) -> list[dict[str, Any]]:
    locations = []
    seen = set()
    lengths: dict[int, int] = {}
    for number, line, phase, count in rows:
        key = (number, line, phase)
        if not (
            type(number) is int
            and 0 <= number < len(files)
            and type(line) is int
            and line >= 0
            and phase in ("setup", "call", "teardown", "collect")
            and type(count) is int
            and count > 0
            and key not in seen
        ):
            raise ValueError
        seen.add(key)
        path = root / files[number]
        if number not in lengths:
            with path.open("rb") as source:
                lengths[number] = sum(1 for _ in source)
        if line > lengths[number] or (phase == "collect" and (line or count != 1)):
            raise ValueError
        locations.append({"file": path.stem, "line": line or None, "phase": phase, "count": count})
    return locations


def collect_pytest(raw: bytes, files: tuple[str, ...], root: Path, result: dict[str, Any]) -> None:
    """每个采集项只能有一次主体结果，清理错误与采集错误单独计数。"""
    *values, rows = json.loads(raw, object_pairs_hook=unique_fields)
    collected, passed, skipped, missing, collect_skipped, teardown_skipped = values
    if not (
        files
        and set(files) <= registered_test_files()[0]
        and isinstance(rows, list)
        and all(type(n) is int and n >= 0 for n in values)
    ):
        raise ValueError
    locations = _pytest_locations(rows, files, root)
    totals = {"setup": 0, "call": 0, "teardown": 0, "collect": 0}
    for row in locations:
        totals[row["phase"]] += row["count"]
    finished = passed + skipped + totals["setup"] + totals["call"]
    if finished + missing != collected or totals["teardown"] + teardown_skipped > finished:
        raise ValueError
    code = result["exit_code"]
    if code == 0 and (locations or missing or not collected):
        raise ValueError
    if collect_skipped + totals["collect"] > len(files) or (code == 5 and collected):
        raise ValueError
    if code == 1 and not locations:
        raise ValueError
    errors = totals["setup"] + totals["teardown"] + totals["collect"]
    if code not in (0, 1, 2, 5):
        errors += 1
    if code in (3, 4, 5) or totals["collect"]:
        missing = None
    result["counts"] = {
        "passed": passed,
        "skipped": skipped,
        "failed": totals["call"],
        "errors": errors,
    }
    result["diagnostics"]["pytest"].update(
        collected=collected,
        missing=missing,
        locations=locations,
        collect_skipped=collect_skipped,
        teardown_skipped=teardown_skipped,
    )
