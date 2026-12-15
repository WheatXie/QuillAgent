"""4 套递进切块策略（A/B/C/D）的外部行为单元测试与压力测试。"""

import json
import time
from pathlib import Path
from typing import cast

import pytest
from helpers import block, line

from quill_agent.blocks import Block, BlocksDoc, upgrade_doc
from quill_agent.chunking import (
    CHILD_MAX_OVERLAP,
    CHUNK_MAX_OVERLAP,
    PARENT_TARGET_CHARS,
    VALID_STRATEGIES,
    ChunkSet,
    Strategy,
    chunk_reading_doc,
)
from quill_agent.reading_doc import ReadingDoc, build_reading_doc

HYBRID_DIR = Path(__file__).resolve().parents[2] / "eval" / "runs" / "hybrid"


def _doc(blocks: list[Block], *, file_id: str = "paper_1", revision: int = 1) -> BlocksDoc:
    """构造最小 BlocksDoc。"""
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
        "elapsed_ms": 10,
    }


def _assert_core_invariants(doc: ReadingDoc, result: ChunkSet) -> None:
    """校验所有策略共享的硬不变量：切片一致、定位一致、无零宽泄漏、全覆盖。"""
    for chunk in result.chunks:
        assert chunk.strategy == result.strategy
        assert chunk.file_id == doc.file_id
        assert 0 <= chunk.start < chunk.end <= len(doc.markdown)
        assert chunk.content == doc.markdown[chunk.start : chunk.end]
        assert "\u200b" not in chunk.content
        assert chunk.source_locators == doc.index.locate(chunk.start, chunk.end)

    for prev, nxt in zip(result.chunks, result.chunks[1:], strict=False):
        assert prev.start < nxt.start

    covered = bytearray(len(doc.markdown))
    for chunk in result.chunks:
        covered[chunk.start : chunk.end] = b"\x01" * (chunk.end - chunk.start)
    for span in doc.spans:
        for pos in range(span.start, span.end):
            if not doc.markdown[pos].isspace():
                assert covered[pos], f"字符偏移 {pos} 未被任何分块覆盖"


def _max_adjacent_overlap(result: ChunkSet) -> int:
    """计算相邻分块之间的最大字符重叠长度。"""
    return max(
        (
            max(0, prev.end - nxt.start)
            for prev, nxt in zip(result.chunks, result.chunks[1:], strict=False)
        ),
        default=0,
    )


def test_empty_noise_and_single_char_documents() -> None:
    """空文档、纯噪声文档返回空分块；单字符文档在 4 套策略下均正常产出 1 个分块。"""
    empty_doc = build_reading_doc(_doc([]))
    noise_doc = build_reading_doc(
        _doc(
            [
                block(id="h1", type="header", text="Header", lines=[line(0, 10, "Header")]),
                block(id="p1", type="page_number", text="1", lines=[line(770, 780, "1")]),
                block(id="f1", type="footnote", text="Note", lines=[line(720, 730, "Note")]),
                block(id="r1", type="reference", text="[1] Ref", lines=[line(740, 750, "[1] Ref")]),
            ]
        )
    )
    for reading in (empty_doc, noise_doc):
        for strategy in VALID_STRATEGIES:
            res = chunk_reading_doc(reading, strategy=strategy, doc_title="Empty Paper")
            assert res == ChunkSet(strategy=strategy, chunks=[], parents={})

    single_doc = build_reading_doc(
        _doc(
            [
                block(
                    id="only",
                    type="text",
                    text="A",
                    lines=[line(10, 20, "A")],
                    section_path=["Intro"],
                )
            ]
        )
    )
    for strategy in VALID_STRATEGIES:
        res = chunk_reading_doc(single_doc, strategy=strategy, doc_title="Mini")
        _assert_core_invariants(single_doc, res)
        assert len(res.chunks) == 1
        assert res.chunks[0].content == "A"
        assert res.chunks[0].start == 0
        assert res.chunks[0].end == 1
        if strategy == "D":
            assert len(res.parents) == 1
            pid = res.chunks[0].parent_id
            assert pid is not None and pid in res.parents
        else:
            assert res.parents == {}
            assert res.chunks[0].parent_id is None


def test_invalid_strategy_raises_value_error() -> None:
    """非法策略名必须显式抛出 ValueError。"""
    reading = build_reading_doc(
        _doc([block(id="b1", type="text", text="Hello", lines=[line(0, 10, "Hello")])])
    )
    for bad in ("E", "b", "", "AB"):
        with pytest.raises(ValueError, match="Unsupported chunking strategy"):
            chunk_reading_doc(reading, strategy=cast(Strategy, bad))


