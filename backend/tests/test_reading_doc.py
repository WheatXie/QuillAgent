"""正向 Markdown 拼装与 max_end 二分定位回查的外部行为测试。"""

from helpers import block, line

from quill_agent.blocks import Block, BlocksDoc
from quill_agent.reading_doc import (
    LocatorIndex,
    SpanEntry,
    build_reading_doc,
)


def _doc(blocks: list[Block], *, file_id: str = "file_1", revision: int = 2) -> BlocksDoc:
    """构造测试用最小 BlocksDoc。"""
    pages = sorted({item["page"] for item in blocks}) or [1]
    return {
        "file_id": file_id,
        "parse_revision": revision,
        "engine": "hybrid",
        "page_count": max(pages),
        "pages": [
            {
                "page": page,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            }
            for page in pages
        ],
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 12,
    }


def test_build_reading_doc_filters_noise_and_renders_blocks() -> None:
    """过滤噪声与纯图片块，标题/公式/表格规范渲染且区间切片与正文逐条一致。"""
    blocks = [
        block(
            id="hdr", type="header", text="Running Header", lines=[line(0, 10, "Running Header")]
        ),
        block(id="pg", type="page_number", text="1", lines=[line(760, 770, "1")]),
        block(id="fig_empty", type="figure", text="", lines=[]),
        block(id="blank", type="text", text="   ", lines=[line(10, 20, "   ")]),
        block(
            id="t1",
            type="title",
            level=0,
            text="1.  Introduction\nOverview",
            lines=[line(20, 35, "1. Introduction"), line(35, 50, "Overview")],
            section_path=["1. Introduction Overview"],
        ),
        block(
            id="t2",
            type="title",
            level=9,
            text="1.1 Details",
            lines=[line(55, 68, "1.1 Details")],
            section_path=["1. Introduction Overview", "1.1 Details"],
        ),
        block(
            id="p1",
            type="text",
            bbox=[46.0, 70.0, 300.0, 94.0],
            text="First line\nSecond line",
            lines=[line(70, 82, "First line"), line(82, 94, "Second line")],
            section_path=["1. Introduction Overview", "1.1 Details"],
        ),
        block(
            id="f1",
            type="formula",
            bbox=[46.0, 100.0, 300.0, 130.0],
            text="fallback",
            markup="\\mathrm{Attention}(Q,K,V)",
            markup_format="latex",
            section_path=["1. Introduction Overview", "1.1 Details"],
        ),
        block(
            id="f2",
            type="formula",
            bbox=[46.0, 140.0, 300.0, 160.0],
            text="a + b = c",
            markup="",
            markup_format=None,
        ),
        block(
            id="tb1",
            type="table",
            text="raw table",
            cells=[["Model", "BLEU\nScore"], ["Base | 1", "27.3"], ["Big"]],
        ),
        block(
            id="tb2",
            type="table",
            text="fallback table text",
            markup="",
            cells=None,
        ),
        block(
            id="p_nolines",
            type="caption",
            text="  Figure 1: Architecture  ",
            lines=[],
        ),
        block(
            id="fn", type="footnote", text="Footnote text", lines=[line(700, 712, "Footnote text")]
        ),
        block(
            id="ref",
            type="reference",
            text="[1] Vaswani et al.",
            lines=[line(720, 732, "[1] Vaswani et al.")],
        ),
    ]

    reading = build_reading_doc(_doc(blocks), file_hash="sha256:abc")

    assert reading.file_id == "file_1"
    assert reading.parse_revision == 2
    assert reading.file_hash == "sha256:abc"

    expected_markdown = "\n\n".join(
        [
            "# 1. Introduction Overview",
            "###### 1.1 Details",
            "First line\nSecond line",
            "$$\n\\mathrm{Attention}(Q,K,V)\n$$",
            "$$\na + b = c\n$$",
            "| Model | BLEU Score |\n| --- | --- |\n| Base \\| 1 | 27.3 |\n| Big |  |",
            "fallback table text",
            "Figure 1: Architecture",
        ]
    )
    assert reading.markdown == expected_markdown

    emitted_ids = [span.block_id for span in reading.spans]
    assert emitted_ids == ["t1", "t2", "p1", "p1", "f1", "f2", "tb1", "tb2", "p_nolines"]
    # 噪声块与纯图片块均不进入 spans 与 markdown
    for excluded in ("Running Header", "Footnote text", "[1] Vaswani et al."):
        assert excluded not in reading.markdown

    # 多行标题压成单行记整块定位，单行标题保留行级定位 0
    assert reading.spans[0].line_index is None
    assert reading.spans[1].line_index == 0
    assert reading.spans[2].section_path == ("1. Introduction Overview", "1.1 Details")
    assert reading.spans[-1].line_index is None

    # 每条 SpanEntry 的切片必须与最终 markdown 严格一致
    expected_slices = [
        "# 1. Introduction Overview",
        "###### 1.1 Details",
        "First line",
        "Second line",
        "$$\n\\mathrm{Attention}(Q,K,V)\n$$",
        "$$\na + b = c\n$$",
        "| Model | BLEU Score |\n| --- | --- |\n| Base \\| 1 | 27.3 |\n| Big |  |",
        "fallback table text",
        "Figure 1: Architecture",
    ]
    actual_slices = [reading.markdown[span.start : span.end] for span in reading.spans]
    assert actual_slices == expected_slices


