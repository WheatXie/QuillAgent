"""PgHybridRetriever：双库混合检索器（向量 + BM25 + 加权 RRF + Rerank + 学术软加权）。

设计要点：
- 入库时调用 reading_doc + chunking 切块，先删旧分块再批量写父/子块；仅对 is_parent=False
  的可检索子块算向量，PostgreSQL 下额外以原生 CAST(:vec AS vector) 写入 vector(1024) 列；
- 检索严格按 project_id（与可选 file_ids）隔离并排除软删文件；PG 向量检索前在同事务执行
  SET LOCAL hnsw.iterative_scan = relaxed_order 防止过滤召回断崖，SQLite 降级纯 Python 余弦；
- 学术公式/表格意图仅做轻微软加权，禁止硬过滤；最终按固定 Token 预算截断并对方案 D 父块去重展开。
"""

import asyncio
import json
import logging
import math
import re
import time
from bisect import bisect_right
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

from sqlalchemy import Select, delete, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.blocks import BlocksDoc
from quill_agent.chunking import PARENT_TARGET_CHARS, ChunkSet, Strategy, chunk_reading_doc
from quill_agent.db.models import ChunkEmbeddingRow, ChunkRow, utcnow
from quill_agent.db.models import File as FileRow
from quill_agent.model_providers.client import ProviderError
from quill_agent.model_providers.embeddings import embed_texts
from quill_agent.model_providers.reranker import RerankItem, rerank_documents
from quill_agent.model_providers.settings import RetrievalSettings, load_retrieval_settings
from quill_agent.reading_doc import ReadingDoc, SourceLocator, build_reading_doc
from quill_agent.retrieval.bm25 import bm25_rank, detect_academic_intent, estimate_tokens
from quill_agent.retrieval.protocol import (
    IndexSummary,
    RetrievalMode,
    RetrievedChunk,
    SearchRequest,
    SearchResult,
)

logger = logging.getLogger(__name__)

EmbedFn = Callable[[Sequence[str]], Awaitable[list[list[float]]]]
RerankFn = Callable[[str, Sequence[str], int], Awaitable[Sequence[RerankItem]]]

SOFT_BOOST_FACTOR = 1.08
SOFT_BOOST_DELTA = 0.08
SOFT_BOOST_EPSILON = 1e-6
BLOCK_TYPE_DOMINANCE_RATIO = 0.4
DEFAULT_INJECTED_MODEL_ID = "injected-embedding"

PG_ITERATIVE_SCAN_SQL = "SET LOCAL hnsw.iterative_scan = relaxed_order"
PG_UPDATE_EMBEDDING_SQL = (
    "UPDATE chunk_embeddings SET embedding = CAST(:vec AS vector) WHERE chunk_id = :cid"
)

_TABLE_SEP_RE = re.compile(r"^\s*\|(?:\s*:?-{1,}:?\s*\|)+\s*$", re.MULTILINE)
_MIN_PIPE_ROW_LEN = 2


@dataclass(frozen=True, slots=True)
class _ScoredCandidate:
    """内部排序候选：记录 chunk_id、综合得分与是否经过重排。"""

    chunk_id: str
    score: float
    reranked: bool = False


@dataclass(frozen=True, slots=True)
class _RankingContext:
    """将排序结果物化为 RetrievedChunk 所需的查表上下文。"""

    chunk_by_id: dict[str, ChunkRow]
    parent_by_id: dict[str, ChunkRow]
    bm25_ranks: dict[str, int]
    vec_ranks: dict[str, int]
    rerank_scores: dict[str, float]


@dataclass(frozen=True, slots=True)
class _IndexWriteSpec:
    """入库写表所需的文档元信息、切块产物与向量载荷。"""

    project_id: str
    file_id: str
    parse_revision: int
    strategy: Strategy
    reading_doc: ReadingDoc
    chunk_set: ChunkSet
    vectors: Sequence[list[float]]
    model_id: str