def test_strategy_a_maps_blocks_one_to_one_by_page_and_block_id() -> None:
    """方案 A 按 (page, block_id) 归并多行块 1:1 产出分块，跨页同 block_id 不误合并。"""
    blocks = [
        block(
            id="shared_id",
            page=1,
            type="text",
            text="Page 1 line 1\nPage 1 line 2",
            lines=[line(10, 22, "Page 1 line 1"), line(22, 34, "Page 1 line 2")],
            section_path=["1. Intro"],
        ),
        block(
            id="shared_id",
            page=2,
            type="text",
            bbox=[46.0, 10.0, 300.0, 34.0],
            text="Page 2 line 1\nPage 2 line 2",
            lines=[line(10, 22, "Page 2 line 1"), line(22, 34, "Page 2 line 2")],
            section_path=["2. Method"],
        ),
        block(
            id="f1",
            page=2,
            type="formula",
            bbox=[46.0, 50.0, 300.0, 80.0],
            text="x = y",
            markup="x = y",
            markup_format="latex",
            section_path=["2. Method"],
        ),
    ]
    reading = build_reading_doc(_doc(blocks))
    res = chunk_reading_doc(reading, strategy="A", doc_title="Ignored By A")

    _assert_core_invariants(reading, res)
    assert res.parents == {}
    assert len(res.chunks) == 3
    assert [c.content for c in res.chunks] == [
        "Page 1 line 1\nPage 1 line 2",
        "Page 2 line 1\nPage 2 line 2",
        "$$\nx = y\n$$",
    ]
    assert all(c.search_text == c.content for c in res.chunks)
    assert [c.section_path for c in res.chunks] == [("1. Intro",), ("2. Method",), ("2. Method",)]
    assert res.chunks[0].source_locators[0]["page"] == 1
    assert res.chunks[0].source_locators[0]["line_start"] == 0
    assert res.chunks[0].source_locators[0]["line_end"] == 1
    assert res.chunks[1].source_locators[0]["page"] == 2


def test_strategy_b_recursive_split_overlap_and_short_merge() -> None:
    """方案 B 自动合并短正文段、按优先级递归切分超长段，且严格保证重叠 <= 80 字符。"""
    short_blocks = [
        block(
            id=f"s{i}",
            type="text",
            text=f"Short note {i}: brief observation.",
            lines=[line(i * 12.0, (i + 1) * 12.0, f"Short note {i}: brief observation.")],
        )
        for i in range(4)
    ]
    long_sentences = " ".join(
        f"Sentence {i} reports a BLEU score of 27.{i % 9} on the benchmark dataset."
        for i in range(25)
    )
    long_block = block(
        id="long_body",
        type="text",
        text=long_sentences,
        lines=[line(100, 300, long_sentences)],
    )
    reading = build_reading_doc(_doc([*short_blocks, long_block]))
    res = chunk_reading_doc(reading, strategy="B")

    _assert_core_invariants(reading, res)
    assert res.parents == {}
    assert len(res.chunks) >= 3
    # 4 条极短正文（总计约 140 字）必须被合并进首块，不拆成 4 个碎块
    for i in range(4):
        assert f"Short note {i}" in res.chunks[0].content
    # 相邻重叠严格 <= 80 且非零（长段落被切分后应具备上下文重叠）
    max_ov = _max_adjacent_overlap(res)
    assert 0 < max_ov <= CHUNK_MAX_OVERLAP
    # 小数 27.x 不被句点误切
    for chunk in res.chunks:
        assert not chunk.content.endswith("27.")


