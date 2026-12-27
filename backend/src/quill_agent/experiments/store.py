"""有界的单文献实验记录。保存新快照、批准与完成均以条件更新隔离并发操作。"""

from typing import cast

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.db.models import File, PaperExperiment, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.schemas import iso

from .measure import data_payload, fingerprint
from .source import active_file, verify
from .types import MAX_RECORDS, Progress, Record, Result, Snapshot, State, Summary


async def find(db: AsyncSession, file_id: str, run_id: str) -> PaperExperiment:
    """按原文和记录双键查找，软删后不提供实验历史。"""
    await active_file(db, file_id)
    row = await db.get(PaperExperiment, run_id, populate_existing=True)
    if not row or row.file_id != file_id:
        raise ApiError(ErrorCode.EXPERIMENT_MISSING)
    return row


def _summary(row: PaperExperiment, *, stale: bool) -> Summary:
    return Summary(
        id=row.id,
        claim=row.snapshot["plan"]["claim"],
        state=cast(State, row.state),
        revision=row.snapshot["source"]["revision"],
        created_at=iso(row.created_at),
        updated_at=iso(row.updated_at),
        stale=stale,
    )


def report(row: PaperExperiment, *, stale: bool = False) -> Record:
    """下载与屏幕展示共用同一份类型化结果。"""
    return Record(
        **_summary(row, stale=stale).model_dump(),
        approved_at=iso(row.approved_at) if row.approved_at else None,
        fingerprint=row.fingerprint,
        snapshot=Snapshot.model_validate(row.snapshot),
        result=Result.model_validate(row.result) if row.result else None,
    )


async def history(db: AsyncSession, file_id: str) -> list[Summary]:
    """列表只比较版本和登记指纹，打开记录后再核对原件。"""
    file = await active_file(db, file_id)
    rows = await db.scalars(
        select(PaperExperiment)
        .where(PaperExperiment.file_id == file_id)
        .order_by(PaperExperiment.created_at.desc())
        .limit(MAX_RECORDS)
    )
    items: list[Summary] = []
    for row in rows:
        src = row.snapshot["source"]
        stale = (
            file.status != "ready"
            or src["revision"] != file.parse_revision
            or bool(file.content_hash and src["file_hash"] != file.content_hash)
        )
        items.append(_summary(row, stale=stale))
    return items


async def progress(db: AsyncSession, file_id: str, run_id: str) -> Progress:
    """只读状态列，轮询期间避免重复装载大段输入和日志。"""
    value = await db.scalar(
        select(PaperExperiment.state)
        .join(File, PaperExperiment.file_id == File.id)
        .where(File.id == file_id, File.deleted_at.is_(None), PaperExperiment.id == run_id)
    )
    if not value:
        raise ApiError(ErrorCode.EXPERIMENT_MISSING)
    return Progress(state=cast(State, value))


async def detail(db: AsyncSession, file_id: str, run_id: str) -> Record:
    """资料失效仍能查看和导出历史，不允许旧版再次执行。"""
    row = await find(db, file_id, run_id)
    frozen = Snapshot.model_validate(row.snapshot)
    if row.state != "running":
        try:
            await verify(db, frozen.source)
        except ApiError:
            return report(row, stale=True)
    return report(row)


async def save(db: AsyncSession, snapshot: Snapshot) -> Record:
    """先校验输入，再按文献锁定名额。达到上限时不自动删除用户的旧记录。"""
    _, missing = data_payload(snapshot.plan)
    source = snapshot.source
    accepted = await db.scalar(
        update(File)
        .where(
            File.id == source.file_id,
            File.deleted_at.is_(None),
            File.status == "ready",
            File.parse_revision == source.revision,
        )
        .values(updated_at=File.updated_at)
        .returning(File.id)
    )
    if not accepted:
        raise ApiError(ErrorCode.EXPERIMENT_STALE)
    used = await db.scalar(
        select(func.count())
        .select_from(PaperExperiment)
        .where(PaperExperiment.file_id == source.file_id)
    )
    if (used or 0) >= MAX_RECORDS:
        raise ApiError(ErrorCode.EXPERIMENT_LIMIT, f"每篇保留 {MAX_RECORDS} 份记录")
    row = PaperExperiment(
        file_id=source.file_id,
        state="missing" if missing else "review",
        fingerprint=fingerprint(snapshot),
        snapshot=snapshot.model_dump(mode="json"),
        result=Result(reason=missing).model_dump() if missing else None,
    )
    db.add(row)
    await db.commit()
    return report(row)


async def start(db: AsyncSession, row: PaperExperiment, snapshot: Snapshot) -> None:
    """同一条方案最多批准一次。原文更新或删除也会让本次批准失效。"""
    current_file = select(File.id).where(
        File.id == row.file_id,
        File.deleted_at.is_(None),
        File.status == "ready",
        File.parse_revision == snapshot.source.revision,
    )
    now = utcnow()
    changed = await db.scalar(
        update(PaperExperiment)
        .where(
            PaperExperiment.id == row.id,
            PaperExperiment.file_id.in_(current_file),
            PaperExperiment.fingerprint == fingerprint(snapshot),
            PaperExperiment.state == "review",
        )
        .values(state="running", approved_at=now, updated_at=now)
        .returning(PaperExperiment.id)
    )
    if not changed:
        raise ApiError(ErrorCode.EXPERIMENT_CONFLICT)
    await db.commit()


async def finish(db: AsyncSession, run_id: str, state: State, result: Result) -> bool:
    """完成、停止与超时抢同一个终态，迟到的结果不能覆盖已确认的停止。"""
    changed = await db.scalar(
        update(PaperExperiment)
        .where(PaperExperiment.id == run_id, PaperExperiment.state == "running")
        .values(state=state, result=result.model_dump(mode="json"), updated_at=utcnow())
        .returning(PaperExperiment.id)
    )
    await db.commit()
    return bool(changed)


async def remove(db: AsyncSession, file_id: str, run_id: str) -> None:
    """须先停止再删除运行中的记录。"""
    await find(db, file_id, run_id)
    changed = await db.scalar(
        delete(PaperExperiment)
        .where(PaperExperiment.id == run_id, PaperExperiment.state != "running")
        .returning(PaperExperiment.id)
    )
    if not changed:
        raise ApiError(ErrorCode.EXPERIMENT_CONFLICT, "请先停止实验")
    await db.commit()


async def cancel_for_file(db: AsyncSession, file_id: str) -> None:
    """软删与终止状态同一事务写入，避免容器任务尚未开始就被取消后遗留运行中记录。"""
    await db.execute(
        update(PaperExperiment)
        .where(PaperExperiment.file_id == file_id, PaperExperiment.state == "running")
        .values(
            state="cancelled",
            result=Result(reason="原文已移入回收站，实验停止").model_dump(),
            updated_at=utcnow(),
        )
    )


async def recover(db: AsyncSession) -> None:
    """随服务启动中止未完成实验，任何重跑都要重新审阅。由外层事务提交。"""
    await db.execute(
        update(PaperExperiment)
        .where(PaperExperiment.state == "running")
        .values(
            state="interrupted",
            result=Result(reason="服务曾中断，未自动重跑").model_dump(),
            updated_at=utcnow(),
        )
    )