def format_pg_vector(vector: Sequence[float]) -> str:
    """将浮点向量格式化为 pgvector 文本字面量（如 `[0.1,0.2,...]`）。"""
    values: list[float] = []
    for entry in vector:
        val = float(entry)
        if not math.isfinite(val):
            raise ValueError("向量包含非法非有限浮点值")
        values.append(val)
    return json.dumps(values, separators=(",", ":"))


def build_pg_vector_search_sql(*, filter_file_ids: bool) -> str:
    """构造 PostgreSQL pgvector 余弦近邻查询 SQL，支持按 file_ids 白名单过滤。"""
    file_filter = " AND c.file_id = ANY(:fids)" if filter_file_ids else ""
    return (
        "SELECT ce.chunk_id, 1 - (ce.embedding <=> CAST(:qvec AS vector)) AS score "
        "FROM chunk_embeddings ce "
        "JOIN chunks c ON c.id = ce.chunk_id "
        "JOIN files f ON f.id = c.file_id "
        "WHERE ce.project_id = :pid AND c.project_id = :pid AND f.project_id = :pid "
        "AND ce.model_id = :model AND ce.dimensions = :dims "
        "AND c.is_parent = FALSE "
        "AND f.deleted_at IS NULL AND c.parse_revision = f.parse_revision "
        f"AND ce.embedding IS NOT NULL{file_filter} "
        "ORDER BY ce.embedding <=> CAST(:qvec AS vector), ce.chunk_id ASC "
        "LIMIT :lim"
    )


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """计算两条同维向量的余弦相似度，零向量或维度不一致时返回 0.0。"""
    if not left or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if norm_left == 0.0 or norm_right == 0.0:
        return 0.0
    return dot / (norm_left * norm_right)


def infer_block_type(reading_doc: ReadingDoc, start: int, end: int, content: str) -> str:
    """按区间重叠 span 与内容特征推断分块主类型（formula / table / prose）。"""
    weights = _span_type_weights(reading_doc, start, end)
    total = sum(weights.values())
    if total > 0:
        formula_ratio = weights["formula"] / total
        table_ratio = weights["table"] / total
        if formula_ratio >= BLOCK_TYPE_DOMINANCE_RATIO and formula_ratio >= table_ratio:
            return "formula"
        if table_ratio >= BLOCK_TYPE_DOMINANCE_RATIO:
            return "table"

    stripped = content.strip()
    if stripped.startswith("$$") and stripped.endswith("$$"):
        return "formula"
    if _looks_like_markdown_table(stripped):
        return "table"
    return "prose"


class IndexSupersededError(Exception):
    """构建新向量期间文献已换版或被移除，当前结果应丢弃。"""


