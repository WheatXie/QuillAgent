"""流式问答诊断。只传固定字段，业务事件背压与写库分开，中途可查本进程状态。"""

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast, get_args

from pydantic import TypeAdapter

from quill_agent.agent import steering, trace_store
from quill_agent.agent.numeric_evidence import MAX_CHECKED, MAX_SOURCE_IDS, QuantityCounts
from quill_agent.agent.trace_store import Detail, Factory, Kind, Mode, Node, Run, Status, Timing
from quill_agent.db.models import new_id
from quill_agent.errors import ApiError, ErrorCode, ToolCallError
from quill_agent.model_providers.client import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderTimeoutError,
    TokenUsage,
)

type Event = dict[str, object]

_SCHEMA = "trace.v2"
_POLICY = "research.v1"
_SAVE_WINDOW = 0.04
_SAVE_TIMEOUT = 0.30
_HEARTBEAT_SECONDS = 5.0
_TOOLS = frozenset(
    {
        "propose_studio",
        "read_annotations",
        "list_files",
        "read_file",
        "search_project",
        "run_python",
        "write_note",
    }
)
_SOURCE_FIELDS = frozenset({"evidence_scout", "claim_reviewer", "team_retained"})
_MAX_SOURCES = 4
_NAMES = {
    "prepare": frozenset({"reading_context", "active_file", "studio_preview"}),
    "agent": frozenset({"evidence_scout", "claim_reviewer"}),
    "model": frozenset({"history", "rewrite"}),
    "approval": _TOOLS,
    "tool": _TOOLS | {"mcp_discover", "mcp_preview", "mcp_call", "mcp_reject"},
}
_REASONS = frozenset(
    {
        "provider_timeout",
        "provider_rejected",
        "provider_unavailable",
        "invalid_request",
        "stream_error",
        "tool_error",
        "sandbox_unavailable",
        "sandbox_busy",
        "invalid_input",
        "execution_failed",
        "timeout",
        "over_limit",
        "user_rejected",
        "no_change",
        "unverified",
        "insufficient_evidence",
        "no_evidence",
        "empty_answer",
        "missing_citation",
        "unknown_citation",
        "missing_locator",
        "missing_inline",
        "missing_end",
        "producer_cancelled",
        "cancelled",
        "disconnected",
    }
)
logger = logging.getLogger(__name__)


def _reason(exc: BaseException) -> str:
    if isinstance(exc, (ProviderTimeoutError, TimeoutError)):
        return "provider_timeout"
    if isinstance(exc, (ProviderAuthError, ProviderConfigError)):
        return "provider_rejected"
    if isinstance(exc, ProviderError):
        return "provider_unavailable"
    if isinstance(exc, ApiError):
        return "invalid_request"
    return "stream_error"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _safe_quantities(raw: object, registered: int) -> bool:
    if not isinstance(raw, dict) or raw.keys() != QuantityCounts.__required_keys__:
        return False
    checked, missing, ids = raw["checked"], raw["missing"], raw["sources"]
    return (
        type(checked) is int
        and type(missing) is int
        and 0 <= missing <= checked <= MAX_CHECKED
        and checked > 0
        and isinstance(ids, list)
        and len(ids) <= MAX_SOURCE_IDS
        and (not ids or missing > 0)
        and type(registered) is int
        and all(type(i) is int and 0 < i <= registered for i in ids)
    )


def _safe_counts(
    values: trace_store.Citations, *, quantities: bool
) -> trace_store.Citations | None:
    """不透传新增字段或任意字符串，即使未来有其他调用点填入核验数据。"""
    safe = values.copy()
    counts = safe.pop("quantities", None)
    if safe.keys() != trace_store.Citations.__required_keys__:
        return None
    for name, value in safe.items():
        if name in _SOURCE_FIELDS:
            if not isinstance(value, list) or len(value) > _MAX_SOURCES:
                return None
            if not all(type(i) is int and i > 0 for i in value):
                return None
        elif type(value) is not int or value < 0:
            return None
    if quantities and counts and _safe_quantities(counts, safe["registered"]):
        safe["quantities"] = counts
    return safe