def test_strategy_b_protects_formulas_and_does_not_merge_across_atoms() -> None:
    """公式块（含超长 >500 字独立公式与行内 $$...$$）不被切断，短正文不跨原子块合并。"""
    huge_latex = " + ".join(f"\\alpha_{{{i}}} x_{{{i}}}^{{2}}" for i in range(45))
    inline_formula = "$$\\mathrm{Attention}(Q,K,V)=\\mathrm{softmax}(QK^T/\\sqrt{d_k})V$$"
    long_with_inline = (
        ("Context sentence before equation explains the design. " * 7)
        + inline_formula
        + (" Context sentence after equation analyzes convergence." * 7)
    )
    blocks = [
        block(
            id="pre",
            type="text",
            bbox=[46.0, 10.0, 300.0, 22.0],
            text="Short before.",
            lines=[line(10, 22, "Short before.")],
        ),
        block(
            id="huge_eq",
            type="formula",
            bbox=[46.0, 30.0, 300.0, 70.0],
            text=huge_latex,
            markup=huge_latex,
            markup_format="latex",
        ),
        block(
            id="post",
            type="text",
            bbox=[46.0, 80.0, 300.0, 92.0],
            text="Short after.",
            lines=[line(80, 92, "Short after.")],
        ),
        block(
            id="inline_para",
            type="text",
            bbox=[46.0, 110.0, 300.0, 200.0],
            text=long_with_inline,
            lines=[line(110, 200, long_with_inline)],
        ),
    ]
    reading = build_reading_doc(_doc(blocks))
    res = chunk_reading_doc(reading, strategy="B")

    _assert_core_invariants(reading, res)
    assert _max_adjacent_overlap(res) <= CHUNK_MAX_OVERLAP

    # 短正文不能跨越原子公式块合并
    assert res.chunks[0].content == "Short before."
    assert res.chunks[1].content == f"$$\n{huge_latex}\n$$"
    assert len(res.chunks[1].content) > 500
    assert "Short after." not in res.chunks[0].content

    # 任何分块中都不能出现成对破坏的 $$，且行内公式完整出现在某分块中
    assert all(chunk.content.count("$$") % 2 == 0 for chunk in res.chunks)
    assert any(inline_formula in chunk.content for chunk in res.chunks)


def test_strategy_b_large_table_zero_width_header_and_row_protection() -> None:
    """跨块大表逐行切分不断行；第 2 块起仅在 search_text 注入零宽表头，content 与定位零偏移。"""
    cells = [["Model", "Params", "BLEU", "Notes"]]
    cells.extend(
        [f"Transformer-Variant-{i:02d}", f"{65 + i}M", f"{27.0 + i * 0.1:.1f}", "WMT14 EN-DE eval"]
        for i in range(18)
    )
    table_block = block(
        id="big_tbl",
        page=4,
        type="table",
        text="raw",
        cells=cells,
        section_path=["4. Results"],
    )
    reading = build_reading_doc(_doc([table_block], file_id="tbl_paper", revision=3), file_hash="h")
    res = chunk_reading_doc(reading, strategy="B")

    _assert_core_invariants(reading, res)
    assert len(res.chunks) >= 3
    assert _max_adjacent_overlap(res) == 0

    expected_zw = "\u200b| Model | Params | BLEU | Notes |\n\u200b| --- | --- | --- | --- |\n"
    # 首块包含真实表头，不注入零宽表头
    assert res.chunks[0].content.startswith("| Model | Params | BLEU | Notes |")
    assert res.chunks[0].search_text == res.chunks[0].content
    assert "\u200b" not in res.chunks[0].search_text

    # 后续每块：content 仍严格等于原文数据行切片，search_text 开头注入零宽表头
    for cont in res.chunks[1:]:
        assert cont.content == reading.markdown[cont.start : cont.end]
        assert "\u200b" not in cont.content
        assert cont.search_text == expected_zw + cont.content
        assert cont.source_locators == reading.index.locate(cont.start, cont.end)
        assert cont.source_locators[0]["block_id"] == "big_tbl"
        assert cont.source_locators[0]["page"] == 4
        # 每一行都是完整表格行，绝不拦腰切断
        for row_line in cont.content.splitlines():
            assert row_line.startswith("| ") and row_line.endswith(" |")


