"""基于规范 Markdown 阅读流实现 4 套递进切块策略（A/B/C/D）。

所有策略均直接切分 ReadingDoc.markdown 的字符区间 [start, end)，严格保证：
- Chunk.content == doc.markdown[start:end]，绝不将合成表头或章节前缀写入 content；
- Chunk.source_locators == doc.index.locate(start, end)，确保坐标零偏移；
- 确定性输出，同输入重复调用逐字节一致。
"""

import re
from bisect import bisect_right
from dataclasses import dataclass
from typing import Literal

from .reading_doc import ReadingDoc, SourceLocator, SpanEntry

Strategy = Literal["A", "B", "C", "D"]
VALID_STRATEGIES: tuple[Strategy, ...] = ("A", "B", "C", "D")

# 方案 B/C 与方案 D 的默认切分参数
CHUNK_TARGET_CHARS = 500
CHUNK_MAX_OVERLAP = 80
PARENT_TARGET_CHARS = 1000
CHILD_TARGET_CHARS = 380
CHILD_MAX_OVERLAP = 60

# 重叠回退窗口内优先寻找干净断点的最大前移比例（占最大重叠的一半）
_OVERLAP_SNAP_DIVISOR = 2
_MIN_TABLE_LINES_WITH_BODY = 3
_MIN_PIPE_ROW_LEN = 2
_ZERO_WIDTH_SPACE = "\u200b"

# 匹配成对的 $$...$$ 公式（含跨行独立块与行内块）
_FORMULA_RE = re.compile(r"\$\$.+?\$\$", re.DOTALL)
# 匹配 Markdown 管道表格的分隔行，如 | --- | :---: |
_TABLE_SEP_RE = re.compile(r"^\s*\|(?:\s*:?-{1,}:?\s*\|)+\s*$")
# 段落空行分隔、单行分隔、句末标点分隔（句点后紧跟数字时不切，避免切碎小数与编号）
_PARA_SEP_RE = re.compile(r"\n[ \t]*\n")
_LINE_SEP_RE = re.compile(r"\n")
_SENTENCE_END_RE = re.compile(r"(?:[。！？!?;；]+|\.(?!\d))")
_WS_SEP_RE = re.compile(r"\s+")
_OVERLAP_BOUNDARY_CHARS = frozenset("\n。！？!?;；")


@dataclass(frozen=True, slots=True)
class Chunk:
    """供检索索引使用的切块单元，携带原文切片、检索文本与精确物理定位。"""

    chunk_id: str
    strategy: Strategy
    file_id: str
    start: int
    end: int
    content: str
    search_text: str
    section_path: tuple[str, ...]
    parent_id: str | None
    source_locators: list[SourceLocator]


@dataclass(frozen=True, slots=True)
class ParentChunk:
    """方案 D 的父块上下文，供子块命中后按 parent_id O(1) 回溯展开。"""

    parent_id: str
    file_id: str
    start: int
    end: int
    content: str
    section_path: tuple[str, ...]
    source_locators: list[SourceLocator]


@dataclass(frozen=True, slots=True)
class ChunkSet:
    """一次切分的完整产出；A/B/C 的 parents 为空，D 将父块存入 parents。"""

    strategy: Strategy
    chunks: list[Chunk]
    parents: dict[str, ParentChunk]


@dataclass(frozen=True, slots=True)
class _SplitConfig:
    """单层切分配置：目标长度、最大重叠与是否允许跨原子块合并。"""

    target_chars: int
    max_overlap: int
    pack_across_atoms: bool = False


@dataclass(frozen=True, slots=True)
class _TableInfo:
    """Markdown 表格在全文中的区间与零宽合成表头。"""

    start: int
    end: int
    header_end: int
    zw_header: str


@dataclass(frozen=True, slots=True)
class _DocStructure:
    """预扫描的公式与表格结构索引，供父子两层切分共用。"""

    markdown: str
    formulas: tuple[tuple[int, int], ...]
    formula_ends: tuple[int, ...]
    tables: tuple[_TableInfo, ...]
    table_ends: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _Segment:
    """区域内的顶层结构段：普通正文、独立公式块或表格段。"""

    start: int
    end: int
    kind: Literal["prose", "formula", "table"]


