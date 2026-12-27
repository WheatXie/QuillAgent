"""快速解析：用 PyMuPDF 抽出文字块、行坐标、页信息和大纲。

产物写到 data/derived/<file_id>/blocks.json，字段定义在 blocks.py，评测脚本读同一份。
"""

import json
import time
from pathlib import Path
from typing import Any, cast

import pymupdf

from .blocks import (
    NUMBER_HEAD,
    Block,
    BlocksDoc,
    BlockType,
    Line,
    OutlineItem,
    PageMeta,
    ParseSummary,
    assign_reading_order,
    is_meta_line,
    new_block_id,
    title_level,
    upgrade_doc,
)
from .pdf_io import serial_pdf

# 标题候选。大字号正文不能直接当作标题。
BOX_SIDES = 4
MIN_BODY_SAMPLE = 3
MIN_BODY_CHARS = 24
TITLE_SHARE = 0.45
TITLE_MIN_SIZE = 13
TITLE_MAX_LINES = 2
# 正文 12pt 的会议版式里，13pt 这条线一个标题都兜不住，所以要拿正文字号作参照。
# 1.15 是实测出来的：CVPR 正文 10pt、章节标题 12pt，比值 1.2；正文 9pt 的
# 综述里小节标题 10.5pt，比值 1.17。取低一点不漏，误判由结尾标点挡掉。
TITLE_RATIO = 1.15
# 标题不会长到这个字数，也不会拿句号收尾，这两条用来挡住被放大排版的正文
TITLE_MAX_CHARS = 120
# 短于这个字数的标题当碎片，图里的大号标签与单字符不要把章节栈带歪
MIN_TITLE_CHARS = 2
SENTENCE_ENDS = ("。", ".", "；", ";", "：", ":")


def page_meta(page: pymupdf.Page, page_no: int) -> PageMeta:
    """一页的尺寸与朝向。rect 已按 rotation 摆正，直接取宽高。"""
    return {
        "page": page_no,
        "width": round(page.rect.width, 2),
        "height": round(page.rect.height, 2),
        "rotation": int(page.rotation),
        "coordinate_space": "page_pt_top_left",
    }


def _outline_paths(outline: list[OutlineItem]) -> list[tuple[int, list[str]]]:
    """把大纲拍成「起始页加完整章节路径」，层级靠 level 截断上一层。"""
    paths: list[tuple[int, list[str]]] = []
    stack: list[str] = []
    for item in outline:
        level = max(1, item["level"])
        stack = stack[: level - 1]
        stack.append(item["title"])
        paths.append((item["page"], list(stack)))
    return paths


def _section_at(paths: list[tuple[int, list[str]]], page_no: int) -> list[str]:
    """这一页所属的章节路径，取页号不超过本页的最后一条。"""
    current: list[str] = []
    for page, path in paths:
        if page <= page_no:
            current = path
    return current


def _clean_title(text: str) -> str:
    """标题压成一行，章节路径里不该混进换行。"""
    return " ".join(text.split())


def _heading_of(block: Block) -> str:
    """能开新章的标题就返回压好的文本，极短碎片与纯符号一律当噪音。

    字号偏大被认成标题的正文行、图里的大号标签都会走到这里，放它们进栈会把
    后续几十页的路径一起带歪，所以只认带字母或汉字、且够长的标题。
    """
    if block["type"] != "title" or block["level"] < 1:
        return ""
    title = _clean_title(block["text"])
    if len(title) < MIN_TITLE_CHARS or not any(char.isalpha() for char in title):
        return ""
    return title


def _assign_section_paths(blocks: list[Block], paths: list[tuple[int, list[str]]]) -> None:
    """按阅读顺序推进章节栈，逐块写 section_path。

    栈以标题块为准：同一页里第二节标题出现前的块仍归上一节，不会因为整页取
    大纲路径而串台。书签大纲只在首个标题块之前、或整篇没认出标题块时兜底。
    """
    stack: list[str] = []
    seen = False
    page_path: list[str] = []
    page = 0
    for block in blocks:
        if block["page"] != page:
            page = block["page"]
            page_path = _section_at(paths, page)
        heading = _heading_of(block)
        if heading:
            stack = stack[: block["level"] - 1]
            stack.append(heading)
            seen = True
        block["section_path"] = list(stack) if seen else list(page_path)


def _lines_of(block: dict[str, Any]) -> list[Line]:
    """块内的行。空行丢掉，行框原样保留，行框是行级高亮的依据。"""
    lines: list[Line] = []
    for line in block.get("lines") or []:
        text = "".join(span.get("text", "") for span in line.get("spans", []))
        if not text.strip():
            continue
        lines.append({"bbox": [round(v, 2) for v in line["bbox"]], "text": text})
    return lines