def test_strategy_c_section_isolation_and_context_prefix_variants() -> None:
    """方案 C 严守章节隔离（短块合并与重叠均不跨节），并优雅拼接标题与章节上下文前缀。"""
    sec1_text = "Section one sentence. " * 26  # > 500 chars
    sec2_short = "Tiny section two body."
    sec3_short = "Tiny section three body."
    cells = [
        ["Metric", "Score"],
        *[[f"Task-{i:02d}", f"{80 + i}.5% accuracy result"] for i in range(18)],
    ]
    blocks = [
        block(
            id="t1",
            type="title",
            level=1,
            text="1. Intro",
            lines=[line(10, 22, "1. Intro")],
            section_path=["1. Intro"],
        ),
        block(
            id="b1",
            type="text",
            text=sec1_text,
            lines=[line(25, 100, sec1_text)],
            section_path=["1. Intro"],
        ),
        block(
            id="b2",
            type="text",
            text=sec2_short,
            lines=[line(110, 122, sec2_short)],
            section_path=["2. Setup", "2.1 Data"],
        ),
        block(
            id="b3",
            type="text",
            text=sec3_short,
            lines=[line(130, 142, sec3_short)],
            section_path=["3. Conclusion"],
        ),
        block(
            id="t_res",
            type="table",
            text="tbl",
            cells=cells,
            section_path=["3. Conclusion"],
        ),
    ]
    reading = build_reading_doc(_doc(blocks))
    res = chunk_reading_doc(reading, strategy="C", doc_title="Attention Paper")

    _assert_core_invariants(reading, res)
    assert res.parents == {}
    assert _max_adjacent_overlap(res) <= CHUNK_MAX_OVERLAP

    # 跨章节的相邻分块不得合并且重叠为 0
    for prev, nxt in zip(res.chunks, res.chunks[1:], strict=False):
        if prev.section_path != nxt.section_path:
            assert nxt.start >= prev.end

    sec2_chunks = [c for c in res.chunks if c.section_path == ("2. Setup", "2.1 Data")]
    assert len(sec2_chunks) == 1
    assert sec2_chunks[0].content == sec2_short
    assert sec2_chunks[0].search_text == f"[Attention Paper > 2. Setup > 2.1 Data]\n{sec2_short}"

    # 章节内跨块大表续块同时包含章节前缀与零宽表头，content 不被污染
    zw_chunks = [c for c in res.chunks if "\u200b" in c.search_text]
    assert len(zw_chunks) >= 1
    for zc in zw_chunks:
        assert zc.search_text.startswith(
            "[Attention Paper > 3. Conclusion]\n\u200b| Metric | Score |\n"
        )
        assert "\u200b" not in zc.content

    # 无 doc_title / 无 section_path / 两者均空时，不产生空 " > " 或 "[]"
    no_sec_doc = build_reading_doc(
        _doc([block(id="p0", type="text", text="Plain body.", lines=[line(0, 12, "Plain body.")])])
    )
    only_title = chunk_reading_doc(no_sec_doc, strategy="C", doc_title="Solo Title")
    assert only_title.chunks[0].search_text == "[Solo Title]\nPlain body."
    neither = chunk_reading_doc(no_sec_doc, strategy="C", doc_title="")
    assert neither.chunks[0].search_text == "Plain body."

    no_title = chunk_reading_doc(reading, strategy="C", doc_title="")
    sec2_no_title = [c for c in no_title.chunks if c.section_path == ("2. Setup", "2.1 Data")]
    assert sec2_no_title[0].search_text == f"[2. Setup > 2.1 Data]\n{sec2_short}"


def test_strategy_b_chinese_punctuation_and_hard_split_with_inline_formula() -> None:
    """方案 B 支持中文句末标点递归切分，并在无标点超长串保底硬切时完整保留行内公式。"""
    zh_text = "".join(f"第{i}句描述实验配置与指标变化情况。" for i in range(40))
    inline_eq = "$$\\int_0^\\infty e^{-x^2} dx = \\frac{\\sqrt{\\pi}}{2}$$"
    unpunctuated = ("a" * 320) + inline_eq + ("b" * 320)
    reading = build_reading_doc(
        _doc(
            [
                block(id="zh", type="text", text=zh_text, lines=[line(0, 20, zh_text)]),
                block(id="raw", type="text", text=unpunctuated, lines=[line(30, 50, unpunctuated)]),
            ]
        )
    )
    res = chunk_reading_doc(reading, strategy="B")

    _assert_core_invariants(reading, res)
    assert _max_adjacent_overlap(res) <= CHUNK_MAX_OVERLAP
    assert all(chunk.content.count("$$") % 2 == 0 for chunk in res.chunks)
    assert any(inline_eq in chunk.content for chunk in res.chunks)


def test_strategy_b_single_oversized_table_row_never_splits_mid_row() -> None:
    """单条表格数据行超过 500 字符时整行保留且后续行仍注入零宽表头。"""
    wide_val = "x" * 520
    cells = [["Col1", "Col2"], ["row1", wide_val], ["row2", "tail value"]]
    reading = build_reading_doc(_doc([block(id="wide_tbl", type="table", text="raw", cells=cells)]))
    res = chunk_reading_doc(reading, strategy="B")

    _assert_core_invariants(reading, res)
    assert len(res.chunks) == 2
    assert wide_val in res.chunks[0].content
    assert res.chunks[1].content == "| row2 | tail value |"
    assert (
        res.chunks[1].search_text
        == "\u200b| Col1 | Col2 |\n\u200b| --- | --- |\n| row2 | tail value |"
    )