class PgHybridRetriever:
    """跨文献双模混合检索器，实现极薄 Retriever 协议。"""

    def __init__(
        self,
        *,
        embed_fn: EmbedFn | None = None,
        rerank_fn: RerankFn | None = None,
        embedding_model_id: str | None = None,
        settings_loader: Callable[[], RetrievalSettings] = load_retrieval_settings,
    ) -> None:
        """支持注入自定义 embed_fn / rerank_fn 以便离线测试与评测，默认读本机模型设置。"""
        self._embed_fn = embed_fn
        self._rerank_fn = rerank_fn
        self._embedding_model_id = embedding_model_id
        self._settings_loader = settings_loader

    async def index_document(  # noqa: PLR0913 入库协议固定接收会话、文档元信息与切块参数
        self,
        db: AsyncSession,
        *,
        project_id: str,
        file_id: str,
        blocks_doc: BlocksDoc,
        file_hash: str,
        doc_title: str = "",
        strategy: Strategy = "D",
        parent_target_chars: int = PARENT_TARGET_CHARS,
        publish_current: bool = False,
    ) -> IndexSummary:
        """切块并落库父子分块与子块向量，自动覆盖同 file_id 旧数据。"""
        reading_doc = build_reading_doc(blocks_doc, file_hash=file_hash)
        chunk_set = chunk_reading_doc(
            reading_doc,
            strategy=strategy,
            doc_title=doc_title,
            parent_target_chars=parent_target_chars,
        )
        parse_revision = int(blocks_doc.get("parse_revision", 1))
        vectors, model_id = await self._embed_chunks(chunk_set)
        spec = _IndexWriteSpec(
            project_id=project_id,
            file_id=file_id,
            parse_revision=parse_revision,
            strategy=strategy,
            reading_doc=reading_doc,
            chunk_set=chunk_set,
            vectors=vectors,
            model_id=model_id,
        )
        if publish_current:
            # 等待模型时不锁表。拿到结果后将版本核验、状态发布和替换分块放在同一事务。
            accepted = await db.scalar(
                update(FileRow)
                .where(
                    FileRow.id == file_id,
                    FileRow.project_id == project_id,
                    FileRow.parse_revision == parse_revision,
                    FileRow.deleted_at.is_(None),
                    FileRow.index_status == "indexing",
                )
                .values(index_status="ready", updated_at=utcnow())
                .returning(FileRow.id)
            )
            if accepted is None:
                raise IndexSupersededError(file_id)
        await _replace_file_chunks(db, spec)
        await db.commit()

        return IndexSummary(
            file_id=file_id,
            parse_revision=parse_revision,
            strategy=strategy,
            chunk_count=len(chunk_set.chunks),
            parent_count=len(chunk_set.parents),
            embedded_count=len(vectors),
            model_id=model_id,
        )

    async def delete_document(self, db: AsyncSession, *, file_id: str) -> int:
        """删除该文献的全部切块（外键级联自动清向量），返回删除的切块数。"""
        result = cast(
            CursorResult[Any],
            await db.execute(delete(ChunkRow).where(ChunkRow.file_id == file_id)),
        )
        await db.commit()
        return int(result.rowcount or 0)

    async def search(self, db: AsyncSession, request: SearchRequest) -> SearchResult:
        """执行项目隔离的双路召回、加权 RRF、可选 Rerank、学术软加权与预算父子展开。"""
        started = time.perf_counter()
        file_ids = tuple(dict.fromkeys(request.file_ids)) if request.file_ids is not None else None
        if not request.query.strip() or request.expanded_top_k <= 0 or file_ids == ():
            return _empty_result(request.mode, started)

        # 先取关键词必需的两列。未入围的块无需解码整段原文、定位 JSON 和章节路径。
        active = _active_children(request.project_id, file_ids)
        bm25_hits: list[tuple[str, float]] = []
        if request.mode != "vector":
            texts = await db.execute(active.with_only_columns(ChunkRow.id, ChunkRow.search_text))
            documents = [(cid, text) for cid, text in texts]
            if not documents:
                return _empty_result(request.mode, started)
            bm25_hits = await asyncio.to_thread(
                bm25_rank, documents, request.query, top_k=request.expanded_top_k
            )
        elif not await has_searchable_chunks(db, request.project_id, file_ids):
            return _empty_result(request.mode, started)

        vec_hits, vector_ran = await self._run_vector_branch(db, request, file_ids)
        fused, mode_used = _fuse_branches(request, bm25_hits, vec_hits, vector_ran=vector_ran)
        if not fused:
            return _empty_result(mode_used, started)
        rows = await db.scalars(active.where(ChunkRow.id.in_([c.chunk_id for c in fused])))
        chunk_by_id = {row.id: row for row in rows}
        # 调用向量服务期间可能发生删除或换版，旧结果不能越过第二次范围过滤。
        fused = [c for c in fused if c.chunk_id in chunk_by_id]
        ranked, rerank_scores, mode_used = await self._maybe_rerank(
            request, fused, chunk_by_id, mode_used
        )
        ranked = _apply_academic_soft_boost(request.query, ranked, chunk_by_id)

        if request.mode == "rrf_rerank":
            # 重排期间可能换版或删除。只读仍可见的候选编号，不再搬运正文。
            live_ids = set(
                await db.scalars(
                    active.with_only_columns(ChunkRow.id).where(ChunkRow.id.in_(chunk_by_id.keys()))
                )
            )
            ranked = [entry for entry in ranked if entry.chunk_id in live_ids]
        parent_by_id = await _load_parents(db, ranked, chunk_by_id)
        ctx = _RankingContext(
            chunk_by_id=chunk_by_id,
            parent_by_id=parent_by_id,
            bm25_ranks={cid: rank for rank, (cid, _) in enumerate(bm25_hits, start=1)},
            vec_ranks={cid: rank for rank, (cid, _) in enumerate(vec_hits, start=1)},
            rerank_scores=rerank_scores,
        )
        candidates = _materialize_candidates(ranked, ctx)
        hits, used_tokens = _truncate_to_budget(candidates, request.token_budget)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return SearchResult(
            hits=hits,
            candidates=candidates,
            used_tokens=used_tokens,
            mode_used=mode_used,
            latency_ms=elapsed_ms,
        )

    async def _embed_chunks(self, chunk_set: ChunkSet) -> tuple[list[list[float]], str]:
        """仅对可检索子块调用 Embedding；未配置时返回空列表且不报错。"""
        if not chunk_set.chunks:
            return [], self._configured_model_id()
        texts = [chunk.search_text for chunk in chunk_set.chunks]
        return await self._embed_if_available(texts)

    async def _embed_if_available(self, texts: Sequence[str]) -> tuple[list[list[float]], str]:
        """若已注入或已配置向量模型则生成向量，否则返回空列表。"""
        if self._embed_fn is not None:
            model_id = self._embedding_model_id or DEFAULT_INJECTED_MODEL_ID
            return await self._embed_fn(texts), model_id
        settings = self._settings_loader().embedding
        if not settings.configured:
            return [], ""
        vectors = await embed_texts(settings, texts)
        return vectors, settings.model

    def _configured_model_id(self) -> str:
        """返回当前有效向量模型名；未配置时返回空串。"""
        if self._embed_fn is not None:
            return self._embedding_model_id or DEFAULT_INJECTED_MODEL_ID
        settings = self._settings_loader().embedding
        return settings.model if settings.configured else ""

    async def _run_vector_branch(
        self,
        db: AsyncSession,
        request: SearchRequest,
        file_ids: tuple[str, ...] | None,
    ) -> tuple[list[tuple[str, float]], bool]:
        """按需执行向量检索路，自动区分 PostgreSQL pgvector 与 SQLite 余弦。"""
        if request.mode == "bm25":
            return [], False
        try:
            vectors, model_id = await self._embed_if_available([request.query])
        except ProviderError as error:
            if request.mode == "vector":
                raise
            logger.warning("向量服务不可用，保留关键词检索 (%s)", type(error).__name__)
            return [], False
        if not vectors:
            return [], False
        query_vector = vectors[0]
        if _is_postgresql(db):
            hits = await _search_vector_pg(db, request, file_ids, query_vector, model_id)
        else:
            hits = await _search_vector_sqlite(db, request, file_ids, query_vector, model_id)
        return hits, True

    async def _maybe_rerank(
        self,
        request: SearchRequest,
        fused: list[_ScoredCandidate],
        chunk_by_id: dict[str, ChunkRow],
        mode_used: RetrievalMode,
    ) -> tuple[list[_ScoredCandidate], dict[str, float], RetrievalMode]:
        """当模式为 rrf_rerank 且重排器可用时，对头部候选做跨编码重排。"""
        if request.mode != "rrf_rerank" or not fused or request.rerank_top_n <= 0:
            return fused, {}, mode_used

        head = fused[: request.rerank_top_n]
        tail = fused[request.rerank_top_n :]
        docs = [chunk_by_id[item.chunk_id].search_text for item in head]
        try:
            reranked_items = await self._rerank_if_available(request.query, docs, len(head))
        except ProviderError as error:
            logger.warning("重排服务不可用，保留召回顺序 (%s)", type(error).__name__)
            return fused, {}, mode_used
        if not reranked_items:
            return fused, {}, mode_used

        scores_by_id: dict[str, float] = {}
        ordered_head: list[_ScoredCandidate] = []
        seen: set[int] = set()
        for entry in reranked_items:
            if (
                entry.index in seen
                or not (0 <= entry.index < len(head))
                or not math.isfinite(entry.score)
            ):
                continue
            seen.add(entry.index)
            cid = head[entry.index].chunk_id
            scores_by_id[cid] = entry.score
            ordered_head.append(_ScoredCandidate(chunk_id=cid, score=entry.score, reranked=True))
        ordered_head.sort(key=lambda item: (-item.score, item.chunk_id))
        if not ordered_head:
            return fused, {}, mode_used
        # 部分服务只回前几条。未评分的候选仍可按原有顺序补入预算。
        remainder = [item for i, item in enumerate(head) if i not in seen]
        return [*ordered_head, *remainder, *tail], scores_by_id, "rrf_rerank"

    async def _rerank_if_available(
        self,
        query: str,
        docs: Sequence[str],
        top_n: int,
    ) -> Sequence[RerankItem] | None:
        """已注入或已开启重排器时执行重排，否则返回 None 表示跳过。"""
        if self._rerank_fn is not None:
            return await self._rerank_fn(query, docs, top_n)
        settings = self._settings_loader().reranker
        if not settings.configured:
            return None
        return await rerank_documents(settings, query, docs, top_n=top_n)


