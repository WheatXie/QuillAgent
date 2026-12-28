"""工作台短事务。版本号解决旧窗口提交，操作租约解决 Agent 与人同时写入。"""

import asyncio
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas
from quill_agent.db.models import File, PaperHistory, PaperLayer, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.pdf_io import verified_hash

from . import source
from .types import CONTENT, Content, CreatedBy, Draft, HistoryItem, Kind, Notes, Snapshot

HISTORY_LIMIT = 20
MAX_DOCUMENT_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Target:
    """标注和编辑稿的版本号各自独立。"""

    file_id: str
    kind: Kind


async def active_file(db: AsyncSession, file_id: str, *, lock: bool = False) -> File:
    """只要是写操作，先以统一的顺序锁文献再锁工作副本。"""
    live = File.deleted_at.is_(None)
    if lock:
        # SQLite 不支持行锁。用同值更新让校验和后续写入处于同一写事务。
        await db.execute(
            update(File)
            .where(File.id == file_id, live)
            .values(updated_at=File.updated_at)
            .execution_options(synchronize_session=False)
        )
    file = await db.scalar(
        select(File).where(File.id == file_id, live).execution_options(populate_existing=True)
    )
    if file is None:
        raise ApiError(ErrorCode.FILE_MISSING)
    return file


async def layer(
    db: AsyncSession, target: Target, version: int | None = None, *, write: bool = False
) -> PaperLayer:
    """原件未变时允许沿用旧稿，重解析不会以新的块编号覆盖历史出处。"""
    file = await active_file(db, target.file_id, lock=write)
    stored = await db.get(
        PaperLayer, (file.id, target.kind), populate_existing=True, with_for_update=write
    )
    if not stored:
        raise ApiError(ErrorCode.LAYER_MISSING)
    if stored.source_hash != file.content_hash:
        raise ApiError(ErrorCode.LAYER_CHANGED)
    if version is not None and stored.version != version:
        raise ApiError(ErrorCode.LAYER_CONFLICT)
    # 旧窗口可能直接保存、回滚或开始助手操作。数据库登记指纹不变，磁盘原件仍可能已换。
    path = await source.pdf_path(db, file)
    await asyncio.to_thread(_check_original, path, stored.source_hash)
    return stored


def is_busy(row: PaperLayer) -> bool:
    """过期的操作不再挡住用户。"""
    return bool(row.lease and row.lease_until and row.lease_until > utcnow())


async def ensure_free(db: AsyncSession, file_id: str) -> None:
    """两个模式共用同一个 PDF 的可写权。"""
    busy = await db.scalar(
        select(PaperLayer.kind)
        .where(
            PaperLayer.file_id == file_id,
            PaperLayer.lease.is_not(None),
            PaperLayer.lease_until > utcnow(),
        )
        .limit(1)
    )
    if busy:
        raise ApiError(ErrorCode.LAYER_BUSY)


def checked(data: dict[str, Any] | bytes) -> Content:
    """损坏或高版本副本不被静默转为空文档。"""
    try:
        if isinstance(data, bytes):
            return CONTENT.validate_json(data)
        return CONTENT.validate_python(data)
    except ValidationError as exc:
        raise ApiError(ErrorCode.LAYER_INVALID, "文稿需要更高版本或格式不完整") from exc


def validate(content: Content, kind: str, page_count: int) -> None:
    """核对图层、页码和序列化后的实际体积。"""
    if content.kind != kind:
        raise ApiError(ErrorCode.LAYER_INVALID, "批注和编辑稿不能混用")
    if isinstance(content, Notes):
        pages = [item.page for item in content.items]
    else:
        pages = [block.origin.page for block in content.blocks if block.origin]
    if any(p > page_count for p in pages):
        raise ApiError(ErrorCode.LAYER_INVALID, "引用的页码超出原件")
    data = content.model_dump_json().encode()
    if len(data) > MAX_DOCUMENT_BYTES or rb"\u0000" in data:
        raise ApiError(ErrorCode.LAYER_INVALID, "文稿包含空字节或超过 8 MiB")


def _header(row: PaperLayer | PaperHistory) -> HistoryItem:
    return HistoryItem(
        version=row.version,
        changed_by=cast(CreatedBy, row.changed_by),
        updated_at=schemas.iso(row.updated_at),
    )


def view(row: PaperLayer) -> Snapshot:
    """只返回用户能看的内容，不暴露正在写入的凭据。"""
    return Snapshot(
        file_id=row.file_id,
        version=row.version,
        source_revision=row.source_revision,
        source_hash=row.source_hash,
        page_count=row.page_count,
        content=checked(row.payload),
        updated_at=schemas.iso(row.updated_at),
        changed_by=cast(CreatedBy, row.changed_by),
        busy=is_busy(row),
    )


async def archive(db: AsyncSession, target: Target) -> Snapshot:
    """只取已保存的独立副本。保留当初的出处，不读取当前 PDF，也不创建空图层。"""
    row = await db.scalar(
        select(PaperLayer)
        .join(File, File.id == PaperLayer.file_id)
        .where(
            File.id == target.file_id,
            File.deleted_at.is_(None),
            PaperLayer.kind == target.kind,
        )
        .execution_options(populate_existing=True)
    )
    if row is None:
        await active_file(db, target.file_id)
        raise ApiError(ErrorCode.LAYER_MISSING)
    saved = view(row)
    validate(saved.content, target.kind, saved.page_count)
    return saved


