"""把本地 Markdown 文本拆成可定位的段落。只读原件，不解析 HTML 或访问链接。"""

import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .blocks import Block, BlocksDoc, BlockType
from .errors import ApiError, ErrorCode

MAX_BYTES = 2 * 1024 * 1024
_MAX_LINES = 32_768
_MAX_BLOCKS = 8_192
_LABEL_LIMIT = 4
# 每段都会复制章节路径，限制异常超长标题的放大倍数。标题块本身保留完整文本。
_SECTION_LIMIT = 160
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+)$")
_UNDERLINE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})")
_LIST = re.compile(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]+")
_TABLE_CELL = re.compile(r":?-+:?")


@dataclass(frozen=True, slots=True)
class MarkdownSummary:
    """随快照一起发布原文指纹，重新解析时磁盘上的文本可能已更改。"""

    size: int
    digest: str
    count: int


def is_markdown(name: str) -> bool:
    """仅按文件扩展名选择解析器，上传客户端的 MIME 不作依据。"""
    return name.lower().endswith(".md")


def paragraph_label(block_ids: Iterable[str]) -> str:
    """使用真实命中的段号，不将不相邻的证据误写成连续区间。"""
    numbers = list(dict.fromkeys(m[1] for key in block_ids if (m := re.match(r"md_(\d+)_", key))))
    if not numbers:
        return "Markdown 原文"
    shown = "、".join(numbers[:_LABEL_LIMIT])
    suffix = f"等 {len(numbers)} 段" if len(numbers) > _LABEL_LIMIT else ""
    return f"第 {shown} 段{suffix}"


def _decode(data: bytes) -> list[str]:
    if len(data) > MAX_BYTES:
        raise ApiError(ErrorCode.MARKDOWN_TOO_LARGE, "单份最多 2 MiB")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ApiError(ErrorCode.MARKDOWN_INVALID, "请先将文件另存为 UTF-8 编码") from exc
    if not text.strip() or _CONTROL.search(text) or text.startswith(("%PDF-", "GIF87a", "GIF89a")):
        raise ApiError(ErrorCode.MARKDOWN_INVALID, "正文为空或含有二进制内容")
    lines = text.splitlines()
    if len(lines) > _MAX_LINES:
        raise ApiError(ErrorCode.MARKDOWN_TOO_LARGE, f"单份最多 {_MAX_LINES} 行")
    return lines


def _fence_end(lines: list[str], start: int, fence: str) -> int:
    """只有同字符且不少于起始长度的一行才能结束围栏。"""
    for i in range(start + 1, len(lines)):
        match = _FENCE.match(lines[i])
        if match and match[1].startswith(fence) and not lines[i][match.end() :].strip():
            return i + 1
    return len(lines)


def _section(lines: list[str], start: int) -> tuple[int, int, str]:
    """找一段的结束行、标题级别与原文。代码围栏优先，内部的井号不进目录。"""
    line = lines[start]
    if fence := _FENCE.match(line):
        end = _fence_end(lines, start, fence[1])
        return end, 0, "\n".join(lines[start:end])
    if title := _HEADING.match(line):
        text = title[2].strip()
        bare = text.rstrip("#")
        if bare.endswith((" ", "\t")):
            text = bare.rstrip()
        if text:
            return start + 1, len(title[1]), text
    if start + 1 < len(lines) and (rule := _UNDERLINE.match(lines[start + 1])):
        return start + 2, 1 if rule[1][0] == "=" else 2, line.strip()
    end = start + 1
    while end < len(lines):
        current = lines[end]
        if not current.strip() or _HEADING.match(current) or _FENCE.match(current):
            break
        end += 1
    return end, 0, "\n".join(lines[start:end])


def markdown_sections(data: bytes) -> list[tuple[int, str]]:
    """上传预检和后台解析共用边界，过限或无法解码的内容在登记前拒绝。"""
    lines = _decode(data)
    sections: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        if len(sections) >= _MAX_BLOCKS:
            raise ApiError(ErrorCode.MARKDOWN_TOO_LARGE, f"单份最多 {_MAX_BLOCKS} 段")
        i, level, text = _section(lines, i)
        sections.append((level, text))
    return sections


def _kind(level: int, text: str) -> BlockType:
    if level:
        return "title"
    if _LIST.match(text):
        return "list"
    lines = text.split("\n", 2)
    if (
        len(lines) > 1
        and "|" in lines[0]
        and "|" in lines[1]
        and all(
            _TABLE_CELL.fullmatch(cell.strip()) for cell in lines[1].strip().strip("|").split("|")
        )
    ):
        return "table"
    return "text"


def _blocks(sections: list[tuple[int, str]], file_id: str, revision: int) -> list[Block]:
    stack: list[tuple[int, str]] = []
    blocks: list[Block] = []
    for order, (level, text) in enumerate(sections):
        if level:
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, text[:_SECTION_LIMIT]))
        digest = sha256(f"{file_id}:{level}:{text}".encode()).hexdigest()[:16]
        blocks.append(
            {
                "id": f"md_{order + 1}_{digest}",
                "page": 1,
                "source_order": order,
                "reading_order": order,
                "type": _kind(level, text),
                "level": level,
                "bbox": [0.0, 0.0, 0.0, 0.0],
                "rects": [],
                "lines": [],
                "text": text,
                "markup": "",
                "markup_format": None,
                "cells": None,
                "asset_ref": None,
                "section_path": [title for _, title in stack],
                "content_source": "markdown",
                "geometry_source": "markdown",
                "type_source": "parser",
                "replaced_block_ids": [],
                "parse_revision": revision,
            }
        )
    return blocks


def parse_markdown(source: Path, out: Path, file_id: str, revision: int) -> MarkdownSummary:
    """单个逻辑页满足定位契约，页面尺寸为零，阅读器仅按段落身份滚动。"""
    start = time.perf_counter()
    with source.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    blocks = _blocks(markdown_sections(data), file_id, revision)
    doc: BlocksDoc = {
        "file_id": file_id,
        "parse_revision": revision,
        "engine": "markdown",
        "page_count": 1,
        "pages": [
            {
                "page": 1,
                "width": 0,
                "height": 0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            }
        ],
        "outline": [
            {"level": b["level"], "title": b["text"], "page": 1}
            for b in blocks
            if b["type"] == "title"
        ],
        "blocks": blocks,
        "elapsed_ms": round((time.perf_counter() - start) * 1000),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "blocks.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return MarkdownSummary(len(data), sha256(data).hexdigest(), len(blocks))
