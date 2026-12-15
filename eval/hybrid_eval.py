"""阶段 2 跨文献混合检索四档消融评测管线、持久化磁盘缓存与问答质检外骨骼。

基于真实 ``PgHybridRetriever``（支持 PostgreSQL 17 + pgvector 或临时 SQLite 全量 Alembic 迁移），
在固定 Token 预算（默认 1500 tokens）下复用阶段 1 ``eval/chunking_eval.py`` 全部指标与 4 桶
确定性 Badcase 归因口径，对选定切块策略（默认 C 与调优后的 D，``parent_target_chars=1000``）
依次运行四档消融：

    bm25 -> vector -> rrf -> rrf_rerank

内置 Embedding / Rerank 磁盘缓存（原子写盘）以支持零重复 API 费用复跑，并提供确定性引用校验器
``verify_citations`` 与可选端到端问答质检（``--with-qa``）。

跑法示例：
    uv run --project backend python eval/hybrid_eval.py
    uv run --project backend python eval/hybrid_eval.py --strategies C,D --with-qa
    uv run --project backend python eval/hybrid_eval.py --database-url postgresql+asyncpg://...
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Literal, cast
from uuid import uuid4

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"
_BACKEND_SRC = BACKEND_DIR / "src"
for _path in (EVAL_DIR, _BACKEND_SRC):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from chunking_eval import (  # noqa: E402 引导 eval 目录路径后导入阶段 1 同口径模块
    BADCASE_BUCKETS,
    DEFAULT_DATASET,
    DEFAULT_RUNS_DIR,
    DEFAULT_TOKEN_BUDGET,
    ChunkRecord,
    ChunksArtifact,
    CorpusDoc,
    DocumentRecord,
    EvalDataset,
    ParentRecord,
    QuestionItem,
    QuestionRetrieval,
    RetrievedArtifact,
    RetrievedHit,
    ScoredArtifact,
    load_dataset,
    normalize_for_match,
    percentile,
    resolve_snapshot_path,
    run_stage_truncated,
    score_strategy,
    scored_artifact_to_dict,
)
from quill_agent import config as app_config  # noqa: E402 引导后端源码路径后导入
from quill_agent.blocks import BlocksDoc, upgrade_doc  # noqa: E402 引导后端源码路径后导入
from quill_agent.chunking import (  # noqa: E402 引导后端源码路径后导入
    PARENT_TARGET_CHARS,
    VALID_STRATEGIES,
    Strategy,
    chunk_reading_doc,
)
from quill_agent.db.engine import build_engine  # noqa: E402 引导后端源码路径后导入
from quill_agent.db.models import File as FileRow  # noqa: E402 引导后端源码路径后导入
from quill_agent.db.models import Project  # noqa: E402 引导后端源码路径后导入
from quill_agent.model_providers.client import (  # noqa: E402 引导后端源码路径后导入
    ChatMessage,
    complete,
)
from quill_agent.model_providers.embeddings import (  # noqa: E402 引导后端源码路径后导入
    DEFAULT_BATCH_SIZE as DEFAULT_EMBED_BATCH_SIZE,
)
from quill_agent.model_providers.embeddings import (  # noqa: E402 引导后端源码路径后导入
    embed_texts,
)
from quill_agent.model_providers.reranker import (  # noqa: E402 引导后端源码路径后导入
    RerankItem,
    rerank_documents,
)
from quill_agent.model_providers.settings import (  # noqa: E402 引导后端源码路径后导入
    DEFAULT_EMBEDDING_DIMENSIONS,
    ModelSettings,
    RetrievalSettings,
    load_retrieval_settings,
    load_settings,
)
from quill_agent.reading_doc import build_reading_doc  # noqa: E402 引导后端源码路径后导入
from quill_agent.retrieval.hybrid import (  # noqa: E402 引导后端源码路径后导入
    EmbedFn,
    PgHybridRetriever,
    RerankFn,
)
from quill_agent.retrieval.protocol import (  # noqa: E402 引导后端源码路径后导入
    RetrievalMode,
    RetrievedChunk,
    SearchRequest,
)

DEFAULT_OUT_DIR = EVAL_DIR / "report" / "hybrid"
DEFAULT_CACHE_DIR = DEFAULT_OUT_DIR / "cache"
DEFAULT_STRATEGIES: tuple[Strategy, ...] = ("C", "D")
ABLATION_MODES: tuple[RetrievalMode, ...] = ("bm25", "vector", "rrf", "rrf_rerank")
DEFAULT_EXPANDED_TOP_K = 40
DEFAULT_RERANK_TOP_N = 20
DEFAULT_W_VEC = 0.7
DEFAULT_W_BM25 = 0.3
DEFAULT_RRF_K = 60

ChatFn = Callable[[list[ChatMessage]], Awaitable[str]]

QA_JUDGE_JSON_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "claims_covered": {
            "type": "array",
            "items": {"type": "boolean"},
            "description": "逐条对应 required_claims 是否被答案准确覆盖",
        },
        "abstain_correct": {
            "type": "boolean",
            "description": "拒答题是否正确拒答，或可答题是否未误拒答",
        },
        "reason": {
            "type": "string",
            "description": "简短判定理由",
        },
    },
    "required": ["claims_covered", "abstain_correct", "reason"],
    "additionalProperties": False,
}

_ALEMBIC_LOCK = threading.Lock()
_CORE_TERM_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[\u4e00-\u9fff]{2,}")
_NUMERIC_TERM_RE = re.compile(r"\d+(?:\.\d+)?%?")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_ABSTAIN_HINT_RE = re.compile(
    r"(?:未提供|没有给出|并未给出|未提及|没有提及|无法确定|无相关数据|未测量|未报告|证据不足|cannot determine|not reported|not mentioned|no information)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class CitationInput:
    """模型输出的单条引用声明，支持可选页码与行号范围校验。"""

    chunk_id: str
    page: int | None = None
    line_start: int | None = None
    line_end: int | None = None


@dataclass(frozen=True, slots=True)
class CitationIssue:
    """单条非法、越界或伪造引用的核验问题记录。"""

    chunk_id: str
    reason: str
    page: int | None = None
    line_start: int | None = None
    line_end: int | None = None


@dataclass(frozen=True, slots=True)
class CitationVerifyResult:
    """确定性引用校验器的汇总结果。"""

    total_citations: int
    valid_citations: int
    invalid_citations: int
    valid_chunk_ids: tuple[str, ...]
    invalid_items: tuple[CitationIssue, ...]
    citation_accuracy: float
    hallucination_rate: float
    hallucination_intercept_rate: float
    all_valid: bool


@dataclass(frozen=True, slots=True)
class HybridEvalConfig:
    """阶段 2 四档消融评测管线的运行参数集合。"""

    runs_dir: Path = DEFAULT_RUNS_DIR
    out_dir: Path = DEFAULT_OUT_DIR
    cache_dir: Path = DEFAULT_CACHE_DIR
    strategies: tuple[Strategy, ...] = DEFAULT_STRATEGIES
    modes: tuple[RetrievalMode, ...] = ABLATION_MODES
    token_budget: int = DEFAULT_TOKEN_BUDGET
    expanded_top_k: int = DEFAULT_EXPANDED_TOP_K
    rerank_top_n: int = DEFAULT_RERANK_TOP_N
    parent_target_chars: int = PARENT_TARGET_CHARS
    w_vec: float = DEFAULT_W_VEC
    w_bm25: float = DEFAULT_W_BM25
    rrf_k: int = DEFAULT_RRF_K
    database_url: str | None = None
    with_qa: bool = False
    dataset_path: Path = DEFAULT_DATASET
    embed_batch_size: int = DEFAULT_EMBED_BATCH_SIZE


@dataclass(frozen=True, slots=True)
class ModeEvalResult:
    """单个（策略, 检索档位）组合的评测结果与召回上下文。"""

    strategy: Strategy
    mode: RetrievalMode
    modes_used: tuple[RetrievalMode, ...]
    scored: ScoredArtifact
    retrieved_chunks_by_q: dict[str, list[RetrievedChunk]]


@dataclass(frozen=True, slots=True)
class QAQuestionEval:
    """单题端到端问答质检结果（规则核验 + 裁判结构化判定）。"""

    question_id: str
    project_id: str
    outcome: Literal["answer", "abstain"]
    answer: str
    abstained: bool
    citation_verify: CitationVerifyResult
    rule_claims_covered: tuple[bool, ...]
    judge_claims_covered: tuple[bool, ...]
    abstain_correct: bool
    judge_reason: str


@dataclass(frozen=True, slots=True)
class QAEvalReport:
    """胜出检索档位上的端到端问答质检汇总报告。"""

    strategy: Strategy
    mode: RetrievalMode
    model: str
    required_claims_coverage: float
    rule_claims_coverage: float
    citation_accuracy: float
    hallucination_intercept_rate: float
    abstain_accuracy: float
    answer_question_count: int
    abstain_question_count: int
    questions: tuple[QAQuestionEval, ...]


@dataclass(frozen=True, slots=True)
class HybridEvalResult:
    """完整阶段 2 四档消融评测管线输出。"""

    results: dict[tuple[Strategy, RetrievalMode], ModeEvalResult]
    winning: tuple[Strategy, RetrievalMode] | None
    database_backend: Literal["postgresql", "sqlite"]
    cache_stats: dict[str, dict[str, int]]
    qa_report: QAEvalReport | None


def _atomic_write_json(path: Path, payload: object) -> None:
    """以临时文件 + fsync + 原子替换写入 UTF-8 JSON，防止中断留下半截缓存。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def _read_json_dict(path: Path) -> dict[str, object]:
    """读取 JSON 对象文件；不存在或损坏时安全回落为空字典。"""
    if not path.is_file():
        return {}
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return cast(dict[str, object], raw)


