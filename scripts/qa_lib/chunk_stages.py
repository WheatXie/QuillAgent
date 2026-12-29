"""切块 QA 审计链。摘要用于核对同包衔接，不能还原原文或证明签发者身份。"""

import re
from collections.abc import Iterator
from copy import deepcopy

from qa_lib import cases_performance
from qa_lib.attribution import Row, digest, require
from qa_lib.metrics_performance import discounts

_WINDOW = cases_performance.CHUNK_WINDOW
_STAGES = ("chunks", "retrieved", "truncated", "scored")
_HEADER = {
    "version": "chunk-stages.v1",
    "purpose": "audit_only",
    "not_run": dict.fromkeys(("rerank", "answer", "judge"), "not_run"),
    **_WINDOW,
}


class StageError(ValueError):
    """跨报告边界只输出固定短码。"""


def _check(condition: bool, code: str) -> None:
    if not condition:
        raise StageError(code)


def _uint(value: int, limit: int = 2**31 - 1) -> bool:
    return type(value) is int and 0 <= value <= limit


def _parents(chunks: Row, key: str) -> list[int]:
    require(chunks.keys() == {"chunk_count", "parent_count", "parent_slots", "variant"})
    _check(chunks["variant"] == key, "stage_binding")
    count, parents = chunks["chunk_count"], chunks["parent_count"]
    slots: list[int] = chunks["parent_slots"]
    require(type(slots) is list and _uint(count) and count == len(slots))
    require(_uint(parents, count) and (key == "D" or parents == 0))
    require(all(_uint(i, parents) for i in slots))
    require(len(set(slots) - {0}) == parents)
    require(key != "D" or 0 not in slots)
    return slots


def _candidates(
    hits: list[Row], parents: list[int], costs: dict[int, int]
) -> Iterator[tuple[int, int, int]]:
    """正数表示按父块计费，负数表示独立块。同一计费单元跨题成本相同。"""
    require(type(hits) is list and len(hits) <= _WINDOW["top_n"])
    seen = set()
    for rank, hit in enumerate(hits, 1):
        require(hit.keys() == {"rank", "slot", "tokens"})
        slot, tokens = hit["slot"], hit["tokens"]
        require(type(hit["rank"]) is int and hit["rank"] == rank)
        require(_uint(slot, len(parents)) and slot > 0 and slot not in seen)
        seen.add(slot)
        unit = parents[slot - 1] or -slot
        require(_uint(tokens) and costs.setdefault(unit, tokens) == tokens)
        yield slot, unit, tokens


def _window(task: str, candidates: list[tuple[int, int, int]]) -> Row:
    """按原榜重算首条超窗保留、重复子块合并和首个超限停止。"""
    selected: dict[int, Row] = {}
    used = 0
    budget = _WINDOW["token_budget"]
    for rank, (slot, unit, tokens) in enumerate(candidates, 1):
        if unit not in selected:
            if selected and used + tokens > budget:
                break
            selected[unit] = {"rank": rank, "tokens": tokens, "slots": []}
            used += tokens
        selected[unit]["slots"].append(slot)
    return {
        "task": task,
        "budget": budget,
        "used": used,
        "overflow_first": used > budget,
        "items": list(selected.values()),
    }


def _score(row: Row, obs: Row, score: Row, window: Row) -> None:
    common = {"task": window["task"], "status": row["status"]}
    if row["status"] == "skipped":
        require(obs["reason"] == "unknown_judgment" and score == common)
        return
    ranks: list[int] = score["hit_ranks"]
    ideal = score["ideal_count"]
    require(type(ranks) is list and all(type(i) is int for i in ranks))
    require(ranks == sorted(set(ranks)) and set(ranks) <= {i["rank"] for i in window["items"]})
    require(_uint(ideal, len(window["items"])) and (bool(ranks) or row["status"] == "failed"))
    require(score == common | {"hit_ranks": ranks, "ideal_count": ideal})
    if "hit_mask" in obs["measurements"]:
        mask = sum(1 << (i - 1) for i in ranks)
        require(obs["measurements"]["hit_mask"] == mask)
        require(obs["measurements"]["ideal_count"] == max(len(ranks), ideal))


def _check_signals(group: Row, signals: Row) -> None:
    require(signals.keys() == set(_STAGES))
    ledger = group["ledger"]
    parents = _parents(signals["chunks"], ledger["run"]["variant"])
    costs: dict[int, int] = {}
    trials = [signals[k] for k in _STAGES[1:]]
    _check(all(type(t) is list and len(t) == len(ledger["rows"]) for t in trials), "missing_stage")
    for row, obs, retrieved, truncated, scored in zip(
        ledger["rows"], group["observations"], *trials, strict=True
    ):
        task = digest([ledger["run"]["variant"], row["task_id"]])
        require(retrieved.keys() == {"task", "hits"})
        _check(all(t["task"] == task for t in (retrieved, truncated, scored)), "stage_binding")
        candidates = list(_candidates(retrieved["hits"], parents, costs))
        require(digest(truncated) == digest(_window(task, candidates)))
        _score(row, obs, scored, truncated)


