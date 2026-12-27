"""只在当前阅读稿里定位原文。位置用半开区间，续读不能跨筛选条件或跨快照。"""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from quill_agent.reading_doc import ReadingDoc, SpanEntry

PAGE_TARGET = 3500
# 只有最后一块可以借用这一小段余量，避免把一句结论留在下一次工具调用。
READ_FILE_CHAR_LIMIT = PAGE_TARGET + PAGE_TARGET // 10
_NUMBER = re.compile(
    r"(?:\beq(?:uation)?\.?|公式|(?<![形方模样])式)\s*[(（]?\s*(\d{1,4}(?:\.\d+)?[a-z]?)\b",
    re.IGNORECASE,
)
_TAG = re.compile(r"\\tag\*?\s*\{\s*([^{}]+?)\s*\}")
_CURSOR = re.compile(r"([0-9]{1,12})-([a-f0-9]{16})")


@dataclass(frozen=True, slots=True)
class ReadSpec:
    """只接收已经校验过的阅读范围。"""

    file_id: str
    page_start: int | None
    page_end: int | None
    section_query: str
    cursor: str = ""
    contains: str = ""


@dataclass(frozen=True, slots=True)
class Passage:
    """可见正文和引用使用同一组区间。"""

    segments: tuple[tuple[int, int], ...]
    section: tuple[str, ...]
    next_cursor: str = ""


def equation_number(query: str) -> str | None:
    """明确提到单个式号才尝试定位，普通数字和多公式比较保留原检索。"""
    numbers = {m[1].casefold() for m in _NUMBER.finditer(query)}
    return numbers.pop() if len(numbers) == 1 else None


def equation_passage(doc: ReadingDoc, number: str, limit: int) -> Passage | None:
    """公式标签需要唯一。分成多行的公式也带上相邻的无编号公式块。"""
    formulas = [
        i
        for i, span in enumerate(doc.spans)
        if span.block_type == "formula"
        and any(t.casefold() == number for t in _TAG.findall(doc.markdown[span.start : span.end]))
    ]
    if len(formulas) != 1:
        return None
    index = formulas[0]
    here = doc.spans[index]
    if here.end - here.start > limit:
        return None
    start = here.start
    if index:
        prev = doc.spans[index - 1]
        if (
            prev.page == here.page
            and prev.block_type == "formula"
            and prev.section_path == here.section_path
            and not _TAG.search(doc.markdown[prev.start : prev.end])
            and here.end - prev.start <= limit
        ):
            start = prev.start
    return Passage(((start, here.end),), here.section_path)


def _token(doc: ReadingDoc, spec: ReadSpec, offset: int) -> str:
    # 同版本也可能刚补完公式，绑定规范正文，不能只检查页码。
    key = (
        spec.file_id,
        doc.parse_revision,
        spec.page_start,
        spec.page_end,
        spec.section_query,
        spec.contains,
        offset,
    )
    tag = hashlib.blake2s(json.dumps(key).encode(), digest_size=8)
    tag.update(doc.markdown.encode())
    return f"{offset}-{tag.hexdigest()}"


def _matches(span: SpanEntry, spec: ReadSpec) -> bool:
    return (
        (spec.page_start is None or span.page >= spec.page_start)
        and (spec.page_end is None or span.page <= spec.page_end)
        and (
            not spec.section_query or spec.section_query in " / ".join(span.section_path).casefold()
        )
    )


def _runs(doc: ReadingDoc, spec: ReadSpec) -> list[tuple[int, int]]:
    """同一块可跨多行。关键词精读返回匹配块，保留原始字符位置。"""
    groups: list[tuple[int, int]] = []
    for i, span in enumerate(doc.spans):
        if not _matches(span, spec):
            continue
        if groups and groups[-1][1] == i and span.block_id == doc.spans[i - 1].block_id:
            groups[-1] = groups[-1][0], i + 1
        else:
            groups.append((i, i + 1))
    if not spec.contains:
        return groups
    return [
        (a, b)
        for a, b in groups
        if spec.contains
        in " ".join(doc.markdown[doc.spans[a].start : doc.spans[b - 1].end].casefold().split())
    ]


def _pack(
    spans: Sequence[SpanEntry], groups: list[tuple[int, int]], offset: int
) -> tuple[list[tuple[int, int]], int]:
    """优先在块边界换页。单个超长块仍能逐段前进，块之间的空白也计入预算。"""
    ranges: list[tuple[int, int]] = []
    prev = -1
    left = READ_FILE_CHAR_LIMIT
    for a, b in groups:
        start, end = max(offset, spans[a].start), spans[b - 1].end
        if start >= end:
            continue
        gap = start - ranges[-1][1] if a == prev else (2 if ranges else 0)
        if ranges and (left <= READ_FILE_CHAR_LIMIT - PAGE_TARGET or end - start + gap > left):
            return ranges, start
        if end - start > left:
            return [(start, start + left)], start + left
        if a == prev:
            ranges[-1] = ranges[-1][0], end
        else:
            ranges.append((start, end))
        left -= end - start + gap
        prev = b
    return ranges, 0


def read_window(doc: ReadingDoc, spec: ReadSpec) -> Passage | None:
    """从上次的第一个未读字符继续；来源或条件不同则要求重新开始。"""
    offset = 0
    if spec.cursor:
        match = _CURSOR.fullmatch(spec.cursor)
        if not match or spec.cursor != _token(doc, spec, int(match[1])):
            raise ValueError("续读位置已失效，请保留原筛选条件，或去掉 cursor 重新读取。")
        offset = int(match[1])
    groups = _runs(doc, spec)
    ranges, following = _pack(doc.spans, groups, offset)
    if not ranges:
        return None
    section = next(s.section_path for s in doc.spans if s.end > ranges[0][0])
    cursor = _token(doc, spec, following) if following else ""
    return Passage(tuple(ranges), section, cursor)
