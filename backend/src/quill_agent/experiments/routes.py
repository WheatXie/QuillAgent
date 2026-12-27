"""原文侧栏的复现实验。浏览、起草、保存、批准和停止是独立操作。"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.agent import sandbox
from quill_agent.db.engine import get_session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.schemas import OkOut

from . import planner, runner, store
from .source import evidence, verify
from .types import (
    MAX_RECORDS,
    Approval,
    Overview,
    Progress,
    Record,
    Snapshot,
    Submission,
    Suggestion,
)

router = APIRouter(prefix="/api/files/{file_id}/experiments")
type SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("")
async def history(file_id: str, db: SessionDep) -> Overview:
    """列出实验；未安装本地镜像时仍能浏览、保存及导出。"""
    rows = await store.history(db, file_id)
    await db.commit()
    return Overview(
        ready=await sandbox.sandbox_ready(),
        image=sandbox.DEFAULT_SANDBOX_IMAGE,
        limit=MAX_RECORDS,
        items=rows,
    )


@router.post("")
async def prepare(file_id: str, body: Submission, db: SessionDep) -> Record:
    """按选中原文保存完整待审方案。此入口没有运行能力。"""
    original = await evidence(db, file_id, body.source)
    model = None
    if body.base_id:
        old = await store.find(db, file_id, body.base_id)
        model = Snapshot.model_validate(old.snapshot).model
    return await store.save(
        db,
        Snapshot(
            source=original,
            plan=body.plan,
            model=model,
            base_id=body.base_id,
            image=sandbox.DEFAULT_SANDBOX_IMAGE,
        ),
    )


@router.post("/suggest")
async def suggest(file_id: str, body: Suggestion, db: SessionDep) -> Record:
    """只向现有对话模型请求待审方案。模型等待期间释放数据库连接。"""
    source = await evidence(db, file_id, body.source)
    await db.commit()
    plan, model = await planner.propose(body)
    await verify(db, source)
    return await store.save(
        db,
        Snapshot(
            source=source,
            plan=plan,
            model=model,
            image=sandbox.DEFAULT_SANDBOX_IMAGE,
        ),
    )


@router.get("/{run_id}")
async def detail(file_id: str, run_id: str, db: SessionDep) -> Record:
    """展示或下载当前版本与旧版记录。"""
    return await store.detail(db, file_id, run_id)


@router.get("/{run_id}/progress")
async def progress(file_id: str, run_id: str, db: SessionDep) -> Progress:
    """运行期间只轮询当前状态。"""
    return await store.progress(db, file_id, run_id)


@router.post("/{run_id}/approve")
async def approve(file_id: str, run_id: str, body: Approval, db: SessionDep) -> Record:
    """唯一执行入口。显式批准后才启动后台容器。"""
    return await runner.approve(db, file_id, run_id, body)


@router.post("/{run_id}/cancel")
async def cancel(file_id: str, run_id: str, db: SessionDep) -> Record:
    """仅允许停止正在执行的本篇实验。"""
    return await runner.cancel(db, file_id, run_id)


@router.post("/{run_id}/repeat")
async def repeat(file_id: str, run_id: str, db: SessionDep) -> Record:
    """重跑保留基本输入和判定标准，新记录必须重新批准。"""
    row = await store.find(db, file_id, run_id)
    if row.state in {"running", "review", "missing"}:
        raise ApiError(ErrorCode.EXPERIMENT_CONFLICT)
    frozen = Snapshot.model_validate(row.snapshot)
    await verify(db, frozen.source)
    return await store.save(
        db,
        frozen.model_copy(
            update={
                "base_id": row.id,
                "image": sandbox.DEFAULT_SANDBOX_IMAGE,
            }
        ),
    )


@router.delete("/{run_id}")
async def remove(file_id: str, run_id: str, db: SessionDep) -> OkOut:
    """删除单份记录，其他版本仍保留独立的输入和结果。"""
    await store.remove(db, file_id, run_id)
    return {"ok": True}