def _start() -> Timing:
    return {
        "status": "running",
        "started_at": _now(),
        "ended_at": None,
        "duration_ms": 0,
        "reason": None,
    }


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 10**10 else None


def _safe_route(raw: object, node: Node, root: str | None) -> trace_store.Route | None:
    """回执整体可信才投影。禁止在子助手、其他模型或工具节点上借用主图目录。"""
    if not root or node["parent_id"] != root or node["kind"] != "model" or node["name"] != "model":
        return None
    if not isinstance(raw, dict) or raw.keys() != {"reason", "candidate_count", "tools"}:
        return None
    reason, count, tools = raw["reason"], raw["candidate_count"], raw["tools"]
    if (
        reason not in ("unknown", "read_only", "explicit", "closed")
        or type(count) is not int
        or not isinstance(tools, list)
        or not len(tools) <= count <= len(_TOOLS)
        or (reason == "closed") != (count == 0)
        or any(not isinstance(name, str) or name not in _TOOLS for name in tools)
        or len(set(tools)) != len(tools)
    ):
        return None
    return {"reason": reason, "candidate_count": count, "tools": list(tools)}


def _citation_count(refs: object) -> int | None:
    """只数回执中可定位的证据。跨行去重编号，旧式无编号引用按关联条目计。"""
    if not isinstance(refs, list):
        return None
    ids: set[str] = set()
    unnumbered = 0
    for ref in refs:
        if (
            not isinstance(ref, dict)
            or ref.get("kind") != "evidence"
            or ref.get("locatable") is not True
        ):
            continue
        numbers = ref.get("evidence_ids")
        if isinstance(numbers, list) and numbers:
            ids.update(n for n in numbers if isinstance(n, str))
        else:
            unnumbered += 1
    return len(ids) + unnumbered


@dataclass(slots=True)
class Step:
    """工具、模型和子助手能写的输出只有分类、短码和数值。"""

    status: Status = "completed"
    reason: str | None = None
    tokens: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    citations: trace_store.Citations | None = None

    def usage(self, usage: TokenUsage | None) -> None:
        """只取数值，缺失的分项和合计均不补算。"""
        if isinstance(usage, dict):
            self.tokens = _count(usage.get("total_tokens"))
            self.prompt_tokens = _count(usage.get("prompt_tokens"))
            self.completion_tokens = _count(usage.get("completion_tokens"))