def test_strategy_d_parent_child_closure_and_line_level_locators() -> None:
    """方案 D 生成章节感知父块与精确行级子块，子块区间落在父块内且重叠严格 <= 60。"""
    para_lines = [
        line(
            i * 12.0, (i + 1) * 12.0, f"Paragraph line {i:02d}: transformer self-attention details."
        )
        for i in range(45)
    ]
    blocks = [
        block(
            id="s1_body",
            page=1,
            type="text",
            text="\n".join(str(item["text"]) for item in para_lines),
            lines=para_lines,
            section_path=["1. Method"],
        ),
        block(
            id="s2_short",
            page=2,
            type="text",
            text="Brief summary of results.",
            lines=[line(10, 22, "Brief summary of results.")],
            section_path=["2. Summary"],
        ),
    ]
    reading = build_reading_doc(_doc(blocks))
    res = chunk_reading_doc(reading, strategy="D", doc_title="ParentChild Paper")

    _assert_core_invariants(reading, res)
    assert len(res.parents) >= 3
    assert _max_adjacent_overlap(res) <= CHILD_MAX_OVERLAP

    for pid, parent in res.parents.items():
        assert parent.parent_id == pid
        assert parent.content == reading.markdown[parent.start : parent.end]
        assert parent.source_locators == reading.index.locate(parent.start, parent.end)
        assert len(parent.content) <= PARENT_TARGET_CHARS

    seen_parents: set[str] = set()
    for chunk in res.chunks:
        assert chunk.parent_id is not None and chunk.parent_id in res.parents
        parent = res.parents[chunk.parent_id]
        seen_parents.add(chunk.parent_id)
        assert parent.start <= chunk.start < chunk.end <= parent.end
        assert chunk.section_path == parent.section_path
        assert chunk.search_text.startswith(f"[ParentChild Paper > {chunk.section_path[0]}]\n")
    assert seen_parents == set(res.parents.keys())

    body_children = [c for c in res.chunks if c.section_path == ("1. Method",)]
    assert len(body_children) >= 4
    for bc in body_children:
        loc = bc.source_locators[0]
        assert loc["block_id"] == "s1_body"
        assert loc["line_start"] is not None and loc["line_end"] is not None
        assert loc["line_start"] <= loc["line_end"]


def test_strategy_d_cross_parent_large_table_injects_zero_width_header() -> None:
    """方案 D 中大表跨多个父块时，后续父块内的子块依然注入零宽表头且不偏移坐标。"""
    big_cells = [["Row", "ColA", "ColB", "Description"]]
    big_cells.extend(
        [f"R{i:02d}", f"{i * 1.5:.1f}", f"{i * 2.5:.1f}", "Long evaluation metric entry value here"]
        for i in range(45)
    )
    reading = build_reading_doc(
        _doc(
            [
                block(
                    id="s2_table",
                    page=2,
                    type="table",
                    text="big table",
                    cells=big_cells,
                    section_path=["2. Experiments"],
                )
            ]
        )
    )
    res = chunk_reading_doc(reading, strategy="D", doc_title="Table Paper")

    _assert_core_invariants(reading, res)
    table_parents = list(res.parents.values())
    assert len(table_parents) >= 2
    second_pid = table_parents[1].parent_id
    second_children = [c for c in res.chunks if c.parent_id == second_pid]
    assert len(second_children) >= 1
    for tc in second_children:
        assert "\u200b| Row | ColA | ColB | Description |\n" in tc.search_text
        assert "\u200b" not in tc.content


def test_cross_page_locators_and_determinism() -> None:
    """跨页分块返回准确双页定位；同输入对 4 套策略重复调用结果逐字节一致。"""
    blocks = [
        block(
            id="p1_tail",
            page=1,
            type="text",
            text="End of page one paragraph.",
            lines=[line(720, 735, "End of page one paragraph.")],
            section_path=["1. Intro"],
        ),
        block(
            id="p2_head",
            page=2,
            type="text",
            text="Start of page two paragraph.",
            lines=[line(40, 55, "Start of page two paragraph.")],
            section_path=["1. Intro"],
        ),
    ]
    reading = build_reading_doc(_doc(blocks, file_id="det_doc"))

    # B/C/D 都会把同章节的两条短段合并为一个跨页分块
    for strategy in ("B", "C", "D"):
        first = chunk_reading_doc(reading, strategy=cast(Strategy, strategy), doc_title="Det")
        second = chunk_reading_doc(reading, strategy=cast(Strategy, strategy), doc_title="Det")
        assert first == second
        assert len(first.chunks) == 1
        pages = [loc["page"] for loc in first.chunks[0].source_locators]
        assert pages == [1, 2]

    a1 = chunk_reading_doc(reading, strategy="A")
    a2 = chunk_reading_doc(reading, strategy="A")
    assert a1 == a2