async def open_layer(db: AsyncSession, target: Target) -> Snapshot:
    """首次打开时建立来源快照。并发首开只保留一份，绝不重置已有改动。"""
    file = await active_file(db, target.file_id)
    path = await source.pdf_path(db, file)
    source_hash = await asyncio.to_thread(verified_hash, path, file.content_hash)
    if await db.get(PaperLayer, (target.file_id, target.kind)):
        return view(await layer(db, target))
    rev = file.parse_revision
    db.expunge(file)
    await db.rollback()
    if target.kind == "notes" or (file.status == "failed" and file.error == "无文字层"):
        doc = await asyncio.to_thread(source.page_images, file, path)
    else:
        doc = await source.snapshot(file)
    try:
        content = (
            Notes() if target.kind == "notes" else await asyncio.to_thread(source.from_pdf, doc)
        )
    except ValidationError as exc:
        raise ApiError(ErrorCode.LAYER_INVALID, "文献结构暂时无法转换") from exc
    validate(content, target.kind, doc["page_count"])
    live = await active_file(db, target.file_id, lock=True)
    if (live.content_hash and live.content_hash != source_hash) or live.parse_revision != rev:
        raise ApiError(ErrorCode.LAYER_CHANGED)
    if not live.content_hash:
        live.content_hash = source_hash
    row = PaperLayer(
        file_id=file.id,
        kind=target.kind,
        source_hash=source_hash,
        source_revision=rev,
        version=1,
        changed_by="import",
        page_count=doc["page_count"],
        payload=content.model_dump(mode="json"),
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        row = await layer(db, target)
    return view(row)


async def commit(db: AsyncSession, row: PaperLayer, content: Content, actor: CreatedBy) -> Snapshot:
    """调用者已按文献锁定并核对版本。落盘和历史快照要么一起成功，要么都不写。"""
    validate(content, row.kind, row.page_count)
    fresh = content.model_dump(mode="json")
    if fresh != row.payload:
        old = checked(row.payload)
        compressed = await asyncio.to_thread(zlib.compress, old.model_dump_json().encode(), 2)
        db.add(
            PaperHistory(
                file_id=row.file_id,
                kind=row.kind,
                version=row.version,
                snapshot=compressed,
                changed_by=row.changed_by,
                updated_at=row.updated_at,
            )
        )
        row.version += 1
        row.payload = fresh
        row.changed_by = actor
        row.updated_at = utcnow()
        await db.execute(
            delete(PaperHistory).where(
                PaperHistory.file_id == row.file_id,
                PaperHistory.kind == row.kind,
                PaperHistory.version != 1,
                PaperHistory.version < row.version - HISTORY_LIMIT,
            )
        )
    row.lease = None
    row.lease_until = None
    row.proposal = None
    await db.commit()
    return view(row)


def _stamp(path: Path) -> tuple[int, ...]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=32)
def _verify_stamp(path: Path, expected: str, stamp: tuple[int, ...]) -> None:
    """自动保存只复用同一文件及指纹的成功校验，换文件或原地修改后重新读原件。"""
    verified_hash(path, expected)
    if _stamp(path) != stamp:
        raise ApiError(ErrorCode.LAYER_CHANGED)


def _check_original(path: Path, expected: str) -> None:
    try:
        _verify_stamp(path, expected, _stamp(path))
    except OSError as exc:
        raise ApiError(ErrorCode.FILE_MISSING_ON_DISK) from exc


async def save(db: AsyncSession, target: Target, version: int, content: Content) -> Snapshot:
    """用户手动保存，校验版本并排除同时写入。"""
    row = await layer(db, target, version, write=True)
    await ensure_free(db, row.file_id)
    return await commit(db, row, content, "user")


async def timeline(db: AsyncSession, target: Target) -> list[HistoryItem]:
    """版本列表只取时间和操作者，不读取压缩正文。"""
    row = await layer(db, target)
    query = (
        select(PaperHistory.version, PaperHistory.changed_by, PaperHistory.updated_at)
        .where(PaperHistory.file_id == row.file_id, PaperHistory.kind == row.kind)
        .order_by(PaperHistory.version.desc())
    )
    return [
        _header(row),
        *[
            HistoryItem(version=v, changed_by=cast(CreatedBy, actor), updated_at=schemas.iso(t))
            for v, actor, t in await db.execute(query)
        ],
    ]


async def historical(db: AsyncSession, target: Target, version: int) -> Content:
    """按完整的文件、模式和版本标识取回存档。"""
    old = await db.get(PaperHistory, (target.file_id, target.kind, version))
    if not old:
        raise ApiError(ErrorCode.LAYER_MISSING)
    try:
        return checked(zlib.decompress(old.snapshot))
    except zlib.error as exc:
        raise ApiError(ErrorCode.LAYER_INVALID, "此版本的历史快照损坏，当前稿未修改") from exc


async def restore(db: AsyncSession, target: Target, version: int, selected: int) -> Snapshot:
    """在当前版本上恢复历史内容，避免覆盖其他窗口的新改动。"""
    row = await layer(db, target, version, write=True)
    await ensure_free(db, row.file_id)
    return await commit(db, row, await historical(db, target, selected), "restore")


def as_draft(row: PaperLayer) -> Draft:
    """校验后取出重排稿，防止将标注误当论文内容。"""
    draft = checked(row.payload)
    if not isinstance(draft, Draft):
        raise ApiError(ErrorCode.LAYER_INVALID)
    return draft