class _Trace:
    """生命周期与正在消费的一条 SSE 连接一致。"""

    def __init__(self, session_id: str, mode: Mode, emit: bool) -> None:
        self.id = new_id()
        self.session_id = session_id
        self.mode: Mode = mode
        self.emit = emit
        self.inbox: steering.Inbox | None = None
        self.truncated = False
        self.event_count = 0
        self.dropped_count = 0
        self.write_failures = 0
        self.citation_count: int | None = None
        self.attempts: Counter[tuple[str | None, Kind, str]] = Counter()
        self.paused = False
        self.cancel_requested = False
        self.detached = False
        self.timeout: float | None = None
        self.deadline: asyncio.Timeout | None = None
        self.committing = False
        self.assistant_id: str | None = None
        self.failure: str | None = None
        self.model_id: str | None = None
        self.nodes: dict[str, Node] = {}
        self.starts: dict[str, float] = {}
        self.dirty = asyncio.Event()
        self.ended = asyncio.Event()
        self.resume = asyncio.Event()
        # 每个节点至多两次变更；业务事件每次只预取一项，等下游确认后再读。
        self.events: asyncio.Queue[Event | None] = asyncio.Queue()
        self.producer: asyncio.Task[None] | None = None
        self.writer: asyncio.Task[None] | None = None
        self.begin("run", "", None)

    def _duration(self, node_id: str) -> int:
        return round((time.monotonic() - self.starts[node_id]) * 1000)

    def summary(self) -> Run:
        root = self.nodes[self.id]
        return {
            "run_id": self.id,
            "schema_version": _SCHEMA,
            "policy_version": _POLICY,
            "citation_count": self.citation_count,
            "session_id": self.session_id,
            "mode": self.mode,
            "assistant_id": self.assistant_id,
            "truncated": self.truncated,
            "event_count": self.event_count,
            "dropped_count": self.dropped_count,
            "write_failures": self.write_failures,
            "started_at": root["started_at"],
            "ended_at": root["ended_at"],
            "duration_ms": root["duration_ms"] if root["ended_at"] else self._duration(self.id),
            "status": root["status"],
            "reason": root["reason"],
        }

    def snapshot(self) -> list[Node]:
        return [
            node if node["ended_at"] else {**node, "duration_ms": self._duration(node["node_id"])}
            for node in self.nodes.values()
        ]

    def _publish(self, node: Node) -> None:
        # 只计已收录的节点变更，供接收方检测缺帧，不是可续播的游标。
        self.event_count += 1
        self.nodes[node["node_id"]] = node
        self.dirty.set()
        if self.emit:
            self.events.put_nowait({"type": "trace", "run": self.summary(), "node": node})

    def begin(
        self, kind: Kind, name: str, parent: str | None, route: trace_store.Route | None = None
    ) -> str | None:
        if self.ended.is_set() or len(self.nodes) >= trace_store.NODE_LIMIT:
            self.truncated = True
            self.dropped_count += 1
            return None
        node_id = self.id if kind == "run" else new_id()
        if kind == "model" and parent is None:
            self.model_id = node_id
        label = name if name in _NAMES.get(kind, ()) else "unknown" if name else kind
        # 按所在分支、类型与安全名称累计调用，跨主模型轮次递增，助手各自计数。
        key = (parent, kind, label)
        self.attempts[key] += 1
        if kind in {"approval", "tool", "compression", "verification"} and not parent:
            parent = self.model_id
        self.starts[node_id] = time.monotonic()
        node: Node = {
            **_start(),
            "node_id": node_id,
            "parent_id": None if kind == "run" else parent or self.id,
            "kind": kind,
            "name": label,
            "attempt": self.attempts[key],
            "prompt_tokens": None,
            "completion_tokens": None,
            "tokens": None,
        }
        if self.mode == "agent" and (safe := _safe_route(route, node, self.id)):
            node["route"] = safe
        self._publish(node)
        return node_id

    def end(self, node_id: str, step: Step) -> None:
        node = self.nodes[node_id]
        if node["ended_at"]:
            return
        updated: Node = {
            **node,
            "status": step.status if step.status in get_args(Status.__value__) else "interrupted",
            "reason": step.reason
            if isinstance(step.reason, str) and step.reason in _REASONS
            else None,
            "tokens": _count(step.tokens),
            "prompt_tokens": _count(step.prompt_tokens),
            "completion_tokens": _count(step.completion_tokens),
            "duration_ms": self._duration(node_id),
            "ended_at": _now(),
        }
        if node["kind"] == "verification" and step.citations:
            allow = self.mode == "agent" and step.status == "completed"
            if citations := _safe_counts(step.citations, quantities=allow):
                updated["citations"] = citations
        self._publish(updated)

    def finish(self, step: Step) -> None:
        if self.ended.is_set():
            return
        # 收到回答回执只能证明整轮完成，悬空的子节点不能补造成功。
        unfinished = Step("interrupted", "missing_end") if step.status == "completed" else step
        for node_id in reversed(self.nodes):
            self.end(node_id, step if node_id == self.id else unfinished)
        self.ended.set()

    def interrupted(self, step: Step, parent: str | None) -> None:
        task = asyncio.current_task()
        if self.cancel_requested or self.detached:
            step.status = "cancelled" if self.cancel_requested else "disconnected"
            step.reason = step.status
        elif self.deadline and self.deadline.expired():
            step.status, step.reason = "interrupted", "timeout"
        elif (
            parent
            and self.nodes[parent]["kind"] == "agent"
            and task
            and task.cancelling()
            and self.producer
            and not self.producer.cancelling()
        ):
            # 子助手的限时上下文会先取消当前调用，再由分支转换为超时。
            step.status, step.reason = "failed", "provider_timeout"
        else:
            step.status, step.reason = "interrupted", "producer_cancelled"

    def stop(self, _task: asyncio.Task[None]) -> None:
        # 也覆盖首帧刚发出、生产者协程尚未来得及进入 try 的竞态。
        if not self.ended.is_set() and not self.cancel_requested and not self.detached:
            self.finish(Step("interrupted", "producer_cancelled"))
            self.events.put_nowait({"type": "error", "message": "本轮生成中断，请检查研究进度。"})
        elif not self.ended.is_set():
            why: Status = "cancelled" if self.cancel_requested else "disconnected"
            self.finish(Step("paused" if self.paused else why, why))
        self.events.put_nowait(None)

    async def _terminal(self, event: Event) -> None:
        if self.inbox:
            await self.inbox.close()
        if self.ended.is_set():
            return  # 上游在回执后的清理异常不能再发第二个终态。
        if event["type"] == "done":
            assistant = cast(Mapping[str, object], event["assistant"])
            self.assistant_id = _identifier(assistant.get("id"))
            self.citation_count = _citation_count(assistant.get("refs"))
            self.finish(Step())
        else:
            paused = self.paused and self.failure == "timeout"
            self.finish(Step("paused" if paused else "failed", self.failure or "stream_error"))
        self.events.put_nowait(event)

    async def produce(self, source: AsyncGenerator[Event]) -> None:
        token = _context.set((self, None))
        self.deadline = asyncio.timeout(self.timeout)
        try:
            async with self.deadline, aclosing(source) as stream:
                async for event in stream:
                    if event["type"] in {"done", "error"}:
                        await self._terminal(event)
                        return
                    self.events.put_nowait(event)
                    await self.resume.wait()
                    self.resume.clear()
            await self._terminal({"type": "error", "message": "回答未完成"})
        except Exception as exc:  # noqa: BLE001  流已建立，保留失败位置，不把异常原文发给客户端
            expired = self.deadline.expired()
            self.failure = "timeout" if expired else _reason(exc)
            message = "运行超时，请核对历史和研究进度。" if expired else "回答未完成，请重试"
            await self._terminal({"type": "error", "message": message})
        finally:
            if self.inbox:
                await self.inbox.close()
            _context.reset(token)

    def _write_failed(self) -> None:
        self.write_failures += 1
        if self.write_failures == 1:
            logger.warning("运行记录暂时无法保存 run_id=%s", self.id)

    async def _write(self, factory: Factory, *, prune: bool, idle: bool) -> None:
        """终态碰上瞬时写失败时重试一次，仍受同一轮超时限制。"""
        if idle:
            await trace_store.touch(factory, self.id)
            return
        try:
            await self._save_snapshot(factory, prune)
        except Exception:
            if not self.ended.is_set():
                raise
            self._write_failed()
            await asyncio.sleep(_SAVE_WINDOW)
            await self._save_snapshot(factory, prune)

    async def _save_snapshot(self, factory: Factory, prune: bool) -> None:
        await trace_store.save(
            factory, self.summary(), self.snapshot(), prune=prune, active=tuple(_active)
        )

    async def persist(self, factory: Factory) -> None:
        # 令牌不触发写入；短时密集节点合并到同一快照，终态立即唤醒。
        prune = True
        try:
            while True:
                try:
                    async with asyncio.timeout(_HEARTBEAT_SECONDS):
                        await self.dirty.wait()
                except TimeoutError:
                    pass
                idle = not self.dirty.is_set() and not prune
                self.dirty.clear()
                last = self.ended.is_set()
                try:
                    async with asyncio.timeout(_SAVE_TIMEOUT):
                        await self._write(factory, prune=prune, idle=idle)
                    prune = False
                except Exception:  # noqa: BLE001  诊断故障隔离，异常可能带参数或本机路径
                    self._write_failed()
                    prune = True  # 下次必须补全快照，不能只更新存活时间。
                if last:
                    return
                try:
                    async with asyncio.timeout(_SAVE_WINDOW):
                        await self.ended.wait()
                except TimeoutError:
                    pass
        finally:
            _active.pop(self.id, None)