def _check_report(source: Row, signals: Row) -> None:
    """落盘前将原评分的数量和排名与独立提取的阶段信号对齐。"""
    for field in ("chunk_count", "parent_count"):
        require(digest(source["metrics"][field]) == digest(signals["chunks"][field]))
    rows = source["answer_questions"] + source["abstain_questions"]
    for row, retrieved, window, score in zip(
        rows, signals["retrieved"], signals["truncated"], signals["scored"], strict=True
    ):
        require(row["retrieved_count"] == len(retrieved["hits"]))
        require(
            row["truncated_count"] == len(window["items"]) and row["used_tokens"] == window["used"]
        )
        if score["status"] != "skipped":
            ranks = score["hit_ranks"]
            require(row["first_hit_rank"] == (ranks[0] if ranks else None))
            mask = sum(1 << (i - 1) for i in ranks)
            require(row["ndcg"] == discounts(mask, max(len(ranks), score["ideal_count"])))
            if source["strategy"] == "D":
                require(row["hit_mask"] == mask and row["ideal_count"] == score["ideal_count"])


def _chain(group: Row, report_sha256: str, signals: Row) -> Row:
    _check_signals(group, signals)
    run = group["ledger"]["run"]
    variant = run["variant"]
    previous = digest([_HEADER, run["dataset_sha256"], cases_performance.PILOT_SNAPSHOTS, variant])
    stages = []
    for name in _STAGES:
        stage = {"stage": name, "status": "executed", "previous": previous, "data": signals[name]}
        previous = digest(stage)
        stages.append(stage | {"sha256": previous})
    binding = digest([report_sha256, group, previous])
    return {"variant": variant, "binding": binding, "stages": stages}


def stage_audit(groups: list[Row], report_sha256: str, signals: Row, strategies: Row) -> Row:
    """按本次台账的变体顺序组织四段凭据，关联同一次子进程输出。"""
    keys = [g["ledger"]["run"]["variant"] for g in groups]
    require(signals.keys() == set(keys))
    variants = []
    for key, group in zip(keys, groups, strict=True):
        variants.append(_chain(group, report_sha256, signals[key]))
        _check_report(strategies[key], signals[key])
    return deepcopy(_HEADER) | {"report_sha256": report_sha256, "variants": variants}


def _check_chain(group: Row, report: str, variant: Row) -> None:
    _check(variant["variant"] == group["ledger"]["run"]["variant"], "stage_binding")
    stages: list[Row] = variant["stages"]
    _check(type(stages) is list and len(stages) == len(_STAGES), "missing_stage")
    names = tuple(s["stage"] for s in stages)
    _check(set(names) == set(_STAGES), "missing_stage")
    _check(names == _STAGES, "stage_order")
    _check(all(s.get("status") == "executed" for s in stages), "stage_status")
    expected = _chain(group, report, {s["stage"]: s["data"] for s in stages})
    for actual, target in zip(stages, expected["stages"], strict=True):
        _check(actual["previous"] == target["previous"], "stage_binding")
        _check(actual["sha256"] == target["sha256"], "stage_digest")
    _check(variant["binding"] == expected["binding"], "stage_binding")
    require(digest(variant) == digest(expected))


def check_stage_audit(detail: Row, *, source: str | None = None) -> None:
    """写入和读取使用同一封闭字段协议，逐项核验且拒绝缺失。"""
    audit = detail.get("stage_audit")
    if not isinstance(audit, dict):
        raise StageError("missing_stage")
    report = audit["report_sha256"]
    require(bool(re.fullmatch("[0-9a-f]{64}", report)))
    _check(source is None or source == report, "stage_binding")
    variants = audit["variants"]
    _check(
        [g["ledger"]["run"]["variant"] for g in detail["groups"]]
        == list(cases_performance.CHUNK_VARIANTS),
        "stage_binding",
    )
    _check(type(variants) is list and len(variants) == len(detail["groups"]) > 0, "stage_binding")
    _check(audit.get("not_run") == _HEADER["not_run"], "stage_status")
    require(digest(audit) == digest(_HEADER | {"report_sha256": report, "variants": variants}))
    for group, variant in zip(detail["groups"], variants, strict=True):
        _check_chain(group, report, variant)


def audit_counts(detail: Row) -> Row:
    """只汇总已核对过的阶段数量与预算，不输出题次或机器路径。"""
    result = {}
    for variant in detail["stage_audit"]["variants"]:
        chunks, retrieved, truncated, scored = (s["data"] for s in variant["stages"])
        result[variant["variant"]] = {
            "chunks": chunks["chunk_count"],
            "retrieved": sum(len(r["hits"]) for r in retrieved),
            "truncated": sum(len(r["items"]) for r in truncated),
            "used_tokens": sum(r["used"] for r in truncated),
            "scored": sum(r["status"] != "skipped" for r in scored),
            "unknown_judgment": sum(r["status"] == "skipped" for r in scored),
        }
    return deepcopy(_HEADER) | {"variants": result}
