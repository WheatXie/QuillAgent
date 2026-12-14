"""融合的单元测试：三种判据各走一条路，正文永远不丢，双栏顺序不动。"""

from typing import Any

from helpers import block, line

from quill_agent.blocks import Block, BlocksDoc
from quill_agent.merge import COVER, fuse, overlap


def _doc(blocks: list[Block], *, engine: str = "pymupdf") -> BlocksDoc:
    return {
        "file_id": "f1",
        "parse_revision": 1,
        "engine": engine,  # type: ignore[typeddict-item]
        "page_count": 1,
        "pages": [
            {
                "page": 1,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            }
        ],
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 10,
    }


def test_overlap_is_ratio_of_source_covered() -> None:
    """被完全包住是 1，只碰一角接近 0。"""
    outer = [0.0, 0.0, 100.0, 100.0]
    assert overlap([10.0, 10.0, 20.0, 20.0], outer) == 1.0
    assert overlap([0.0, 0.0, 100.0, 100.0], [0.0, 0.0, 50.0, 100.0]) == 0.5
    assert overlap([200.0, 200.0, 210.0, 210.0], outer) == 0.0


def test_table_replaces_overlapping_block() -> None:
    """表格只要盖住三成，就把那块正文让出来，行框随过去。"""
    body = block(text="表里的字", bbox=[0.0, 0.0, 300.0, 100.0], lines=[line(0, 12)])
    table = block(
        type="table",
        text="a | b",
        markup="<table><tr><td>a</td><td>b</td></tr></table>",
        markup_format="html",
        bbox=[0.0, 0.0, 300.0, 100.0],
        cells=[["a", "b"]],
        content_source="mineru",
        geometry_source="mineru",
    )
    fused = fuse(_doc([body]), _doc([table], engine="mineru"))
    hits = [item for item in fused["blocks"] if item["type"] == "table"]
    assert fused["engine"] == "hybrid"
    assert len(hits) == 1
    assert hits[0]["replaced_block_ids"] == [body["id"]]
    # 行框继承自正文块，高亮仍能落到行
    assert hits[0]["lines"] == body["lines"]
    assert hits[0]["geometry_source"] == "pymupdf"
    # 表格 HTML 摊成二维视图
    assert hits[0]["cells"] == [["a", "b"]]


def test_formula_inside_long_paragraph_splits_in_three() -> None:
    """公式整块落在长正文里，正文够长就拆成头、公式、尾三段。"""
    # 公式占 48 到 60 这一段，正文行绕开它，和排版里公式单独一行一样
    tops = [0, 12, 24, 36, 60, 72, 84, 96, 108]
    lines = [line(y, y + 12, f"第{i}行正文够长用来占位置") for i, y in enumerate(tops)]
    body = block(
        text="\n".join(str(item["text"]) for item in lines),
        bbox=[0.0, 0.0, 300.0, 120.0],
        lines=lines,
    )
    formula = block(
        type="formula",
        text="\\frac{a}{b}",
        markup="\\frac{a}{b}",
        markup_format="latex",
        bbox=[46.0, 48.0, 120.0, 60.0],
        content_source="mineru",
        geometry_source="mineru",
    )
    fused = fuse(_doc([body]), _doc([formula], engine="mineru"))
    kinds = [item["type"] for item in fused["blocks"]]
    assert kinds == ["text", "formula", "text"]
    head, middle, tail = fused["blocks"]
    assert head["id"] == body["id"]
    assert middle["markup_format"] == "latex"
    assert len(head["lines"]) + len(tail["lines"]) == len(lines)
    assert middle["replaced_block_ids"] == [body["id"]]


def test_formula_covering_most_of_block_replaces_it() -> None:
    """正文块几乎只有公式时整块换掉，不留空壳。"""
    body = block(text="E = mc^2", bbox=[0.0, 0.0, 200.0, 30.0], lines=[line(0, 30, "E = mc^2")])
    formula = block(
        type="formula",
        text="E = mc^2",
        markup="E=mc^2",
        markup_format="latex",
        bbox=[0.0, 0.0, 200.0, 30.0],
        content_source="mineru",
        geometry_source="mineru",
    )
    fused = fuse(_doc([body]), _doc([formula], engine="mineru"))
    assert [item["type"] for item in fused["blocks"]] == ["formula"]


def test_weak_cover_keeps_original_block() -> None:
    """只搭上一点边就不动，宁可公式没结构，也不丢正文。"""
    body = block(text="正文一整段", bbox=[0.0, 0.0, 300.0, 100.0], lines=[line(0, 12)])
    formula = block(
        type="formula",
        text="x",
        bbox=[0.0, 80.0, 300.0, 100.0],
        content_source="mineru",
        geometry_source="mineru",
    )
    fused = fuse(_doc([body]), _doc([formula], engine="mineru"))
    kinds = [item["type"] for item in fused["blocks"]]
    # 正文原样保留，公式按独立块并在一旁
    assert kinds == ["text", "formula"]
    assert fused["blocks"][0]["id"] == body["id"]


def test_cover_constant_matches_documented_threshold() -> None:
    """阈值是公开约定，改它要同步改文档。"""
    assert COVER == 0.5