def _is_table_row(line: str) -> bool:
    """判断单行是否为 Markdown 管道表格行。"""
    stripped = line.strip()
    return len(stripped) >= _MIN_PIPE_ROW_LEN and stripped.startswith("|") and "|" in stripped[1:]


def _line_spans(text: str, base: int) -> list[tuple[int, int]]:
    """按行拆分切片并返回每行不含换行符的全局 [start, end) 偏移列表。"""
    spans: list[tuple[int, int]] = []
    cursor = 0
    for raw in text.splitlines(keepends=True):
        line_len = len(raw.rstrip("\r\n"))
        spans.append((base + cursor, base + cursor + line_len))
        cursor += len(raw)
    return spans


def _enclosing_formula(
    formulas: tuple[tuple[int, int], ...],
    formula_ends: tuple[int, ...],
    pos: int,
) -> tuple[int, int] | None:
    """若 pos 严格落在某条 $$...$$ 公式内部则返回其区间，否则返回 None。"""
    idx = bisect_right(formula_ends, pos)
    if idx < len(formulas):
        fs, fe = formulas[idx]
        if fs < pos < fe:
            return (fs, fe)
    return None


def _overlaps_any_formula(
    formulas: tuple[tuple[int, int], ...],
    formula_ends: tuple[int, ...],
    start: int,
    end: int,
) -> bool:
    """判断区间 [start, end) 是否与任意公式块相交。"""
    idx = bisect_right(formula_ends, start)
    if idx < len(formulas):
        fs, fe = formulas[idx]
        return fs < end and fe > start
    return False


def _scan_tables(
    markdown: str,
    formulas: tuple[tuple[int, int], ...],
    formula_ends: tuple[int, ...],
) -> tuple[_TableInfo, ...]:
    """线性扫描全文中的 Markdown 管道表格，跳过位于公式块内的行。"""
    lines = _line_spans(markdown, 0)
    tables: list[_TableInfo] = []
    idx = 0
    total = len(lines)
    while idx + 1 < total:
        s0, e0 = lines[idx]
        s1, e1 = lines[idx + 1]
        if (
            _overlaps_any_formula(formulas, formula_ends, s0, e1)
            or not _is_table_row(markdown[s0:e0])
            or not _TABLE_SEP_RE.match(markdown[s1:e1])
        ):
            idx += 1
            continue

        end_idx = idx + 2
        while end_idx < total:
            rs, re_ = lines[end_idx]
            if _overlaps_any_formula(formulas, formula_ends, rs, re_) or not _is_table_row(
                markdown[rs:re_]
            ):
                break
            end_idx += 1

        table_end = lines[end_idx - 1][1]
        header_end = lines[idx + 2][0] if end_idx > idx + 2 else e1
        zw_header = f"{_ZERO_WIDTH_SPACE}{markdown[s0:e0]}\n{_ZERO_WIDTH_SPACE}{markdown[s1:e1]}\n"
        tables.append(
            _TableInfo(start=s0, end=table_end, header_end=header_end, zw_header=zw_header)
        )
        idx = end_idx
    return tuple(tables)


def _scan_structure(markdown: str) -> _DocStructure:
    """预扫描文档的公式与表格结构，供所有策略复用。"""
    formulas = tuple((match.start(), match.end()) for match in _FORMULA_RE.finditer(markdown))
    formula_ends = tuple(end for _, end in formulas)
    tables = _scan_tables(markdown, formulas, formula_ends)
    table_ends = tuple(table.end for table in tables)
    return _DocStructure(
        markdown=markdown,
        formulas=formulas,
        formula_ends=formula_ends,
        tables=tables,
        table_ends=table_ends,
    )


def _trim_interval(text: str, start: int, end: int) -> tuple[int, int] | None:
    """去除区间两端空白，返回紧凑的非空区间；全为空白时返回 None。"""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if start < end else None


def _is_standalone_formula(markdown: str, fs: int, fe: int, region: tuple[int, int]) -> bool:
    """判断公式是否独占起止行（独立公式块），而非嵌在正文行内的行内公式。"""
    reg_start, reg_end = region
    line_start = markdown.rfind("\n", reg_start, fs)
    prefix_start = reg_start if line_start == -1 else line_start + 1
    if markdown[prefix_start:fs].strip():
        return False
    line_end = markdown.find("\n", fe, reg_end)
    suffix_end = reg_end if line_end == -1 else line_end
    return not markdown[fe:suffix_end].strip()


