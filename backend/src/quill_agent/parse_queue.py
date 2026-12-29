"""持久解析队列。状态和文件同事务切换，后台工作不占用数据库连接。"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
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