def test_locate_single_block_partial_lines() -> None:
    """5 行正文只切中间第 1~3 行时，定位精确落到 line_start=1, line_end=3。"""
    body_lines = [
        line(0, 12, "Line zero should not match"),
        line(12, 24, "Line one begins the target"),
        line(24, 36, "Line two is fully included"),
        line(36, 48, "Line three ends the target"),
        line(48, 60, "Line four should not match"),
    ]
    body = block(
        id="blk_para",
        page=3,
        type="text",
        text="\n".join(str(item["text"]) for item in body_lines),
        lines=body_lines,
    )
    reading = build_reading_doc(_doc([body], file_id="paper_9", revision=4), file_hash="hash_9")

    # 从第 1 行中段切到第 3 行中段，排除第 0 行和第 4 行
    start = reading.markdown.index("begins the target")
    end = reading.markdown.index("ends the target") + len("ends")
    locators = reading.index.locate(start, end)

    assert locators == [
        {
            "file_id": "paper_9",
            "parse_revision": 4,
            "file_hash": "hash_9",
            "page": 3,
            "block_id": "blk_para",
            "line_start": 1,
            "line_end": 3,
            "quote": "begins the target\nLine two is fully included\nLine three ends",
        }
    ]


def test_locate_cross_block_merges_adjacent_body_lines() -> None:
    """横跨标题与正文前两行时产出两条定位，且正文相邻两行自动合并为一条。"""
    title = block(
        id="blk_title",
        page=1,
        type="title",
        level=2,
        text="2. Method",
        lines=[line(10, 24, "2. Method")],
    )
    para = block(
        id="blk_body",
        page=1,
        type="text",
        text="Alpha line\nBeta line\nGamma line",
        lines=[
            line(30, 42, "Alpha line"),
            line(42, 54, "Beta line"),
            line(54, 66, "Gamma line"),
        ],
    )
    reading = build_reading_doc(_doc([title, para]), file_hash="h_cross")

    start = reading.markdown.index("Method")
    end = reading.markdown.index("Beta line") + len("Beta")
    locators = reading.index.locate(start, end)

    assert locators == [
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_cross",
            "page": 1,
            "block_id": "blk_title",
            "line_start": 0,
            "line_end": 0,
            "quote": "Method",
        },
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_cross",
            "page": 1,
            "block_id": "blk_body",
            "line_start": 0,
            "line_end": 1,
            "quote": "Alpha line\nBeta",
        },
    ]

    # 仅落在块分隔符 \n\n 内时不应命中任何块
    sep_start = reading.spans[0].end
    sep_end = reading.spans[1].start
    assert reading.index.locate(sep_start, sep_end) == []


def test_locate_across_pages() -> None:
    """横跨第 1 页末尾与第 2 页开头时，按页与块准确拆出多条定位。"""
    p1_tail = block(
        id="blk_p1",
        page=1,
        type="text",
        text="Page one line A\nPage one line B",
        lines=[line(700, 712, "Page one line A"), line(712, 724, "Page one line B")],
    )
    p2_head = block(
        id="blk_p2",
        page=2,
        type="text",
        text="Page two line A\nPage two line B",
        lines=[line(40, 52, "Page two line A"), line(52, 64, "Page two line B")],
    )
    reading = build_reading_doc(_doc([p1_tail, p2_head]), file_hash="h_pages")

    start = reading.markdown.index("Page one line B")
    end = reading.markdown.index("Page two line A") + len("Page two line A")
    locators = reading.index.locate(start, end)

    assert locators == [
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_pages",
            "page": 1,
            "block_id": "blk_p1",
            "line_start": 1,
            "line_end": 1,
            "quote": "Page one line B",
        },
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_pages",
            "page": 2,
            "block_id": "blk_p2",
            "line_start": 0,
            "line_end": 0,
            "quote": "Page two line A",
        },
    ]