def _is_postgresql(db: AsyncSession) -> bool:
    """判断当前异步会话底层方言是否为 PostgreSQL。"""
    bind = db.bind if db.bind is not None else db.get_bind()
    return bind.dialect.name == "postgresql"


def _empty_result(mode: RetrievalMode, started: float) -> SearchResult:
    """构造空检索结果并结算耗时。"""
    return SearchResult(
        hits=[],
        candidates=[],
        used_tokens=0,
        mode_used=mode,
        latency_ms=(time.perf_counter() - started) * 1000.0,
    )


def _span_type_weights(reading_doc: ReadingDoc, start: int, end: int) -> dict[str, int]:
    """统计 [start, end) 区间内与公式、表格、正文 span 的字符重叠长度。"""
    weights = {"formula": 0, "table": 0, "prose": 0}
    spans = reading_doc.index.spans
    if not spans or end <= start:
        return weights
    idx = bisect_right(reading_doc.index.max_end, start)
    while idx < len(spans):
        span = spans[idx]
        if span.start >= end:
            break
        overlap_len = min(span.end, end) - max(span.start, start)
        if overlap_len > 0:
            bucket = span.block_type if span.block_type in ("formula", "table") else "prose"
            weights[bucket] += overlap_len
        idx += 1
    return weights


