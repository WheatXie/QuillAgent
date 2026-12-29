"""逐题关联只保留原生运行号、帧数和受控的执行结果。与离线门禁共享。"""

import json
import re
from hashlib import sha256
from typing import Any

type Row = dict[str, Any]

VERSION = "goal-links.v1"
# 断开时已有的节点中，服务端另行关闭根节点或根节点与审批节点。
_ENDS = {
    "approval_required": ("paused", 2),
    "tool_result": ("paused", 1),
    "done": ("completed", 0),
    "error": ("failed", 0),
}


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("invalid native run link")


def fingerprint(case: Row) -> str:
    """绑定题次和该题全部运行，供归档复核，不是数字签名。"""
    value = [VERSION, case["id"], case["trial_id"], case["native_runs"]]
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _check(run: Row) -> None:
    sources = {"stream", "history", "detail", "export"}
    _require(
        run.keys()
        == sources
        | {
            "run_id",
            "span_count",
            "status",
            "terminal_confirmed",
            "stream_complete",
            "last_event",
            "read_count",
            "write_calls",
            "approval",
            "write",
        }
    )
    key = run["run_id"]
    _require(bool(re.fullmatch("[a-f0-9]{12}", key)))
    status, tail = _ENDS[run["last_event"]]
    _require(run["status"] == status and run["terminal_confirmed"] is True)
    _require(run["stream_complete"] is (tail == 0))
    spans = run["span_count"]
    _require(type(spans) is int and 0 < spans <= 128)
    for name in sources:
        expected = spans * 2 - (tail if name == "stream" else 0)
        _require(type(run[name]["event_count"]) is int and expected > 0)
        _require(run[name] == {"run_id": key, "event_count": expected})
    for field in ("read_count", "write_calls"):
        _require(type(run[field]) is int and 0 <= run[field] <= spans)
    for field in ("approval", "write"):
        _require(run[field] in (None, "completed", "disconnected", "failed", "rejected", "skipped"))


def validate_links(cases: list[Row]) -> None:
    """一批内禁止复用原生运行，缺链题显式留空。"""
    seen = set()
    for case in cases:
        runs = case["native_runs"]
        _require(isinstance(runs, list) and case["native_sha256"] == fingerprint(case))
        _require(case["native_status"] == ("verified" if runs else "missing"))
        if not runs:
            _require(case["trace_id"] is None and case["checks"] == {"execution": False})
            continue
        _require(case["trace_id"] == runs[-1]["run_id"])
        for run in runs:
            _check(run)
            _require(run["run_id"] not in seen)
            seen.add(run["run_id"])