# 与同会话锁一致：单进程、本机使用。任务上下文隔离并行助手，禁止混写。
_active: dict[str, _Trace] = {}
_context: ContextVar[tuple[_Trace, str | None] | None] = ContextVar("trace", default=None)


@asynccontextmanager
async def standalone_tool(factory: Factory, session_id: str, name: str) -> AsyncIterator[Run]:
    """独立授权动作只保存终态，不占用对话锁、追加指令或消息。"""
    trace = _Trace(session_id, "agent", False)
    node_id = trace.begin("tool", name, trace.id)
    run = trace.summary()
    step = Step("rejected", "user_rejected") if name == "mcp_reject" else Step()
    failure = None
    try:
        yield run
    except asyncio.CancelledError:
        step = Step("cancelled", "cancelled")
        raise
    except ApiError as exc:
        failure = exc.code
        reason = {
            ErrorCode.MCP_UNAVAILABLE: "tool_error",
            ErrorCode.MCP_LIMIT: "timeout" if exc.detail == "timeout" else "over_limit",
        }.get(exc.code, "invalid_request")
        step = Step("failed", reason)
    except Exception as exc:
        step = Step("failed", _reason(exc))
        raise
    finally:
        if node_id:
            trace.end(node_id, step)
        trace.finish(step)
        await trace.persist(factory)
        run.update(trace.summary())
    if failure is not None:
        raise ToolCallError(failure, run["run_id"], run["duration_ms"])


