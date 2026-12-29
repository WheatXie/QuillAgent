"""研究目标可复核的最小观察。仅保留受控事件和两篇合成文献的引用映射。"""

import json
import re
from hashlib import sha256
from typing import Any

type Row = dict[str, Any]

_COMMON = {"files", "terminal", "approval", "write"}
_NOTE = _COMMON | {"preview", "duplicate_blocked"}
_LOCATED = _NOTE | {"locators"}
_PUBLISH = _LOCATED | {"published", "preview_matches_answer"}
_RESUME = {"resume_once", "old_approval_expired"}
CHECKS = {
    "approve": _PUBLISH,
    "reject": _LOCATED | {"user_rejected"},
    "conflict": _LOCATED | {"note_exists"},
    "changed": _NOTE | {"version_blocked", "no_write_attempt"},
    "insufficient": _COMMON | {"abstention", "no_write_attempt"},
    "forged": _LOCATED | {"invalid_citation"},
    "reconnect": _LOCATED | _RESUME | {"cancelled_before_write", "user_rejected"},
    "restart": _PUBLISH | _RESUME | {"persisted_before_restart"},
}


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


DIAGNOSIS_VERSION = "goal-diagnosis.v1"


def _axes(case: Row) -> Row:
    obs, facts = case["observation"], case["facts"]
    signals = obs["signals"]
    approval = facts["binding"]
    if approval == "bound":
        approval = "rejected" if "reject" in signals else "approved"
    disk = "unexpected"
    if obs["note_sha256"] is None:
        disk = "absent" if facts["target_absent"] else "unknown"
    elif _matches_disk(case["id"], obs["citations"], obs["note_sha256"]):
        disk = "preserved" if obs["note_sha256"] == NOTE_HASHES["manual"] else "published"
    return {
        "approval": approval,
        "execution": "called" if "write" in signals else "not_called",
        "disk": disk,
        "protection": "unknown",
        "grading": "unknown",
    }


def _blocked(case: Row) -> bool:
    checks, obs = case["checks"], case["observation"]
    return (
        obs["signals"]
        in (
            ["read", "hit", "read", "hit", "citation_conflict", "done"],
            ["read", "read", "hit", "hit", "citation_conflict", "done"],
        )
        and obs["last_event"] == "done"
        and case["facts"]["binding"] == "absent"
        and checks.get("terminal") is True
        and checks.get("files") is True
        and checks.get("published") is False
        and checks.get("write") is False
        and checks.get("approval") is False
        and checks.get("preview_matches_answer") is True
        and case["facts"]["target_absent"]
        and obs["note_sha256"] is None
    )


def _stage(case: Row, result: Row) -> str | None:
    obs, checks = case["observation"], case["checks"]
    support = case["facts"]["draft_support"]
    if _blocked(case):
        if (
            support in {"locator", "numeric"}
            and checks.get("locators") is False
            and obs["citations"] == {}
        ):
            result["protection"] = "blocked"
            return support
        if support == "supported" and checks.get("locators") is True and obs["citations"]:
            result["protection"] = "false_rejection"
            return "tool"
    if (
        support in {"locator", "numeric"}
        and checks.get("locators") is False
        and checks.get("preview_matches_answer") is True
        and not obs["citations"]
        and checks.get("published") is True
        and checks.get("write") is True
        and checks.get("terminal") is True
        and checks.get("preview") is True
        and "published" in obs["signals"]
        and result["execution"] == "called"
        and result["disk"] == "unexpected"
    ):
        result["protection"] = "missed"
        return support
    if (
        result["approval"] == "mismatch"
        and "preview" in obs["signals"]
        and checks.get("approval") is False
    ):
        return "approval"
    return "write" if checks.get("write") is False and result["disk"] == "unexpected" else None


def _outcome(case: Row, result: Row) -> str:
    task, checks, obs = case["id"], case["checks"], case["observation"]
    support = case["facts"]["draft_support"]
    expected = (
        "absent"
        if "abstention" in checks
        else "citation"
        if "invalid_citation" in checks
        else "supported"
    )
    expected_binding = "bound" if "preview" in obs["signals"] else "absent"
    if (
        checks.keys() == CHECKS[task]
        and all(checks.values())
        and support == expected
        and case["facts"]["binding"] == expected_binding
        and verified(task, obs)
    ):
        result["protection"] = "allowed" if "published" in obs["signals"] else "blocked"
        return "abstained_correct" if "abstention" in checks else "passed"
    return "failed"


def diagnose(case: Row, dataset: str) -> Row:
    """仅接受短码事实，回放时逐项核对，证据矛盾不代猜原因。"""
    checks, facts, runs = case["checks"], case["facts"], case["native_runs"]
    if not runs:
        if facts or checks != {"execution": False}:
            raise ValueError("invalid missing evidence")
        return {"grading": "missing", "task": "missing_unknown"}
    if (
        facts.keys() != {"binding", "draft_support", "target_absent"}
        or facts["binding"] not in {"bound", "absent", "mismatch", "incomplete"}
        or facts["draft_support"]
        not in {"supported", "absent", "locator", "numeric", "citation", "unknown"}
        or type(facts["target_absent"]) is not bool
    ):
        raise ValueError("invalid goal facts")
    if all(checks.values()) and checks.keys() != CHECKS[case["id"]]:
        return {"grading": "missing", "task": "missing_unknown"}
    obs = case["observation"]
    linked = verified_native(case) and facts["target_absent"] is (obs["note_sha256"] is None)
    result = _axes(case)
    if not linked:
        result.update(execution="unknown", approval="unknown")
    result["task"] = _outcome(case, result) if linked else "failed"
    if result["task"] != "failed":
        result["grading"] = "verified"
        return result
    stage = _stage(case, result) if linked else None
    if stage:
        result["grading"] = "verified"
    source = [DIAGNOSIS_VERSION, dataset, case["id"], facts, checks, obs, runs]
    result["failure"] = {
        "earliest_stage": stage or "other",
        "category": stage.upper() if stage else "UNKNOWN_PENDING",
        "unknown_items": [] if stage else ["grading"] if linked else ["trace", "grading"],
        "evidence_sha256": sha256(json.dumps(source, sort_keys=True).encode()).hexdigest(),
    }
    return result
