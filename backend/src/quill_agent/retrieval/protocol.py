"""极薄 Retriever 抽象协议与跨文献检索公开数据结构。

上层只依赖本模块的 3 个异步方法（index_document / delete_document / search）与
不可变数据契约，底层存储实现（SQLite / PostgreSQL pgvector / 未来替换引擎）可独立演进。
"""

from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass
from typing import Literal, Protocol, runtime_checkable

from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.blocks import BlocksDoc
from quill_agent.chunking import PARENT_TARGET_CHARS, Strategy
from quill_agent.reading_doc import SourceLocator

RetrievalMode = Literal["bm25", "vector", "rrf", "rrf_rerank"]


@dataclass(frozen=True, slots=True)
class SearchRequest:
    """单次跨文献检索请求参数。"""

    project_id: str
    query: str
    _: KW_ONLY
    file_ids: Sequence[str] | None = None
    mode: RetrievalMode = "rrf_rerank"
    expanded_top_k: int = 40
    rerank_top_n: int = 20
    token_budget: int = 2400
    w_vec: float = 0.7
    w_bm25: float = 0.3
    rrf_k: int = 60


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    """单条命中分块，同时保留子块原文/定位与展开后的大模型上下文。"""

    chunk_id: str
    file_id: str
    parse_revision: int
    strategy: str
    parent_id: str | None
    content: str
    context_text: str
    section_path: tuple[str, ...]
    block_type: str
    source_locators: list[SourceLocator]
    score: float
    bm25_rank: int | None
    vector_rank: int | None
    rerank_score: float | None
    original_rank: int


@dataclass(frozen=True, slots=True)
class SearchResult:
    """检索最终产出：Token 预算截断后的 hits、完整排序候选与耗时统计。"""

    hits: list[RetrievedChunk]
    candidates: list[RetrievedChunk]
    used_tokens: int
    mode_used: RetrievalMode
    latency_ms: float


@dataclass(frozen=True, slots=True)
class IndexSummary:
    """单篇文献建索引的落库统计摘要。"""

    file_id: str
    parse_revision: int
    strategy: str
    chunk_count: int
    parent_count: int
    embedded_count: int
    model_id: str


@runtime_checkable
class Retriever(Protocol):
    """极薄检索器协议：建索引、删索引、跨文献检索。"""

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
    ) -> IndexSummary:
        """切块并写入文本与向量索引，同 file_id 先清旧数据再重建。"""
        ...

    async def delete_document(self, db: AsyncSession, *, file_id: str) -> int:
        """删除指定文献的全部切块与级联向量，返回删除的切块行数。"""
        ...

    async def search(self, db: AsyncSession, request: SearchRequest) -> SearchResult:
        """在指定项目（及可选文献白名单）范围内执行混合检索与预算截断。"""
        ...