def _looks_like_markdown_table(stripped: str) -> bool:
    """启发式判断片段是否为 Markdown 管道表格或其续表行。"""
    if not stripped:
        return False
    if _TABLE_SEP_RE.search(stripped):
        return True
    lines = [line.strip() for line in stripped.splitlines() if line.strip()]
    return bool(lines) and all(
        len(line) >= _MIN_PIPE_ROW_LEN and line.startswith("|") and "|" in line[1:]
        for line in lines
    )


async def _replace_file_chunks(db: AsyncSession, spec: _IndexWriteSpec) -> None:
    """在当前事务中原子替换指定文件的父子切块与向量记录。"""
    await db.execute(delete(ChunkRow).where(ChunkRow.file_id == spec.file_id))
    await db.flush()

    parent_rows = [
        ChunkRow(
            id=parent.parent_id,
            project_id=spec.project_id,
            file_id=spec.file_id,
            parse_revision=spec.parse_revision,
            strategy=spec.strategy,
            is_parent=True,
            parent_id=None,
            start_offset=parent.start,
            end_offset=parent.end,
            content=parent.content,
            search_text=parent.content,
            section_path_json=list(parent.section_path),
            block_type=infer_block_type(spec.reading_doc, parent.start, parent.end, parent.content),
            source_locators_json=[dict(loc) for loc in parent.source_locators],
        )
        for parent in spec.chunk_set.parents.values()
    ]
    child_rows = [
        ChunkRow(
            id=chunk.chunk_id,
            project_id=spec.project_id,
            file_id=spec.file_id,
            parse_revision=spec.parse_revision,
            strategy=spec.strategy,
            is_parent=False,
            parent_id=chunk.parent_id,
            start_offset=chunk.start,
            end_offset=chunk.end,
            content=chunk.content,
            search_text=chunk.search_text,
            section_path_json=list(chunk.section_path),
            block_type=infer_block_type(spec.reading_doc, chunk.start, chunk.end, chunk.content),
            source_locators_json=[dict(loc) for loc in chunk.source_locators],
        )
        for chunk in spec.chunk_set.chunks
    ]
    db.add_all(parent_rows)
    db.add_all(child_rows)
    await db.flush()

    if not spec.vectors:
        return

    emb_rows = [
        ChunkEmbeddingRow(
            chunk_id=chunk.chunk_id,
            project_id=spec.project_id,
            file_id=spec.file_id,
            model_id=spec.model_id,
            dimensions=len(vec),
            embedding_json=json.dumps(vec, separators=(",", ":")),
        )
        for chunk, vec in zip(spec.chunk_set.chunks, spec.vectors, strict=True)
    ]
    db.add_all(emb_rows)
    await db.flush()

    if _is_postgresql(db):
        await db.execute(
            text(PG_UPDATE_EMBEDDING_SQL),
            [
                {"vec": format_pg_vector(vec), "cid": chunk.chunk_id}
                for chunk, vec in zip(spec.chunk_set.chunks, spec.vectors, strict=True)
            ],
        )


