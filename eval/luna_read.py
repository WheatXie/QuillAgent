"""Injected, one-shot final reading over frozen, synthetic benchmark traces."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, cast

from agent_eval import _load_corpus_blocks, _match_gold_evidences, _resolve_cited_locators
from chunking_eval import parse_dataset
from context_eval import simulate
from final_read import build_final_messages
from quill_agent.agent.anchors import mark_anchors
from quill_agent.agent.graph import (
    NO_EVIDENCE_REPLY,
    UNVERIFIED_REPLY,
    ModelCaller,
    _verify_final_answer,
)
from quill_agent.agent.tools import EvidenceRegistry
from quill_agent.model_providers.client import ToolChatMessage
from quill_agent.model_providers.settings import ModelSettings

CASES = ("q11", "q13", "q14", "q20", "q23")
COMPACT_CASES = ("q11", "q12", "q23")
ANCHOR_CASES = ("q11", "q12", "q14", "q23", "q24")
READ_TOOLS = {"list_files", "search_project", "read_file"}
_LOCAL_PATH = re.compile(
    r"(?:/Users/|/home/|/var/folders/|/private/(?:tmp|var/folders)/|[A-Za-z]:\\)"
)
_SECRET = re.compile(
    r"(?i)(?:api[_ -]?key|password|secret|authorization\s*[:=]|bearer\s+[A-Za-z0-9._-]{12,})"
)
_PATH_VALUE = re.compile(
    r"/(?:Users|home|tmp|var/folders|private/(?:tmp|var/folders))/[^\s<>\"']+|[A-Za-z]:\\[^\s<>\"']+"
)


def _snapshot_path(pack_root: Path) -> Path:
    return pack_root / "eval" / "report" / "context" / "tools.json"


def _trace_audit(snapshot: dict[str, Any]) -> dict[str, Any]:
    calls = [call for case in snapshot["questions"].values() for call in case["calls"]]
    serialized = [json.dumps(call, ensure_ascii=False) for call in calls]
    local_paths = sum(bool(_LOCAL_PATH.search(text)) for text in serialized)
    secret_markers = sum(bool(_SECRET.search(text)) for text in serialized)
    disallowed_tools = sum(call.get("name") not in READ_TOOLS for call in calls)
    return {
        "messages_checked": len(calls),
        "local_path_messages": local_paths,
        "secret_marker_messages": secret_markers,
        "non_read_tool_messages": disallowed_tools,
        "safe": not (secret_markers or disallowed_tools),
    }


def _load_inputs(pack_root: Path) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    dataset_path = pack_root / "eval" / "datasets" / "research-benchmark.v2.json"
    snapshot_path = _snapshot_path(pack_root)
    dataset = parse_dataset(json.loads(dataset_path.read_text(encoding="utf-8")))
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    audit = _trace_audit(snapshot)
    if not audit["safe"]:
        raise ValueError("frozen_trace_audit_failed")
    blocks = _load_corpus_blocks(
        dataset,
        runs_dir=pack_root / "eval" / "runs" / "hybrid",
        blocks_by_doc=None,
    )
    lookup = {
        key: {block["id"]: block for block in docs[0]["blocks"]} for key, docs in blocks.items()
    }
    return dataset, snapshot, {"audit": audit, "lookup": lookup}


def _case(snapshot: dict[str, Any], qid: str) -> tuple[str, dict[str, Any]]:
    matches = [
        (key, value) for key, value in snapshot["questions"].items() if key.startswith(qid + "-")
    ]
    if len(matches) != 1:
        raise ValueError("benchmark_case_missing_or_ambiguous")
    return matches[0]


def prepare(pack_root: Path) -> list[dict[str, Any]]:
    """Return unique one-call cells; groups identify reused paired observations."""
    snapshot = json.loads(_snapshot_path(pack_root).read_text(encoding="utf-8"))
    audit = _trace_audit(snapshot)
    if not audit["safe"]:
        raise ValueError("frozen_trace_audit_failed")
    for qid in set(CASES + COMPACT_CASES + ANCHOR_CASES):
        _case(snapshot, qid)
    rows: dict[str, dict[str, Any]] = {}

    def add(qid: str, policy: str, group: str) -> None:
        run_id = f"{qid}|{policy}"
        row = rows.setdefault(
            run_id,
            {
                "run_id": run_id,
                "question_id": qid,
                "policy": policy,
                "groups": [],
                "question_trace_group": qid,
                "trace_audit": audit,
            },
        )
        if group not in row["groups"]:
            row["groups"].append(group)

    for qid in CASES:
        add(qid, "prefix", "prefix_current")
        add(qid, "current", "prefix_current")
    for qid in COMPACT_CASES:
        add(qid, "previous_marked", "previous_current")
        add(qid, "current_marked", "previous_current")
    for qid in ANCHOR_CASES:
        add(qid, "current", "anchors")
        add(qid, "current_marked", "anchors")
    for row in rows.values():
        row["reused_across_groups"] = len(row["groups"]) > 1
    return list(rows.values())


async def run_cell(run_id: str, model: ModelCaller, pack_root: Path) -> dict[str, Any]:
    """Run one final-answer call and return counts only; exceptions are not retried."""
    started = time.perf_counter()
    try:
        qid, policy = run_id.split("|", 1)
        if qid not in set(CASES + COMPACT_CASES + ANCHOR_CASES):
            raise ValueError("unknown_run_policy")
        if policy not in {"prefix", "current", "previous_marked", "current_marked"}:
            raise ValueError("unknown_run_policy")
        dataset, snapshot, support = _load_inputs(pack_root)
        key, case = _case(snapshot, qid)
        questions = {question.id: question for question in dataset.questions}
        question = questions[key]
        if not all(call.get("name") in READ_TOOLS for call in case["calls"]):
            raise ValueError("frozen_trace_has_non_read_tool")
        registry = EvidenceRegistry.from_dict(case["registry"])
        base_policy = {
            "previous_marked": "previous",
            "current_marked": "current",
        }.get(policy, policy)
        messages, counters = simulate(base_policy, case["calls"], question.question, registry)
        marked_count = 0
        anchor_changed = False
        if policy.endswith("_marked"):
            marked = mark_anchors(messages, registry)
            anchor_changed = marked != messages
            messages = marked
            marked_count = sum((message.get("content") or "").count("⟦") for message in messages)
        messages = build_final_messages(question.question, messages)
        path_messages = 0
        sanitized: list[ToolChatMessage] = []
        for message in messages:
            content = message.get("content") or ""
            cleaned, count = _PATH_VALUE.subn("[local path redacted]", content)
            message_had_path = count > 0
            tool_calls = []
            for tool_call in message.get("tool_calls", []):
                function = tool_call.get("function", {})
                arguments = function.get("arguments", "")
                safe_arguments, argument_count = _PATH_VALUE.subn(
                    "[local path redacted]", arguments
                )
                message_had_path = message_had_path or argument_count > 0
                tool_calls.append(
                    {
                        **tool_call,
                        "function": {**function, "arguments": safe_arguments},
                    }
                )
            path_messages += int(message_had_path)
            item = {**message, "content": cleaned}
            if "tool_calls" in message:
                item["tool_calls"] = tool_calls
            sanitized.append(cast(ToolChatMessage, item))
        messages = sanitized
        model_name = getattr(model, "model_id", getattr(model, "model", "injected"))
        safe_model = (
            model_name
            if isinstance(model_name, str) and re.fullmatch(r"[\w.-]{1,80}", model_name)
            else "injected"
        )
        settings = ModelSettings("", safe_model, "")
        try:
            output = await model(settings, messages, tools=None)
        except Exception:  # noqa: BLE001 - model failures are missing, never retried here
            return {
                "status": "missing",
                "reason": "model_call_failed",
                "halt_batch": True,
                "measurements": {"trajectory_frozen": True, "new_answer": False},
            }
        if output.tool_calls:
            return {
                "status": "partial",
                "reason": "final_read_requested_tools",
                "halt_batch": True,
                "measurements": {
                    "trajectory_frozen": True,
                    "new_answer": False,
                    "frozen_tool_calls": len(case["calls"]),
                    "anchor_marks": marked_count,
                    "anchor_changed": anchor_changed,
                    "trace_audit": support["audit"],
                },
            }
        if not output.text.strip():
            return {
                "status": "missing",
                "reason": "model_returned_no_answer",
                "halt_batch": True,
                "measurements": {"trajectory_frozen": True, "new_answer": False},
            }
        answer, refs, missing = _verify_final_answer(output.text, registry, case["calls"])
        hits, complete, recall = _match_gold_evidences(
            question,
            dataset,
            _resolve_cited_locators(refs, registry),
            snapshot["files"],
            support["lookup"],
        )
        return {
            "status": "complete",
            "reason": None,
            "halt_batch": False,
            "measurements": {
                "trajectory_frozen": True,
                "new_answer": True,
                "frozen_tool_calls": len(case["calls"]),
                "final_tool_chars": counters["final_chars"],
                "peak_tool_chars": counters["peak_tool_chars"],
                "anchor_marks": marked_count,
                "anchor_changed": anchor_changed,
                "cited_evidence_count": len(hits),
                "complete_evidence": complete,
                "evidence_recall": recall,
                "unknown_citation_count": len(missing),
                "refused": answer == NO_EVIDENCE_REPLY,
                "unverified": answer == UNVERIFIED_REPLY,
                "trace_audit": support["audit"],
                "redacted_path_messages": path_messages,
                "elapsed_seconds": round(time.perf_counter() - started, 2),
            },
        }
    except Exception as exc:  # noqa: BLE001 - do not expose model or corpus text in the ledger
        reason = (
            "unknown_run_policy" if str(exc) == "unknown_run_policy" else "input_or_model_error"
        )
        return {
            "status": "failed",
            "reason": reason,
            "halt_batch": True,
            "measurements": {"trajectory_frozen": False, "new_answer": False},
        }