def _collect_region_atoms(struct: _DocStructure, start: int, end: int) -> list[_Segment]:
    """收集落在区域 [start, end) 内的独立公式块与表格段，按起始偏移有序返回。"""
    atoms: list[_Segment] = []

    f_idx = bisect_right(struct.formula_ends, start)
    while f_idx < len(struct.formulas):
        fs, fe = struct.formulas[f_idx]
        if fs >= end:
            break
        if (
            fs >= start
            and fe <= end
            and _is_standalone_formula(struct.markdown, fs, fe, (start, end))
        ):
            atoms.append(_Segment(fs, fe, "formula"))
        f_idx += 1

    t_idx = bisect_right(struct.table_ends, start)
    while t_idx < len(struct.tables):
        table = struct.tables[t_idx]
        if table.start >= end:
            break
        lo, hi = max(start, table.start), min(end, table.end)
        if lo < hi:
            atoms.append(_Segment(lo, hi, "table"))
        t_idx += 1

    atoms.sort(key=lambda seg: seg.start)
    return atoms


def _segment_region(struct: _DocStructure, start: int, end: int) -> list[_Segment]:
    """将区域 [start, end) 拆为有序的独立公式、表格与普通正文段。"""
    atoms = _collect_region_atoms(struct, start, end)
    segments: list[_Segment] = []
    cursor = start
    for atom in atoms:
        if atom.start > cursor:
            trimmed = _trim_interval(struct.markdown, cursor, atom.start)
            if trimmed is not None:
                segments.append(_Segment(trimmed[0], trimmed[1], "prose"))
        segments.append(atom)
        cursor = max(cursor, atom.end)

    if cursor < end:
        trimmed = _trim_interval(struct.markdown, cursor, end)
        if trimmed is not None:
            segments.append(_Segment(trimmed[0], trimmed[1], "prose"))
    return segments


def _split_by_pattern(
    struct: _DocStructure,
    start: int,
    end: int,
    pattern: re.Pattern[str],
    *,
    keep_match: bool,
) -> list[tuple[int, int]]:
    """按正则切分区间，跳过落在公式内部的匹配；keep_match 为真时保留标点在前一段。"""
    parts: list[tuple[int, int]] = []
    cursor = start
    for match in pattern.finditer(struct.markdown, start, end):
        split_pos = match.end() if keep_match else match.start()
        if _enclosing_formula(struct.formulas, struct.formula_ends, split_pos) is not None:
            continue
        piece = _trim_interval(struct.markdown, cursor, split_pos)
        if piece is not None:
            parts.append(piece)
        cursor = match.end()

    tail = _trim_interval(struct.markdown, cursor, end)
    if tail is not None:
        parts.append(tail)
    return parts


def _hard_split_protecting_formulas(
    struct: _DocStructure,
    start: int,
    end: int,
    target_chars: int,
) -> list[tuple[int, int]]:
    """无可用分隔符时的保底切分：按目标长度硬切非公式文本，完整保留任意超长公式。"""
    pieces: list[tuple[int, int]] = []
    cursor = start
    f_idx = bisect_right(struct.formula_ends, start)
    while f_idx < len(struct.formulas):
        fs, fe = struct.formulas[f_idx]
        if fs >= end:
            break
        if fs > cursor:
            pieces.extend(_hard_slice(struct.markdown, cursor, fs, target_chars))
        pieces.append((max(cursor, fs), min(end, fe)))
        cursor = max(cursor, min(end, fe))
        f_idx += 1

    if cursor < end:
        pieces.extend(_hard_slice(struct.markdown, cursor, end, target_chars))
    return pieces


def _hard_slice(markdown: str, start: int, end: int, step: int) -> list[tuple[int, int]]:
    """对不含公式的连续文本按固定步长硬切。"""
    out: list[tuple[int, int]] = []
    pos = start
    while pos < end:
        nxt = min(pos + step, end)
        piece = _trim_interval(markdown, pos, nxt)
        if piece is not None:
            out.append(piece)
        pos = nxt
    return out


