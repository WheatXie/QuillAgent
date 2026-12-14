"""块结构的单元测试：身份、排序、标题定级、旧产物升级。"""

from helpers import block

from quill_agent.blocks import (
    match_key,
    new_block_id,
    squash,
    title_level,
    upgrade_doc,
)


def test_new_block_id_has_prefix_and_is_unique() -> None:
    """身份带 blk_ 前缀，连着给一千个不重复。"""
    ids = {new_block_id() for _ in range(1000)}
    assert len(ids) == 1000
    assert all(item.startswith("blk_") and len(item) == 12 for item in ids)


def test_squash_removes_every_whitespace() -> None:
    """去空白要连全角空格与换行一起，比对时不受断行影响。"""
    assert squash("观察\n[10,11,35]\n，早期 文献") == "观察[10,11,35]，早期文献"


def test_match_key_uses_page_text_head_and_type() -> None:
    """三键里文本截到四十字，超长部分不参与比对。"""
    long_text = "正文" * 40
    key = match_key(block(page=7, type="text", text=long_text))
    assert key == (7, squash(long_text)[:40], "text")


def test_title_level_by_numbering() -> None:
    """有编号按点号数定级，不管字号。"""
    assert title_level("2 相关工作", 18.0, 10.0) == 1
    assert title_level("2.1 前人的尝试", 18.0, 10.0) == 2
    assert title_level("3.2.1 细节", 18.0, 10.0) == 3


def test_title_level_by_size_when_unnumbered() -> None:
    """无编号看字号与正文的比例，一点六倍算一级、一点二五倍算二级。"""
    assert title_level("Related Work", 16.0, 10.0) == 1
    assert title_level("Related Work", 13.0, 10.0) == 2
    assert title_level("Related Work", 11.0, 10.0) == 0


def test_upgrade_doc_fills_missing_fields() -> None:
    """旧产物只有基础字段，升级后 21 个字段齐全，身份重新给。"""
    raw = {
        "file_id": "f1",
        "page_count": 1,
        "pages": [],
        "blocks": [{"page": 1, "bbox": [0, 0, 10, 10], "type": "text", "text": "旧块"}],
    }
    doc = upgrade_doc(raw)
    assert doc["engine"] == "pymupdf"
    assert doc["parse_revision"] == 1
    one = doc["blocks"][0]
    assert one["id"].startswith("blk_")
    assert one["source_order"] == 0
    assert one["reading_order"] == 0
    assert one["content_source"] == "pymupdf"
    assert one["section_path"] == []
    assert one["replaced_block_ids"] == []