@asynccontextmanager
async def span(
    kind: Kind, name: str = "", *, route: trace_store.Route | None = None
) -> AsyncIterator[Step]:
    """显式边界；无流上下文（如同步调用、单测）不创建节点。"""
    step = Step()
    context = _context.get()
    if context is None:
        yield step
        return
    trace, parent = context
    node_id = trace.begin(kind, name, parent, route)
    if node_id is None:
        yield step
        return
    token = _context.set((trace, node_id))
    try:
        yield step
    except (asyncio.CancelledError, GeneratorExit):
        trace.interrupted(step, parent)
        raise
    except Exception as exc:
        step.status = "failed"
        step.reason = _reason(exc)
        if parent is None and kind != "agent":
            trace.failure = step.reason
        raise
    finally:
        _context.reset(token)
        trace.end(node_id, step)


def open_inbox(factory: Factory) -> steering.Inbox | None:
    """只有实际持有会话执行锁的研究任务能收件。"""
    if context := _context.get():
        trace = context[0]
        trace.inbox = steering.Inbox(factory, trace.session_id, trace.id, trace.events.put_nowait)
        return trace.inbox
    return None


def current_inbox() -> steering.Inbox | None:
    """只读本次主图所绑定的运行。"""
    return context[0].inbox if (context := _context.get()) else None


def find_inbox(session_id: str, run_id: str) -> steering.Inbox | None:
    """终止请求生效后立即停止投递。"""
    trace = _active.get(run_id)
    if (
        not trace
        or trace.session_id != session_id
        or trace.cancel_requested
        or trace.ended.is_set()
    ):
        return None
    return trace.inbox


def pause_available() -> None:
    """只记录已有断点，不复制断点里的任何内容。"""
    if context := _context.get():
        context[0].paused = True


def observe(
    factory: Factory, session_id: str, mode: Mode, source: AsyncGenerator[Event], emit: bool
) -> AsyncGenerator[Event]:
    """生产者等待模型或审批期间独立转发增量节点，旧客户端只接收原协议。"""
    return _observe(factory, _Trace(session_id, mode, emit), source)