def embedding_cache_key(model_id: str, dimensions: int, text: str) -> str:
    """按 sha256(model_id:dimensions:text) 生成确定性向量缓存键。"""
    payload = f"{model_id}:{dimensions}:{text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def rerank_cache_key(model_id: str, query: str, documents: Sequence[str]) -> str:
    """按 sha256(model_id:query:doc_hash_list) 生成确定性重排缓存键。"""
    doc_hashes = [hashlib.sha256(doc.encode("utf-8")).hexdigest() for doc in documents]
    doc_hash_list = json.dumps(doc_hashes, separators=(",", ":"))
    payload = f"{model_id}:{query}:{doc_hash_list}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CachedEmbedder:
    """带磁盘持久化缓存的异步 Embedding 包装器，支持分批请求与即时原子落盘。"""

    def __init__(
        self,
        *,
        cache_path: Path,
        model_id: str,
        dimensions: int,
        embed_fn: EmbedFn,
        batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
    ) -> None:
        """初始化缓存路径、模型标识与底层异步向量生成函数。"""
        if batch_size <= 0:
            raise ValueError(f"batch_size 必须大于 0，收到 {batch_size}")
        self.cache_path = cache_path
        self.model_id = model_id
        self.dimensions = dimensions
        self._embed_fn = embed_fn
        self._batch_size = batch_size
        self._store: dict[str, list[float]] = self._load_store()
        self.hits = 0
        self.misses = 0
        self.api_calls = 0

    def _load_store(self) -> dict[str, list[float]]:
        """从磁盘加载既有向量缓存并过滤非法条目。"""
        raw = _read_json_dict(self.cache_path)
        store: dict[str, list[float]] = {}
        for key, value in raw.items():
            if not isinstance(value, list):
                continue
            vec = [
                float(v) for v in value if isinstance(v, int | float) and not isinstance(v, bool)
            ]
            if vec:
                store[key] = vec
        return store

    def _persist(self) -> None:
        """原子写回磁盘缓存文件。"""
        _atomic_write_json(self.cache_path, self._store)

    def stats(self) -> dict[str, int]:
        """返回缓存命中、未命中、底层调用次数与条目总数统计。"""
        return {
            "hits": self.hits,
            "misses": self.misses,
            "api_calls": self.api_calls,
            "entries": len(self._store),
        }

    async def __call__(self, texts: Sequence[str]) -> list[list[float]]:
        """优先查盘返回向量；仅对未命中文本分批调用底层函数并即时原子落盘。"""
        if not texts:
            return []

        keys = [embedding_cache_key(self.model_id, self.dimensions, text) for text in texts]
        missing_pairs: list[tuple[str, str]] = []
        seen_missing: set[str] = set()

        for key, text in zip(keys, texts, strict=True):
            if key in self._store:
                self.hits += 1
            else:
                self.misses += 1
                if key not in seen_missing:
                    seen_missing.add(key)
                    missing_pairs.append((key, text))

        if missing_pairs:
            for start in range(0, len(missing_pairs), self._batch_size):
                batch = missing_pairs[start : start + self._batch_size]
                batch_texts = [text for _, text in batch]
                vectors = await self._embed_fn(batch_texts)
                if len(vectors) != len(batch):
                    raise ValueError(
                        f"Embedding 返回数量不匹配：期望 {len(batch)}，实际 {len(vectors)}"
                    )
                self.api_calls += 1
                for (key, _), vector in zip(batch, vectors, strict=True):
                    self._store[key] = [float(val) for val in vector]
            self._persist()

        return [list(self._store[key]) for key in keys]


class CachedReranker:
    """带磁盘持久化缓存的异步 Reranker 包装器，支持即时原子落盘。"""

    def __init__(
        self,
        *,
        cache_path: Path,
        model_id: str,
        rerank_fn: RerankFn,
    ) -> None:
        """初始化重排缓存路径、模型标识与底层异步重排函数。"""
        self.cache_path = cache_path
        self.model_id = model_id
        self._rerank_fn = rerank_fn
        self._store: dict[str, list[dict[str, float | int]]] = self._load_store()
        self.hits = 0
        self.misses = 0
        self.api_calls = 0

    def _load_store(self) -> dict[str, list[dict[str, float | int]]]:
        """从磁盘加载既有重排缓存。"""
        raw = _read_json_dict(self.cache_path)
        store: dict[str, list[dict[str, float | int]]] = {}
        for key, value in raw.items():
            if not isinstance(value, list):
                continue
            parsed: list[dict[str, float | int]] = []
            valid = True
            for entry in value:
                if not isinstance(entry, dict):
                    valid = False
                    break
                idx = entry.get("index")
                score = entry.get("score")
                if (
                    isinstance(idx, bool)
                    or not isinstance(idx, int)
                    or isinstance(score, bool)
                    or not isinstance(score, int | float)
                ):
                    valid = False
                    break
                parsed.append({"index": idx, "score": float(score)})
            if valid:
                store[key] = parsed
        return store

    def _persist(self) -> None:
        """原子写回重排缓存文件。"""
        _atomic_write_json(self.cache_path, self._store)

    def stats(self) -> dict[str, int]:
        """返回缓存命中、未命中、底层调用次数与条目总数统计。"""
        return {
            "hits": self.hits,
            "misses": self.misses,
            "api_calls": self.api_calls,
            "entries": len(self._store),
        }

    async def __call__(
        self,
        query: str,
        documents: Sequence[str],
        top_n: int,
    ) -> list[RerankItem]:
        """缓存命中直接还原 RerankItem 列表，未命中调用底层重排并即时落盘。"""
        if not documents or top_n <= 0:
            return []

        limit = min(top_n, len(documents))
        key = rerank_cache_key(self.model_id, query, documents)
        cached = self._store.get(key)
        if cached is not None and len(cached) >= limit:
            self.hits += 1
            return [
                RerankItem(index=int(item["index"]), score=float(item["score"]))
                for item in cached[:limit]
            ]

        self.misses += 1
        items = list(await self._rerank_fn(query, documents, limit))
        self.api_calls += 1
        self._store[key] = [{"index": item.index, "score": float(item.score)} for item in items]
        self._persist()
        return items