def _decompose_prose(
    struct: _DocStructure,
    start: int,
    end: int,
    target_chars: int,
) -> list[tuple[int, int]]:
    """按 \\n\\n → \\n → 句末标点 → 空白 递归拆分正文，始终保护行内公式不被切断。"""
    if end - start <= target_chars:
        return [(start, end)]

    levels: tuple[tuple[re.Pattern[str], bool], ...] = (
        (_PARA_SEP_RE, False),
        (_LINE_SEP_RE, False),
        (_SENTENCE_END_RE, True),
    )
    for pattern, keep_match in levels:
        parts = _split_by_pattern(struct, start, end, pattern, keep_match=keep_match)
        if len(parts) > 1:
            result: list[tuple[int, int]] = []
            for p_start, p_end in parts:
                result.extend(_decompose_prose(struct, p_start, p_end, target_chars))
            return result

    words = _split_by_pattern(struct, start, end, _WS_SEP_RE, keep_match=False)
    if len(words) > 1:
        result = []
        for w_start, w_end in words:
            if w_end - w_start <= target_chars:
                result.append((w_start, w_end))
            else:
                result.extend(_hard_split_protecting_formulas(struct, w_start, w_end, target_chars))
        return result

    return _hard_split_protecting_formulas(struct, start, end, target_chars)


def _pack_pieces(pieces: list[tuple[int, int]], target_chars: int) -> list[tuple[int, int]]:
    """按目标上限贪心合并相邻碎片，自动归并极短正文且不切碎单条超长原子片段。"""
    if not pieces:
        return []
    packed: list[tuple[int, int]] = []
    cur_start, cur_end = pieces[0]
    for p_start, p_end in pieces[1:]:
        if p_end - cur_start <= target_chars:
            cur_end = p_end
        else:
            packed.append((cur_start, cur_end))
            cur_start, cur_end = p_start, p_end
    packed.append((cur_start, cur_end))
    return packed


def _is_ascii_word_char(char: str) -> bool:
    """判断字符是否为 ASCII 字母或数字，用于避免重叠起点落在英文单词中间。"""
    return char.isascii() and char.isalnum()