def test_locate_formula_and_table_whole_block() -> None:
    """公式与二维表格命中时均按整块定位（line_start=None, line_end=None）且 quote 准确。"""
    formula = block(
        id="blk_formula",
        page=2,
        type="formula",
        text="x^2 + y^2 = z^2",
        markup="x^2 + y^2 = z^2",
        markup_format="latex",
    )
    table = block(
        id="blk_table",
        page=2,
        type="table",
        text="col1 col2",
        cells=[["Metric", "Value"], ["F1", "91.4"]],
    )
    reading = build_reading_doc(_doc([formula, table]), file_hash="h_struct")

    formula_span, table_span = reading.spans
    # 局部切公式与表格，同样应返回整块定位和精确交集 quote
    f_start = reading.markdown.index("y^2")
    f_end = reading.markdown.index("z^2") + len("z^2")
    assert reading.index.locate(f_start, f_end) == [
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_struct",
            "page": 2,
            "block_id": "blk_formula",
            "line_start": None,
            "line_end": None,
            "quote": "y^2 = z^2",
        }
    ]

    t_start = reading.markdown.index("Metric")
    t_end = reading.markdown.index("91.4") + len("91.4")
    assert reading.index.locate(t_start, t_end) == [
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_struct",
            "page": 2,
            "block_id": "blk_table",
            "line_start": None,
            "line_end": None,
            "quote": reading.markdown[t_start:t_end],
        }
    ]

    # 同时跨越公式和表格时，两个 line_index=None 的整块保持独立不合并
    both = reading.index.locate(formula_span.start, table_span.end)
    assert [(loc["block_id"], loc["line_start"], loc["line_end"]) for loc in both] == [
        ("blk_formula", None, None),
        ("blk_table", None, None),
    ]


def test_locator_index_binary_search_edges_and_nested_spans() -> None:
    """手动构造嵌套外框、无交集跳过、半包含、全包含、越界与空区间，验证 max_end 二分精确性。"""
    markdown = "0123456789abcdefghijABCDEFGHIJ0123456789"  # len == 40
    # 刻意乱序传入，验证索引内部按 start 稳定排序并计算单调 max_end
    raw_spans = (
        SpanEntry(20, 25, 1, "inner_b", "text", 2, ()),
        SpanEntry(0, 40, 1, "outer", "table", None, ()),
        SpanEntry(5, 10, 1, "inner_a", "text", 0, ()),
        SpanEntry(30, 35, 1, "tail", "text", 0, ()),
        SpanEntry(32, 38, 1, "tail", "text", 0, ()),  # 同块同行重叠
    )
    index = LocatorIndex(
        markdown=markdown,
        file_id="f_manual",
        parse_revision=1,
        file_hash="h_manual",
        spans=raw_spans,
    )

    assert [s.start for s in index.spans] == [0, 5, 20, 30, 32]
    assert index.max_end == (40, 40, 40, 40, 40)

    # 1) 落在外框内但在两个内嵌区间之间：跳过无交集的 inner_a，并在 inner_b 处提前终止
    gap_hits = index.locate(12, 18)
    assert gap_hits == [
        {
            "file_id": "f_manual",
            "parse_revision": 1,
            "file_hash": "h_manual",
            "page": 1,
            "block_id": "outer",
            "line_start": None,
            "line_end": None,
            "quote": markdown[12:18],
        }
    ]

    # 2) 半包含两个内嵌区间：命中 outer + inner_a + inner_b 且 quote 为精确交集
    partial_hits = index.locate(8, 22)
    assert [(h["block_id"], h["line_start"], h["line_end"], h["quote"]) for h in partial_hits] == [
        ("outer", None, None, markdown[8:22]),
        ("inner_a", 0, 0, markdown[8:10]),
        ("inner_b", 2, 2, markdown[20:22]),
    ]

    # 3) 全包含且越界裁剪，同时验证同块同行重叠归并（tail 两条合并为 [30, 38)）
    full_hits = index.locate(-10, 100)
    assert [(h["block_id"], h["line_start"], h["line_end"], h["quote"]) for h in full_hits] == [
        ("outer", None, None, markdown[0:40]),
        ("inner_a", 0, 0, markdown[5:10]),
        ("inner_b", 2, 2, markdown[20:25]),
        ("tail", 0, 0, markdown[30:38]),
    ]

    # 4) 空区间、反转区间、完全越界区间均返回空列表
    assert index.locate(10, 10) == []
    assert index.locate(20, 10) == []
    assert index.locate(-20, 0) == []
    assert index.locate(40, 60) == []

    # 5) 空索引查询返回空列表
    empty_index = LocatorIndex(
        markdown="",
        file_id="f_empty",
        parse_revision=1,
        file_hash="",
        spans=(),
    )
    assert empty_index.max_end == ()
    assert empty_index.locate(0, 10) == []


