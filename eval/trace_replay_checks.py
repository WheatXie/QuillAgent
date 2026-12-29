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
    "wrong_call_id": "business",
    "disk_mismatch": "write",
}


def _same(left: Row, right: Row, fields: tuple[str, ...]) -> bool:
    return all(type(left[k]) is type(right[k]) and left[k] == right[k] for k in fields)


def _chain(frames: list[Row], detail: Row, export: Row, tail: int = 0) -> str | None:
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
        type(r["event_count"]) is not int
        or r["event_count"] != (i if i <= len(frames) else len(frames) + tail)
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


def _tree(frames: list[Row], detail: Row, tail: int = 0) -> bool:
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
            or (
                i < len(frames) + tail - 1
                and (run["status"] != "running" or run["ended_at"] is not None)
            )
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
            or nodes[key].get("route") != node.get("route")
            or not _same(nodes[key], node, (*LABELS, "parent_id", "started_at"))
            or (key == root) != (i == len(frames) + tail - 1)
        ):
            return False
        nodes[key] = node
    complete = _paused_tree(nodes, detail) if tail else list(nodes.values()) == detail["nodes"]
    return complete and len(nodes) * 2 == len(frames) + tail


def _paused_tree(nodes: dict[str, Row], detail: Row) -> bool:
    # 断开后核对已开启节点的收尾，不生成或声称收到过这些帧。
    if list(nodes) != [node["node_id"] for node in detail["nodes"]]:
        return False
    for node in detail["nodes"]:
        prefix = nodes[node["node_id"]]
        if prefix["status"] != "running":
            if prefix != node:
                return False
        elif (
            not _same(prefix, node, (*LABELS, "parent_id", "started_at"))
            or node["kind"] not in ("run", "approval")
            or node["status"] != ("paused" if node["kind"] == "run" else "disconnected")
            or node["reason"] != "disconnected"
        ):
            return False
    return True


def _span(node: Row, span: Row) -> bool:
    counts = node.get("citations")
    return (
        span["span_id"] == node["node_id"]
        and span["parent_span_id"] == node["parent_id"]
        and span["terminal_confirmed"] is True
        and span["ended_at"]
        and span["started_at"]
        and _same(span, node, (*TIMING, *LABELS, *USAGE))
        and span.get("route") == node.get("route")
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
    calls = [
        (e["type"], e.get("call_id"), e.get("name", e.get("tool")))
        for e in events
        if e["type"] != "trace"
    ]
    # public_events deliberately replaces internal provider IDs with these stable,
    # ordered public IDs. Validate the projection exactly, including approval links.
    reads = [
        (kind, key, "read_file")
        for key in ("call_1", "call_2")
        for kind in ("tool_call", "tool_result")
    ]
    expected: list[tuple[str, str | None, str | None]] = [
        *reads,
        ("approval_required", "call_3", "write_note"),
        ("approval_resolved", "call_3", "write_note"),
    ]
    if approved:
        expected.append(("tool_call", "call_3", "write_note"))
    expected.extend(
        [("tool_result", "call_3", "write_note"), ("text", None, None), ("done", None, None)]
    )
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
    # Public SSE intentionally removes tool_call arguments. Its private-script
    # approval checker therefore cannot compare those arguments; _business above
    # checks the complete public ID, approval, tool-result, and span sequence.
    checks = {key: value for key, value in result["checks"].items() if key != "approval"}
    if not result["terminal_confirmed"] or not all(checks.values()):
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
        case "wrong_call_id":
            next(e for e in events if e["type"] == "approval_resolved")["call_id"] = "call_4"
        case "disk_mismatch":
            copy["result"]["note_sha256"] = None
        case _:
            raise ValueError("unknown control")
    return copy


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("invalid native trace")


def _reference(source: Row) -> Row:
    return {key: source[key] for key in ("run_id", "event_count")}


def _goal_terminal(events: list[Row], detail: Row, export: Row) -> int:
    """按业务边界确定是否有只在服务端收尾的节点。"""
    last = events[-1]
    ends = [e["type"] for e in events if e["type"] in {"done", "error"}]
    _require(
        export["terminal_confirmed"] is True
        and _same(detail, export, (*TIMING, "citation_count"))
        and _same(detail, detail["nodes"][0], TIMING)
    )
    if last["type"] == "done":
        _require(
            ends == ["done"]
            and detail["status"] == "completed"
            and detail["reason"] is None
            and detail["assistant_id"] == last["assistant"]["id"]
            and detail["session_id"] == last["session"]["id"]
        )
        return 0
    _require(detail["assistant_id"] is None and detail["citation_count"] is None)
    if last["type"] == "error":
        _require(ends == ["error"] and detail["status"] == "failed")
        return 0
    _require(not ends and detail["status"] == "paused" and detail["reason"] == "disconnected")
    if last["type"] == "approval_required":
        return 2
    _require(last["type"] == "tool_result" and last["name"] == "write_note" and last["ok"] is True)
    return 1


def _effects(events: list[Row], spans: list[Row]) -> Row:
    reads = [s for s in spans if s["kind"] == "tool" and s["name"] == "read_file"]
    calls = [e for e in events if e["type"] == "tool_call"]
    results = [e for e in events if e["type"] == "tool_result"]
    keys = [e["call_id"] for e in calls if e["name"] == "read_file"]
    _require(
        len(keys) == len(reads) == len(set(keys))
        and all(s["status"] == "completed" for s in reads)
        and Counter(keys) == Counter(e["call_id"] for e in results if e["name"] == "read_file")
    )

    def status(kind: str) -> str | None:
        matches = [s for s in spans if s["kind"] == kind and s["name"] == "write_note"]
        if not matches:
            return None
        (span,) = matches
        _require(span["status"] in {"completed", "rejected", "failed", "skipped", "disconnected"})
        return span["status"]

    return {
        "read_count": len(reads),
        "approval": status("approval"),
        "write": status("tool"),
        "write_calls": sum(e["name"] == "write_note" for e in calls),
    }


def native_receipt(record: Row, history: Row) -> Row:
    """研究目标只复用回放的帧、节点和导出契约，不固定读取与模型步骤顺序。"""
    events, detail, export = record["events"], record["detail"], record["export"]
    _require(bool(detail and export and history))
    frames = [e for e in events if e["type"] == "trace"]
    tail = _goal_terminal(events, detail, export)
    _require(_chain(frames, detail, export, tail) is None and _tree(frames, detail, tail))
    _require(history == {k: v for k, v in detail.items() if k != "nodes"})
    if not tail:
        _require(events[-2]["type"] == "trace" and frames[-1]["run"] == history)
    spans = export["spans"]
    _require(
        export["purpose"] == "diagnostic"
        and export["replayable"] is False
        and all(_span(n, s) for n, s in zip(detail["nodes"], spans, strict=True))
    )
    return {
        "run_id": detail["run_id"],
        "stream": _reference(frames[-1]["run"]),
        "history": _reference(history),
        "detail": _reference(detail),
        "export": _reference(export),
        "span_count": len(spans),
        "status": detail["status"],
        "terminal_confirmed": export["terminal_confirmed"],
        "stream_complete": not tail,
        "last_event": events[-1]["type"],
        **_effects(events, spans),
    }
