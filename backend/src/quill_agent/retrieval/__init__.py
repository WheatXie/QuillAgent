"""跨文献混合检索子包：对外暴露极薄 Retriever 协议、双语 BM25 工具与 PgHybridRetriever。"""

from quill_agent.retrieval.bm25 import (
    bm25_rank,
    detect_academic_intent,
    estimate_tokens,
    tokenize_bilingual,
)
from quill_agent.retrieval.hybrid import (
    PgHybridRetriever,
    build_pg_vector_search_sql,
    cosine_similarity,
    format_pg_vector,
    infer_block_type,
)
from quill_agent.retrieval.protocol import (
    IndexSummary,
    RetrievalMode,
    RetrievedChunk,
    Retriever,
    SearchRequest,
    SearchResult,
)

__all__ = [
    "IndexSummary",
    "PgHybridRetriever",
    "RetrievalMode",
    "RetrievedChunk",
    "Retriever",
    "SearchRequest",
    "SearchResult",
    "bm25_rank",
    "build_pg_vector_search_sql",
    "cosine_similarity",
    "detect_academic_intent",
    "estimate_tokens",
    "format_pg_vector",
    "infer_block_type",
    "tokenize_bilingual",
]
