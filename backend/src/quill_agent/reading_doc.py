"""基于 blocks.json 正向拼装规范 Markdown 阅读流与区间定位回查索引。

所有噪声过滤在正向拼装前完成，拼出的 Markdown 文本保持不可变，确保每条
SpanEntry 的字符区间 [start, end) 与最终文本严格一致，供上游切块与引用回查使用。
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from typing import TypedDict

from .blocks import Block, BlocksDoc, BlockType
from .merge import overlap

# 非正文噪声块类型，拼装前统一剔除，避免污染阅读流与偏移坐标
NOISE_TYPES: frozenset[BlockType] = frozenset({"header", "page_number", "footnote", "reference"})

# 正文块被同页公式框覆盖面积达到该阈值时，视为孤立公式残留碎片并跳过
FORMULA_OVERLAP_THRESHOLD = 0.5
BBOX_COORDS = 4

MAX_HEADING_LEVEL = 6
BLOCK_SEP = "\n\n"
LINE_SEP = "\n"


class SourceLocator(TypedDict):
    """分块字符区间回查出的原始文件物理定位记录。"""

    file_id: str
    parse_revision: int
    file_hash: str
    page: int
    block_id: str
    line_start: int | None
    line_end: int | None
    quote: str


@dataclass(frozen=True, slots=True)
class SpanEntry:
    """规范 Markdown 中的一段字符区间及其对应的原始文字块信息。"""

    start: int
    end: int
    page: int
    block_id: str
    block_type: BlockType
    line_index: int | None
    section_path: tuple[str, ...]


@dataclass(slots=True)
class _PendingHit:
    """回查过程中用于归并同块相邻行的临时命中区间。"""

    page: int
    block_id: str
    line_start: int | None
    line_end: int | None
    lo: int
    hi: int


def _append_hit(hits: list[_PendingHit], span: SpanEntry, lo: int, hi: int) -> None:
    """追加命中区间，若与上一条为同块相邻行或同行重叠则就地归并。"""
    if hits:
        prev = hits[-1]
        if (
            prev.page == span.page
            and prev.block_id == span.block_id
            and prev.line_start is not None
            and prev.line_end is not None
            and span.line_index is not None
            and prev.line_start <= span.line_index <= prev.line_end + 1
        ):
            prev.line_end = max(prev.line_end, span.line_index)
            prev.lo = min(prev.lo, lo)
            prev.hi = max(prev.hi, hi)
            return
    hits.append(
        _PendingHit(
            page=span.page,
            block_id=span.block_id,
            line_start=span.line_index,
            line_end=span.line_index,
            lo=lo,
            hi=hi,
        )
    )


@dataclass(frozen=True, slots=True)
class LocatorIndex:
    """基于前缀最大终点 max_end 的字符区间二分求交索引。"""

    markdown: str
    file_id: str
    parse_revision: int
    file_hash: str
    spans: tuple[SpanEntry, ...]
    max_end: tuple[int, ...] = field(init=False)

    def __post_init__(self) -> None:
        """按起点稳定排序并预计算单调不减的前缀最大终点数组。"""
        ordered = tuple(sorted(self.spans, key=lambda span: span.start))
        prefix: list[int] = []
        running = 0
        for span in ordered:
            running = span.end if not prefix else max(running, span.end)
            prefix.append(running)
        object.__setattr__(self, "spans", ordered)
        object.__setattr__(self, "max_end", tuple(prefix))

    def locate(self, start: int, end: int) -> list[SourceLocator]:
        """将 Markdown 字符区间 [start, end) 映射为紧凑的原始定位列表。"""
        clamped_start = max(0, start)
        clamped_end = min(len(self.markdown), end)
        if clamped_end <= clamped_start or not self.spans:
            return []

        # max_end[i] <= clamped_start 的前缀全部落在查询起点左侧，不可能有交集
        first = bisect_right(self.max_end, clamped_start)
        hits: list[_PendingHit] = []
        for idx in range(first, len(self.spans)):
            span = self.spans[idx]
            if span.start >= clamped_end:
                break
            lo = max(span.start, clamped_start)
            hi = min(span.end, clamped_end)
            if hi <= lo:
                continue
            _append_hit(hits, span, lo, hi)

        return [
            {
                "file_id": self.file_id,
                "parse_revision": self.parse_revision,
                "file_hash": self.file_hash,
                "page": hit.page,
                "block_id": hit.block_id,
                "line_start": hit.line_start,
                "line_end": hit.line_end,
                "quote": self.markdown[hit.lo : hit.hi],
            }
            for hit in hits
        ]


@dataclass(frozen=True, slots=True)
class ReadingDoc:
    """正向拼装后的规范 Markdown 阅读流及其配套定位索引。"""

    file_id: str
    parse_revision: int
    file_hash: str
    markdown: str
    spans: tuple[SpanEntry, ...]
    index: LocatorIndex


def _render_title(block: Block) -> str:
    """把标题块按 level 夹在 1..6 渲染为单行 Markdown 标题。"""
    raw = block["text"] or " ".join(line["text"] for line in block["lines"])
    heading = " ".join(raw.split())
    if not heading:
        return ""
    level = min(MAX_HEADING_LEVEL, max(1, block["level"]))
    return f"{'#' * level} {heading}"


def _render_formula(block: Block) -> str:
    """公式优先取 LaTeX markup，否则退回纯文本，包成独立公式块。"""
    markup = block["markup"].strip()
    body = markup if block["markup_format"] == "latex" and markup else block["text"].strip()
    if not body:
        return ""
    return f"$$\n{body}\n$$"


def _escape_cell(value: str) -> str:
    """把单元格压成单行并转义竖线，防止破坏 Markdown 表格列边界。"""
    return " ".join(value.split()).replace("|", "\\|")


def _render_cells(cells: list[list[str]]) -> str:
    """把二维单元格矩阵渲染为补齐列宽的标准 Markdown 表格。"""
    rows = [[_escape_cell(cell) for cell in row] for row in cells if row]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    padded = [row + [""] * (width - len(row)) for row in rows]
    lines = [
        "| " + " | ".join(padded[0]) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in padded[1:])
    return "\n".join(lines)


def _render_table(block: Block) -> str:
    """表格优先由二维 cells 渲染，缺失时退回 markup 或纯文本。"""
    if block["cells"]:
        rendered = _render_cells(block["cells"])
        if rendered:
            return rendered
    return block["markup"].strip() or block["text"].strip()


def _block_segments(block: Block) -> list[tuple[str, int | None]]:
    """把单个非噪声块转为待拼装的 (文本片段, 行号) 列表。"""
    kind = block["type"]
    if kind == "title":
        rendered = _render_title(block)
        # 单行标题保留行级定位，多行压成单行后按整块定位避免误标行号
        line_index = 0 if len(block["lines"]) == 1 else None
        return [(rendered, line_index)] if rendered else []

    if kind == "formula":
        rendered = _render_formula(block)
        return [(rendered, None)] if rendered else []

    if kind == "table":
        rendered = _render_table(block)
        return [(rendered, None)] if rendered else []

    visible_lines: list[tuple[str, int | None]] = [
        (line["text"], idx) for idx, line in enumerate(block["lines"]) if line["text"].strip()
    ]
    if visible_lines:
        return visible_lines

    # Markdown 按段落定位，保留原文缩进及围栏中的空行。
    fallback = block["text"] if block["content_source"] == "markdown" else block["text"].strip()
    return [(fallback, None)] if fallback else []


def _collect_formula_boxes(blocks: list[Block]) -> dict[int, list[list[float]]]:
    """按页收集有效公式框坐标，用于剔除公式框内残留的重复正文碎片。"""
    boxes: dict[int, list[list[float]]] = {}
    for block in blocks:
        if block["type"] == "formula" and len(block["bbox"]) == BBOX_COORDS:
            boxes.setdefault(block["page"], []).append(block["bbox"])
    return boxes


def _is_formula_residual(block: Block, formula_boxes: dict[int, list[list[float]]]) -> bool:
    """判断正文块是否被同页公式框覆盖达到阈值，属于应跳过的残留碎片。"""
    if block["type"] != "text" or len(block["bbox"]) != BBOX_COORDS:
        return False
    page_boxes = formula_boxes.get(block["page"])
    if not page_boxes:
        return False
    bbox = block["bbox"]
    return any(
        overlap(bbox, formula_bbox) >= FORMULA_OVERLAP_THRESHOLD for formula_bbox in page_boxes
    )


def build_reading_doc(doc: BlocksDoc, *, file_hash: str = "") -> ReadingDoc:
    """从 BlocksDoc 正向拼装规范 Markdown 阅读流并同步构建区间定位索引。"""
    formula_boxes = _collect_formula_boxes(doc["blocks"])
    parts: list[str] = []
    spans: list[SpanEntry] = []
    cursor = 0

    for block in doc["blocks"]:
        if block["type"] in NOISE_TYPES:
            continue
        if _is_formula_residual(block, formula_boxes):
            continue
        segments = _block_segments(block)
        if not segments:
            continue

        if parts:
            parts.append(BLOCK_SEP)
            cursor += len(BLOCK_SEP)

        section_path = tuple(block["section_path"])
        for offset, (text, line_index) in enumerate(segments):
            if offset > 0:
                parts.append(LINE_SEP)
                cursor += len(LINE_SEP)
            start = cursor
            parts.append(text)
            cursor += len(text)
            spans.append(
                SpanEntry(
                    start=start,
                    end=cursor,
                    page=block["page"],
                    block_id=block["id"],
                    block_type=block["type"],
                    line_index=line_index,
                    section_path=section_path,
                )
            )

    markdown = "".join(parts)
    index = LocatorIndex(
        markdown=markdown,
        file_id=doc["file_id"],
        parse_revision=doc["parse_revision"],
        file_hash=file_hash,
        spans=tuple(spans),
    )
    return ReadingDoc(
        file_id=doc["file_id"],
        parse_revision=doc["parse_revision"],
        file_hash=file_hash,
        markdown=markdown,
        spans=index.spans,
        index=index,
    )