def tracked_stream(
    factory: Factory, session_id: str, mode: Mode, source: AsyncGenerator[Event], timeout: float
) -> tuple[str, AsyncGenerator[Event]]:
    """续接与诊断共用宿主生成的运行号。根节点报告停止或中断的实际结果。"""
    trace = _Trace(session_id, mode, True)
    trace.timeout = timeout
    return trace.id, _observe(factory, trace, source)


async def _observe(
    factory: Factory, trace: _Trace, source: AsyncGenerator[Event]
) -> AsyncGenerator[Event]:
    _active[trace.id] = trace
    trace.writer = asyncio.create_task(trace.persist(factory))
    trace.producer = asyncio.create_task(trace.produce(source))
    trace.producer.add_done_callback(trace.stop)
    try:
        while (event := await trace.events.get()) is not None:
            yield event
            if event["type"] not in {"trace", "steering"}:
                trace.resume.set()
    finally:
        if not trace.producer.done() and not trace.ended.is_set():
            trace.detached = True
            trace.producer.cancel()
        # SQLite 遇到写锁时，驱动清理可能比取消超时长得多。让写任务自己清理，
        # 由 _active 持有它并防止清除竞态，不让 HTTP 连接跟着等整段锁超时。
        await asyncio.wait((trace.writer,), timeout=_SAVE_TIMEOUT + _SAVE_WINDOW)


def committing() -> None:
    """最后一次数据库提交开始后，不能再承诺取消本轮。"""
    if context := _context.get():
        trace = context[0]
        if trace.cancel_requested:
            raise asyncio.CancelledError
        trace.committing = True


def cancel(session_id: str, run_id: str) -> None:
    """主动取消与客户端静默断连分开归因。"""
    trace = _active.get(run_id)
    if not trace or trace.session_id != session_id or trace.ended.is_set():
        raise ApiError(ErrorCode.RUN_MISSING)
    if trace.committing:
        raise ApiError(ErrorCode.RUN_SETTLING)
    trace.cancel_requested = True
    if trace.inbox:
        trace.inbox.stopping = True
    if trace.producer:
        trace.producer.cancel()


_RUN = TypeAdapter(Run)
_NODE = TypeAdapter(Node)


def _public_timing(row: Timing) -> None:
    if row.get("reason") not in (*_REASONS, "restart"):
        row["reason"] = None
    row["started_at"] = _timestamp(row.get("started_at")) or ""
    row["ended_at"] = _timestamp(row.get("ended_at"))


def _public_run(row: Run, session_id: str) -> Run:
    """历史记录按当前白名单重投影，保留旧版本缺项。"""
    run = _RUN.validate_python(row, strict=True)
    _public_timing(run)
    run["session_id"] = session_id
    run["run_id"] = _identifier(run.get("run_id")) or ""
    run["assistant_id"] = _identifier(run.get("assistant_id"))
    if run.get("schema_version") != _SCHEMA:
        run.pop("schema_version", None)
    if run.get("policy_version") != _POLICY:
        run.pop("policy_version", None)
    return run


def _public_node(row: Node, root: str | None) -> Node:
    clean = row.copy()
    raw = clean.pop("route", None)
    node = _NODE.validate_python(clean, strict=True)
    if route := _safe_route(raw, node, root):
        node["route"] = route
    _public_timing(node)
    node["node_id"] = _identifier(node.get("node_id")) or ""
    node["parent_id"] = _identifier(node.get("parent_id"))
    kind, name = node["kind"], node["name"]
    if name != kind and name not in _NAMES.get(kind, ()):
        node["name"] = "unknown"
    return node


async def list_runs(factory: Factory, session_id: str) -> list[Run]:
    """合并进行中的最新状态，持久化滞后时仍能看见卡在哪一步。"""
    # 查询期间写任务可能刚好收尾。保留这些对象，以免将其旧快照误判成服务重启。
    active = {key: run for key, run in _active.items() if run.session_id == session_id}
    snapshots = await trace_store.summaries(factory, session_id)
    runs = {item["run_id"]: _public_run(item, session_id) for item in snapshots}
    for trace in (active | _active).values():
        if trace.session_id == session_id:
            runs[trace.id] = trace.summary()
    return sorted(runs.values(), key=lambda run: run["started_at"], reverse=True)[
        : trace_store.SESSION_LIMIT
    ]