def test_locator_index_prefix_jump_and_non_adjacent_lines() -> None:
    """验证递增 max_end 前缀二分跳过左侧区间，且同块非相邻行不误合并。"""
    markdown = "abcdefghijklmnopqrstuvwxyz0123"  # len == 30
    spans = (
        SpanEntry(0, 4, 1, "b1", "text", 0, ()),
        SpanEntry(5, 9, 1, "b1", "text", 1, ()),
        SpanEntry(10, 22, 1, "b2", "text", 0, ()),
        SpanEntry(12, 15, 1, "b_inner", "text", 0, ()),
        SpanEntry(23, 28, 1, "b2", "text", 2, ()),  # 与 line 0 不相邻，不能合并
    )
    index = LocatorIndex(
        markdown=markdown,
        file_id="f_jump",
        parse_revision=1,
        file_hash="h_jump",
        spans=spans,
    )

    assert index.max_end == (4, 9, 22, 22, 28)

    # 查询 [16, 26)：跳过 [0,4)、[5,9) 与无交集的 [12,15)，命中 b2 的 line 0 与 line 2 且拆成两条
    hits = index.locate(16, 26)
    assert [(h["block_id"], h["line_start"], h["line_end"], h["quote"]) for h in hits] == [
        ("b2", 0, 0, markdown[16:22]),
        ("b2", 2, 2, markdown[23:26]),
    ]


def test_formula_overlap_filters_residual_text_and_preserves_locate() -> None:
    """同页 text 块被公式框覆盖 >=50% 时剔除，正常正文、公式块与回查定位均不受影响。"""
    blocks = [
        block(
            id="body_before",
            page=1,
            type="text",
            bbox=[50.0, 100.0, 450.0, 130.0],
            text="We compute scaled dot-product attention as follows:",
            lines=[line(100, 130, "We compute scaled dot-product attention as follows:")],
        ),
        block(
            id="frag_inside",
            page=1,
            type="text",
            bbox=[120.0, 160.0, 320.0, 185.0],
            text="Attention(Q, K, V) = softmax(QKT",
            lines=[line(160, 185, "Attention(Q, K, V) = softmax(QKT")],
        ),
        block(
            id="formula_main",
            page=1,
            type="formula",
            bbox=[100.0, 150.0, 400.0, 210.0],
            text="Attention(Q, K, V)",
            markup="\\mathrm{Attention}(Q, K, V) = \\mathrm{softmax}(\\frac{QK^T}{\\sqrt{d_k}})V",
            markup_format="latex",
        ),
        block(
            id="frag_half",
            page=1,
            type="text",
            bbox=[120.0, 200.0, 320.0, 220.0],  # 高度 20，其中 10pt 落在公式框内（恰好 50%）
            text=")V (1)",
            lines=[line(200, 220, ")V (1)")],
        ),
        block(
            id="body_after",
            page=1,
            type="text",
            bbox=[50.0, 240.0, 450.0, 270.0],
            text="The scaling factor counteracts large dot products.",
            lines=[line(240, 270, "The scaling factor counteracts large dot products.")],
        ),
    ]

    reading = build_reading_doc(_doc(blocks), file_hash="h_formula_filter")

    assert [span.block_id for span in reading.spans] == [
        "body_before",
        "formula_main",
        "body_after",
    ]
    assert "softmax(QKT" not in reading.markdown
    assert ")V (1)" not in reading.markdown
    assert "\\mathrm{Attention}(Q, K, V)" in reading.markdown

    # 正常正文与公式的区间定位全部精确回查
    f_start = reading.markdown.index("\\mathrm{Attention}")
    f_end = f_start + len("\\mathrm{Attention}(Q, K, V)")
    assert reading.index.locate(f_start, f_end) == [
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_formula_filter",
            "page": 1,
            "block_id": "formula_main",
            "line_start": None,
            "line_end": None,
            "quote": "\\mathrm{Attention}(Q, K, V)",
        }
    ]

    after_start = reading.markdown.index("scaling factor")
    after_end = after_start + len("scaling factor")
    assert reading.index.locate(after_start, after_end) == [
        {
            "file_id": "file_1",
            "parse_revision": 2,
            "file_hash": "h_formula_filter",
            "page": 1,
            "block_id": "body_after",
            "line_start": 0,
            "line_end": 0,
            "quote": "scaling factor",
        }
    ]


