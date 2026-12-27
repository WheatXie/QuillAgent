"""项目只有部分文件建好索引时，给有可读正文的其余文件一次关键词检索机会。"""

import asyncio
import logging
from dataclasses import replace
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.agent.retrieval import retrieve
from quill_agent.db.models import ChunkRow, File
from quill_agent.parse import load_blocks
from quill_agent.retrieval.bm25 import estimate_tokens
from quill_agent.retrieval.protocol import RetrievedChunk, SearchRequest, SearchResult

logger = logging.getLogger(__name__)


def _lookup(path: Path, file: File, query: str) -> RetrievedChunk | None:
    """不将原始块写入索引。每份缺索引的文献仅提名首条命中。"""
    try:
        doc = load_blocks(path / file.id)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if doc["parse_revision"] != file.parse_revision or doc["file_id"] != file.id:
        return None
    found = retrieve(doc["blocks"], query, top_k=1)
    if not found.candidates:
        return None
    hit = found.candidates[0]
    block = hit.block
    lines = block["lines"]
    text = block["text"] or " ".join(line["text"] for line in lines)
    if not text.strip():
        return None
    return RetrievedChunk(
        chunk_id=f"fallback:{file.id}:{block['id']}",
        file_id=file.id,
        parse_revision=file.parse_revision,
        strategy="fallback",
        parent_id=None,
        content=text,
        context_text=text,
        section_path=tuple(block["section_path"]),
        block_type=block["type"],
        source_locators=[
            {
                "file_id": file.id,
                "file_hash": file.content_hash or "",
                "block_id": block["id"],
                "page": block["page"],
                "parse_revision": file.parse_revision,
                "quote": text,
                "line_start": 0 if lines else None,
                "line_end": len(lines) - 1 if lines else None,
            }
        ],
        score=hit.score,
        bm25_rank=1,
        vector_rank=None,
        rerank_score=None,
        original_rank=1,
    )


async def supplement(
    db: AsyncSession, request: SearchRequest, result: SearchResult, directory: Path
) -> SearchResult:
    """只查混合范围。保留已建索引的第一条，按原 token 预算接入缺口中的命中。"""
    if request.file_ids is not None and len(request.file_ids) <= 1:
        return result
    indexed = (
        select(ChunkRow.id)
        .where(
            ChunkRow.project_id == request.project_id,
            ChunkRow.file_id == File.id,
            ChunkRow.parse_revision == File.parse_revision,
            ChunkRow.is_parent.is_(False),
        )
        .exists()
    )
    scope = select(File).where(
        File.project_id == request.project_id,
        File.deleted_at.is_(None),
        File.status.in_(("ready", "enriching")),
        ~indexed,
    )
    if request.file_ids is not None:
        scope = scope.where(File.id.in_(request.file_ids))
    gaps = (await db.scalars(scope)).all()
    if not gaps:
        return result
    extra: list[RetrievedChunk] = []
    for file in gaps:
        match = await asyncio.to_thread(_lookup, directory, file, request.query)
        if match:
            extra.append(match)
    if not extra:
        return result
    return _interleave(request, result, extra, len(gaps))


def _interleave(
    request: SearchRequest, result: SearchResult, extra: list[RetrievedChunk], missing: int
) -> SearchResult:
    extra.sort(key=lambda item: (-item.score, item.file_id))
    # 两种分数不在同一量尺上。交错取候选，超预算时跳过过长段落。
    hits: list[RetrievedChunk] = []
    used = 0
    for i in range(max(len(result.hits), len(extra))):
        for lane in (result.hits, extra):
            if i >= len(lane):
                continue
            item = lane[i]
            cost = estimate_tokens(item.context_text)
            if hits and used + cost > request.token_budget:
                continue
            hits.append(item)
            used += cost
    logger.info(
        "partial_index missing=%d matching=%d included=%d",
        missing,
        len(extra),
        sum(h.strategy == "fallback" for h in hits),
    )
    return replace(result, hits=hits, candidates=[*result.candidates, *extra], used_tokens=used)
