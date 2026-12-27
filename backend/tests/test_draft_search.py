"""编辑中的原句定位和相似段落必须区分。"""

from quill_agent.retrieval import bm25
from quill_agent.studio.search import literal_search, search_draft


def test_latest_snapshot_is_visible_and_cannot_reuse_old_phrase() -> None:
    """当前稿件的大小写与换行不影响字面定位，不执行正则语法。"""
    rows = [("a", "全角ＡＢＣ \n 第一组（25%）"), ("b", "第二组（45%）")]
    assert literal_search(rows, "abc 第一组(25%)")[0]["block_id"] == "a"
    assert literal_search(rows, ".*") == []
    assert literal_search(rows, "", limit=1) == []
    rows[0] = ("a", "第一组（30%）")
    assert search_draft(rows, "第一组（25%）", mode="literal") == []
    assert search_draft(rows, "第一组（30%）")[0]["match"] == "literal"
    assert all(hit["match"] == "keywords" for hit in search_draft(rows, "第一组（25%）"))


def test_volatile_ranking_does_not_store_draft_text() -> None:
    """共用同一打分器，改稿不在阅读缓存上创建快照。"""
    rows = [("alpha", "method beta beta"), ("beta", "method delta")]
    reference = bm25.bm25_rank(rows, "beta", top_k=2)
    before = bm25._cached_postings.cache_info()
    assert bm25.volatile_bm25(rows, "beta", top_k=2) == reference
    assert bm25.volatile_bm25([("draft", "testing alpha")], "alpha", top_k=2)
    assert before == bm25._cached_postings.cache_info()
