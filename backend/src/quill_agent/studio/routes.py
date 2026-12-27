"""论文工作台。副本按需建立，读者不会因查看原件提交临时版本。"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.db.engine import get_session

from . import lookup, paper, store
from .store import Target
from .types import Content, HistoryItem, Kind, Save, SearchRequest, Snapshot, Version

router = APIRouter()
router.include_router(paper.router)
layers = APIRouter(prefix="/api/files/{file_id}/studio")
type SessionDep = Annotated[AsyncSession, Depends(get_session)]


@layers.post("/{kind}/open")
async def open_layer(file_id: str, kind: Kind, db: SessionDep) -> Snapshot:
    """首次打开从解析结果派生，后续只读已保存的稿件。"""
    return await store.open_layer(db, Target(file_id, kind))


@layers.put("/{kind}")
async def save(file_id: str, kind: Kind, body: Save, db: SessionDep) -> Snapshot:
    """带上所见版本，阻止旧窗口覆盖新内容。"""
    return await store.save(db, Target(file_id, kind), body.version, body.content)


@layers.get("/{kind}/history")
async def history(file_id: str, kind: Kind, db: SessionDep) -> list[HistoryItem]:
    """按保存时间倒序列出当前和可恢复的版本。"""
    return await store.timeline(db, Target(file_id, kind))


@layers.get("/{kind}/history/{selected}")
async def history_content(file_id: str, kind: Kind, selected: int, db: SessionDep) -> Content:
    """只取所选历史稿，预览不改变现有版本。"""
    target = Target(file_id, kind)
    row = await store.layer(db, target)
    if row.version == selected:
        return store.checked(row.payload)
    return await store.historical(db, target, selected)


@layers.post("/{kind}/restore/{selected}")
async def restore(
    file_id: str, kind: Kind, selected: int, body: Version, db: SessionDep
) -> Snapshot:
    """恢复旧稿会生成新版本，刚才的手动修改仍然能找回。"""
    return await store.restore(db, Target(file_id, kind), body.version, selected)


@layers.post("/draft/search")
async def search(file_id: str, body: SearchRequest, db: SessionDep) -> lookup.Matches:
    """在正在编辑的版本查找，搜索结果不混入原 PDF 的证据库。"""
    return await lookup.find(db, file_id, body)


router.include_router(layers)
