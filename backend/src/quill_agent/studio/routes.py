"""论文工作台。副本按需建立，读者不会因查看原件提交临时版本。"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.db.engine import get_session
from quill_agent.db.models import PaperLayer

from . import assistant, lookup, paper, publishing, store
from .store import Target
from .types import Content, HistoryItem, Kind, Notes, Save, SearchRequest, Snapshot, Version

router = APIRouter()
router.include_router(paper.router)
router.include_router(assistant.router)
layers = APIRouter(prefix="/api/files/{file_id}/studio")
type SessionDep = Annotated[AsyncSession, Depends(get_session)]


@layers.get("/annotations")
async def annotations(file_id: str, db: SessionDep) -> Notes:
    """阅读模式只取与原句相连的说明。没有标注时不建图层，不让普通阅读触发写入。"""
    await store.active_file(db, file_id)
    if not await db.get(PaperLayer, (file_id, "notes")):
        return Notes()
    snapshot = await store.open_layer(db, Target(file_id, "notes"))
    assert isinstance(snapshot.content, Notes)
    return Notes(items=[m for m in snapshot.content.items if m.regions and m.text])


@layers.post("/{kind}/open")
async def open_layer(file_id: str, kind: Kind, db: SessionDep) -> Snapshot:
    """首次打开从解析结果派生，后续只读已保存的稿件。"""
    return await store.open_layer(db, Target(file_id, kind))


@layers.put("/{kind}")
async def save(file_id: str, kind: Kind, body: Save, db: SessionDep) -> Snapshot:
    """带上所见版本，阻止旧窗口覆盖新内容。"""
    return await store.save(db, Target(file_id, kind), body.version, body.content)


@layers.get("/{kind}/archive")
async def archive(file_id: str, kind: Kind, response: Response, db: SessionDep) -> Snapshot:
    """下载已保存副本，保留原来源和坐标，不把它叠加到当前文件。"""
    response.headers["Cache-Control"] = "no-store"
    return await store.archive(db, Target(file_id, kind))


@layers.get("/draft/archive.md")
async def archive_text(file_id: str, db: SessionDep) -> Response:
    """脱离 PDF 取回最新稿件的文字和原始出处。"""
    saved = await store.archive(db, Target(file_id, "draft"))
    await db.rollback()
    return Response(
        await asyncio.to_thread(publishing.archive_markdown, saved),
        media_type="text/markdown",
        headers={
            "Content-Disposition": "attachment; filename=manuscript-archive.md",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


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


@layers.post("/draft/export/{output}")
async def export_draft(
    file_id: str, output: publishing.Format, body: Version, db: SessionDep
) -> Response:
    """从指定的已保存版本导出，不依赖浏览器中可能尚未确认的临时内容。"""
    row = await store.layer(db, Target(file_id, "draft"), body.version)
    draft = store.as_draft(row)
    original = await paper.original(db, file_id)
    await db.rollback()
    payload = await asyncio.to_thread(publishing.publish, draft, original, output)
    media = {"html": "text/html", "md": "text/markdown", "pdf": "application/pdf"}
    return Response(
        payload,
        media_type=media[output],
        headers={
            "Content-Disposition": f"attachment; filename=manuscript.{output}",
            "Cache-Control": "no-store",
        },
    )


router.include_router(layers)
