"""本地运行快照。一次短事务更新一行，按会话和全局数量清理，列表不加载节点。"""

from datetime import UTC, datetime
from typing import Literal, NotRequired, TypedDict, cast

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from quill_agent.agent.numeric_evidence import QuantityCounts
from quill_agent.db.models import Session, TraceRow, utcnow
from quill_agent.errors import ApiError, ErrorCode

SESSION_LIMIT = 50
TOTAL_LIMIT = 500
NODE_LIMIT = 128

type Factory = async_sessionmaker[AsyncSession]
type Mode = Literal["chat", "agent", "rag"]
type Status = Literal[
    "running",
    "completed",
    "failed",
    "cancelled",
    "disconnected",
    "interrupted",
    "paused",
    "rejected",
    "skipped",
]
type Kind = Literal[
    "run",
    "prepare",
    "model",
    "tool",
    "approval",
    "compression",
    "verification",
    "retrieval",
    "save",
    "agent",
]


class Timing(TypedDict):
    """根和子步骤共用的计时字段。"""

    status: Status
    started_at: str
    ended_at: str | None
    duration_ms: int
    reason: str | None


class Citations(TypedDict):
    """本轮短编号统计。助手来源只保留本地分配的序号，不保存上游给出的编号。"""

    registered: int
    cited: int
    inline: int
    unknown: int
    retained: int
    locators: int
    evidence_scout: list[int]
    claim_reviewer: list[int]
    team_retained: list[int]
    quantities: NotRequired[QuantityCounts]


class Route(TypedDict):
    """仅记录本次实际派发的内置工具目录。"""

    reason: str
    candidate_count: int
    tools: list[str]


class Node(Timing):
    """只允许本地关联号、预定义分类与数值。"""

    node_id: str
    parent_id: str | None
    kind: Kind
    name: str
    tokens: int | None
    attempt: NotRequired[int]
    prompt_tokens: NotRequired[int | None]
    completion_tokens: NotRequired[int | None]
    citations: NotRequired[Citations]
    route: NotRequired[Route]


class Run(Timing):
    """运行摘要只通过生成的助手消息 ID 关联历史。"""

    run_id: str
    session_id: str
    assistant_id: str | None
    mode: Mode
    truncated: bool
    event_count: NotRequired[int]
    dropped_count: NotRequired[int]
    write_failures: NotRequired[int]
    schema_version: NotRequired[str]
    policy_version: NotRequired[str]
    citation_count: NotRequired[int | None]


class Detail(Run):
    """列表展开后才读取完整步骤。"""

    nodes: list[Node]


async def _prune(db: AsyncSession, session_id: str, active: tuple[str, ...]) -> None:
    # 不删除其他会话进行中的快照。旧进程的遗留运行也参与清理。
    ordered = select(TraceRow.id).order_by(TraceRow.started_at.desc(), TraceRow.id.desc())
    local = ordered.where(TraceRow.session_id == session_id).offset(SESSION_LIMIT)
    old = ordered.offset(TOTAL_LIMIT)
    await db.execute(
        delete(TraceRow)
        .where(TraceRow.id.not_in(active), TraceRow.id.in_(local) | TraceRow.id.in_(old))
        .execution_options(synchronize_session=False)
    )


async def save(
    factory: Factory, run: Run, nodes: list[Node], *, prune: bool, active: tuple[str, ...]
) -> None:
    """更新自有快照。没有任何用户消息、工具参数或上游内容参与存储。"""
    async with factory.begin() as db:
        await db.merge(
            TraceRow(
                id=run["run_id"],
                session_id=run["session_id"],
                started_at=datetime.fromisoformat(run["started_at"]).replace(tzinfo=None),
                updated_at=utcnow(),
                summary=dict(run),
                nodes=[dict(node) for node in nodes],
            )
        )
        if prune:
            await _prune(db, run["session_id"], active)


async def touch(factory: Factory, run_id: str) -> None:
    """长时间没有事件时只更新最后存活时间，不重复读写节点 JSON。"""
    async with factory.begin() as db:
        await db.execute(update(TraceRow).where(TraceRow.id == run_id).values(updated_at=utcnow()))


def _recover(item: Timing, last_seen: datetime, reason: str = "restart") -> None:
    # 只算最后一次观察前的耗时。机器校时回拨也不能让结束早于开始。
    if item["status"] != "running":
        return
    started = datetime.fromisoformat(item["started_at"])
    ended = max(started, last_seen.replace(tzinfo=UTC))
    elapsed = ended - started
    item.update(
        status="interrupted",
        reason=reason,
        ended_at=ended.isoformat(timespec="milliseconds"),
        duration_ms=max(0, round(elapsed.total_seconds() * 1000)),
    )


async def summaries(factory: Factory, session_id: str) -> list[Run]:
    """在读时标注未收尾的快照，调用方再覆盖本进程的即时状态。"""
    async with factory() as db:
        if not await db.scalar(select(Session.id).where(Session.id == session_id)):
            raise ApiError(ErrorCode.SESSION_MISSING)
        records = await db.execute(
            select(TraceRow.summary, TraceRow.updated_at)
            .where(TraceRow.session_id == session_id)
            .order_by(TraceRow.started_at.desc(), TraceRow.id.desc())
            .limit(SESSION_LIMIT)
        )
        runs: list[Run] = []
        for summary, last_seen in records:
            run = cast(Run, summary)
            _recover(run, last_seen)
            runs.append(run)
        return runs


async def detail(factory: Factory, session_id: str, run_id: str) -> Detail:
    """按会话限定单次查询，重启后所有未结束子步骤也标记为中断。"""
    async with factory() as db:
        row = await db.scalar(
            select(TraceRow).where(TraceRow.id == run_id, TraceRow.session_id == session_id)
        )
        if row is None:
            raise ApiError(ErrorCode.RUN_MISSING)
        run = cast(Run, row.summary)
        nodes = cast(list[Node], row.nodes)
        # 旧版快照中整轮可能已完成，仅某个节点缺少终态。此时不能归因于服务重启。
        reason = "restart" if run["status"] == "running" else "missing_end"
        _recover(run, row.updated_at)
        until = datetime.fromisoformat(run["ended_at"]) if run["ended_at"] else row.updated_at
        for node in nodes:
            _recover(node, until, reason)
        return {**run, "nodes": nodes}


async def remove(factory: Factory, session_id: str, run_id: str) -> None:
    """仅删除指定快照。问答、研究断点和其他会话不受影响。"""
    async with factory.begin() as db:
        removed = await db.scalar(
            delete(TraceRow)
            .where(TraceRow.session_id == session_id, TraceRow.id == run_id)
            .returning(TraceRow.id)
        )
        if not removed:
            raise ApiError(ErrorCode.RUN_MISSING)