def test_real_hybrid_snapshots_smoke() -> None:
    """若本地存在真实融合快照，抽样验证 4 套策略全不变量与大表零宽表头。"""
    candidates = [HYBRID_DIR / "03-table.json", HYBRID_DIR / "attention-is-all-you-need.json"]
    existing = [path for path in candidates if path.exists()]
    if not existing:
        pytest.skip("eval/runs/hybrid 下无样本快照，跳过真实样本冒烟")

    for snapshot in existing:
        raw = json.loads(snapshot.read_text(encoding="utf-8"))
        reading = build_reading_doc(upgrade_doc(raw), file_hash=snapshot.stem)
        for strategy in VALID_STRATEGIES:
            res = chunk_reading_doc(reading, strategy=strategy, doc_title=snapshot.stem)
            _assert_core_invariants(reading, res)
            assert len(res.chunks) > 0
            if strategy in ("B", "C"):
                assert _max_adjacent_overlap(res) <= CHUNK_MAX_OVERLAP
            elif strategy == "D":
                assert _max_adjacent_overlap(res) <= CHILD_MAX_OVERLAP
                assert len(res.parents) > 0


def _synthetic_stress_block(i: int) -> Block:
    """按索引构造压力测试用的混合类型块（标题、公式、表格与正文）。"""
    page = (i // 40) + 1
    slot = i % 40
    y0, y1 = slot * 18.0, slot * 18.0 + 14.0
    bbox = [46.0, y0, 450.0, y1]
    section = [f"Section {i // 200}"]
    if i % 200 == 0:
        return block(
            id=f"blk_{i}",
            page=page,
            type="title",
            level=1,
            bbox=bbox,
            text=f"Section {i // 200}",
            lines=[line(y0, y1, f"Section {i // 200}")],
            section_path=section,
        )
    if i % 97 == 0:
        return block(
            id=f"blk_{i}",
            page=page,
            type="formula",
            bbox=bbox,
            text=f"y_{i} = x_{i}^2 + 1",
            markup=f"y_{{{i}}} = \\sum_{{k=1}}^{{n}} x_{{k}}^{{2}}",
            markup_format="latex",
            section_path=section,
        )
    if i % 199 == 0:
        cells = [["Key", "Val"], *[[f"k{r}", f"v{r}_{i}"] for r in range(12)]]
        return block(
            id=f"blk_{i}",
            page=page,
            type="table",
            bbox=bbox,
            text="tbl",
            cells=cells,
            section_path=section,
        )
    body = f"Block {i} describes experimental detail and metric {i % 100}.5 on dataset."
    return block(
        id=f"blk_{i}",
        page=page,
        type="text",
        bbox=bbox,
        text=body,
        lines=[line(y0, y1, body)],
        section_path=section,
    )


def test_stress_4000_blocks_performance_and_invariants() -> None:
    """4000 块混合正文/标题/公式/表格的合成文档在 4 套策略下无崩溃且性能可控。"""
    reading = build_reading_doc(
        _doc([_synthetic_stress_block(i) for i in range(4000)], file_id="stress_4000")
    )
    start_time = time.perf_counter()
    for strategy in VALID_STRATEGIES:
        res = chunk_reading_doc(reading, strategy=strategy, doc_title="Stress Doc")
        _assert_core_invariants(reading, res)
        if strategy == "A":
            assert len(res.chunks) == 4000
        elif strategy in ("B", "C"):
            assert _max_adjacent_overlap(res) <= CHUNK_MAX_OVERLAP
        else:
            assert _max_adjacent_overlap(res) <= CHILD_MAX_OVERLAP
            assert len(res.parents) > 0
    elapsed = time.perf_counter() - start_time
    assert elapsed < 5.0, f"4000 块 4 策略耗时过长: {elapsed:.2f}s"