def _kind_of(block: dict[str, Any]) -> tuple[str, float]:
    """分出标题、正文与图片，同时给出块内最大字号。"""
    if block.get("type") == 1:
        return "figure", 0.0
    lines = block.get("lines") or []
    size = max(
        (float(span.get("size", 0)) for line in lines for span in line.get("spans", [])),
        default=0.0,
    )
    if size >= TITLE_MIN_SIZE and len(lines) <= TITLE_MAX_LINES:
        return "title", size
    return "text", size


def _assign_title_levels(pairs: list[tuple[Block, float]], body_size: float) -> None:
    """给标题定层级：编号优先，没有编号的按字号挂到最近的一层。

    单看一个标题的字号定不了级。正文 10pt 的会议上，12pt 的章标题算第一级；
    同样的 12pt 出现在正文 12pt 的期刊里只是小标题。所以先让带编号的标题把
    各层的字号标出来，摘要、参考文献这类没编号的再就近归类。
    """
    anchors: dict[int, float] = {}
    pending: list[tuple[Block, float]] = []
    for block, size in pairs:
        if block["type"] != "title":
            continue
        match = NUMBER_HEAD.match(block["text"])
        if match:
            level = min(6, match.group(1).count(".") + 1)
            block["level"] = level
            anchors[level] = max(anchors.get(level, 0.0), size)
        else:
            pending.append((block, size))

    for block, size in pending:
        if not anchors:
            block["level"] = max(1, title_level(block["text"], size, body_size))
            continue
        # 同字号的两层取浅的那层，章节名通常不会比它的上级还大
        block["level"] = min(anchors, key=lambda k: (abs(anchors[k] - size), k))


def _looks_like_title(block: Block, size: float, body_size: float) -> bool:
    """按字号相对正文的比例补判标题。

    PyMuPDF 只给字号，先按 13pt 绝对线粗判一次，剩下的在这里补：比正文明显大、
    不超过两行、不像一句话。宁可多认几个，漏掉的话大纲是空的。
    """
    if body_size <= 0 or size < body_size * TITLE_RATIO:
        return False
    if len(block["lines"]) > TITLE_MAX_LINES:
        return False
    text = block["text"].strip()
    if not text or len(text) > TITLE_MAX_CHARS:
        return False
    return not text.endswith(SENTENCE_ENDS)


def _block_of(
    block: dict[str, Any],
    *,
    page_no: int,
    order: int,
    revision: int,
) -> tuple[Block, float]:
    """建一个块，顺带返回块内最大字号，供后面算标题层级。"""
    kind, size = _kind_of(block)
    bbox = [round(v, 2) for v in block["bbox"]]
    lines = _lines_of(block)
    data: Block = {
        "id": new_block_id(),
        "page": page_no,
        "source_order": order,
        "reading_order": order,
        "type": cast(BlockType, kind),
        "level": 0,
        "bbox": bbox,
        "rects": [bbox],
        "lines": lines,
        "text": "\n".join(line["text"] for line in lines),
        "markup": "",
        "markup_format": None,
        "cells": None,
        "asset_ref": None,
        "section_path": [],
        "content_source": "pymupdf",
        "geometry_source": "pymupdf",
        # 图片块是 PDF 自己标的，标题与正文是我们按字号猜的
        "type_source": "parser" if kind == "figure" else "inferred",
        "replaced_block_ids": [],
        "parse_revision": revision,
    }
    return data, size


@serial_pdf
def is_scanned(pdf_path: Path, *, probe_pages: int = 5, per_page: int = 50) -> bool:
    """整篇几乎没有文字层就当扫描件。

    不做 OCR 是产品边界。与其抽出一堆空块让阅读器白屏，不如在上传后立刻说清楚。
    只抽前几页：真扫描件不会前五页有字后面没字。
    """
    with pymupdf.open(pdf_path) as doc:
        pages = min(probe_pages, doc.page_count)
        if pages <= 0:
            return False
        # get_text 的重载把返回值写成 union，默认取的是纯文本，这里显式收窄
        chars = sum(len(cast(str, doc[index].get_text()).strip()) for index in range(pages))
    return chars < per_page * pages


def load_blocks(out_dir: Path) -> BlocksDoc:
    """读回 blocks.json，旧版产物就地补齐字段。文件不在就抛，由调用方决定怎么报。"""
    raw = cast(dict[str, Any], json.loads((out_dir / "blocks.json").read_text(encoding="utf-8")))
    return upgrade_doc(raw)