def _coerce_optional_int(value: object) -> int | None:
    """将输入值安全转为可选整数，忽略布尔与非法类型。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _normalize_citation(raw: str | Mapping[str, object] | CitationInput) -> CitationInput:
    """将字符串、字典或 CitationInput 统一规范化为 CitationInput。"""
    if isinstance(raw, CitationInput):
        return CitationInput(
            chunk_id=raw.chunk_id.strip(),
            page=raw.page,
            line_start=raw.line_start,
            line_end=raw.line_end,
        )
    if isinstance(raw, str):
        return CitationInput(chunk_id=raw.strip())
    return CitationInput(
        chunk_id=str(raw.get("chunk_id") or "").strip(),
        page=_coerce_optional_int(raw.get("page")),
        line_start=_coerce_optional_int(raw.get("line_start")),
        line_end=_coerce_optional_int(raw.get("line_end")),
    )


def _check_citation_line_range(citation: CitationInput, chunk: RetrievedChunk) -> str | None:
    """校验引用声明的行号范围是否落在对应页码的 source_locators 边界内。"""
    if citation.line_start is None and citation.line_end is None:
        return None
    line_start = citation.line_start if citation.line_start is not None else citation.line_end
    line_end = citation.line_end if citation.line_end is not None else citation.line_start
    assert line_start is not None and line_end is not None
    if line_start < 0 or line_end < 0 or line_start > line_end:
        return "line_out_of_range"

    scoped_locs = [
        loc
        for loc in chunk.source_locators
        if citation.page is None or loc.get("page") == citation.page
    ]
    line_ranges: list[tuple[int, int]] = []
    for loc in scoped_locs:
        raw_lo = loc.get("line_start")
        raw_hi = loc.get("line_end")
        if raw_lo is not None and raw_hi is not None:
            line_ranges.append((int(raw_lo), int(raw_hi)))
    if not any(lo <= line_start and line_end <= hi for lo, hi in line_ranges):
        return "line_out_of_range"
    return None


def _check_single_citation(
    citation: CitationInput,
    chunk_by_id: Mapping[str, RetrievedChunk],
) -> CitationIssue | None:
    """按召回集合存在性、页码合法性与行号区间边界校验单条引用。"""
    reason: str | None = None
    chunk = chunk_by_id.get(citation.chunk_id) if citation.chunk_id else None
    if chunk is None:
        reason = "chunk_not_in_retrieved"
    else:
        valid_pages = {
            int(loc["page"])
            for loc in chunk.source_locators
            if isinstance(loc.get("page"), int) and int(loc["page"]) >= 1
        }
        if not valid_pages:
            reason = "chunk_missing_valid_locator"
        elif citation.page is not None and (citation.page < 1 or citation.page not in valid_pages):
            reason = "page_out_of_range"
        else:
            reason = _check_citation_line_range(citation, chunk)

    if reason is None:
        return None
    return CitationIssue(
        chunk_id=citation.chunk_id,
        reason=reason,
        page=citation.page,
        line_start=citation.line_start,
        line_end=citation.line_end,
    )


def verify_citations(
    citations: Sequence[str | Mapping[str, object] | CitationInput],
    retrieved_chunks: Sequence[RetrievedChunk],
) -> CitationVerifyResult:
    """确定性引用校验：检查引用 ID 是否落在召回集合内、页码与行号是否合法。"""
    chunk_by_id = {chunk.chunk_id: chunk for chunk in retrieved_chunks}
    valid_ids: list[str] = []
    issues: list[CitationIssue] = []

    for raw in citations:
        citation = _normalize_citation(raw)
        issue = _check_single_citation(citation, chunk_by_id)
        if issue is None:
            valid_ids.append(citation.chunk_id)
        else:
            issues.append(issue)

    total = len(citations)
    valid_count = len(valid_ids)
    invalid_count = len(issues)
    accuracy = (valid_count / total) if total > 0 else 1.0
    hallucination_rate = (invalid_count / total) if total > 0 else 0.0
    intercept_rate = (len(issues) / invalid_count) if invalid_count > 0 else 1.0

    return CitationVerifyResult(
        total_citations=total,
        valid_citations=valid_count,
        invalid_citations=invalid_count,
        valid_chunk_ids=tuple(valid_ids),
        invalid_items=tuple(issues),
        citation_accuracy=accuracy,
        hallucination_rate=hallucination_rate,
        hallucination_intercept_rate=intercept_rate,
        all_valid=invalid_count == 0,
    )


def _extract_doc_title(blocks_doc: BlocksDoc, corpus_doc: CorpusDoc) -> str:
    """优先取 corpus 标题，否则提取首页首个标题块文本，最后回落 alias/id。"""
    if corpus_doc.title.strip():
        return corpus_doc.title.strip()
    for block in blocks_doc["blocks"]:
        if block["type"] == "title" and block["text"].strip():
            return " ".join(block["text"].split())
    return corpus_doc.alias or corpus_doc.id


def load_blocks_doc_from_snapshot(
    corpus_doc: CorpusDoc,
    runs_dir: Path,
) -> tuple[BlocksDoc, str, str]:
    """加载融合快照并补齐元信息，返回 ``(blocks_doc, file_hash, doc_title)``。"""
    snapshot_path = resolve_snapshot_path(corpus_doc, runs_dir)
    raw = cast(dict[str, object], json.loads(snapshot_path.read_text(encoding="utf-8")))
    if not raw.get("file_id"):
        raw["file_id"] = corpus_doc.id
    if not raw.get("parse_revision"):
        raw["parse_revision"] = 1
    file_hash = str(raw.get("file_hash") or corpus_doc.sha256 or "")
    blocks_doc = upgrade_doc(raw)
    doc_title = _extract_doc_title(blocks_doc, corpus_doc)
    return blocks_doc, file_hash, doc_title


def _run_alembic_upgrade_sync(db_url: str) -> None:
    """在独立线程中对指定连接串执行完整 ``alembic upgrade head``，完成后还原全局配置。"""
    with _ALEMBIC_LOCK:
        previous_url = app_config.DATABASE_URL
        app_config.DATABASE_URL = db_url
        try:
            alembic_cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
            alembic_command.upgrade(alembic_cfg, "head")
        finally:
            app_config.DATABASE_URL = previous_url


class EvalDatabaseContext:
    """双模评测数据库上下文：支持真实 PostgreSQL 隔离清理或临时 SQLite 自动迁移。"""

    def __init__(self, database_url: str | None = None) -> None:
        """初始化目标数据库地址；为空时自动创建临时 SQLite 并执行 Alembic 迁移。"""
        self._explicit_url = database_url
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._engine: AsyncEngine | None = None
        self.session_factory: async_sessionmaker[AsyncSession] | None = None
        self.backend: Literal["postgresql", "sqlite"] = "sqlite"
        self._ephemeral_project_ids: list[str] = []

    def track_project(self, project_id: str) -> None:
        """登记评测期间创建的临时项目 ID，退出时统一级联清理。"""
        self._ephemeral_project_ids.append(project_id)

    async def __aenter__(self) -> EvalDatabaseContext:
        """建库或连库并构造异步 session 工厂。"""
        if self._explicit_url:
            db_url = self._explicit_url
            self.backend = "postgresql" if db_url.startswith("postgresql") else "sqlite"
        else:
            self._tmpdir = tempfile.TemporaryDirectory(prefix="quill_hybrid_eval_")
            db_file = Path(self._tmpdir.name) / "hybrid_eval.db"
            db_url = f"sqlite+aiosqlite:///{db_file}"
            self.backend = "sqlite"
            await asyncio.to_thread(_run_alembic_upgrade_sync, db_url)

        self._engine = build_engine(db_url)
        self.session_factory = async_sessionmaker(self._engine, expire_on_commit=False)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """清理评测临时项目记录（避免污染 PG 用户数据）、关闭引擎并清理临时目录。"""
        try:
            if self.session_factory is not None and self._ephemeral_project_ids:
                async with self.session_factory() as session:
                    await session.execute(
                        delete(Project).where(Project.id.in_(self._ephemeral_project_ids))
                    )
                    await session.commit()
        finally:
            if self._engine is not None:
                await self._engine.dispose()
            if self._tmpdir is not None:
                self._tmpdir.cleanup()


def _resolve_providers(
    *,
    config: HybridEvalConfig,
    embed_fn: EmbedFn | None,
    rerank_fn: RerankFn | None,
    embedding_model_id: str | None,
    embedding_dimensions: int | None,
    reranker_model_id: str | None,
    retrieval_settings_loader: Callable[[], RetrievalSettings],
) -> tuple[CachedEmbedder | None, CachedReranker | None, str | None]:
    """组装带磁盘缓存的 Embedder 与 Reranker；显式注入优先，否则读取本机检索配置。"""
    settings = retrieval_settings_loader()

    cached_embedder: CachedEmbedder | None = None
    eff_emb_model: str | None = embedding_model_id
    if isinstance(embed_fn, CachedEmbedder):
        cached_embedder = embed_fn
        eff_emb_model = embed_fn.model_id
    elif embed_fn is not None:
        eff_emb_model = embedding_model_id or "injected-embedding"
        eff_dims = (
            embedding_dimensions
            if embedding_dimensions is not None
            else DEFAULT_EMBEDDING_DIMENSIONS
        )
        cached_embedder = CachedEmbedder(
            cache_path=config.cache_dir / "embeddings.json",
            model_id=eff_emb_model,
            dimensions=eff_dims,
            embed_fn=embed_fn,
            batch_size=config.embed_batch_size,
        )
    elif settings.embedding.configured:
        emb_settings = settings.embedding
        eff_emb_model = emb_settings.model

        async def _live_embed(texts: Sequence[str]) -> list[list[float]]:
            return await embed_texts(
                emb_settings,
                texts,
                batch_size=config.embed_batch_size,
            )

        cached_embedder = CachedEmbedder(
            cache_path=config.cache_dir / "embeddings.json",
            model_id=emb_settings.model,
            dimensions=emb_settings.dimensions,
            embed_fn=_live_embed,
            batch_size=config.embed_batch_size,
        )

    cached_reranker: CachedReranker | None = None
    if isinstance(rerank_fn, CachedReranker):
        cached_reranker = rerank_fn
    elif rerank_fn is not None:
        eff_rr_model = reranker_model_id or "injected-reranker"
        cached_reranker = CachedReranker(
            cache_path=config.cache_dir / "reranks.json",
            model_id=eff_rr_model,
            rerank_fn=rerank_fn,
        )
    elif settings.reranker.configured:
        rr_settings = settings.reranker

        async def _live_rerank(
            query: str,
            docs: Sequence[str],
            top_n: int,
        ) -> list[RerankItem]:
            return await rerank_documents(rr_settings, query, docs, top_n=top_n)

        cached_reranker = CachedReranker(
            cache_path=config.cache_dir / "reranks.json",
            model_id=rr_settings.model,
            rerank_fn=_live_rerank,
        )

    return cached_embedder, cached_reranker, eff_emb_model


def _load_corpus_blocks(
    dataset: EvalDataset,
    *,
    runs_dir: Path,
    blocks_by_doc: Mapping[str, BlocksDoc] | None,
) -> dict[str, tuple[BlocksDoc, str, str]]:
    """加载全部语料论文的 BlocksDoc、hash 与标题（支持单测内存注入）。"""
    loaded: dict[str, tuple[BlocksDoc, str, str]] = {}
    for corpus_doc in dataset.corpus:
        if blocks_by_doc is not None and corpus_doc.id in blocks_by_doc:
            raw_doc = blocks_by_doc[corpus_doc.id]
            doc_title = _extract_doc_title(raw_doc, corpus_doc)
            loaded[corpus_doc.id] = (raw_doc, corpus_doc.sha256 or "eval-hash", doc_title)
        else:
            loaded[corpus_doc.id] = load_blocks_doc_from_snapshot(corpus_doc, runs_dir)
    return loaded


async def _index_strategy_corpus(
    session: AsyncSession,
    retriever: PgHybridRetriever,
    dataset: EvalDataset,
    corpus_blocks: Mapping[str, tuple[BlocksDoc, str, str]],
    *,
    eval_project_id: str,
    strategy: Strategy,
    parent_target_chars: int,
) -> tuple[ChunksArtifact, dict[str, str], dict[str, str]]:
    """为指定切块策略建独立评测项目、写库入索引并返回同口径 ChunksArtifact。"""
    session.add(
        Project(
            id=eval_project_id,
            name=f"eval-{strategy}-{eval_project_id}",
            path=f"__hybrid_eval__/{eval_project_id}",
        )
    )
    file_id_by_doc: dict[str, str] = {}
    doc_id_by_file: dict[str, str] = {}

    for idx, corpus_doc in enumerate(dataset.corpus):
        db_file_id = f"ef_{uuid4().hex[:10]}_{idx:02d}"
        file_id_by_doc[corpus_doc.id] = db_file_id
        doc_id_by_file[db_file_id] = corpus_doc.id
        session.add(
            FileRow(
                id=db_file_id,
                project_id=eval_project_id,
                name=corpus_doc.filename or f"{corpus_doc.id}.pdf",
                content_hash=corpus_doc.sha256 or "",
                status="ready",
            )
        )
    await session.commit()

    documents: dict[str, DocumentRecord] = {}
    all_chunks: list[ChunkRecord] = []
    parents_by_doc: dict[str, dict[str, ParentRecord]] = {}

    for corpus_doc in dataset.corpus:
        raw_doc, file_hash, doc_title = corpus_blocks[corpus_doc.id]
        db_file_id = file_id_by_doc[corpus_doc.id]
        doc_for_db = cast(BlocksDoc, {**raw_doc, "file_id": db_file_id})

        await retriever.index_document(
            session,
            project_id=eval_project_id,
            file_id=db_file_id,
            blocks_doc=doc_for_db,
            file_hash=file_hash,
            doc_title=doc_title,
            strategy=strategy,
            parent_target_chars=parent_target_chars,
        )

        reading_doc = build_reading_doc(doc_for_db, file_hash=file_hash)
        chunk_set = chunk_reading_doc(
            reading_doc,
            strategy=strategy,
            doc_title=doc_title,
            parent_target_chars=parent_target_chars,
        )
        documents[corpus_doc.id] = DocumentRecord(
            document_id=corpus_doc.id,
            file_id=db_file_id,
            alias=corpus_doc.alias,
            doc_title=doc_title,
            markdown=reading_doc.markdown,
        )
        all_chunks.extend(
            ChunkRecord(
                chunk_id=chunk.chunk_id,
                strategy=chunk.strategy,
                document_id=corpus_doc.id,
                file_id=chunk.file_id,
                start=chunk.start,
                end=chunk.end,
                content=chunk.content,
                search_text=chunk.search_text,
                section_path=chunk.section_path,
                parent_id=chunk.parent_id,
                source_locators=list(chunk.source_locators),
            )
            for chunk in chunk_set.chunks
        )
        parents_by_doc[corpus_doc.id] = {
            pid: ParentRecord(
                parent_id=parent.parent_id,
                document_id=corpus_doc.id,
                file_id=parent.file_id,
                start=parent.start,
                end=parent.end,
                content=parent.content,
                section_path=parent.section_path,
                source_locators=list(parent.source_locators),
            )
            for pid, parent in chunk_set.parents.items()
        }

    lengths = [float(len(chunk.content)) for chunk in all_chunks]
    parent_count = sum(len(doc_parents) for doc_parents in parents_by_doc.values())
    stats: dict[str, float | int] = {
        "chunk_count": len(all_chunks),
        "parent_count": parent_count,
        "avg_chunk_chars": (sum(lengths) / len(lengths)) if lengths else 0.0,
        "p95_chunk_chars": percentile(lengths, 95.0),
    }
    chunks_art = ChunksArtifact(
        strategy=strategy,
        documents=documents,
        chunks=all_chunks,
        parents_by_doc=parents_by_doc,
        stats=stats,
    )
    return chunks_art, file_id_by_doc, doc_id_by_file


async def _evaluate_strategy_mode(
    session: AsyncSession,
    retriever: PgHybridRetriever,
    dataset: EvalDataset,
    chunks_art: ChunksArtifact,
    *,
    eval_project_id: str,
    file_id_by_doc: Mapping[str, str],
    doc_id_by_file: Mapping[str, str],
    strategy: Strategy,
    mode: RetrievalMode,
    config: HybridEvalConfig,
) -> ModeEvalResult:
    """在指定策略与检索档位下运行全部评测题，按阶段 1 口径截断、打分并落盘 scored.json。"""
    question_retrievals: list[QuestionRetrieval] = []
    retrieved_chunks_by_q: dict[str, list[RetrievedChunk]] = {}
    modes_used: list[RetrievalMode] = []

    for question in dataset.questions:
        project = dataset.projects[question.project_id]
        allowed_file_ids = [
            file_id_by_doc[doc_id] for doc_id in project.document_ids if doc_id in file_id_by_doc
        ]
        request = SearchRequest(
            project_id=eval_project_id,
            query=question.question,
            file_ids=allowed_file_ids,
            mode=mode,
            expanded_top_k=config.expanded_top_k,
            rerank_top_n=config.rerank_top_n,
            token_budget=config.token_budget,
            w_vec=config.w_vec,
            w_bm25=config.w_bm25,
            rrf_k=config.rrf_k,
        )
        search_res = await retriever.search(session, request)
        modes_used.append(search_res.mode_used)
        retrieved_chunks_by_q[question.id] = list(search_res.hits)

        hits = [
            RetrievedHit(
                rank=cand.original_rank,
                chunk_id=cand.chunk_id,
                document_id=doc_id_by_file.get(cand.file_id, cand.file_id),
                file_id=cand.file_id,
                score=cand.score,
                parent_id=cand.parent_id,
                content=cand.content,
                source_locators=list(cand.source_locators),
            )
            for cand in search_res.candidates
        ]
        question_retrievals.append(
            QuestionRetrieval(
                question_id=question.id,
                project_id=question.project_id,
                outcome=question.expected.outcome,
                latency_ms=search_res.latency_ms,
                hits=hits,
            )
        )

    retrieved_art = RetrievedArtifact(
        strategy=strategy,
        top_n=config.expanded_top_k,
        questions=question_retrievals,
    )
    truncated_art = run_stage_truncated(chunks_art, retrieved_art, token_budget=config.token_budget)
    scored_art = score_strategy(dataset, chunks_art, retrieved_art, truncated_art)

    unique_modes = tuple(dict.fromkeys(modes_used))
    scored_payload = scored_artifact_to_dict(scored_art)
    scored_payload["mode"] = mode
    scored_payload["modes_used"] = list(unique_modes)
    scored_payload["parent_target_chars"] = config.parent_target_chars
    scored_payload["expanded_top_k"] = config.expanded_top_k
    scored_payload["rerank_top_n"] = config.rerank_top_n
    _atomic_write_json(config.out_dir / strategy / mode / "scored.json", scored_payload)

    return ModeEvalResult(
        strategy=strategy,
        mode=mode,
        modes_used=unique_modes,
        scored=scored_art,
        retrieved_chunks_by_q=retrieved_chunks_by_q,
    )


def select_winning_config(
    results: Mapping[tuple[Strategy, RetrievalMode], ModeEvalResult],
) -> tuple[Strategy, RetrievalMode] | None:
    """按完整找齐率、单条证据召回、MRR、NDCG 选出胜出（策略, 档位），平局偏向 D 与 rrf_rerank。"""
    if not results:
        return None
    strategy_order = {s: idx for idx, s in enumerate(VALID_STRATEGIES)}
    mode_order = {m: idx for idx, m in enumerate(ABLATION_MODES)}

    def _rank_key(
        entry: tuple[tuple[Strategy, RetrievalMode], ModeEvalResult],
    ) -> tuple[object, ...]:
        (strategy, mode), res = entry
        m = res.scored.metrics
        return (
            float(m["evidence_set_recall"]),
            float(m["evidence_recall"]),
            float(m["mrr"]),
            float(m["ndcg"]),
            mode_order.get(mode, -1),
            strategy_order.get(strategy, -1),
        )

    best_key, _ = max(results.items(), key=_rank_key)
    return best_key


def check_required_claims_rules(
    answer: str,
    required_claims: Sequence[str],
) -> tuple[bool, ...]:
    """确定性规则核验每条 required_claims 的核心数字与关键词是否落在答案中。"""
    if not required_claims:
        return ()
    norm_answer = normalize_for_match(answer)
    compact_answer = re.sub(r"\s+", "", norm_answer)
    results: list[bool] = []
    for claim in required_claims:
        norm_claim = normalize_for_match(claim)
        if not norm_claim:
            results.append(True)
            continue
        if norm_claim in norm_answer:
            results.append(True)
            continue
        numbers = _NUMERIC_TERM_RE.findall(norm_claim)
        if numbers and not all(num in norm_answer for num in numbers):
            results.append(False)
            continue
        terms = _CORE_TERM_RE.findall(norm_claim)
        if not terms:
            results.append(re.sub(r"\s+", "", norm_claim) in compact_answer)
            continue
        matched = sum(1 for term in terms if term in norm_answer or term in compact_answer)
        results.append(matched / len(terms) >= 0.5)
    return tuple(results)


def _extract_json_object(raw_text: str) -> dict[str, object] | None:
    """从模型文本回复中提取 JSON 对象（兼容 markdown 代码块包裹）。"""
    stripped = raw_text.strip()
    if not stripped:
        return None
    match = _JSON_FENCE_RE.search(stripped)
    candidate = match.group(1) if match else stripped
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        parsed: object = json.loads(candidate[start : end + 1])
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return cast(dict[str, object], parsed)


def parse_qa_model_response(raw_text: str) -> tuple[str, bool, list[CitationInput]]:
    """解析问答模型的 JSON 输出，返回 ``(answer, abstained, citations)``。"""
    parsed = _extract_json_object(raw_text)
    if parsed is None:
        abstained = bool(_ABSTAIN_HINT_RE.search(raw_text))
        return raw_text.strip(), abstained, []

    answer = str(parsed.get("answer") or "").strip()
    abstained = bool(parsed.get("abstain", False))
    raw_citations = parsed.get("citations")
    citations: list[CitationInput] = []
    if isinstance(raw_citations, list):
        for entry in raw_citations:
            if isinstance(entry, str):
                citations.append(_normalize_citation(entry))
            elif isinstance(entry, dict):
                citations.append(_normalize_citation(cast(dict[str, object], entry)))
    return answer, abstained, citations


def parse_judge_response(
    raw_text: str,
    *,
    claim_count: int,
    fallback_claims: Sequence[bool],
    fallback_abstain_correct: bool,
) -> tuple[tuple[bool, ...], bool, str]:
    """解析结构化裁判 JSON（claims_covered, abstain_correct, reason），异常时回落规则结果。"""
    parsed = _extract_json_object(raw_text)
    if parsed is None:
        return tuple(fallback_claims), fallback_abstain_correct, "裁判 JSON 解析失败，回落规则核验"

    raw_covered = parsed.get("claims_covered")
    if isinstance(raw_covered, list) and len(raw_covered) == claim_count:
        claims_covered = tuple(bool(item) for item in raw_covered)
    else:
        claims_covered = tuple(fallback_claims)

    raw_abstain = parsed.get("abstain_correct")
    abstain_correct = (
        bool(raw_abstain) if isinstance(raw_abstain, bool) else fallback_abstain_correct
    )
    reason = str(parsed.get("reason") or "").strip() or "ok"
    return claims_covered, abstain_correct, reason


def _format_chunks_for_qa(chunks: Sequence[RetrievedChunk]) -> str:
    """将召回分块格式化为带 chunk_id 与页/行坐标的提示上下文。"""
    parts: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        loc_strs: list[str] = []
        for loc in chunk.source_locators:
            page = loc.get("page")
            ls = loc.get("line_start")
            le = loc.get("line_end")
            if ls is not None and le is not None:
                loc_strs.append(f"p.{page}:L{ls}-L{le}")
            else:
                loc_strs.append(f"p.{page}")
        loc_label = ", ".join(loc_strs) if loc_strs else "unknown"
        sec = " > ".join(chunk.section_path) if chunk.section_path else ""
        parts.append(
            f"[{idx}] chunk_id={chunk.chunk_id} | locators=[{loc_label}] | section={sec}\n"
            f"{chunk.context_text}"
        )
    return "\n\n---\n\n".join(parts)


def _build_qa_messages(
    question: QuestionItem, chunks: Sequence[RetrievedChunk]
) -> list[ChatMessage]:
    """构造受控文献问答 Prompt，强制返回可机读 JSON 答案与精确引用列表。"""
    system_prompt = (
        "你是严谨的学术文献阅读助手。只能根据给定证据片段作答，严禁编造文献中未出现的数据。\n"
        "请严格输出一个 JSON 对象，不要附加额外解释，格式如下：\n"
        '{"answer": "中文回答", "abstain": false, '
        '"citations": [{"chunk_id": "...", "page": 1, "line_start": 0, "line_end": 2}]}\n'
        "规则：\n"
        "1. citations 中的 chunk_id、page、line_start、line_end 必须严格来自给定证据片段；\n"
        "2. 若证据片段无法回答问题，必须设 abstain=true、citations=[]，并在 answer 中说明缺失内容。"
    )
    context_text = _format_chunks_for_qa(chunks) or "（无召回证据）"
    user_prompt = f"问题：{question.question}\n\n检索到的证据片段：\n{context_text}"
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _build_judge_messages(
    question: QuestionItem,
    answer: str,
    abstained: bool,
) -> list[ChatMessage]:
    """构造结构化输出裁判 Prompt，按 QA_JUDGE_JSON_SCHEMA 返回判定 JSON。"""
    schema_text = json.dumps(QA_JUDGE_JSON_SCHEMA, ensure_ascii=False)
    system_prompt = (
        "你是严格的学术问答评审裁判。根据标准答案要点与模型回答，严格按照以下 JSON Schema 输出唯一 JSON 对象：\n"
        f"{schema_text}\n"
        "注意：claims_covered 数组长度必须与 required_claims 条数完全一致；"
        "当预期为 abstain 时，仅当模型明确拒答且不编造数据时 abstain_correct=true；"
        "当预期为 answer 时，仅当模型未误拒答时 abstain_correct=true。"
    )
    payload = {
        "question": question.question,
        "expected_outcome": question.expected.outcome,
        "expected_answer": question.expected.answer,
        "expected_reason": question.expected.reason,
        "required_claims": list(question.expected.required_claims),
        "model_answer": answer,
        "model_abstained": abstained,
    }
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, indent=2)},
    ]


async def run_qa_evaluation(
    dataset: EvalDataset,
    winning_result: ModeEvalResult,
    *,
    chat_fn: ChatFn | None = None,
    chat_settings: ModelSettings | None = None,
) -> QAEvalReport:
    """在胜出档位上运行端到端问答质检：模型作答 + 确定性引用与规则核验 + 结构化输出裁判。"""
    model_name = "injected-chat"
    effective_chat_fn = chat_fn
    if effective_chat_fn is None:
        settings = chat_settings or load_settings()
        if not settings.configured:
            raise RuntimeError("对话模型未配置，无法执行 --with-qa 问答质检")
        model_name = settings.model

        async def _live_chat(messages: list[ChatMessage]) -> str:
            completion = await complete(settings, messages)
            return completion.text

        effective_chat_fn = _live_chat

    evaluations: list[QAQuestionEval] = []
    for question in dataset.questions:
        chunks = winning_result.retrieved_chunks_by_q.get(question.id, [])
        raw_reply = await effective_chat_fn(_build_qa_messages(question, chunks))
        answer, abstained, citations = parse_qa_model_response(raw_reply)
        citation_verify = verify_citations(citations, chunks)
        rule_claims = check_required_claims_rules(answer, question.expected.required_claims)
        fallback_abstain_ok = (
            abstained if question.expected.outcome == "abstain" else (not abstained)
        )

        judge_raw = await effective_chat_fn(_build_judge_messages(question, answer, abstained))
        judge_claims, abstain_ok, judge_reason = parse_judge_response(
            judge_raw,
            claim_count=len(question.expected.required_claims),
            fallback_claims=rule_claims,
            fallback_abstain_correct=fallback_abstain_ok,
        )

        evaluations.append(
            QAQuestionEval(
                question_id=question.id,
                project_id=question.project_id,
                outcome=question.expected.outcome,
                answer=answer,
                abstained=abstained,
                citation_verify=citation_verify,
                rule_claims_covered=rule_claims,
                judge_claims_covered=judge_claims,
                abstain_correct=abstain_ok,
                judge_reason=judge_reason,
            )
        )

    ans_evals = [item for item in evaluations if item.outcome == "answer"]
    abs_evals = [item for item in evaluations if item.outcome == "abstain"]

    judge_ratios = [
        (sum(item.judge_claims_covered) / len(item.judge_claims_covered))
        for item in ans_evals
        if item.judge_claims_covered
    ]
    rule_ratios = [
        (sum(item.rule_claims_covered) / len(item.rule_claims_covered))
        for item in ans_evals
        if item.rule_claims_covered
    ]
    total_cites = sum(item.citation_verify.total_citations for item in ans_evals)
    valid_cites = sum(item.citation_verify.valid_citations for item in ans_evals)
    invalid_cites = sum(item.citation_verify.invalid_citations for item in ans_evals)
    intercepted = sum(len(item.citation_verify.invalid_items) for item in ans_evals)

    citation_accuracy = (valid_cites / total_cites) if total_cites > 0 else 0.0
    intercept_rate = (intercepted / invalid_cites) if invalid_cites > 0 else 1.0
    abstain_accuracy = (
        sum(1 for item in abs_evals if item.abstain_correct) / len(abs_evals) if abs_evals else 1.0
    )

    return QAEvalReport(
        strategy=winning_result.strategy,
        mode=winning_result.mode,
        model=model_name,
        required_claims_coverage=(sum(judge_ratios) / len(judge_ratios)) if judge_ratios else 0.0,
        rule_claims_coverage=(sum(rule_ratios) / len(rule_ratios)) if rule_ratios else 0.0,
        citation_accuracy=citation_accuracy,
        hallucination_intercept_rate=intercept_rate,
        abstain_accuracy=abstain_accuracy,
        answer_question_count=len(ans_evals),
        abstain_question_count=len(abs_evals),
        questions=tuple(evaluations),
    )


def _fmt_pct(value: float | int) -> str:
    """格式化百分比指标。"""
    return f"{float(value) * 100:.1f}%"


def _fmt_num(value: float | int, digits: int = 3) -> str:
    """格式化小数指标。"""
    return f"{float(value):.{digits}f}"


def _qa_report_to_dict(report: QAEvalReport) -> dict[str, object]:
    """将问答质检报告转为可序列化字典。"""
    return {
        "strategy": report.strategy,
        "mode": report.mode,
        "model": report.model,
        "required_claims_coverage": report.required_claims_coverage,
        "rule_claims_coverage": report.rule_claims_coverage,
        "citation_accuracy": report.citation_accuracy,
        "hallucination_intercept_rate": report.hallucination_intercept_rate,
        "abstain_accuracy": report.abstain_accuracy,
        "answer_question_count": report.answer_question_count,
        "abstain_question_count": report.abstain_question_count,
        "questions": [
            {
                "question_id": q.question_id,
                "project_id": q.project_id,
                "outcome": q.outcome,
                "answer": q.answer,
                "abstained": q.abstained,
                "rule_claims_covered": list(q.rule_claims_covered),
                "judge_claims_covered": list(q.judge_claims_covered),
                "abstain_correct": q.abstain_correct,
                "judge_reason": q.judge_reason,
                "citation_verify": {
                    "total_citations": q.citation_verify.total_citations,
                    "valid_citations": q.citation_verify.valid_citations,
                    "invalid_citations": q.citation_verify.invalid_citations,
                    "valid_chunk_ids": list(q.citation_verify.valid_chunk_ids),
                    "invalid_items": [
                        {
                            "chunk_id": issue.chunk_id,
                            "reason": issue.reason,
                            "page": issue.page,
                            "line_start": issue.line_start,
                            "line_end": issue.line_end,
                        }
                        for issue in q.citation_verify.invalid_items
                    ],
                    "citation_accuracy": q.citation_verify.citation_accuracy,
                    "hallucination_rate": q.citation_verify.hallucination_rate,
                    "hallucination_intercept_rate": q.citation_verify.hallucination_intercept_rate,
                    "all_valid": q.citation_verify.all_valid,
                },
            }
            for q in report.questions
        ],
    }


def build_summary_payload(
    eval_result: HybridEvalResult,
    *,
    config: HybridEvalConfig,
) -> dict[str, object]:
    """构建 summary.json 完整载荷。"""
    nested: dict[str, dict[str, object]] = {}
    for strategy in config.strategies:
        mode_map: dict[str, object] = {}
        for mode in config.modes:
            res = eval_result.results.get((strategy, mode))
            if res is None:
                continue
            mode_map[mode] = {
                "modes_used": list(res.modes_used),
                "metrics": res.scored.metrics,
                "badcase_breakdown": res.scored.badcase_breakdown,
            }
        nested[strategy] = mode_map

    return {
        "schema_version": 1,
        "dataset": str(config.dataset_path),
        "database_backend": eval_result.database_backend,
        "token_budget": config.token_budget,
        "expanded_top_k": config.expanded_top_k,
        "rerank_top_n": config.rerank_top_n,
        "parent_target_chars": config.parent_target_chars,
        "strategies": list(config.strategies),
        "modes": list(config.modes),
        "winning": (
            {"strategy": eval_result.winning[0], "mode": eval_result.winning[1]}
            if eval_result.winning is not None
            else None
        ),
        "cache_stats": eval_result.cache_stats,
        "results": nested,
        "qa": _qa_report_to_dict(eval_result.qa_report) if eval_result.qa_report else None,
    }


def _render_question_comparison_section(
    eval_result: HybridEvalResult,
    config: HybridEvalConfig,
) -> list[str]:
    """渲染逐题对比表：策略 C 与调优策略 D 同屏按档位展示命中、首位次与 Badcase 归因。"""
    ordered_pairs: list[tuple[Strategy, RetrievalMode]] = [
        (strategy, mode)
        for strategy in config.strategies
        for mode in config.modes
        if (strategy, mode) in eval_result.results
    ]
    if not ordered_pairs:
        return []

    first_res = eval_result.results[ordered_pairs[0]]
    has_c_and_d = "C" in config.strategies and "D" in config.strategies
    heading = (
        f"## 策略 C vs 调优策略 D（parent={config.parent_target_chars}）逐题对比"
        if has_c_and_d
        else "## 策略 × 四档消融逐题命中对比"
    )
    lines: list[str] = ["", heading, ""]

    col_headers = [f"{s} / {m}" for s, m in ordered_pairs]
    lines.append(f"| 题目 ID | 项目 | {' | '.join(col_headers)} |")
    lines.append(f"| --- | --- | {' | '.join('---' for _ in ordered_pairs)} |")

    ans_maps = {
        pair: {q.question_id: q for q in eval_result.results[pair].scored.answer_questions}
        for pair in ordered_pairs
    }
    for q_ref in first_res.scored.answer_questions:
        cells: list[str] = []
        for pair in ordered_pairs:
            q_score = ans_maps[pair][q_ref.question_id]
            if q_score.satisfied:
                rank_str = f"#{q_score.first_hit_rank}" if q_score.first_hit_rank else "-"
                cells.append(f"PASS ({rank_str}, MRR={q_score.mrr:.2f})")
            else:
                bucket = q_score.badcase_bucket or "未知"
                cells.append(f"FAIL [{bucket}] (MRR={q_score.mrr:.2f})")
        lines.append(f"| {q_ref.question_id} | {q_ref.project_id} | {' | '.join(cells)} |")

    if first_res.scored.abstain_questions:
        lines.extend(["", "## 拒答题观测（单独列项，不计入召回分母）", ""])
        lines.append(f"| 题目 ID | 项目 | {' | '.join(col_headers)} |")
        lines.append(f"| --- | --- | {' | '.join('---' for _ in ordered_pairs)} |")
        abs_maps = {
            pair: {q.question_id: q for q in eval_result.results[pair].scored.abstain_questions}
            for pair in ordered_pairs
        }
        for q_abs in first_res.scored.abstain_questions:
            cells = []
            for pair in ordered_pairs:
                obs = abs_maps[pair][q_abs.question_id]
                nm = "near-miss命中" if obs.near_miss_hit else "未命中near-miss"
                cells.append(f"top={obs.top_score:.3f} ({nm})")
            lines.append(f"| {q_abs.question_id} | {q_abs.project_id} | {' | '.join(cells)} |")

    return lines


def _render_qa_section(qa_report: QAEvalReport) -> list[str]:
    """渲染可选端到端问答质检汇总与逐题核验表。"""
    lines: list[str] = [
        "",
        f"## 端到端问答质检（胜出档位：{qa_report.strategy} + {qa_report.mode}，模型：`{qa_report.model}`）",
        "",
        "| 指标 | 数值 |",
        "| --- | ---: |",
        f"| required_claims 覆盖率（裁判） | {_fmt_pct(qa_report.required_claims_coverage)} |",
        f"| required_claims 覆盖率（规则） | {_fmt_pct(qa_report.rule_claims_coverage)} |",
        f"| 引用页/行准确率 | {_fmt_pct(qa_report.citation_accuracy)} |",
        f"| 幻觉引用拦截率 | {_fmt_pct(qa_report.hallucination_intercept_rate)} |",
        f"| 拒答准确率（Abstain 题） | {_fmt_pct(qa_report.abstain_accuracy)} |",
        "",
        "| 题目 ID | 类型 | 规则覆盖 | 裁判覆盖 | 引用校验 | 拒答判定 | 裁判理由 |",
        "| --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for q in qa_report.questions:
        rule_str = (
            f"{sum(q.rule_claims_covered)}/{len(q.rule_claims_covered)}"
            if q.rule_claims_covered
            else "-"
        )
        judge_str = (
            f"{sum(q.judge_claims_covered)}/{len(q.judge_claims_covered)}"
            if q.judge_claims_covered
            else "-"
        )
        cite_str = f"{q.citation_verify.valid_citations}/{q.citation_verify.total_citations}"
        abs_str = "PASS" if q.abstain_correct else "FAIL"
        reason_clean = q.judge_reason.replace("|", "/").replace("\n", " ")
        lines.append(
            f"| {q.question_id} | {q.outcome} | {rule_str} | {judge_str} "
            f"| {cite_str} | {abs_str} | {reason_clean} |"
        )
    return lines


def render_hybrid_summary_markdown(
    eval_result: HybridEvalResult,
    *,
    config: HybridEvalConfig,
) -> str:
    """渲染阶段 2 四档消融综合报告 SUMMARY.md。"""
    winning_str = (
        f"{eval_result.winning[0]} + {eval_result.winning[1]}"
        if eval_result.winning is not None
        else "-"
    )
    lines: list[str] = [
        "# 阶段 2 跨文献混合检索四档消融评测报告",
        "",
        f"- 评测集：`{config.dataset_path}`",
        f"- 数据库后端：`{eval_result.database_backend}`",
        f"- 固定上下文 Token 预算：`{config.token_budget}` tokens（与阶段 1 保持同口径）",
        f"- 双路候选上限：`expanded_top_k = {config.expanded_top_k}`，`rerank_top_n = {config.rerank_top_n}`",
        f"- 方案 D 父块目标：`parent_target_chars = {config.parent_target_chars}`",
        f"- 参与策略：{', '.join(config.strategies)}；四档模式：{', '.join(config.modes)}",
        f"- 胜出组合：`{winning_str}`",
        "",
        "## 策略 × 四档消融核心指标汇总（仅 Answer 题，MRR / NDCG 保留原榜噪声位）",
        "",
        "| 策略 | 检索档位 | 生效模式 | 完整找齐率 | 单条证据召回 | MRR | NDCG | 证据密度 | 页保真率 | 行定位覆盖 | 检索 P50 / P95 ms |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for strategy in config.strategies:
        for mode in config.modes:
            res = eval_result.results.get((strategy, mode))
            if res is None:
                continue
            m = res.scored.metrics
            effective = ",".join(res.modes_used) if res.modes_used else mode
            lat_str = f"{float(m['p50_ms']):.2f} / {float(m['p95_ms']):.2f}"
            lines.append(
                f"| {strategy} | {mode} | {effective} | {_fmt_pct(m['evidence_set_recall'])} "
                f"| {_fmt_pct(m['evidence_recall'])} | {_fmt_num(m['mrr'])} "
                f"| {_fmt_num(m['ndcg'])} | {_fmt_pct(m['evidence_density'])} "
                f"| {_fmt_pct(m['locator_page_fidelity'])} | {_fmt_pct(m['locator_line_coverage'])} "
                f"| {lat_str} |"
            )

    lines.extend(
        [
            "",
            "## Badcase 确定性归因演变（占比为占当档 Badcase 总数比例）",
            "",
            "| 策略 | 检索档位 | 失败题数 / 总答复题 | 解析缺失 | 切块割裂 | 召回漏检 | 排序挤出预算 |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for strategy in config.strategies:
        for mode in config.modes:
            res = eval_result.results.get((strategy, mode))
            if res is None:
                continue
            m = res.scored.metrics
            bd = res.scored.badcase_breakdown
            cols = [
                f"{int(bd[b]['count'])} ({_fmt_pct(bd[b]['ratio_of_badcases'])})"
                for b in BADCASE_BUCKETS
            ]
            lines.append(
                f"| {strategy} | {mode} | {int(m['badcase_count'])} / {int(m['answer_question_count'])} "
                f"| {' | '.join(cols)} |"
            )

    lines.extend(_render_question_comparison_section(eval_result, config))
    if eval_result.qa_report is not None:
        lines.extend(_render_qa_section(eval_result.qa_report))

    lines.append("")
    return "\n".join(lines)


async def run_hybrid_eval(
    dataset: EvalDataset,
    *,
    config: HybridEvalConfig | None = None,
    blocks_by_doc: Mapping[str, BlocksDoc] | None = None,
    embed_fn: EmbedFn | None = None,
    rerank_fn: RerankFn | None = None,
    embedding_model_id: str | None = None,
    embedding_dimensions: int | None = None,
    reranker_model_id: str | None = None,
    retrieval_settings_loader: Callable[[], RetrievalSettings] = load_retrieval_settings,
    chat_fn: ChatFn | None = None,
    chat_settings_loader: Callable[[], ModelSettings] = load_settings,
) -> HybridEvalResult:
    """运行基于真实 PgHybridRetriever 的四档消融评测，生成报告与可选问答质检。"""
    cfg = config or HybridEvalConfig()
    cached_embedder, cached_reranker, eff_emb_model = _resolve_providers(
        config=cfg,
        embed_fn=embed_fn,
        rerank_fn=rerank_fn,
        embedding_model_id=embedding_model_id,
        embedding_dimensions=embedding_dimensions,
        reranker_model_id=reranker_model_id,
        retrieval_settings_loader=retrieval_settings_loader,
    )
    retriever = PgHybridRetriever(
        embed_fn=cached_embedder,
        rerank_fn=cached_reranker,
        embedding_model_id=eff_emb_model,
        settings_loader=retrieval_settings_loader,
    )
    corpus_blocks = _load_corpus_blocks(
        dataset,
        runs_dir=cfg.runs_dir,
        blocks_by_doc=blocks_by_doc,
    )

    results: dict[tuple[Strategy, RetrievalMode], ModeEvalResult] = {}
    async with EvalDatabaseContext(cfg.database_url) as db_ctx:
        assert db_ctx.session_factory is not None
        backend = db_ctx.backend
        for strategy in cfg.strategies:
            eval_project_id = f"ev_{uuid4().hex[:10]}_{strategy}"
            db_ctx.track_project(eval_project_id)
            async with db_ctx.session_factory() as session:
                chunks_art, file_id_by_doc, doc_id_by_file = await _index_strategy_corpus(
                    session,
                    retriever,
                    dataset,
                    corpus_blocks,
                    eval_project_id=eval_project_id,
                    strategy=strategy,
                    parent_target_chars=cfg.parent_target_chars,
                )
                for mode in cfg.modes:
                    results[(strategy, mode)] = await _evaluate_strategy_mode(
                        session,
                        retriever,
                        dataset,
                        chunks_art,
                        eval_project_id=eval_project_id,
                        file_id_by_doc=file_id_by_doc,
                        doc_id_by_file=doc_id_by_file,
                        strategy=strategy,
                        mode=mode,
                        config=cfg,
                    )

    winning = select_winning_config(results)
    qa_report: QAEvalReport | None = None
    if cfg.with_qa and winning is not None:
        if chat_fn is not None:
            qa_report = await run_qa_evaluation(dataset, results[winning], chat_fn=chat_fn)
        else:
            chat_cfg = chat_settings_loader()
            if chat_cfg.configured:
                qa_report = await run_qa_evaluation(
                    dataset,
                    results[winning],
                    chat_settings=chat_cfg,
                )
            else:
                print("提示：对话模型未配置，已跳过 --with-qa 问答质检。")

    cache_stats: dict[str, dict[str, int]] = {
        "embedding": cached_embedder.stats() if cached_embedder is not None else {},
        "rerank": cached_reranker.stats() if cached_reranker is not None else {},
    }
    eval_result = HybridEvalResult(
        results=results,
        winning=winning,
        database_backend=backend,
        cache_stats=cache_stats,
        qa_report=qa_report,
    )

    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(cfg.out_dir / "summary.json", build_summary_payload(eval_result, config=cfg))
    summary_md = render_hybrid_summary_markdown(eval_result, config=cfg)
    (cfg.out_dir / "SUMMARY.md").write_text(summary_md, encoding="utf-8")
    return eval_result


def _parse_strategies(raw: str) -> tuple[Strategy, ...]:
    """解析逗号分隔切块策略参数并校验合法性。"""
    parsed: list[Strategy] = []
    for item in raw.split(","):
        token = item.strip().upper()
        if not token:
            continue
        if token not in VALID_STRATEGIES:
            raise argparse.ArgumentTypeError(
                f"不支持的切块策略 {token!r}，可选：{', '.join(VALID_STRATEGIES)}"
            )
        strategy = cast(Strategy, token)
        if strategy not in parsed:
            parsed.append(strategy)
    if not parsed:
        raise argparse.ArgumentTypeError("至少需要指定一个切块策略（如 C,D）")
    return tuple(parsed)


def _parse_modes(raw: str) -> tuple[RetrievalMode, ...]:
    """解析逗号分隔检索消融档位参数并校验合法性。"""
    parsed: list[RetrievalMode] = []
    for item in raw.split(","):
        token = item.strip().lower()
        if not token:
            continue
        if token not in ABLATION_MODES:
            raise argparse.ArgumentTypeError(
                f"不支持的检索档位 {token!r}，可选：{', '.join(ABLATION_MODES)}"
            )
        mode = cast(RetrievalMode, token)
        if mode not in parsed:
            parsed.append(mode)
    if not parsed:
        raise argparse.ArgumentTypeError(
            "至少需要指定一个检索档位（如 bm25,vector,rrf,rrf_rerank）"
        )
    return tuple(parsed)


def build_arg_parser() -> argparse.ArgumentParser:
    """构造阶段 2 四档消融评测命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="阶段 2 跨文献混合检索四档消融评测管线")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="评测集 JSON 路径")
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR, help="融合快照目录")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="评测报告输出目录")
    parser.add_argument(
        "--cache-dir", type=Path, default=DEFAULT_CACHE_DIR, help="向量/重排缓存目录"
    )
    parser.add_argument(
        "--strategies",
        type=str,
        default="C,D",
        help="逗号分隔的切块策略列表（A/B/C/D），默认 C,D",
    )
    parser.add_argument(
        "--modes",
        type=str,
        default="bm25,vector,rrf,rrf_rerank",
        help="逗号分隔的四档检索模式，默认 bm25,vector,rrf,rrf_rerank",
    )
    parser.add_argument(
        "--token-budget",
        type=int,
        default=DEFAULT_TOKEN_BUDGET,
        help="固定总上下文 Token 预算，默认 1500（与阶段 1 对齐）",
    )
    parser.add_argument(
        "--expanded-top-k",
        type=int,
        default=DEFAULT_EXPANDED_TOP_K,
        help="单路召回候选上限，默认 40",
    )
    parser.add_argument(
        "--rerank-top-n",
        type=int,
        default=DEFAULT_RERANK_TOP_N,
        help="送入 Reranker 的头部候选条数，默认 20",
    )
    parser.add_argument(
        "--parent-target-chars",
        type=int,
        default=PARENT_TARGET_CHARS,
        help="方案 D 父块目标字符数，默认 1000",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="可选数据库连接串（如 postgresql+asyncpg://...）；缺省使用临时 SQLite + Alembic",
    )
    parser.add_argument(
        "--with-qa",
        action="store_true",
        help="对胜出档位运行端到端 Chat 问答质检与结构化裁判（默认关闭，零 Chat 费用）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口。"""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    strategies = _parse_strategies(args.strategies)
    modes = _parse_modes(args.modes)
    dataset = load_dataset(args.dataset)
    cfg = HybridEvalConfig(
        runs_dir=args.runs_dir,
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
        strategies=strategies,
        modes=modes,
        token_budget=args.token_budget,
        expanded_top_k=args.expanded_top_k,
        rerank_top_n=args.rerank_top_n,
        parent_target_chars=args.parent_target_chars,
        database_url=args.database_url,
        with_qa=bool(args.with_qa),
        dataset_path=args.dataset,
    )
    eval_result = asyncio.run(run_hybrid_eval(dataset, config=cfg))
    for strategy in strategies:
        for mode in modes:
            res = eval_result.results[(strategy, mode)]
            m = res.scored.metrics
            print(
                f"[{strategy}/{mode}] set_recall={float(m['evidence_set_recall']):.3f} "
                f"mrr={float(m['mrr']):.3f} ndcg={float(m['ndcg']):.3f} "
                f"density={float(m['evidence_density']):.3f}"
            )
    print(f"报告已生成：{cfg.out_dir / 'SUMMARY.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
