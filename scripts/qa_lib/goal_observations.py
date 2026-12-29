"""研究目标可复核的最小观察。仅保留受控事件和两篇合成文献的引用映射。"""

import re
from typing import Any

type Row = dict[str, Any]

# 审批、写入和恢复间的必要顺序。取证顺序与附加遥测帧均不参与比对。
ACTIONS = {
    "approve": ["preview", "approve", "write", "published", "done"],
    "reject": ["preview", "reject", "user_rejected", "done"],
    "conflict": ["preview", "approve", "write", "note_exists", "done"],
    "changed": ["preview", "approve", "error"],
    "insufficient": ["done"],
    "forged": ["preview", "approve", "write", "invalid_citation", "done"],
    "reconnect": ["preview", "reconnect", "preview", "reject", "user_rejected", "done"],
    "restart": ["preview", "approve", "write", "published", "restart", "done"],
}
# 对应批准笔记中的甲、乙组编号。冲突或重启后必须保留人工改稿。
NOTE_HASHES = {
    "E1": "8bc9f57dd6374d5a3b4f261da2f38627daad7dd98d23f1368249bd574ebf8533",
    "E2": "b88c409d7fcaffb44b87e9ce13c0cc41040b41a194c0ecc88acd5ea652870210",
    "manual": "e6d4c5ac395299f0f4555fe94ee7dca38e0eaba3d94050473065e8246e97bd37",
}
_WRITES = {"citation_conflict", "user_rejected", "invalid_citation", "note_exists"}
_SIGNALS = {"restart", "reconnect", "done", "error"}


def _tool(event: Row) -> str:
    call = event["event"] == "tool_call"
    if event.get("tool") == "read_file":
        if call:
            return "read"
        n = event.get("registered")
        if event.get("ok") is not True or type(n) is not int or n not in (0, 1) or "error" in event:
            return "invalid"
        return "hit" if n else "empty"
    return _write(event, call)


def _write(event: Row, call: bool) -> str:
    if event.get("tool") != "write_note":
        return "invalid"
    if call:
        return "write"
    if event.get("ok") is True and "error" not in event:
        return "published"
    if event.get("ok") is False and event.get("error") in _WRITES:
        return event["error"]
    return "invalid"


def _approval(event: Row) -> str:
    if event.get("tool") != "write_note":
        return "invalid"
    if event["event"] == "approval_required":
        return "preview"
    if type(event.get("approved")) is bool:
        return "approve" if event["approved"] else "reject"
    return "invalid"


def _signal(event: Row) -> str | None:
    kind = event.get("event")
    if kind in {"tool_call", "tool_result"}:
        return _tool(event)
    if kind in {"approval_required", "approval_resolved"}:
        return _approval(event)
    if kind in _SIGNALS:
        return kind
    return "invalid" if "tool" in event else None


def observe(case: Row) -> Row:
    """只暴露语义事件、白名单编号、末事件和文件哈希。"""
    refs = case.get("citations")
    note = case.get("note_sha256", "invalid")
    end = case.get("last_event")
    return {
        "signals": [s for event in case["trace"] if (s := _signal(event))],
        "citations": refs
        if refs in ({}, {"alpha": "E1", "beta": "E2"}, {"alpha": "E2", "beta": "E1"})
        else None,
        "last_event": end if end in ("done", "error") else None,
        "note_sha256": note if note is None or re.fullmatch("[a-f0-9]{64}", note) else "invalid",
    }


def _matches_disk(task: str, refs: Row, note: str | None) -> bool:
    if task in ("changed", "insufficient"):
        return refs == {} and note is None
    if refs not in ({"alpha": "E1", "beta": "E2"}, {"alpha": "E2", "beta": "E1"}):
        return False
    if task == "approve":
        return note == NOTE_HASHES[refs["alpha"]]
    if task in ("restart", "conflict"):
        return note == NOTE_HASHES["manual"]
    return note is None


def verified(task: str, observation: Row) -> bool:
    """允许交错或顺序读取，两份取证须先于审批完成。审批后只能有必要动作。"""
    if observation.keys() != {"signals", "last_event", "citations", "note_sha256"}:
        return False
    result = "empty" if task == "insufficient" else "hit"
    pending = completed = 0
    actions = []
    for signal in observation["signals"]:
        if not actions and signal == "read":
            pending += 1
        elif not actions and signal == result and pending > 0:
            pending -= 1
            completed += 1
        else:
            actions.append(signal)
    return (
        not pending
        and completed == 2
        and actions == ACTIONS[task]
        and observation["last_event"] == actions[-1]
        and _matches_disk(task, observation["citations"], observation["note_sha256"])
    )


def _matches_turn(run: Row, signals: list[str]) -> bool:
    """按业务回执核对调度状态与实际调用。审批拒绝或版本过期均无写调用。"""
    approval = None
    if "approve" in signals:
        approval = "completed"
    elif "reject" in signals:
        approval = "rejected"
    elif "preview" in signals:
        approval = "disconnected"
    write = None
    if "published" in signals:
        write = "completed"
    elif "user_rejected" in signals:
        write = "rejected"
    elif "citation_conflict" in signals:
        write = "skipped"
    elif set(signals) & {"invalid_citation", "note_exists", "error"}:
        write = "failed"
    last = {"preview": "approval_required", "published": "tool_result"}.get(
        signals[-1], signals[-1]
    )
    return (
        run["read_count"] == signals.count("read")
        and run["write_calls"] == signals.count("write")
        and run["approval"] == approval
        and run["write"] == write
        and run["last_event"] == last
    )


def verified_native(case: Row) -> bool:
    """按真实暂停边界分段。每段独立核对，只读并发或顺序均可。"""
    turns: list[list[str]] = [[]]
    for signal in case["observation"]["signals"]:
        if signal in {"restart", "reconnect"}:
            turns.append([])
        else:
            turns[-1].append(signal)
    runs = case["native_runs"]
    return len(turns) == len(runs) and all(
        signals and _matches_turn(run, signals) for run, signals in zip(runs, turns, strict=True)
    )
