"""只用当前文献原件和指定版本的解析块确认出处。"""

import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import config
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.models import Dir, File, Project
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.parse import load_blocks
from quill_agent.pdf_io import verified_hash

from .types import Evidence, Source


async def active_file(db: AsyncSession, file_id: str) -> File:
    """软删期间禁止读取、创建与批准实验。"""
    file = await db.get(File, file_id, populate_existing=True)
    if file is None or file.deleted_at:
        raise ApiError(ErrorCode.FILE_MISSING)
    return file


def _digest(root: str, folder: str, name: str, expected: str) -> str:
    base = Path(root).resolve()
    path = (base / folder / name).resolve()
    if not path.is_relative_to(base):
        raise ApiError(ErrorCode.EXPERIMENT_STALE)
    return verified_hash(path, expected)


async def _file_hash(db: AsyncSession, file: File) -> str:
    project = await db.get(Project, file.project_id)
    folder = await db.get(Dir, file.dir_id) if file.dir_id else None
    if not project or (file.dir_id and (not folder or folder.project_id != project.id)):
        raise ApiError(ErrorCode.EXPERIMENT_STALE)
    try:
        return await asyncio.to_thread(
            _digest, project.path, folder.name if folder else "", file.name, file.content_hash
        )
    except (OSError, ApiError) as exc:
        raise ApiError(ErrorCode.EXPERIMENT_STALE, "磁盘上的原件已缺失或被修改") from exc


def _locate(doc: BlocksDoc, source: Source) -> Block:
    block = next((b for b in doc["blocks"] if b["id"] == source.block_id), None)
    if not block:
        raise ApiError(ErrorCode.EXPERIMENT_STALE)
    text = block["text"] or block["markup"] or "\n".join(line["text"] for line in block["lines"])
    if not source.quote.strip() or source.quote not in text:
        raise ApiError(ErrorCode.EXPERIMENT_INVALID, "选文必须是该段中的连续原文")
    return block


def _load(file_id: str, source: Source) -> tuple[BlocksDoc, Block]:
    try:
        doc = load_blocks(config.DERIVED_DIR / file_id)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ApiError(ErrorCode.EXPERIMENT_STALE) from exc
    if doc["file_id"] != file_id or doc["parse_revision"] != source.revision:
        raise ApiError(ErrorCode.EXPERIMENT_STALE)
    return doc, _locate(doc, source)


async def evidence(db: AsyncSession, file_id: str, source: Source) -> Evidence:
    """以服务器重读结果为准，文件名、章节路径和位置不能由模型或客户端代填。"""
    file = await active_file(db, file_id)
    if file.status != "ready" or source.revision != file.parse_revision:
        raise ApiError(ErrorCode.EXPERIMENT_STALE)
    doc, block = await asyncio.to_thread(_load, file_id, source)
    location = (
        f"第 {block['reading_order'] + 1} 段"
        if doc["engine"] == "markdown"
        else f"第 {block['page']} 页"
    )
    return Evidence(
        revision=source.revision,
        block_id=source.block_id,
        quote=source.quote,
        file_id=file.id,
        file_name=file.name,
        file_hash=await _file_hash(db, file),
        location=location,
        section=" / ".join(block["section_path"])[:800],
        engine=doc["engine"],
    )


async def verify(db: AsyncSession, source: Evidence) -> None:
    """批准前重新读取原件和解析产物。仅路径变化不影响内容相同的原件。"""
    current = await evidence(db, source.file_id, source)
    if current.file_hash != source.file_hash or current.engine != source.engine:
        raise ApiError(ErrorCode.EXPERIMENT_STALE)
