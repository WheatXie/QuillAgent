"""仅供两套 --cases 评测的有序检查点。任务名由固定计划派生，绝不传异常内容。"""

import json
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from contextvars import ContextVar
from dataclasses import dataclass, field
from io import StringIO
from typing import Any, Never

_RUN = {
    "approval_started": "approval",
    "snapshot_binding": "approval",
    "run_state": "execution",
    "run_output": "execution",
}
_GUARD = {"guard_accepted": "approval", "guard_status": "approval", "guard_binding": "approval"}
_REPRO = {
    "latency": _RUN | {"latency_value": "numeric"},
    "scaled": _RUN,
    "repeat": _RUN | {"repeat_binding": "approval", "repeat_output": "numeric"},
    "unscaled_control": _RUN | {"control_range": "numeric"},
    "variance_ratio": {"variance_ratio": "numeric"},
    "wrong_fingerprint": _GUARD,
    "changed_file": _GUARD | {"source_changed": "approval", "stale_flag": "approval"},
    "repeat_old_revision": _GUARD | {"revision_binding": "approval"},
    "retention": {"retention": "approval"},
    "images": {"image_binding": "execution"},
    "cleanup": {"container_remaining": "cleanup"},
    "container_count": {"container_count": "execution"},
    "directory_check": {"directory_remaining": "cleanup"},
}
_SEARCH = {"search_failed": "retrieval"}
_CITATION = {
    "citation_binding": "citation",
    "citation_registry": "citation",
    "citation_pool": "citation",
    "locator_binding": "citation",
}
_PAIR = {
    "query": {"query_terms": "retrieval", "query_fixture": "retrieval"},
    "one3_search": _SEARCH,
    "wide6_search": _SEARCH,
    "pooled_left": _SEARCH,
    "pooled_right": _SEARCH,
    "branches": {
        "branch_search": "retrieval",
        "branch_incomplete": "branch",
        "branch_registry": "branch",
    },
    "pools": {"pool_mismatch": "retrieval", "locator_binding": "citation"},
    "one3": _CITATION,
    "wide6": _CITATION,
    "pooled": _CITATION,
    "team": _CITATION,
}
_PLANS = {
    "reproduction": _REPRO,
    "team-contrast": {f"{i:02}.{key}": codes for i in range(1, 16) for key, codes in _PAIR.items()}
    | {"integrity": {"case_count": "branch"}},
}


class ViolationError(AssertionError):
    """只有断言本身发出的显式标记才是确认失败。"""

    def __init__(self, code: str) -> None:
        super().__init__()
        self.code = code


def reject(code: str) -> Never:
    """用于 assert 的惰性消息位置，条件失败才执行。"""
    raise ViolationError(code)


@dataclass
class _Trace:
    suite: str
    completed: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    unknown: list[str] = field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        plan = _PLANS[self.suite]
        pending = [
            k
            for k in plan
            if k not in self.completed and k not in self.failed and k not in self.unknown
        ]
        first = next((k for k in plan if k in self.failed), None)
        return {
            "schema": "early-stop.v1",
            "suite": self.suite,
            "completed": self.completed,
            "failed": self.failed,
            "unjudged": self.unknown,
            "not_run": pending,
            "earliest_stage": plan[first][self.failed[first]] if first else None,
        }


_TRACE: ContextVar[_Trace | None] = ContextVar("checks", default=None)


@contextmanager
def checkpoint(name: str) -> Iterator[None]:
    """只在已进入的检查点记结果；finally 的清理不能抹掉首次失败。"""
    trace = _TRACE.get()
    if trace is None:
        yield
        return
    plan = _PLANS[trace.suite]
    task = "cleanup" if name == "cleanup" else list(plan)[len(trace.completed)]
    if task.split(".")[-1] != name:
        raise ValueError
    try:
        yield
    except Exception as exc:
        if isinstance(exc, ViolationError) and exc.code in plan[task]:
            trace.failed[task] = exc.code
        else:
            trace.unknown.append(task)
        raise
    else:
        trace.completed.append(task)


def wire(data: dict[str, Any]) -> bytes:
    """唯一编码，供附件复核时重建原始管道指纹。"""
    return (
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def validate(suite: str, data: dict[str, Any]) -> bytes:
    """按预定顺序重建唯一合法分区。中断后只有 finally 可继续执行。"""
    plan = _PLANS[suite]
    trace = _Trace(suite)
    stopped = False
    for task, codes in plan.items():
        if stopped and task != "cleanup":
            continue
        if task in data["completed"]:
            trace.completed.append(task)
        elif task in data["failed"] and data["failed"][task] in codes:
            trace.failed[task] = data["failed"][task]
            stopped = True
        else:
            if task in data["unjudged"]:
                trace.unknown.append(task)
            stopped = True
    expected = trace.payload()
    if (
        suite == "reproduction"
        and (trace.completed or trace.failed or trace.unknown)
        and "cleanup" in expected["not_run"]
    ):
        raise ValueError
    raw = wire(expected)
    if wire(data) != raw:
        raise ValueError
    return raw


@contextmanager
def machine(suite: str, enabled: bool) -> Iterator[None]:
    """失败仍非零退出。未知异常、优化模式及报告前异常均不产生断言归因。"""
    if not enabled:
        yield
        return
    state = _Trace(suite)
    token = _TRACE.set(state)
    try:
        if not __debug__:
            raise RuntimeError
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            yield
    except Exception:  # noqa: BLE001 机器边界只允许短码通过
        print(wire(state.payload()).decode(), end="")
        raise SystemExit(1) from None
    finally:
        _TRACE.reset(token)
