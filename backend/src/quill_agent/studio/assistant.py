"""短期独占 → 预览 → 作者确认。等待模型期间不持有文件行锁或数据库连接。"""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas, skills
from quill_agent.db.engine import get_session
from quill_agent.db.models import PaperLayer, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.settings import ModelSettings
from quill_agent.pdf_io import verified_hash

from . import paper, passages, planner, revisions, store
from .operations import Confirm, Job, Request, Review
from .research_focus import Focus
from .store import Target
from .types import Kind, Notes, Snapshot, Version
from .workspace import Workspace

router = APIRouter(prefix="/api/files/{file_id}/studio/{kind}/assistant")
type SessionDep = Annotated[AsyncSession, Depends(get_session)]
_IN_FLIGHT: dict[str, asyncio.Task[Review]] = {}
_PLAN_SECONDS = 85
_ART_SECONDS = 150
_LEASE = timedelta(seconds=120)
_REVIEW = timedelta(minutes=10)


class ResearchRequest(Request):
    """仅供宿主在内存传递。公开路由仍只接受 Request，不能客户端开启或覆盖。"""

    focus: Focus
    model: ModelSettings


@dataclass(slots=True)
class _Source:
    space: Workspace
    original: paper.Original
    selection: skills.Selection


async def _owned(db: AsyncSession, target: Target, job: Job) -> PaperLayer:
    row = await store.layer(db, target, job.version, write=True)
    if row.lease != job.lease or not store.is_busy(row):
        raise ApiError(ErrorCode.PROPOSAL_EXPIRED)
    return row


async def _release(db: AsyncSession, target: Target, job: Job) -> None:
    # 只清理自己的那次操作。旧标签迟到的取消不能解开新任务的锁。
    await db.rollback()
    released = await db.scalar(
        update(PaperLayer)
        .where(
            PaperLayer.file_id == target.file_id,
            PaperLayer.kind == target.kind,
            PaperLayer.version == job.version,
            PaperLayer.lease == job.lease,
        )
        .values(lease=None, lease_until=None, proposal=None)
        .returning(PaperLayer.file_id)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    if released is not None and (task := _IN_FLIGHT.get(job.lease)):
        task.cancel()


@router.post("/start")
async def start(file_id: str, kind: Kind, body: Version, db: SessionDep) -> Job:
    """整个文件同时只允许一位写入者。浏览和已存版本的导出不受影响。"""
    row = await store.layer(db, Target(file_id, kind), body.version, write=True)
    await store.ensure_free(db, file_id)
    token = uuid4().hex
    row.lease = token
    row.lease_until = utcnow() + _LEASE
    row.proposal = None
    await db.commit()
    return Job(version=body.version, lease=token)


async def _read(db: AsyncSession, row: PaperLayer, target: Target, body: Request) -> _Source:
    if target.kind == "draft" and body.illustration:
        raise ApiError(ErrorCode.LAYER_INVALID, "手绘只在批注层开放")
    if target.kind == "draft" and body.vision:
        raise ApiError(ErrorCode.LAYER_INVALID, "编辑模式只读取当前稿件文字")
    if not body.instruction.strip():
        raise ApiError(ErrorCode.LAYER_INVALID, "请写下希望怎样改")
    file = await store.active_file(db, target.file_id)
    library = await skills.library_for(db, file.project_id)
    context = _Source(
        Workspace(store.checked(row.payload), row.page_count, body.selected),
        await paper.original(db, target.file_id),
        skills.choose(library, target.kind, body.instruction),
    )
    if isinstance(body, ResearchRequest):
        context.space.focus = body.focus
    if body.illustration:
        context.space.illustration = True
        # 从进入构图开始计时。强制关闭后即使客户端没能通知服务端，也不会长期锁页。
        row.lease_until = utcnow() + timedelta(seconds=_ART_SECONDS + 20)
    row.proposal = {"working": True}
    await db.commit()
    return context


async def _prepare(source: _Source, body: Request) -> Review:
    space = source.space
    if isinstance(space.base, Notes):
        space.page = await asyncio.to_thread(
            passages.extract, source.original, body.page, vision=body.vision
        )
    else:
        await asyncio.to_thread(verified_hash, source.original.path, source.original.fingerprint)
    if isinstance(body, ResearchRequest):
        return await planner.generate(space, body.instruction, source.selection, model=body.model)
    return await planner.generate(space, body.instruction, source.selection)


async def _wait(source: _Source, body: Request) -> Review:
    # 进程内取消可以尽早关闭上游流。跨进程或上游未响应取消时，仍由落库前的校验守住写入权。
    task = asyncio.create_task(_prepare(source, body))
    _IN_FLIGHT[body.lease] = task
    try:
        async with asyncio.timeout(_ART_SECONDS if body.illustration else _PLAN_SECONDS):
            return await task
    except TimeoutError as exc:
        raise ApiError(ErrorCode.PROVIDER_TIMEOUT, "这次操作耗时较长，请缩小范围") from exc
    except asyncio.CancelledError as exc:
        if (owner := asyncio.current_task()) and owner.cancelling():
            raise
        raise ApiError(ErrorCode.PROPOSAL_EXPIRED) from exc
    finally:
        _IN_FLIGHT.pop(body.lease, None)


@router.post("/plan")
async def plan(file_id: str, kind: Kind, body: Request, db: SessionDep) -> Review:
    """模型只返回可预览的数据。不能提交任意脚本，也不接触原文件。"""
    target = Target(file_id, kind)
    owner = await _owned(db, target, body)
    if owner.proposal is not None:
        raise ApiError(ErrorCode.LAYER_BUSY, "每次操作只能发起一次提议")
    try:
        source = await _read(db, owner, target, body)
        review = await _wait(source, body)
        row = await _owned(db, target, body)
        if not review.content:
            await _release(db, target, body)
            return review
        row.proposal = await asyncio.to_thread(
            revisions.freeze, source.space.base, review, body.lease
        )
        expires = utcnow() + _REVIEW
        row.lease_until = expires
        review.expires_at = schemas.iso(expires)
        await db.commit()
        return review
    except (Exception, asyncio.CancelledError):
        await _release(db, target, body)
        raise


@router.post("/accept")
async def accept(file_id: str, kind: Kind, body: Confirm, db: SessionDep) -> Snapshot:
    """只接受当前提议编号。客户端即便改写预览数据也不能借此提交。"""
    target = Target(file_id, kind)
    try:
        row = await _owned(db, target, body)
    except ApiError:
        await _release(db, target, body)
        raise
    # 不匹配的客户端编号不能撤销当前提议。拆组选错仍可在同一预演上重选。
    if not row.proposal or row.proposal.get("id") != body.proposal_id:
        raise ApiError(ErrorCode.PROPOSAL_EXPIRED)
    try:
        content = await asyncio.to_thread(revisions.select, row.payload, row.proposal, body)
        pdf = await paper.original(db, file_id)
        await asyncio.to_thread(verified_hash, pdf.path, pdf.fingerprint)
        if not store.is_busy(row):
            raise ApiError(ErrorCode.PROPOSAL_EXPIRED)
    except ApiError as exc:
        if exc.code != ErrorCode.REVIEW_SELECTION:
            await _release(db, target, body)
        raise
    return await store.commit(db, row, content, "agent")


@router.post("/cancel", status_code=204)
async def cancel(file_id: str, kind: Kind, body: Job, db: SessionDep) -> Response:
    """幂等停止。未确认的候选稿不留在历史中。"""
    await _release(db, Target(file_id, kind), body)
    return Response(status_code=204)