def body_like_titles(blocks: list[Block]) -> set[str]:
    """短行大字的论文常把正文整批判成标题。只纠正明显过量的自动判断。

    历史解析产物只有行框，没有字号。用长句中的常见行高估计正文，
    保留有编号的章节、更大的字和专业解析器给出的标题。
    """
    inferred = [
        b for b in blocks if b["type_source"] == "inferred" and b["type"] in ("title", "text")
    ]
    titles = [b for b in inferred if b["type"] == "title"]
    if len(titles) < MIN_BODY_SAMPLE or len(titles) < len(inferred) * TITLE_SHARE:
        return set()
    heights: dict[str, float] = {}
    histogram: dict[float, int] = {}
    for block in inferred:
        rects = [line["bbox"] for line in block["lines"] if len(line["bbox"]) == BOX_SIDES]
        if not rects:
            continue
        height = max(min(r[3] - r[1], r[2] - r[0]) for r in rects)
        heights[block["id"]] = height
        if (
            height > 0
            and len(block["text"]) >= MIN_BODY_CHARS
            and not NUMBER_HEAD.match(block["text"])
        ):
            key = round(height, 1)
            histogram[key] = histogram.get(key, 0) + 1
    if not histogram:
        return set()
    main = max(histogram, key=lambda h: histogram[h])
    if histogram[main] < MIN_BODY_SAMPLE:
        return set()
    return {
        b["id"]
        for b in titles
        if 0 < heights.get(b["id"], 0) <= main * 1.04 and not NUMBER_HEAD.match(b["text"])
    }


def _orient_block(block: Block, page: pymupdf.Page) -> None:
    """PyMuPDF 的抽字坐标与 page.rect 方向不同。存储时统一为摆正后的坐标。"""
    if not page.rotation:
        return
    matrix = page.rotation_matrix

    def orient(box: list[float]) -> list[float]:
        return [round(value, 2) for value in pymupdf.Rect(box) * matrix]

    block["bbox"] = orient(block["bbox"])
    block["rects"] = [orient(r) for r in block["rects"]]
    for line in block["lines"]:
        line["bbox"] = orient(line["bbox"])


def _collect(
    doc: pymupdf.Document,
    revision: int,
) -> tuple[list[PageMeta], list[Block], list[float], dict[float, int]]:
    """逐页抽块，返回页信息、块、每块字号和正文字号直方图。"""
    pages: list[PageMeta] = []
    blocks: list[Block] = []
    sizes: list[float] = []
    histogram: dict[float, int] = {}

    for page_index in range(doc.page_count):
        page = doc[page_index]
        page_no = page_index + 1
        pages.append(page_meta(page, page_no))
        # get_text("dict") 的重载把返回值写成 union，按 blocks 取用时显式收窄
        page_dict = cast(dict[str, Any], page.get_text("dict"))
        for item in page_dict["blocks"]:
            if item.get("type") not in (0, 1):
                continue
            block, size = _block_of(item, page_no=page_no, order=len(blocks), revision=revision)
            if block["type"] != "figure" and not block["text"].strip():
                continue
            _orient_block(block, page)
            blocks.append(block)
            sizes.append(size)
            if block["type"] == "text":
                key = round(size, 1)
                histogram[key] = histogram.get(key, 0) + len(block["text"])
    return pages, blocks, sizes, histogram


@serial_pdf
def fast_parse(
    pdf_path: Path,
    out_dir: Path,
    *,
    file_id: str,
    parse_revision: int = 1,
) -> ParseSummary:
    """抽全文、块坐标、页信息和大纲，写出 blocks.json。

    15 页的论文通常一两秒内完成，够阅读器和列表先用起来。标题层级放在最后
    统一回填，因为要先知道正文字号才能判断相对大小。
    """
    started = time.perf_counter()
    with pymupdf.open(pdf_path) as doc:
        # 没有大纲的 PDF 返回空列表
        outline: list[OutlineItem] = [
            {"level": level, "title": title.strip(), "page": page}
            for level, title, page in doc.get_toc(simple=True)
            if title.strip()
        ]
        pages, blocks, sizes, histogram = _collect(doc, parse_revision)

        body_size = max(histogram, key=lambda k: histogram[k]) if histogram else 0.0
        pairs = list(zip(blocks, sizes, strict=True))
        for block, size in pairs:
            if block["type"] == "title" and is_meta_line(block["text"]):
                block["type"] = "text"
            elif block["type"] == "text" and _looks_like_title(block, size, body_size):
                block["type"] = "title"
        body_ids = body_like_titles(blocks)
        for block in blocks:
            if block["id"] in body_ids:
                block["type"] = "text"
        _assign_title_levels(pairs, body_size)
        # 层级定完才谈得上按阅读顺序推进章节栈
        _assign_section_paths(blocks, _outline_paths(outline))
        assign_reading_order(blocks)

        payload: BlocksDoc = {
            "file_id": file_id,
            "parse_revision": parse_revision,
            "engine": "pymupdf",
            "page_count": doc.page_count,
            "pages": pages,
            "outline": outline,
            "blocks": blocks,
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "blocks.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {
        "page_count": payload["page_count"],
        "block_count": len(blocks),
        "elapsed_ms": payload["elapsed_ms"],
    }
