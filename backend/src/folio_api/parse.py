"""快速解析：用 PyMuPDF 抽出文字块、行坐标、页信息和大纲。

产物写到 data/derived/<file_id>/blocks.json，字段定义在 blocks.py，评测脚本读同一份。
"""

import json
import time
from pathlib import Path
from typing import Any, cast

import pymupdf

from .blocks import (
    Block,
    BlocksDoc,
    BlockType,
    Line,
    OutlineItem,
    PageMeta,
    ParseSummary,
    assign_reading_order,
    new_block_id,
    title_level,
    upgrade_doc,
)

# 判定标题的两条线：字号不小于 13pt，且不超过两行
TITLE_MIN_SIZE = 13
TITLE_MAX_LINES = 2


def _page_meta(page: pymupdf.Page, page_no: int) -> PageMeta:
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


def _block_of(
    block: dict[str, Any],
    *,
    page_no: int,
    order: int,
    section_path: list[str],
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
        "section_path": list(section_path),
        "content_source": "pymupdf",
        "geometry_source": "pymupdf",
        # 图片块是 PDF 自己标的，标题与正文是我们按字号猜的
        "type_source": "parser" if kind == "figure" else "inferred",
        "replaced_block_ids": [],
        "parse_revision": revision,
    }
    return data, size


def load_blocks(out_dir: Path) -> BlocksDoc:
    """读回 blocks.json，旧版产物就地补齐字段。文件不在就抛，由调用方决定怎么报。"""
    raw = cast(dict[str, Any], json.loads((out_dir / "blocks.json").read_text(encoding="utf-8")))
    return upgrade_doc(raw)


def _collect(
    doc: pymupdf.Document,
    paths: list[tuple[int, list[str]]],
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
        pages.append(_page_meta(page, page_no))
        section_path = _section_at(paths, page_no)
        # get_text("dict") 的重载把返回值写成 union，按 blocks 取用时显式收窄
        page_dict = cast(dict[str, Any], page.get_text("dict"))
        for item in page_dict["blocks"]:
            if item.get("type") not in (0, 1):
                continue
            block, size = _block_of(
                item,
                page_no=page_no,
                order=len(blocks),
                section_path=section_path,
                revision=revision,
            )
            if block["type"] != "figure" and not block["text"].strip():
                continue
            blocks.append(block)
            sizes.append(size)
            if block["type"] == "text":
                key = round(size, 1)
                histogram[key] = histogram.get(key, 0) + len(block["text"])
    return pages, blocks, sizes, histogram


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
        pages, blocks, sizes, histogram = _collect(doc, _outline_paths(outline), parse_revision)

        body_size = max(histogram, key=lambda k: histogram[k]) if histogram else 0.0
        for block, size in zip(blocks, sizes, strict=True):
            if block["type"] == "title":
                block["level"] = title_level(block["text"], size, body_size)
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