def _active_children(project_id: str, file_ids: Sequence[str] | None) -> Select[ChunkRow]:
    """查询指定项目下未软删文件的全部可检索子块（is_parent=False）。"""
    stmt = (
        select(ChunkRow)
        .join(FileRow, FileRow.id == ChunkRow.file_id)
        .where(
            ChunkRow.project_id == project_id,
            FileRow.project_id == project_id,
            ChunkRow.is_parent.is_(False),
            FileRow.deleted_at.is_(None),
            ChunkRow.parse_revision == FileRow.parse_revision,
        )
    )
    if file_ids is not None:
        stmt = stmt.where(ChunkRow.file_id.in_(file_ids))
    return stmt


async def has_searchable_chunks(
    db: AsyncSession, project_id: str, file_ids: Sequence[str] | None = None
) -> bool:
    """单篇、项目与 Agent 共用相同的范围、软删及版本过滤。"""
    stmt = _active_children(project_id, file_ids).with_only_columns(ChunkRow.id).limit(1)
    return await db.scalar(stmt) is not None


async def _search_vector_pg(
    db: AsyncSession,
    request: SearchRequest,
    file_ids: tuple[str, ...] | None,
    query_vector: Sequence[float],
    model_id: str,
) -> list[tuple[str, float]]:
    """PostgreSQL 原生 pgvector 余弦检索，同事务开启 hnsw.iterative_scan=relaxed_order。"""
    await db.execute(text(PG_ITERATIVE_SCAN_SQL))
    stmt = text(build_pg_vector_search_sql(filter_file_ids=file_ids is not None))
    params: dict[str, object] = {
        "qvec": format_pg_vector(query_vector),
        "model": model_id,
        "dims": len(query_vector),
        "pid": request.project_id,
        "lim": request.expanded_top_k,
    }
    if file_ids is not None:
        params["fids"] = list(file_ids)
    rows = (await db.execute(stmt, params)).all()
    return [(str(row[0]), float(row[1])) for row in rows]


