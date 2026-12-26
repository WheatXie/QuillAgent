"""检索倒排缓存的复用、隔离与容量阈值测试。"""

from collections.abc import Iterator

import pytest

from quill_agent.retrieval import bm25 as bm25_module
from quill_agent.retrieval import bm25_rank


@pytest.fixture(autouse=True)
def _clean_search_cache() -> Iterator[None]:
    """确保每个用例从空缓存开始且不污染后续测试。"""
    bm25_module.clear_search_cache()
    yield
    bm25_module.clear_search_cache()


def test_repeated_query_reuses_postings() -> None:
    """同一有序语料反复查询只构建一次倒排表。"""
    docs = (("c1", "alpha beta"), ("c2", "beta gamma"))
    assert len(bm25_rank(docs, "beta", top_k=2)) == 2
    assert bm25_rank(docs, "alpha", top_k=2)[0][0] == "c1"
    info = bm25_module._cached_postings.cache_info()
    assert (info.hits, info.misses, info.currsize) == (1, 1, 1)


def test_cache_isolates_changed_text_subset_order_and_clear() -> None:
    """同 ID 改文本、缩子集、换顺序或清空缓存后均不复用旧倒排表。"""
    docs = (("c1", "alpha beta"), ("c2", "alpha gamma"))
    assert len(bm25_rank(docs, "alpha", top_k=5)) == 2
    assert bm25_module._cached_postings.cache_info().misses == 1

    changed = (("c1", "delta beta"), ("c2", "alpha gamma"))
    assert bm25_rank(changed, "delta", top_k=5)[0][0] == "c1"
    assert bm25_module._cached_postings.cache_info().misses == 2

    assert bm25_rank(docs[:1], "alpha", top_k=5)[0][0] == "c1"
    assert bm25_module._cached_postings.cache_info().misses == 3

    reordered = (docs[1], docs[0])
    assert [cid for cid, _ in bm25_rank(reordered, "alpha", top_k=5)] == ["c1", "c2"]
    assert bm25_module._cached_postings.cache_info().misses == 4

    bm25_module.clear_search_cache()
    assert bm25_module._cached_postings.cache_info().currsize == 0
    assert bm25_rank(docs, "alpha", top_k=5)
    info = bm25_module._cached_postings.cache_info()
    assert (info.hits, info.misses, info.currsize) == (0, 1, 1)


def test_oversized_corpus_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """超过可配置字符阈值时仍检索但绝不保留倒排表。"""
    monkeypatch.setattr(bm25_module, "MAX_CACHED_CHARS", 5)
    docs = (("c1", "alpha beta"),)
    assert bm25_rank(docs, "alpha", top_k=1)[0][0] == "c1"
    assert bm25_rank(docs, "beta", top_k=1)[0][0] == "c1"
    info = bm25_module._cached_postings.cache_info()
    assert (info.hits, info.misses, info.currsize) == (0, 0, 0)