def _snap_overlap_boundary(
    struct: _DocStructure,
    candidate: int,
    prev_end: int,
    max_overlap: int,
) -> int:
    """将候选重叠起点微调到右侧最近的标点/词边界，并跳过空白字符。"""
    markdown = struct.markdown
    snap_limit = min(prev_end, candidate + max_overlap // _OVERLAP_SNAP_DIVISOR)
    for pos in range(candidate, snap_limit):
        if markdown[pos] in _OVERLAP_BOUNDARY_CHARS:
            after = pos + 1
            if _enclosing_formula(struct.formulas, struct.formula_ends, after) is None:
                candidate = after
                break

    if candidate < prev_end and _is_ascii_word_char(markdown[candidate - 1]):
        while candidate < prev_end and _is_ascii_word_char(markdown[candidate]):
            candidate += 1

    while candidate < prev_end and markdown[candidate].isspace():
        candidate += 1
    return candidate


def _pull_overlap_start(
    struct: _DocStructure,
    prev: tuple[int, int],
    cur_start: int,
    max_overlap: int,
) -> int:
    """计算后一块的重叠起点，严格保证 0 <= prev_end - start <= max_overlap 且不切公式。"""
    prev_start, prev_end = prev
    if max_overlap <= 0:
        return cur_start

    # 起点只允许右移，因此初始下界即可永久锁死重叠不超过 max_overlap 且严格前进
    candidate = max(prev_start + 1, prev_end - max_overlap)
    if candidate >= prev_end:
        return cur_start

    enclosing = _enclosing_formula(struct.formulas, struct.formula_ends, candidate)
    if enclosing is not None:
        candidate = enclosing[1]

    candidate = _snap_overlap_boundary(struct, candidate, prev_end, max_overlap)
    if candidate >= prev_end:
        return cur_start
    if _enclosing_formula(struct.formulas, struct.formula_ends, candidate) is not None:
        return cur_start
    return candidate


def _apply_overlap(
    struct: _DocStructure,
    intervals: list[tuple[int, int]],
    max_overlap: int,
) -> list[tuple[int, int]]:
    """在同一连续正文段内的相邻分块之间回拉受限重叠窗口。"""
    if len(intervals) <= 1 or max_overlap <= 0:
        return intervals
    out = [intervals[0]]
    for cur_start, cur_end in intervals[1:]:
        new_start = _pull_overlap_start(struct, out[-1], cur_start, max_overlap)
        out.append((new_start, cur_end))
    return out


def _table_at(struct: _DocStructure, start: int) -> _TableInfo | None:
    """查找覆盖位置 start 的 Markdown 表格元信息。"""
    idx = bisect_right(struct.table_ends, start)
    if idx < len(struct.tables):
        table = struct.tables[idx]
        if table.start <= start < table.end:
            return table
    return None


def _split_table_segment(
    struct: _DocStructure,
    start: int,
    end: int,
    target_chars: int,
) -> list[tuple[int, int]]:
    """按完整表格行切分表格段，绝不拦腰切断单行，首块保留表头+分隔行+至少一行数据。"""
    if end - start <= target_chars:
        return [(start, end)]

    lines = [(ls, le) for ls, le in _line_spans(struct.markdown[start:end], start) if ls < le]
    if not lines:
        return [(start, end)]

    table = _table_at(struct, start)
    chunks: list[tuple[int, int]] = []
    idx = 0
    if table is not None and start == table.start and len(lines) >= _MIN_TABLE_LINES_WITH_BODY:
        cur_start, cur_end = lines[0][0], lines[2][1]
        idx = 3
        while idx < len(lines) and lines[idx][1] - cur_start <= target_chars:
            cur_end = lines[idx][1]
            idx += 1
        chunks.append((cur_start, cur_end))

    while idx < len(lines):
        cur_start, cur_end = lines[idx]
        idx += 1
        while idx < len(lines) and lines[idx][1] - cur_start <= target_chars:
            cur_end = lines[idx][1]
            idx += 1
        chunks.append((cur_start, cur_end))
    return chunks


def _split_segment_units(
    struct: _DocStructure,
    seg: _Segment,
    target_chars: int,
) -> list[tuple[int, int]]:
    """将单个顶层段拆成满足原子保护的基本片段列表。"""
    if seg.kind == "formula":
        return [(seg.start, seg.end)]
    if seg.kind == "table":
        return _split_table_segment(struct, seg.start, seg.end, target_chars)
    return _decompose_prose(struct, seg.start, seg.end, target_chars)


def _split_region(
    struct: _DocStructure,
    start: int,
    end: int,
    cfg: _SplitConfig,
) -> list[tuple[int, int]]:
    """按配置切分指定字符区间，返回有序、无空洞且满足原子保护的 [start, end) 列表。"""
    segments = _segment_region(struct, start, end)
    if not segments:
        return []

    if cfg.pack_across_atoms:
        units: list[tuple[int, int]] = []
        for seg in segments:
            units.extend(_split_segment_units(struct, seg, cfg.target_chars))
        return _pack_pieces(units, cfg.target_chars)

    intervals: list[tuple[int, int]] = []
    for seg in segments:
        pieces = _split_segment_units(struct, seg, cfg.target_chars)
        if seg.kind == "prose":
            packed = _pack_pieces(pieces, cfg.target_chars)
            intervals.extend(_apply_overlap(struct, packed, cfg.max_overlap))
        else:
            intervals.extend(pieces)
    return intervals


def _continuation_table_header(struct: _DocStructure, start: int, end: int) -> str:
    """若分块为跨块大表的后续分片，返回零宽合成表头前缀，否则返回空串。"""
    table = _table_at(struct, start)
    if table is not None and table.header_end <= start < end:
        return table.zw_header
    return ""


def _context_prefix(doc_title: str, section_path: tuple[str, ...]) -> str:
    """构造章节上下文前缀，自动省略空白标题或空章节路径，不留多余分隔符。"""
    parts = [part for part in (doc_title.strip(), *(s.strip() for s in section_path)) if part]
    if not parts:
        return ""
    return f"[{' > '.join(parts)}]\n"


def _dominant_section_path(doc: ReadingDoc, start: int, end: int) -> tuple[str, ...]:
    """根据与 [start, end) 交集覆盖长度最大的 span 确定分块的章节路径。"""
    spans = doc.index.spans
    if not spans or end <= start:
        return ()
    idx = bisect_right(doc.index.max_end, start)
    weights: dict[tuple[str, ...], int] = {}
    while idx < len(spans):
        span = spans[idx]
        if span.start >= end:
            break
        overlap_len = min(span.end, end) - max(span.start, start)
        if overlap_len > 0:
            weights[span.section_path] = weights.get(span.section_path, 0) + overlap_len
        idx += 1
    if not weights:
        return ()
    return max(weights.items(), key=lambda item: item[1])[0]


def _group_sections(doc: ReadingDoc) -> list[tuple[int, int, tuple[str, ...]]]:
    """按连续相同的 section_path 将阅读流划分为互不重叠的章节区间列表。"""
    if not doc.spans:
        trimmed = _trim_interval(doc.markdown, 0, len(doc.markdown))
        return [(trimmed[0], trimmed[1], ())] if trimmed is not None else []

    sections: list[tuple[int, int, tuple[str, ...]]] = []
    cur_start = doc.spans[0].start
    cur_end = doc.spans[0].end
    cur_path = doc.spans[0].section_path
    for span in doc.spans[1:]:
        if span.section_path == cur_path:
            cur_end = max(cur_end, span.end)
        else:
            if cur_start < cur_end:
                sections.append((cur_start, cur_end, cur_path))
            cur_start = max(span.start, cur_end)
            cur_end = max(cur_start, span.end)
            cur_path = span.section_path
    if cur_start < cur_end:
        sections.append((cur_start, cur_end, cur_path))
    return sections


def _merge_block_spans(spans: tuple[SpanEntry, ...]) -> list[tuple[int, int, tuple[str, ...]]]:
    """按相邻的 (page, block_id) 归并同一解析块的所有行区间，供方案 A 1:1 映射。"""
    if not spans:
        return []
    merged: list[tuple[int, int, tuple[str, ...]]] = []
    cur_key = (spans[0].page, spans[0].block_id)
    cur_start = spans[0].start
    cur_end = spans[0].end
    cur_path = spans[0].section_path
    for span in spans[1:]:
        key = (span.page, span.block_id)
        if key == cur_key:
            cur_end = max(cur_end, span.end)
        else:
            merged.append((cur_start, cur_end, cur_path))
            cur_key = key
            cur_start = span.start
            cur_end = span.end
            cur_path = span.section_path
    merged.append((cur_start, cur_end, cur_path))
    return merged


def _make_chunk_id(file_id: str, strategy: Strategy, index: int) -> str:
    """生成确定性分块 ID。"""
    prefix = file_id or "doc"
    return f"{prefix}:{strategy}:c{index:04d}"


def _make_parent_id(file_id: str, index: int) -> str:
    """生成方案 D 的确定性父块 ID。"""
    prefix = file_id or "doc"
    return f"{prefix}:D:p{index:04d}"


def _chunk_strategy_a(doc: ReadingDoc) -> ChunkSet:
    """方案 A：按解析块（page + block_id 归并）1:1 产出基线分块。"""
    chunks: list[Chunk] = []
    for idx, (start, end, section_path) in enumerate(_merge_block_spans(doc.spans)):
        content = doc.markdown[start:end]
        chunks.append(
            Chunk(
                chunk_id=_make_chunk_id(doc.file_id, "A", idx),
                strategy="A",
                file_id=doc.file_id,
                start=start,
                end=end,
                content=content,
                search_text=content,
                section_path=section_path,
                parent_id=None,
                source_locators=doc.index.locate(start, end),
            )
        )
    return ChunkSet(strategy="A", chunks=chunks, parents={})


def _chunk_strategy_b(doc: ReadingDoc, struct: _DocStructure) -> ChunkSet:
    """方案 B：递归切分 + 短块合并 + 原子保护 + 跨块大表零宽表头。"""
    cfg = _SplitConfig(target_chars=CHUNK_TARGET_CHARS, max_overlap=CHUNK_MAX_OVERLAP)
    intervals = _split_region(struct, 0, len(doc.markdown), cfg)
    chunks: list[Chunk] = []
    for idx, (start, end) in enumerate(intervals):
        content = doc.markdown[start:end]
        zw_header = _continuation_table_header(struct, start, end)
        chunks.append(
            Chunk(
                chunk_id=_make_chunk_id(doc.file_id, "B", idx),
                strategy="B",
                file_id=doc.file_id,
                start=start,
                end=end,
                content=content,
                search_text=f"{zw_header}{content}",
                section_path=_dominant_section_path(doc, start, end),
                parent_id=None,
                source_locators=doc.index.locate(start, end),
            )
        )
    return ChunkSet(strategy="B", chunks=chunks, parents={})


def _chunk_strategy_c(doc: ReadingDoc, struct: _DocStructure, doc_title: str) -> ChunkSet:
    """方案 C：章节边界隔离切分，节内复用方案 B，并在 search_text 注入上下文前缀。"""
    cfg = _SplitConfig(target_chars=CHUNK_TARGET_CHARS, max_overlap=CHUNK_MAX_OVERLAP)
    chunks: list[Chunk] = []
    for sec_start, sec_end, section_path in _group_sections(doc):
        prefix = _context_prefix(doc_title, section_path)
        for start, end in _split_region(struct, sec_start, sec_end, cfg):
            content = doc.markdown[start:end]
            zw_header = _continuation_table_header(struct, start, end)
            chunks.append(
                Chunk(
                    chunk_id=_make_chunk_id(doc.file_id, "C", len(chunks)),
                    strategy="C",
                    file_id=doc.file_id,
                    start=start,
                    end=end,
                    content=content,
                    search_text=f"{prefix}{zw_header}{content}",
                    section_path=section_path,
                    parent_id=None,
                    source_locators=doc.index.locate(start, end),
                )
            )
    return ChunkSet(strategy="C", chunks=chunks, parents={})


def _chunk_strategy_d(
    doc: ReadingDoc,
    struct: _DocStructure,
    doc_title: str,
    *,
    parent_target_chars: int = PARENT_TARGET_CHARS,
) -> ChunkSet:
    """方案 D：按章节生成父块，再在父块内切分精确行级子块并建立 parent_id 映射。"""
    parent_cfg = _SplitConfig(
        target_chars=parent_target_chars,
        max_overlap=0,
        pack_across_atoms=True,
    )
    child_cfg = _SplitConfig(target_chars=CHILD_TARGET_CHARS, max_overlap=CHILD_MAX_OVERLAP)
    parents: dict[str, ParentChunk] = {}
    chunks: list[Chunk] = []

    for sec_start, sec_end, section_path in _group_sections(doc):
        prefix = _context_prefix(doc_title, section_path)
        for p_start, p_end in _split_region(struct, sec_start, sec_end, parent_cfg):
            parent_id = _make_parent_id(doc.file_id, len(parents))
            parents[parent_id] = ParentChunk(
                parent_id=parent_id,
                file_id=doc.file_id,
                start=p_start,
                end=p_end,
                content=doc.markdown[p_start:p_end],
                section_path=section_path,
                source_locators=doc.index.locate(p_start, p_end),
            )
            for c_start, c_end in _split_region(struct, p_start, p_end, child_cfg):
                content = doc.markdown[c_start:c_end]
                zw_header = _continuation_table_header(struct, c_start, c_end)
                chunks.append(
                    Chunk(
                        chunk_id=_make_chunk_id(doc.file_id, "D", len(chunks)),
                        strategy="D",
                        file_id=doc.file_id,
                        start=c_start,
                        end=c_end,
                        content=content,
                        search_text=f"{prefix}{zw_header}{content}",
                        section_path=section_path,
                        parent_id=parent_id,
                        source_locators=doc.index.locate(c_start, c_end),
                    )
                )
    return ChunkSet(strategy="D", chunks=chunks, parents=parents)


def chunk_reading_doc(
    doc: ReadingDoc,
    *,
    strategy: Strategy = "B",
    doc_title: str = "",
    parent_target_chars: int = PARENT_TARGET_CHARS,
) -> ChunkSet:
    """按指定策略（A/B/C/D）对规范 ReadingDoc 切块，返回统一 ChunkSet。"""
    if strategy not in VALID_STRATEGIES:
        raise ValueError(f"Unsupported chunking strategy: {strategy!r}")
    if parent_target_chars <= 0:
        raise ValueError(f"parent_target_chars must be positive: {parent_target_chars}")

    if not doc.markdown.strip():
        return ChunkSet(strategy=strategy, chunks=[], parents={})

    if strategy == "A":
        return _chunk_strategy_a(doc)

    struct = _scan_structure(doc.markdown)
    if strategy == "B":
        return _chunk_strategy_b(doc, struct)
    if strategy == "C":
        return _chunk_strategy_c(doc, struct, doc_title)
    return _chunk_strategy_d(doc, struct, doc_title, parent_target_chars=parent_target_chars)