async def _search_vector_sqlite(
    db: AsyncSession,
    request: SearchRequest,
    file_ids: tuple[str, ...] | None,
    query_vector: Sequence[float],
    model_id: str,
) -> list[tuple[str, float]]:
    """SQLite / 降级路径：读 embedding_json 做纯 Python 余弦排序并确定性破平。"""
    stmt = (
        select(ChunkEmbeddingRow.chunk_id, ChunkEmbeddingRow.embedding_json)
        .join(ChunkRow, ChunkRow.id == ChunkEmbeddingRow.chunk_id)
        .join(FileRow, FileRow.id == ChunkRow.file_id)
        .where(
            ChunkEmbeddingRow.project_id == request.project_id,
            ChunkRow.project_id == request.project_id,
            FileRow.project_id == request.project_id,
            ChunkEmbeddingRow.model_id == model_id,
            ChunkEmbeddingRow.dimensions == len(query_vector),
            ChunkRow.is_parent.is_(False),
            FileRow.deleted_at.is_(None),
            ChunkRow.parse_revision == FileRow.parse_revision,
        )
    )
    if file_ids is not None:
        stmt = stmt.where(ChunkRow.file_id.in_(file_ids))
    rows = (await db.execute(stmt)).all()

    scored: list[tuple[str, float]] = []
    for raw_cid, raw_json in rows:
        cid = str(raw_cid)
        vec = _parse_embedding_json(raw_json)
        if len(vec) == len(query_vector) and all(math.isfinite(v) for v in vec):
            scored.append((cid, cosine_similarity(query_vector, vec)))
    scored.sort(key=lambda item: (-item[1], item[0]))
    return scored[: request.expanded_top_k]


def _parse_embedding_json(raw_json: object) -> list[float]:
    """安全反序列化 embedding_json 浮点数组，损坏数据时返回空列表。"""
    if not isinstance(raw_json, str) or not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [
        float(val) for val in parsed if isinstance(val, int | float) and not isinstance(val, bool)
    ]


def _fuse_branches(
    request: SearchRequest,
    bm25_hits: Sequence[tuple[str, float]],
    vec_hits: Sequence[tuple[str, float]],
    *,
    vector_ran: bool,
) -> tuple[list[_ScoredCandidate], RetrievalMode]:
    """按检索模式输出单路或加权 RRF 融合后的候选列表与实际生效模式。"""
    if request.mode == "bm25":
        return [_ScoredCandidate(cid, score) for cid, score in bm25_hits], "bm25"
    if request.mode == "vector":
        return [_ScoredCandidate(cid, score) for cid, score in vec_hits], "vector"
    if not vector_ran or not vec_hits:
        return [_ScoredCandidate(cid, score) for cid, score in bm25_hits], "bm25"

    bm25_ranks = {cid: rank for rank, (cid, _) in enumerate(bm25_hits, start=1)}
    vec_ranks = {cid: rank for rank, (cid, _) in enumerate(vec_hits, start=1)}
    all_ids = set(bm25_ranks) | set(vec_ranks)

    fused: list[_ScoredCandidate] = []
    for cid in all_ids:
        score = 0.0
        if cid in vec_ranks:
            score += request.w_vec / (request.rrf_k + vec_ranks[cid])
        if cid in bm25_ranks:
            score += request.w_bm25 / (request.rrf_k + bm25_ranks[cid])
        fused.append(_ScoredCandidate(chunk_id=cid, score=score))
    fused.sort(key=lambda item: (-item.score, item.chunk_id))
    return fused, "rrf"


def _boost_score(score: float) -> float:
    """正向放大得分：正分乘以 1.08，零或负分（如重排 logit）向上平移同比例增量。"""
    if score > 0.0:
        return score * SOFT_BOOST_FACTOR
    return score + abs(score) * SOFT_BOOST_DELTA + SOFT_BOOST_EPSILON


def _apply_academic_soft_boost(
    query: str,
    candidates: Sequence[_ScoredCandidate],
    chunk_by_id: dict[str, ChunkRow],
) -> list[_ScoredCandidate]:
    """对命中公式/表格意图的对应 block_type 做轻微软加权，绝不丢弃其他块。"""
    intents = detect_academic_intent(query)
    if not intents or not candidates:
        return list(candidates)

    boosted = [
        _ScoredCandidate(
            chunk_id=item.chunk_id,
            score=_boost_score(item.score)
            if chunk_by_id[item.chunk_id].block_type in intents
            else item.score,
            reranked=item.reranked,
        )
        for item in candidates
    ]
    # 保持已重排头部始终位于未重排尾部之前，避免不同量纲分值倒挂
    boosted.sort(key=lambda item: (0 if item.reranked else 1, -item.score, item.chunk_id))
    return boosted