def test_formula_overlap_keeps_disjoint_and_below_threshold_text() -> None:
    """同页 text 块与公式框无交集或覆盖比例 <50% 时必须完整保留。"""
    blocks = [
        block(
            id="text_disjoint",
            page=1,
            type="text",
            bbox=[100.0, 100.0, 400.0, 140.0],
            text="Disjoint paragraph above the equation.",
            lines=[line(100, 140, "Disjoint paragraph above the equation.")],
        ),
        block(
            id="formula_box",
            page=1,
            type="formula",
            bbox=[100.0, 150.0, 400.0, 210.0],
            text="E = mc^2",
            markup="E = mc^2",
            markup_format="latex",
        ),
        block(
            id="text_slight_overlap",
            page=1,
            type="text",
            bbox=[100.0, 200.5, 400.0, 220.5],  # 高度 20，重叠 9.5pt（47.5% < 50%）
            text="Paragraph slightly touching the bottom edge.",
            lines=[line(200.5, 220.5, "Paragraph slightly touching the bottom edge.")],
        ),
    ]

    reading = build_reading_doc(_doc(blocks))

    assert [span.block_id for span in reading.spans] == [
        "text_disjoint",
        "formula_box",
        "text_slight_overlap",
    ]
    assert "Disjoint paragraph above the equation." in reading.markdown
    assert "Paragraph slightly touching the bottom edge." in reading.markdown


def test_formula_overlap_is_isolated_by_page() -> None:
    """第 1 页的公式框不得过滤第 2 页相同坐标的 text 块。"""
    shared_bbox = [100.0, 200.0, 400.0, 260.0]
    blocks = [
        block(
            id="p1_formula",
            page=1,
            type="formula",
            bbox=shared_bbox,
            text="a^2 + b^2 = c^2",
            markup="a^2 + b^2 = c^2",
            markup_format="latex",
        ),
        block(
            id="p2_text",
            page=2,
            type="text",
            bbox=shared_bbox,
            text="Page two paragraph at the exact same coordinates.",
            lines=[line(200, 260, "Page two paragraph at the exact same coordinates.")],
        ),
    ]

    reading = build_reading_doc(_doc(blocks))

    assert [span.block_id for span in reading.spans] == ["p1_formula", "p2_text"]
    assert "Page two paragraph at the exact same coordinates." in reading.markdown
    start = reading.markdown.index("Page two paragraph")
    hits = reading.index.locate(start, start + len("Page two paragraph"))
    assert len(hits) == 1
    assert hits[0]["page"] == 2
    assert hits[0]["block_id"] == "p2_text"


def test_formula_overlap_only_filters_text_type() -> None:
    """同页与公式框高度重叠的 caption、title、table 等非 text 块不会被误删。"""
    shared_bbox = [100.0, 200.0, 400.0, 260.0]
    blocks = [
        block(
            id="f_box",
            page=1,
            type="formula",
            bbox=shared_bbox,
            text="y = ax + b",
            markup="y = ax + b",
            markup_format="latex",
        ),
        block(
            id="cap_overlap",
            page=1,
            type="caption",
            bbox=shared_bbox,
            text="Figure 2: Linear relation.",
            lines=[line(200, 260, "Figure 2: Linear relation.")],
        ),
        block(
            id="title_overlap",
            page=1,
            type="title",
            level=2,
            bbox=shared_bbox,
            text="2.1 Formulation",
            lines=[line(200, 260, "2.1 Formulation")],
        ),
    ]

    reading = build_reading_doc(_doc(blocks))

    assert [span.block_id for span in reading.spans] == [
        "f_box",
        "cap_overlap",
        "title_overlap",
    ]
    assert "Figure 2: Linear relation." in reading.markdown
    assert "## 2.1 Formulation" in reading.markdown