async def get_run(factory: Factory, session_id: str, run_id: str) -> Detail:
    """读取一条本机会话运行的安全快照。"""
    trace = _active.get(run_id)
    if trace and trace.session_id == session_id:
        return {**trace.summary(), "nodes": trace.snapshot()}
    detail = await trace_store.detail(factory, session_id, run_id)
    run = _public_run(detail, session_id)
    root = run["run_id"] if run["mode"] == "agent" else None
    return {**run, "nodes": [_public_node(node, root) for node in detail["nodes"]]}


async def delete_run(factory: Factory, session_id: str, run_id: str) -> None:
    """避免删除后被尚未结束的写入覆盖。"""
    trace = _active.get(run_id)
    if trace and trace.session_id == session_id:
        raise ApiError(ErrorCode.SESSION_BUSY)
    await trace_store.remove(factory, session_id, run_id)


def _identifier(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{12}", value) else None


def _timestamp(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).isoformat(timespec="milliseconds")
    except ValueError:
        return None


def _timing(row: Timing) -> dict[str, object]:
    status = row.get("status")
    reason = row.get("reason")
    ended = _timestamp(row.get("ended_at"))
    valid = status in get_args(Status.__value__)
    confirmed = (
        valid
        and status != "running"
        and reason not in ("restart", "missing_end")
        and ended is not None
    )
    return {
        "status": status if valid else "unknown",
        "reason": reason if reason in (*_REASONS, "restart") else None,
        "terminal_confirmed": confirmed,
        "started_at": _timestamp(row.get("started_at")),
        "ended_at": ended if confirmed else None,
        "duration_ms": _count(row.get("duration_ms")) if confirmed else None,
    }


def _export_span(node: Node, root: str | None) -> dict[str, object]:
    kind = node["kind"] if node["kind"] in get_args(Kind.__value__) else "unknown"
    name = node.get("name")
    citations = node.get("citations")
    counts = ("registered", "cited", "inline", "unknown", "retained", "locators")
    result: dict[str, object] = {
        **_timing(node),
        "span_id": _identifier(node.get("node_id")),
        "parent_span_id": _identifier(node.get("parent_id")),
        "kind": kind,
        "name": name if name == kind or name in tuple(_NAMES.get(kind, ())) else "unknown",
        "attempt": _count(node.get("attempt")) or None,
        "citations": {key: _count(citations.get(key)) for key in counts}
        if kind == "verification" and isinstance(citations, dict)
        else None,
        "tokens": _count(node.get("tokens")),
        "prompt_tokens": _count(node.get("prompt_tokens")),
        "completion_tokens": _count(node.get("completion_tokens")),
    }
    if route := _safe_route(node.get("route"), node, root):
        result["route"] = route
    return result


def diagnostic(detail: Detail) -> dict[str, object]:
    """只投影可核查字段，旧快照不补写新版本或计数。"""
    root = detail.get("run_id") if detail.get("mode") == "agent" else None
    spans = [_export_span(node, root) for node in detail["nodes"]]
    return {
        **_timing(detail),
        "purpose": "diagnostic",
        "replayable": False,
        "schema_version": _SCHEMA if detail.get("schema_version") == _SCHEMA else None,
        "policy_version": _POLICY if detail.get("policy_version") == _POLICY else None,
        "run_id": _identifier(detail.get("run_id")),
        "mode": detail["mode"] if detail["mode"] in get_args(Mode.__value__) else "unknown",
        "truncated": detail.get("truncated") is True,
        "event_count": _count(detail.get("event_count")),
        "dropped_count": _count(detail.get("dropped_count")),
        "write_failures": _count(detail.get("write_failures")),
        "citation_count": _count(detail.get("citation_count")),
        "missing_end_count": sum(
            span["status"] != "running" and not span["terminal_confirmed"] for span in spans
        ),
        "spans": spans,
    }
