"""合成研究流的只读验收。业务事件没有游标，按固定脚本验收回执和文件结果。"""

import re
from collections import Counter
from copy import deepcopy
from hashlib import sha256

from research_goal import Row

TIMING = ("status", "reason", "started_at", "ended_at", "duration_ms")
LABELS = ("kind", "name", "attempt")
USAGE = ("tokens", "prompt_tokens", "completion_tokens")
CITATIONS = ("registered", "cited", "inline", "unknown", "retained", "locators")
CONTROLS = {
    "lost_frame": "sequence",
    "duplicate_frame": "sequence",
    "lost_tail": "sequence",
    "truncated": "incomplete",
    "dropped_node": "incomplete",
    "write_failure": "incomplete",
    "broken_parent": "tree",
    "duplicate_span": "export",
    "missing_detail": "snapshot",
    "missing_export": "snapshot",
    "wrong_run": "identity",
    "wrong_terminal": "terminal",
    "missing_done": "terminal",
    "duplicate_done": "terminal",
    "unconfirmed": "terminal",
    "lost_read": "business",
    "disk_mismatch": "write",
}


def _same(left: Row, right: Row, fields: tuple[str, ...]) -> bool:
    return all(type(left[k]) is type(right[k]) and left[k] == right[k] for k in fields)


def _chain(frames: list[Row], detail: Row, export: Row) -> str | None:
    rows = [e["run"] for e in frames] + [detail, export]
    if any(
        r["run_id"] != detail["run_id"]
        or r["mode"] != "agent"
        or r["schema_version"] != "trace.v2"
        or r["policy_version"] != "research.v1"
        for r in rows
    ) or not re.fullmatch("[0-9a-f]{12}", detail["run_id"]):
        return "identity"
    if (
        any(
            r["truncated"] is not False
            or type(r["dropped_count"]) is not int
            or r["dropped_count"] != 0
            or type(r["write_failures"]) is not int
            or r["write_failures"] != 0
            for r in rows
        )
        or export["missing_end_count"] != 0
    ):
        return "incomplete"
    if not frames or any(
        type(r["event_count"]) is not int or r["event_count"] != min(i, len(frames))
        for i, r in enumerate(rows, 1)
    ):
        return "sequence"
    return None


def _opening(node: Row, index: int, root: str, model: str | None) -> bool:
    key, kind = node["node_id"], node["kind"]
    if (
        not re.fullmatch("[0-9a-f]{12}", key)
        or node["status"] != "running"
        or node["ended_at"] is not None
    ):
        return False
    if index == 0:
        return key == root and kind == "run" and node["parent_id"] is None
    parent = root if kind in ("prepare", "model", "save") else model
    return kind != "run" and parent is not None and node["parent_id"] == parent


def _tree(frames: list[Row], detail: Row) -> bool:
    nodes: dict[str, Row] = {}
    attempts: Counter[tuple[str, str]] = Counter()
    root = detail["run_id"]
    model = None
    for i, frame in enumerate(frames):
        node, run = frame["node"], frame["run"]
        key, kind = node["node_id"], node["kind"]
        if (
            run["session_id"] != detail["session_id"]
            or run["started_at"] != detail["started_at"]
            or (i < len(frames) - 1 and (run["status"] != "running" or run["ended_at"] is not None))
        ):
            return False
        if key not in nodes:
            if not _opening(node, i, root, model):
                return False
            if kind == "model":
                model = key
            label = kind, node["name"]
            attempts[label] += 1
            if type(node["attempt"]) is not int or node["attempt"] != attempts[label]:
                return False
        elif (
            nodes[key]["status"] != "running"
            or not node["ended_at"]
            or not _same(nodes[key], node, (*LABELS, "parent_id", "started_at"))
            or (key == root) != (i == len(frames) - 1)
        ):
            return False
        nodes[key] = node
    return list(nodes.values()) == detail["nodes"] and len(nodes) * 2 == len(frames)


def _span(node: Row, span: Row) -> bool:
    counts = node.get("citations")
    return (
        span["span_id"] == node["node_id"]
        and span["parent_span_id"] == node["parent_id"]
        and span["terminal_confirmed"] is True
        and span["ended_at"]
        and span["started_at"]
        and _same(span, node, (*TIMING, *LABELS, *USAGE))
        and span["citations"] == ({k: counts[k] for k in CITATIONS} if counts else None)
    )


def _terminal(events: list[Row], detail: Row, export: Row) -> bool:
    return (
        [e["type"] for e in events if e["type"] in ("done", "error")] == ["done"]
        and events[-1]["type"] == "done"
        and events[-2]["type"] == "trace"
        and events[-2]["run"] == {k: v for k, v in detail.items() if k != "nodes"}
        and detail["assistant_id"] == events[-1]["assistant"]["id"]
        and detail["session_id"] == events[-1]["session"]["id"]
        and detail["status"] == "completed"
        and detail["reason"] is None
        and export["terminal_confirmed"] is True
        and _same(detail, export, TIMING)
        and _same(detail, detail["nodes"][0], TIMING)
        and detail["citation_count"] == export["citation_count"] == 2
    )


