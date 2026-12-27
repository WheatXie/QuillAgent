"""快速解析的行为测试：章节路径按阅读顺序推进，同页多节不串台。"""

from collections.abc import Sequence
from pathlib import Path

import pymupdf

from quill_agent.blocks import Block
from quill_agent.parse import fast_parse, load_blocks

# 十磅正文足够长，字号直方图落在它身上，标题才按相对大小的比例补得出来
BODY = "This paragraph stands in for body text and pins the ten point font size."
BODY_A = BODY + " Alpha."
BODY_B = BODY + " Beta."
BODY_C = BODY + " Gamma."


def _pdf(
    tmp_path: Path,
    pages: Sequence[Sequence[tuple[float, str, float]]],
    toc: list[list[object]] | None = None,
) -> Path:
    """拼一份最小 PDF：逐页按给定纵坐标写字，字号决定标题还是正文。"""
    doc = pymupdf.open()
    for rows in pages:
        page = doc.new_page(width=612, height=792)
        for y, text, size in rows:
            page.insert_text((72, y), text, fontsize=size)
    if toc:
        doc.set_toc(toc)
    path = tmp_path / "sample.pdf"
    doc.save(path)
    doc.close()
    return path


def _parse(
    tmp_path: Path,
    pages: Sequence[Sequence[tuple[float, str, float]]],
    toc: list[list[object]] | None = None,
) -> list[Block]:
    """跑一遍快速解析，读回块序列。"""
    out_dir = tmp_path / "out"
    fast_parse(_pdf(tmp_path, pages, toc), out_dir, file_id="f1", parse_revision=1)
    return load_blocks(out_dir)["blocks"]


def _path_of(blocks: list[Block], body: str) -> list[str]:
    """按正文取那一块的章节路径，正文各不相同所以够唯一。"""
    found = [block for block in blocks if block["type"] == "text" and body in block["text"]]
    assert len(found) == 1, f"以 {body!r} 开头的正文块有 {len(found)} 个"
    return list(found[0]["section_path"])


def test_paths_follow_heading_stack_without_outline(tmp_path: Path) -> None:
    """无书签大纲时，按标题块推进多级路径，下级标题退栈再入栈。"""
    blocks = _parse(
        tmp_path,
        [
            [
                (100.0, "1 Introduction", 14.0),
                (150.0, BODY_A, 10.0),
                (250.0, "1.1 Background", 14.0),
                (300.0, BODY_B, 10.0),
                (400.0, "2 Method", 14.0),
                (450.0, BODY_C, 10.0),
            ]
        ],
    )
    assert _path_of(blocks, BODY_A) == ["1 Introduction"]
    assert _path_of(blocks, BODY_B) == ["1 Introduction", "1.1 Background"]
    assert _path_of(blocks, BODY_C) == ["2 Method"]


def test_same_page_sections_do_not_leak_forward(tmp_path: Path) -> None:
    """同一页里前一节标题之后的正文归前一节，不能被后一节标题抢走。"""
    blocks = _parse(
        tmp_path,
        [
            [
                (100.0, "1 Introduction", 14.0),
                (150.0, BODY_A, 10.0),
                (400.0, "2 Method", 14.0),
                (450.0, BODY_B, 10.0),
            ]
        ],
    )
    assert _path_of(blocks, BODY_A) == ["1 Introduction"]
    assert _path_of(blocks, BODY_B) == ["2 Method"]


def test_outline_fills_pages_before_the_first_heading(tmp_path: Path) -> None:
    """书签大纲只在首个标题块之前兜底，后面的页仍以标题块为准。"""
    blocks = _parse(
        tmp_path,
        [
            [(150.0, BODY_A, 10.0)],
            [(100.0, "2 Method", 14.0), (150.0, BODY_B, 10.0)],
        ],
        toc=[[1, "1 Introduction", 1], [1, "2 Method", 2]],
    )
    assert _path_of(blocks, BODY_A) == ["1 Introduction"]
    assert _path_of(blocks, BODY_B) == ["2 Method"]


def test_short_noise_heading_keeps_the_stack(tmp_path: Path) -> None:
    """图里的大号单字会被认成标题，但不该把章节栈顶掉。"""
    blocks = _parse(
        tmp_path,
        [
            [
                (100.0, "1 Introduction", 14.0),
                (150.0, BODY_A, 10.0),
                (250.0, "A", 18.0),
                (300.0, BODY_B, 10.0),
            ]
        ],
    )
    assert _path_of(blocks, BODY_B) == ["1 Introduction"]


def test_heading_text_is_flattened_to_one_line(tmp_path: Path) -> None:
    """两行排版的标题进路径前压成一行，路径里不能有换行。"""
    blocks = _parse(
        tmp_path,
        [
            [
                (100.0, "1\nIntroduction", 14.0),
                (150.0, BODY_A, 10.0),
            ]
        ],
    )
    assert _path_of(blocks, BODY_A) == ["1 Introduction"]


def test_body_in_large_type_and_rotated_locator(tmp_path: Path) -> None:
    """13pt 正文短行不滥入标题，横版页框与阅读器显示坐标一致。"""
    path = _pdf(
        tmp_path,
        [
            [
                (80, "Paper Title", 20),
                (135, "1 Methods", 16),
                (200, BODY_A, 13),
                (240, BODY_B, 13),
                (280, BODY_C, 13),
            ]
        ],
    )
    rotated = tmp_path / "rotate.pdf"
    with pymupdf.open(path) as doc:
        page = doc[0]
        page.set_rotation(90)
        expected = pymupdf.Rect(page.get_text("blocks")[2][:4]) * page.rotation_matrix
        doc.save(rotated)
    out = tmp_path / "out"
    fast_parse(rotated, out, file_id="f")
    blocks = load_blocks(out)["blocks"]
    assert _path_of(blocks, BODY_A) == ["1 Methods"]
    assert [b["type"] for b in blocks] == ["title", "title", "text", "text", "text"]
    assert (
        max(abs(x - y) for x, y in zip(expected, blocks[2]["lines"][0]["bbox"], strict=True)) < 0.02
    )
