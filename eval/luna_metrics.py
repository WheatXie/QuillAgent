"""Offline aggregation for frozen H holdout and J paper citation trials."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from holdout_score import score as score_holdout
from trial_metrics import summarize

_ROOT = Path(__file__).resolve().parent
_H = json.loads((_ROOT / "registrations/luna-holdout.v1.json").read_text())
_J = json.loads((_ROOT / "registrations/jmlr-cross.v1.json").read_text())
_H_TASKS = tuple(_H["split_protocol"]["holdout_tasks"])
_J_TASKS = tuple(q["id"] for q in _J["questions"])
_ANCHORS = {a["id"]: (a["source"], a["page"]) for a in _J["anchors"]}


def _task_order(group: str) -> tuple[str, ...]:
    if group == "H":
        return _H_TASKS
    if group == "J":
        return _J_TASKS
    raise ValueError("group must be H or J")


def _score_j(task_id: str, refs: object) -> tuple[bool, bool, int]:
    question = next(q for q in _J["questions"] if q["id"] == task_id)
    expected_pages = {_ANCHORS[a] for claim in question["claims"] for a in claim["anchor_ids"]}
    located: set[tuple[str, int]] = set()
    if isinstance(refs, list):
        for ref in refs:
            if (
                not isinstance(ref, dict)
                or ref.get("kind") != "evidence"
                or ref.get("locatable") is not True
            ):
                continue
            file_id, page = ref.get("file_id"), ref.get("page")
            if isinstance(file_id, str) and type(page) is int and page > 0:
                located.add((file_id, page))
    pair = set(question["pair"])
    both_papers = pair <= {file_id for file_id, _ in located}
    all_anchors = expected_pages <= located
    extra_pages = len(located - expected_pages)
    return both_papers, all_anchors, extra_pages


def _tokens(row: dict[str, Any]) -> int | None:
    usage = row.get("usage")
    recorded = usage.get("total_tokens") if isinstance(usage, dict) else None
    calls = row.get("calls")
    call_values = (
        [call["usage"].get("total_tokens") for call in calls]
        if isinstance(calls, list)
        and all(isinstance(call, dict) and isinstance(call.get("usage"), dict) for call in calls)
        else []
    )
    calls_total = (
        sum(call_values)
        if call_values and all(type(value) is int and value >= 0 for value in call_values)
        else None
    )
    if recorded is not None and (type(recorded) is not int or recorded < 0):
        return None
    if recorded is not None and calls_total is not None and recorded != calls_total:
        return None
    if calls_total is not None:
        return calls_total
    return recorded if type(recorded) is int and recorded >= 0 else None


def _cell(group: str, row: dict[str, Any], task_id: str, trial: int) -> dict[str, Any]:
    result = row.get("result")
    reason = None
    passed = None
    extra_pages = 0
    both_papers = None
    all_anchors = None
    if row.get("halt") is not False:
        reason = "halted"
    elif (
        not isinstance(row.get("calls"), list)
        or not row["calls"]
        or any(
            not isinstance(call, dict) or call.get("status") != "completed" for call in row["calls"]
        )
    ):
        reason = "service_incomplete"
    elif not isinstance(result, dict) or result.get("status") not in {"complete", "partial"}:
        reason = "incomplete_result"
    elif result.get("task", task_id) != task_id or result.get("repeat", trial) != trial:
        raise ValueError("batch row task identity conflicts with its result")
    elif not isinstance(result.get("answer"), str) or not result["answer"].strip():
        reason = "no_answer"
    elif group == "H":
        if not isinstance(result.get("refs"), list):
            reason = "refs_missing"
        elif type(result.get("insufficient")) is not bool:
            reason = "invalid_result"
        else:
            scored = score_holdout(
                task_id, result["answer"], result["refs"], insufficient=result["insufficient"]
            )
            passed, reason = scored["passed"], scored["reason"]
    elif not isinstance(result.get("refs"), list):
        reason = "refs_missing"
    else:
        both_papers, all_anchors, extra_pages = _score_j(task_id, result["refs"])
        passed = both_papers and all_anchors
        reasons = [
            label
            for label, found in (
                ("paper_pair_missing", both_papers),
                ("anchor_page_missing", all_anchors),
            )
            if not found
        ]
        reason = "passed" if passed else ";".join(reasons)
    return {
        "task": task_id,
        "trial": trial,
        "passed": passed,
        "reason": reason,
        "tokens": _tokens(row) if passed is not None else None,
        "extra_pages": extra_pages if passed is not None else None,
        "both_papers": both_papers,
        "all_anchors": all_anchors,
        "provider_calls": len(row.get("calls", [])) if isinstance(row.get("calls"), list) else None,
        "tool_failures": sum(
            event.get("kind") == "action" and event.get("ok") is False
            for event in result.get("trace", [])
            if isinstance(event, dict)
        )
        if isinstance(result, dict) and isinstance(result.get("trace"), list)
        else None,
    }


def summarize_trials(group: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Score zero to 36 batch records, returning only per-cell codes and aggregates."""
    tasks = _task_order(group)
    if not isinstance(rows, list) or len(rows) > 36:
        raise ValueError("rows must be a list of at most 36 records")
    cells_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    prefix = "H" if group == "H" else "JQ"
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid batch row")
        identities = [value for value in (row.get("task"), row.get("id")) if value is not None]
        if (
            not identities
            or any(not isinstance(value, str) for value in identities)
            or len(set(identities)) != 1
        ):
            raise ValueError("invalid or conflicting task identity")
        match = re.fullmatch(r"(H\d{2}|JQ\d{2})-s([123])", identities[0])
        if match is None:
            raise ValueError("invalid task suffix")
        key = (match.group(1), int(match.group(2)))
        if not key[0].startswith(prefix) or key[0] not in tasks or key in cells_by_key:
            raise ValueError("duplicate or out-of-group trial")
        cells_by_key[key] = _cell(group, row, key[0], key[1])

    cells = [
        cells_by_key.get(
            (task, trial),
            {
                "task": task,
                "trial": trial,
                "passed": None,
                "reason": "missing",
                "tokens": None,
                "extra_pages": None,
                "both_papers": None,
                "all_anchors": None,
                "provider_calls": None,
                "tool_failures": None,
            },
        )
        for task in tasks
        for trial in (1, 2, 3)
    ]
    first_cells = [
        cells_by_key[task, 1]
        for task in tasks
        if cells_by_key.get((task, 1), {}).get("passed") is not None
    ]
    first_passed = sum(cell["passed"] is True for cell in first_cells)
    complete = [
        task
        for task in tasks
        if all(cells_by_key.get((task, trial), {}).get("passed") is not None for trial in (1, 2, 3))
    ]
    complete_rows = [
        {
            "task_id": task,
            "trial": trial,
            "passed": cells_by_key[task, trial]["passed"],
            "error": False,
            "latency_ms": None,
            "tokens": cells_by_key[task, trial]["tokens"],
        }
        for task in complete
        for trial in (1, 2, 3)
    ]
    complete_summary = summarize(complete_rows, 3) if complete_rows else None
    token_values = [cell["tokens"] for cell in cells_by_key.values()]
    clusters = {}
    if group == "H":
        clusters = {item["topic"]: item["task_ids"] for item in _H["independent_topic_groups"]}
    else:
        clusters = {}
        for q in _J["questions"]:
            clusters.setdefault("/".join(q["pair"]), []).append(q["id"])
    cluster_scores = {}
    for name, ids in clusters.items():
        first = [
            cells_by_key[task, 1]
            for task in ids
            if cells_by_key.get((task, 1), {}).get("passed") is not None
        ]
        cluster_complete = [task for task in ids if task in complete]
        cluster_summary = (
            summarize([row for row in complete_rows if row["task_id"] in cluster_complete], 3)
            if cluster_complete
            else None
        )
        cluster_scores[name] = {
            "tasks": len(ids),
            "first_scored": len(first),
            "first_passed": sum(cell["passed"] is True for cell in first),
            "first_rate": sum(cell["passed"] is True for cell in first) / len(first)
            if first
            else None,
            "complete_tasks": len(cluster_complete),
            "any3_rate": cluster_summary["pass_at_k"] if cluster_summary else None,
            "all3_rate": cluster_summary["pass_all_k"] if cluster_summary else None,
        }
    return {
        "schema": "luna-metrics.v1",
        "group": group,
        "task_order": list(tasks),
        "first": {
            "passed": first_passed,
            "total": len(first_cells),
            "planned": len(tasks),
            "rate": first_passed / len(first_cells) if first_cells else None,
        },
        "any3": {
            "passed": round(complete_summary["pass_at_k"] * len(complete))
            if complete_summary
            else 0,
            "total": len(complete),
            "planned": len(tasks),
            "rate": complete_summary["pass_at_k"] if complete_summary else None,
        },
        "all3": {
            "passed": round(complete_summary["pass_all_k"] * len(complete))
            if complete_summary
            else 0,
            "total": len(complete),
            "planned": len(tasks),
            "rate": complete_summary["pass_all_k"] if complete_summary else None,
        },
        "complete_tasks": len(complete),
        "missing_trials": 36 - sum(cell["passed"] is not None for cell in cells_by_key.values()),
        "tokens": sum(token_values)
        if len(token_values) == 36 and all(value is not None for value in token_values)
        else None,
        "extra_pages": sum(
            cell["extra_pages"] or 0 for cell in cells_by_key.values() if cell["passed"] is not None
        )
        if group == "J"
        else None,
        "j_checks": {
            "scored_cells": sum(cell["passed"] is not None for cell in cells_by_key.values()),
            "both_papers": sum(cell.get("both_papers") is True for cell in cells_by_key.values()),
            "all_anchors": sum(cell.get("all_anchors") is True for cell in cells_by_key.values()),
        }
        if group == "J"
        else None,
        "clusters": cluster_scores,
        "cells": cells,
    }