def _business(events: list[Row], spans: list[Row], approved: bool) -> bool:
    calls = [(e["type"], e.get("call_id")) for e in events if e["type"] != "trace"]
    reads = [(kind, key) for key in ("alpha", "beta") for kind in ("tool_call", "tool_result")]
    expected: list[tuple[str, str | None]] = [
        *reads,
        ("approval_required", "save"),
        ("approval_resolved", "save"),
    ]
    if approved:
        expected.append(("tool_call", "save"))
    expected.extend([("tool_result", "save"), ("text", None), ("done", None)])
    expected_spans = [
        ("run", "run"),
        ("prepare", "prepare"),
        ("model", "model"),
        ("tool", "read_file"),
        ("tool", "read_file"),
        ("compression", "compression"),
        ("model", "model"),
        ("approval", "write_note"),
        ("tool", "write_note"),
        ("compression", "compression"),
        ("model", "model"),
        ("verification", "verification"),
        ("save", "save"),
    ]
    if calls != expected or [(s["kind"], s["name"]) for s in spans] != expected_spans:
        return False
    for s in spans:
        status = "completed"
        if s["name"] == "write_note" and not approved:
            status = "rejected"
        if s["kind"] == "compression":
            status = "skipped"
        if s["status"] != status:
            return False
    resolved = next(e for e in events if e["type"] == "approval_resolved")
    results = [e for e in events if e["type"] == "tool_result"]
    return (
        resolved["approved"] is approved
        and all(e["ok"] is True and e["name"] == "read_file" for e in results[:2])
        and results[-1]["name"] == "write_note"
        and results[-1]["ok"] is approved
        and results[-1]["error"] == (None if approved else "user_rejected")
    )


def _trace_issue(events: list[Row], detail: Row, export: Row) -> str | None:
    if not detail or not export:
        return "snapshot"
    frames = [e for e in events if e["type"] == "trace"]
    if error := _chain(frames, detail, export):
        return error
    if not _tree(frames, detail):
        return "tree"
    if not _terminal(events, detail, export):
        return "terminal"
    return None


def _outcome(events: list[Row], export: Row, result: Row) -> str | None:
    approved = result["id"] == "approve"
    if not _business(events, export["spans"], approved):
        return "business"
    expected = sha256(events[-1]["assistant"]["content"].encode()).hexdigest() if approved else None
    if result["note_sha256"] != expected or not result["checks"]["write"]:
        return "write"
    if not result["terminal_confirmed"] or not all(result["checks"].values()):
        return "outcome"
    return None


def inspect_record(record: Row) -> str | None:
    """每轮重新从空状态检查，不消费或重发工具调用。无证据时拒绝。"""
    try:
        events, detail, export = record["events"], record["detail"], record["export"]
        if issue := _trace_issue(events, detail, export):
            return issue
        if (
            len(detail["nodes"]) != len(export["spans"])
            or export["purpose"] != "diagnostic"
            or export["replayable"] is not False
            or not all(_span(n, s) for n, s in zip(detail["nodes"], export["spans"], strict=True))
        ):
            return "export"
        return _outcome(events, export, record["result"])
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, StopIteration):
        return "malformed"


def inject(record: Row, defect: str) -> Row:
    """对本次真实捕获的独立副本施加一个故障，绝不回写临时数据库或发起调用。"""
    copy = deepcopy(record)
    events, export = copy["events"], copy["export"]
    match defect:
        case "lost_frame":
            events.pop(1)
        case "duplicate_frame":
            events.insert(1, events[1])
        case "lost_tail":
            events.pop(-2)
        case "truncated":
            export["truncated"] = True
        case "dropped_node":
            export["dropped_count"] = 1
        case "write_failure":
            export["write_failures"] = 1
        case "broken_parent":
            key = events[1]["node"]["node_id"]
            for event in events:
                if event.get("node", {}).get("node_id") == key:
                    event["node"]["parent_id"] = key
            copy["detail"]["nodes"][1]["parent_id"] = key
            export["spans"][1]["parent_span_id"] = key
        case "duplicate_span":
            export["spans"].append(export["spans"][1])
        case "missing_detail":
            copy["detail"] = None
        case "missing_export":
            copy["export"] = None
        case "wrong_run":
            events[1]["run"]["run_id"] = events[1]["node"]["node_id"]
        case "wrong_terminal":
            export["status"] = "paused"
        case "missing_done":
            events.pop()
        case "duplicate_done":
            events.append(events[-1])
        case "unconfirmed":
            export["terminal_confirmed"] = False
        case "lost_read":
            events.remove(next(e for e in events if e["type"] == "tool_result"))
        case "disk_mismatch":
            copy["result"]["note_sha256"] = None
        case _:
            raise ValueError("unknown control")
    return copy