async def _load_parents(
    db: AsyncSession,
    ranked: Sequence[_ScoredCandidate],
    chunk_by_id: dict[str, ChunkRow],
) -> dict[str, ChunkRow]:
    """批量回查方案 D 命中子块关联的全部父块。"""
    parent_ids = {
        row.parent_id
        for item in ranked
        if (row := chunk_by_id[item.chunk_id]).parent_id is not None
    }
    if not parent_ids:
        return {}
    stmt = select(ChunkRow).where(ChunkRow.id.in_(parent_ids), ChunkRow.is_parent.is_(True))
    parents = (await db.scalars(stmt)).all()
    return {parent.id: parent for parent in parents}


def _materialize_candidates(
    ranked: Sequence[_ScoredCandidate],
    ctx: _RankingContext,
) -> list[RetrievedChunk]:
    """将排好序的候选物化为 RetrievedChunk，保留 1-based 原榜位次与父块上下文。"""
    out: list[RetrievedChunk] = []
    for rank, item in enumerate(ranked, start=1):
        row = ctx.chunk_by_id[item.chunk_id]
        parent = ctx.parent_by_id.get(row.parent_id) if row.parent_id is not None else None
        context_text = parent.content if parent is not None else row.content
        locators = cast(list[SourceLocator], [dict(loc) for loc in row.source_locators_json])
        out.append(
            RetrievedChunk(
                chunk_id=row.id,
                file_id=row.file_id,
                parse_revision=row.parse_revision,
                strategy=row.strategy,
                parent_id=row.parent_id,
                content=row.content,
                context_text=context_text,
                section_path=tuple(str(part) for part in row.section_path_json),
                block_type=row.block_type,
                source_locators=locators,
                score=item.score,
                bm25_rank=ctx.bm25_ranks.get(row.id),
                vector_rank=ctx.vec_ranks.get(row.id),
                rerank_score=ctx.rerank_scores.get(row.id),
                original_rank=rank,
            )
        )
    return out


def _merge_locators(
    existing: Sequence[SourceLocator],
    incoming: Sequence[SourceLocator],
) -> list[SourceLocator]:
    """按内容去重并保序合并同父块多子块的精确物理定位。"""
    merged = list(existing)
    seen = {json.dumps(loc, sort_keys=True, ensure_ascii=False) for loc in existing}
    for loc in incoming:
        key = json.dumps(loc, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            merged.append(loc)
    return merged


def _truncate_to_budget(
    candidates: Sequence[RetrievedChunk],
    token_budget: int,
) -> tuple[list[RetrievedChunk], int]:
    """按固定 Token 预算截断上下文：首条保底保留，方案 D 同父块去重不重复计费。"""
    hits: list[RetrievedChunk] = []
    parent_slots: dict[tuple[str, str], int] = {}
    used_tokens = 0

    for cand in candidates:
        parent_key = (cand.file_id, cand.parent_id) if cand.parent_id is not None else None
        if parent_key is not None and parent_key in parent_slots:
            slot = parent_slots[parent_key]
            prev = hits[slot]
            hits[slot] = replace(
                prev,
                source_locators=_merge_locators(prev.source_locators, cand.source_locators),
            )
            continue

        item_tokens = estimate_tokens(cand.context_text)
        if hits and used_tokens + item_tokens > token_budget:
            # 当前段落放不下时，后续短段和已入选同父块的定位仍可能有用。
            continue

        if parent_key is not None:
            parent_slots[parent_key] = len(hits)
        hits.append(cand)
        used_tokens += item_tokens

    return hits, used_tokens
