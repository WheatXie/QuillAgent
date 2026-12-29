"""持久解析队列。状态和文件同事务切换，后台工作不占用数据库连接。"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .db.engine import get_session
from .db.models import File, ParseJob, Project, utcnow
from .errors import ApiError, ErrorCode

router = APIRouter(prefix="/api/projects/{project_id}/parse-jobs")
type SessionDep = Annotated[AsyncSession, Depends(get_session)]
WAITING = ("queued", "retrying")
ACTIVE = (*WAITING, "running")


class JobView(BaseModel):
    """进度是当前阶段的进度，增强期间快版已经可读。"""

    id: str
    file_id: str
    revision: int
    stage: str
    status: str
    priority: int
    attempts: int
    progress: int
    backoff_seconds: int
    retry_at: datetime | None
    reason: str


class Priority(BaseModel):
    """大数字先运行，同优先级先到先服务。"""

    priority: int = Field(ge=0, le=100)


async def enqueue(db: AsyncSession, row: File, priority: int = 0) -> None:
    """调用方须先认领文件版本。老任务 ID 不可控制新一轮解析。"""
    await db.flush()
    await db.execute(delete(ParseJob).where(ParseJob.file_id == row.id))
    db.add(
        ParseJob(
            file_id=row.id,
            revision=row.parse_revision,
            priority=priority,
            stage="enrich" if row.status == "enriching" else "parse",
        )
    )


def _view(job: ParseJob, row: File) -> JobView:
    return JobView.model_validate({**vars(job), "progress": row.progress})


@router.get("")
async def list_jobs(project_id: str, session: SessionDep) -> list[JobView]:
    """只列出当前项目内仍存在的原件。"""
    if await session.get(Project, project_id) is None:
        raise ApiError(ErrorCode.PROJECT_MISSING)
    pairs = await session.execute(
        select(ParseJob, File)
        .join(File)
        .where(File.project_id == project_id, File.deleted_at.is_(None))
        .order_by(ParseJob.priority.desc(), ParseJob.created_at)
    )
    return [_view(job, file) for job, file in pairs]


async def _find(db: AsyncSession, project_id: str, job_id: str) -> tuple[ParseJob, File]:
    pair = (
        await db.execute(
            select(ParseJob, File)
            .join(File)
            .where(ParseJob.id == job_id, File.project_id == project_id, File.deleted_at.is_(None))
        )
    ).one_or_none()
    if pair is None:
        raise ApiError(ErrorCode.FILE_MISSING)
    return pair[0], pair[1]


@router.patch("/{job_id}")
async def prioritize(project_id: str, job_id: str, body: Priority, session: SessionDep) -> JobView:
    """仅可调整还没运行的任务。"""
    job, row = await _find(session, project_id, job_id)
    changed = await session.scalar(
        update(ParseJob)
        .where(ParseJob.id == job.id, ParseJob.status.in_(WAITING))
        .values(priority=body.priority)
        .returning(ParseJob.id)
    )
    if changed is None:
        raise ApiError(ErrorCode.PARSE_JOB_CLOSED)
    await session.commit()
    return _view(job, row)


@router.post("/{job_id}/cancel")
async def cancel(project_id: str, job_id: str, session: SessionDep) -> JobView:
    """撤销发布资格，保留增强前已就绪的快版。"""
    job, row = await _find(session, project_id, job_id)
    if job.status != "cancelled":
        changed = await session.scalar(
            update(ParseJob)
            .where(ParseJob.id == job.id, ParseJob.status.in_(ACTIVE))
            .values(status="cancelled", retry_at=None, reason="已取消解析")
            .returning(ParseJob)
            .execution_options(populate_existing=True)
        )
        if changed is None:
            raise ApiError(ErrorCode.PARSE_JOB_CLOSED)
        await session.refresh(row)
        if row.parse_revision == changed.revision and row.deleted_at is None:
            _stop(row, job)
        await session.commit()
    return _view(job, row)


def _stop(row: File, job: ParseJob) -> None:
    row.error, row.updated_at = job.reason, utcnow()
    if job.stage == "enrich":
        row.status, row.progress = "ready", 100
    else:
        row.status, row.index_status, row.progress = "failed", "failed", 0


MAX_ATTEMPTS = 5
MAX_DELAY = 8


@dataclass(frozen=True)
class Attempt:
    """只有持有同一任务、版本、阶段、尝试号的执行者才可发布。"""

    id: str
    file_id: str
    revision: int
    stage: str
    number: int


def _due() -> ColumnElement[bool]:
    return ParseJob.status.in_(WAITING) & (
        ParseJob.retry_at.is_(None) | (ParseJob.retry_at <= utcnow())
    )


async def next_job(db: AsyncSession) -> ParseJob | None:
    """跳过未到期项，避免坏件阻塞后续文件。"""
    return await db.scalar(
        select(ParseJob)
        .join(File)
        .where(
            _due(),
            File.deleted_at.is_(None),
            ParseJob.revision == File.parse_revision,
        )
        .order_by(ParseJob.priority.desc(), ParseJob.created_at, ParseJob.id)
        .limit(1)
    )


async def claim(db: AsyncSession, row: File, *, enrich: bool) -> Attempt | None:
    """旧版直接运行的文件也走相同的认领和发布检查。"""
    expected = ("ready", "enriching") if enrich else ("pending",)
    if row.status not in expected:
        return None
    if await db.get(ParseJob, row.id) is None:
        db.add(
            ParseJob(
                file_id=row.id, revision=row.parse_revision, stage="enrich" if enrich else "parse"
            )
        )
        await db.flush()
    job = await db.scalar(
        update(ParseJob)
        .where(
            ParseJob.file_id == row.id,
            ParseJob.stage == ("enrich" if enrich else "parse"),
            ParseJob.revision == row.parse_revision,
            _due(),
        )
        .values(status="running", attempts=ParseJob.attempts + 1, retry_at=None)
        .returning(ParseJob)
        .execution_options(populate_existing=True)
    )
    if job is None:
        return None
    started = await db.scalar(
        update(File)
        .where(
            File.id == row.id,
            File.status.in_(expected),
            File.deleted_at.is_(None),
            File.parse_revision == job.revision,
        )
        .values(
            status="enriching" if enrich else "parsing",
            progress=100 if enrich else 10,
            updated_at=utcnow(),
        )
        .returning(File.id)
    )
    if started is None:
        return None
    await db.commit()
    return Attempt(job.id, job.file_id, job.revision, job.stage, job.attempts)


def _fail(job: ParseJob, reason: str) -> None:
    job.reason = reason or "解析失败"
    if job.attempts >= MAX_ATTEMPTS:
        job.status = "isolated"
        job.retry_at = None
        return
    job.status = "retrying"
    job.backoff_seconds = min(2**job.attempts, MAX_DELAY)
    job.retry_at = utcnow() + timedelta(seconds=job.backoff_seconds)


async def settle(
    db: AsyncSession, attempt: Attempt, values: dict[str, Any], *, permanent: bool
) -> bool:
    """CAS 认领发布权。调用方同一事务内再检查文件状态和版本。"""
    job = await db.scalar(
        update(ParseJob)
        .where(
            ParseJob.id == attempt.id,
            ParseJob.revision == attempt.revision,
            ParseJob.stage == attempt.stage,
            ParseJob.attempts == attempt.number,
            ParseJob.status == "running",
        )
        .values(status="succeeded", reason="")
        .returning(ParseJob)
    )
    if job is None:
        return False
    if permanent:
        job.status, job.reason = "isolated", values["error"]
    elif values["status"] == "failed":
        _fail(job, values["error"])
        if job.status == "retrying":
            values.update(status="pending", index_status="pending")
    elif values["status"] == "enriching":
        job.status, job.stage, job.attempts = "queued", "enrich", 0
        job.backoff_seconds = 0
    else:
        job.revision = values.get("parse_revision", job.revision)
    return True


async def resume(db: AsyncSession, row: File) -> bool:
    """单进程重启后，保留已有退避时刻，重新排入中断任务。"""
    job = await db.get(ParseJob, row.id)
    if job is None or job.status not in ACTIVE:
        return False
    if job.revision != row.parse_revision:
        job.status, job.reason = "cancelled", "文件版本已更新"
        return False
    if job.status == "running":
        job.reason = "上次解析中断"
        if job.attempts >= MAX_ATTEMPTS:
            job.status = "isolated"
            _stop(row, job)
        else:
            job.status = "queued"
            if job.stage == "parse":
                row.status, row.progress = "pending", 0
    return True


async def abandon(db: AsyncSession, file_id: str) -> None:
    """撤回删除时也不允许原工作线程重新获得写权限。"""
    await db.execute(
        update(ParseJob)
        .where(ParseJob.file_id == file_id, ParseJob.status.in_(ACTIVE))
        .values(status="cancelled", retry_at=None, reason="原件已删除")
    )


class Worker:
    """单个消费协程，休眠等待新上传，定期检查退避到期的任务。"""

    def __init__(self) -> None:
        self.wake: asyncio.Event | None = None
        self.upload_lock = asyncio.Lock()
        self.stopping = False

    async def _loop(self, run: Callable[[], Awaitable[bool]], wake: asyncio.Event) -> None:
        while not self.stopping:
            wake.clear()
            try:
                if await run():
                    continue
            except Exception:
                logging.exception("解析调度失败")
            with suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=1)

    @asynccontextmanager
    async def start(self, run: Callable[[], Awaitable[bool]]) -> AsyncIterator[None]:
        """退出时只等待当前解析结束，其余工作留在库里。"""
        self.upload_lock = asyncio.Lock()
        self.stopping = False
        self.wake = asyncio.Event()
        task = asyncio.create_task(self._loop(run, self.wake))
        try:
            yield
        finally:
            self.stopping = True
            self.wake.set()
            await task
            self.wake = None