def test_reading_order_is_rebuilt_across_pages() -> None:
    """融合后整篇重编阅读顺序，页码小的在前。"""
    first = block(page=1, bbox=[0.0, 100.0, 300.0, 120.0], text="第一页下面的块")
    second = block(page=2, bbox=[0.0, 0.0, 300.0, 20.0], text="第二页上面的块")
    fused = fuse(_doc([first, second]), _doc([], engine="mineru"))
    assert [item["reading_order"] for item in fused["blocks"]] == [0, 1]


def _mineru(**overrides: Any) -> Block:
    """造一个 MinerU 命中块，来源两栏都标 mineru。"""
    return block(content_source="mineru", geometry_source="mineru", **overrides)


def test_two_column_page_keeps_left_column_before_right() -> None:
    """左栏底块的 y 比右栏顶块还大，融合后仍是左栏两块全读完再读右栏。"""
    left_top = block(bbox=[40.0, 100.0, 290.0, 600.0], text="左栏上半页")
    left_bottom = block(bbox=[40.0, 600.0, 290.0, 740.0], text="左栏下半页")
    right_top = block(bbox=[320.0, 100.0, 570.0, 400.0], text="右栏上半页")
    right_bottom = block(bbox=[320.0, 400.0, 570.0, 740.0], text="右栏下半页")
    table = _mineru(
        type="table",
        text="右栏表格",
        markup="<table><tr><td>1</td></tr></table>",
        markup_format="html",
        bbox=[320.0, 400.0, 570.0, 740.0],
    )
    fused = fuse(
        _doc([left_top, left_bottom, right_top, right_bottom]), _doc([table], engine="mineru")
    )
    assert [item["id"] for item in fused["blocks"]] == [
        left_top["id"],
        left_bottom["id"],
        right_top["id"],
        table["id"],
    ]
    # 阅读顺序按融合后的列表重编，块的 id 不动
    assert [item["reading_order"] for item in fused["blocks"]] == [0, 1, 2, 3]


def test_table_stands_where_its_first_covered_block_was() -> None:
    """表格盖住左栏后两块，就站在左栏第二块的位置，不下沉也不去页首。"""
    left_head = block(
        bbox=[40.0, 100.0, 290.0, 200.0], text="左栏表前的正文", section_path=["2 Method"]
    )
    left_first = block(
        bbox=[40.0, 200.0, 290.0, 260.0], text="表里第一行", section_path=["2 Method"]
    )
    left_second = block(bbox=[40.0, 260.0, 290.0, 320.0], text="表里第二行")
    right = block(bbox=[320.0, 100.0, 570.0, 500.0], text="右栏正文", section_path=["2 Method"])
    table = _mineru(
        type="table",
        text="表格",
        markup="<table><tr><td>1</td></tr></table>",
        markup_format="html",
        bbox=[40.0, 200.0, 290.0, 320.0],
    )
    fused = fuse(_doc([left_head, left_first, left_second, right]), _doc([table], engine="mineru"))
    kinds = [item["type"] for item in fused["blocks"]]
    assert kinds == ["text", "table", "text"]
    adopted = fused["blocks"][1]
    assert adopted["replaced_block_ids"] == [left_first["id"], left_second["id"]]
    # 被替换正文块的章节路径跟到表格上，首个非空的那条算
    assert adopted["section_path"] == ["2 Method"]


def test_split_formula_keeps_order_and_inherits_section_path() -> None:
    """公式拆三段时前文、公式、后文原地排好，章节路径跟着正文块。"""
    tops = [0, 12, 24, 36, 60, 72, 84, 96, 108]
    lines = [line(y, y + 12, f"第{i}行正文够长用来占位置") for i, y in enumerate(tops)]
    body = block(
        text="\n".join(str(item["text"]) for item in lines),
        bbox=[0.0, 0.0, 300.0, 120.0],
        lines=lines,
        section_path=["4 Experiments", "4.2 Settings"],
    )
    formula = _mineru(
        type="formula",
        text="\\frac{a}{b}",
        markup="\\frac{a}{b}",
        markup_format="latex",
        bbox=[46.0, 48.0, 120.0, 60.0],
    )
    fused = fuse(_doc([body]), _doc([formula], engine="mineru"))
    assert [item["type"] for item in fused["blocks"]] == ["text", "formula", "text"]
    for item in fused["blocks"]:
        assert item["section_path"] == ["4 Experiments", "4.2 Settings"]


def test_loose_hit_lands_between_its_same_column_neighbours() -> None:
    """没盖住正文的孤立公式，插到同栏竖直最近的邻居旁，双栏顺序不动。"""
    left_top = block(bbox=[40.0, 100.0, 290.0, 300.0], text="左栏上半页")
    left_bottom = block(bbox=[40.0, 300.0, 290.0, 500.0], text="左栏下半页")
    right_top = block(
        bbox=[320.0, 100.0, 570.0, 300.0], text="右栏上半页", section_path=["3 Results"]
    )
    right_bottom = block(bbox=[320.0, 300.0, 570.0, 500.0], text="右栏下半页")
    formula = _mineru(type="formula", text="x", bbox=[320.0, 200.0, 570.0, 230.0])
    fused = fuse(
        _doc([left_top, left_bottom, right_top, right_bottom]),
        _doc([formula], engine="mineru"),
    )
    assert [item["id"] for item in fused["blocks"]] == [
        left_top["id"],
        left_bottom["id"],
        right_top["id"],
        formula["id"],
        right_bottom["id"],
    ]
    # 孤立公式没替换任何正文块，章节路径跟着身旁这块正文走
    assert fused["blocks"][3]["section_path"] == ["3 Results"]
