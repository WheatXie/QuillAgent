"""把解析产物导出成 Markdown，并生成原材料体检报告。

导出按 blocks.json 现有顺序逐块写，块前留一行 HTML 注释便于溯源；体检报告
统计双栏阅读顺序、section_path 与短块噪声。跑法：
    uv run --project backend python eval/export_markdown.py
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from quill_agent.blocks import Block, OutlineItem, upgrade_doc

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
RUNS = EVAL_DIR / "runs"
OUT_DIR = EVAL_DIR / "report" / "markdown"

HYBRID_DOCS: tuple[str, ...] = (
    "01-long-survey",
    "02-formula",
    "03-table",
    "05-chinese",
    "06-thesis",
    "07-twocol",
    "08-figure",
    "09-short",
)

ATTENTION_ALIAS = "attention-is-all-you-need"
ATTENTION_PATH = REPO_ROOT / "data" / "derived" / "0875fe851ac9" / "blocks.json"

# 正文块的最低门槛，双栏判据只吃这些，图内标签与刻度自然被排除
PROSE_MIN_CHARS = 80
PROSE_MIN_LETTERS = 40
PROSE_MIN_WIDTH = 0.2

# 页宽中线的容差，块贴中线仍算落在单侧
COLUMN_SLACK = 0.03

# 落在左右单侧的正文块达到这个比例才当双栏页
TWO_COLUMN_SHARE = 0.8

# 短块上限，含全角标点的块按去空白后的字符数算
SHORT_CHARS = 10

TYPE_ORDER: tuple[str, ...] = ("title", "text", "formula", "table", "figure", "caption")

COLUMN_NAME: dict[str, str] = {"L": "左", "R": "右", "S": "跨"}

NUMERIC = re.compile(r"^[\d\s.,:;%+\-–—/×()\[\]∗*=<>≤≥]+$")

# 解析产物里夹着 \x00、\x02 这类控制符，写进 Markdown 会把文件变成二进制
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class Doc:
    """一篇解析产物与其页尺寸。

    融合产物没存 pages，页尺寸从同一篇的 PyMuPDF 产物借，借不到就留空，
    指标遇到空页宽会跳过该页。
    """

    alias: str
    path: Path
    engine: str
    label: str
    page_count: int
    blocks: list[Block]
    page_sizes: dict[int, tuple[float, float]]
    outline: list[OutlineItem]


@dataclass(frozen=True)
class PageOrder:
    """一页正文块的阅读顺序指标。"""

    page: int
    two_column: bool
    inversions: int
    switches: int
    body: int


@dataclass(frozen=True)
class OrderStats:
    """一篇产物的阅读顺序汇总。"""

    two_column_pages: int
    affected_pages: list[int]
    inversions: int
    switches: int
    worst_page: int
    worst_inversions: int


@dataclass(frozen=True)
class PathStats:
    """一篇产物的 section_path 覆盖情况。"""

    total: int
    empty: int
    mineru_total: int
    mineru_empty: int


@dataclass(frozen=True)
class PathPage:
    """一页里的路径切换与标题出现顺序。

    `sections` 是按块顺序去重后的路径末节点；`stray` 是路径在非标题块处跳变的
    块数，也就是真正串了台的块，标题处跳变才是正常的换节。
    """

    page: int
    sections: tuple[str, ...]
    headings: tuple[str, ...]
    switches: int
    heading_switches: int
    stray: int


def _read_json(path: Path) -> dict[str, Any]:
    """读一个 JSON 对象。"""
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def _page_sizes(raw: dict[str, Any]) -> dict[int, tuple[float, float]]:
    """从 pages 或 page_sizes 取每页宽高。"""
    pages = raw.get("pages")
    if isinstance(pages, list) and pages:
        sizes: dict[int, tuple[float, float]] = {}
        for page in cast(list[dict[str, Any]], pages):
            sizes[int(page["page"])] = (float(page["width"]), float(page["height"]))
        return sizes
    table = raw.get("page_sizes")
    if isinstance(table, dict):
        sizes = {}
        for key, value in cast(dict[str, Any], table).items():
            pair = cast(list[Any], value)
            if len(pair) >= 2:
                sizes[int(key)] = (float(pair[0]), float(pair[1]))
        return sizes
    return {}


def _doc_of(
    alias: str,
    path: Path,
    raw: dict[str, Any],
    label: str,
    sizes: dict[int, tuple[float, float]],
) -> Doc:
    """用升级后的产物建一个 Doc。"""
    payload = upgrade_doc(raw)
    return Doc(
        alias=alias,
        path=path,
        engine=payload["engine"],
        label=label,
        page_count=payload["page_count"],
        blocks=payload["blocks"],
        page_sizes=sizes,
        outline=payload["outline"],
    )


def load_hybrid(alias: str) -> Doc:
    """读一篇融合产物，页尺寸缺失时借同一篇的 PyMuPDF 产物。"""
    path = RUNS / "hybrid" / f"{alias}.json"
    raw = _read_json(path)
    sizes = _page_sizes(raw)
    if not any(width > 0 for width, _ in sizes.values()):
        sizes = _page_sizes(_read_json(RUNS / "pymupdf" / f"{alias}.json"))
    return _doc_of(alias, path, raw, "hybrid", sizes)


def load_baseline(alias: str) -> Doc:
    """读同一篇的 PyMuPDF 产物，作阅读顺序对照。"""
    path = RUNS / "pymupdf" / f"{alias}.json"
    raw = _read_json(path)
    return _doc_of(alias, path, raw, "pymupdf", _page_sizes(raw))


def load_attention() -> Doc:
    """读 Attention 的融合产物；缺失时才退回只存了 PyMuPDF 一路的旧 blocks.json。

    旧产物没有 page_sizes，页宽全空会让阅读顺序指标整篇跳过，所以能读融合产物
    就读融合产物。
    """
    path = RUNS / "hybrid" / f"{ATTENTION_ALIAS}.json"
    if path.is_file():
        raw = _read_json(path)
        sizes = _page_sizes(raw)
        if not any(width > 0 for width, _ in sizes.values()):
            sizes = _page_sizes(_read_json(RUNS / "pymupdf" / f"{ATTENTION_ALIAS}.json"))
        return _doc_of(ATTENTION_ALIAS, path, raw, "hybrid", sizes)
    raw = _read_json(ATTENTION_PATH)
    return _doc_of(ATTENTION_ALIAS, ATTENTION_PATH, raw, "pymupdf-only", _page_sizes(raw))


def _clean(text: str) -> str:
    """去掉控制字符，保留换行与制表。"""
    return CONTROL.sub("", text)


def _comment_safe(text: str) -> str:
    """把文本收成一行，并避开 HTML 注释里的双连字符。"""
    return _clean(" ".join(text.split())).replace("--", "—")


def _block_comment(block: Block) -> str:
    """块前的溯源注释，写清 id、类型、来源与章节路径。"""
    section = " / ".join(block["section_path"]) or "-"
    return (
        f"<!-- id={block['id']} type={block['type']} "
        f"source={block['content_source']} section={_comment_safe(section)} -->"
    )


def _cell_text(value: str) -> str:
    """单元格压成一行，去掉控制符并转义竖线。"""
    text = _clean(" ".join(value.split()))
    return text.replace("|", "\\|") or " "


def _cells_table(cells: list[list[str]]) -> str:
    """把二维单元格渲染成 Markdown 表格，行不齐时补空格。"""
    rows = [[_cell_text(cell) for cell in row] for row in cells if row]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    filled = [row + [""] * (width - len(row)) for row in rows]
    lines = [
        "| " + " | ".join(filled[0]) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in filled[1:])
    return "\n".join(lines)


def _render_title(block: Block) -> str:
    """标题按 level 转 Markdown 标题，层级收在 1 到 6。"""
    level = min(6, max(1, block["level"]))
    text = " ".join(block["text"].split())
    return f"{'#' * level} {text}"


def _render_formula(block: Block) -> str:
    """公式优先用 LaTeX markup，包成独立公式块。"""
    markup = block["markup"].strip()
    if markup and block["markup_format"] == "latex":
        return f"$$\n{markup}\n$$"
    return markup or block["text"].strip()


def _render_table(block: Block) -> str:
    """表格优先用 cells，缺 cells 时退回 markup 或纯文本。"""
    if block["cells"]:
        return _cells_table(block["cells"])
    markup = block["markup"].strip()
    return markup or block["text"].strip()


def _render_body(block: Block) -> str:
    """按块类型选渲染方式，其余类型原样输出文本。"""
    if block["type"] == "title":
        return _render_title(block)
    if block["type"] == "formula":
        return _render_formula(block)
    if block["type"] == "table":
        return _render_table(block)
    return block["text"].strip()


def _block_markdown(block: Block) -> str:
    """一个块的注释加正文。"""
    body = _clean(_render_body(block))
    head = _block_comment(block)
    return f"{head}\n\n{body}" if body else head


def _doc_header(doc: Doc) -> list[str]:
    """导出文件头：来源、引擎、页数与块数。"""
    engine = f"- engine：`{doc.engine}`"
    if doc.label == "pymupdf-only":
        engine += "（pymupdf-only，未融合 MinerU）"
    relative = doc.path.relative_to(REPO_ROOT)
    return [
        f"# {doc.alias}",
        "",
        f"- 来源：`{relative}`",
        engine,
        f"- 总页数：{doc.page_count}",
        f"- 总块数：{len(doc.blocks)}",
    ]


def render_doc(doc: Doc) -> str:
    """整篇导出：文件头、按页分隔、逐块注释加正文。"""
    parts: list[str] = ["\n".join(_doc_header(doc))]
    current = 0
    first = True
    for block in doc.blocks:
        if block["page"] != current:
            current = block["page"]
            marker = f"<!-- page {current} -->"
            parts.append(marker if first else f"---\n\n{marker}")
            first = False
        parts.append(_block_markdown(block))
    return "\n\n".join(parts).rstrip() + "\n"


def _percentile(values: list[int], ratio: float) -> int:
    """最近秩分位数，空列表返回 0。"""
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(ratio * (len(ordered) - 1))))
    return ordered[index]


def _share(part: int, total: int) -> str:
    """占比，一位小数。"""
    return f"{part / total:.1%}" if total else "—"


def _is_prose(block: Block, width: float) -> bool:
    """够长、够宽、字母够多的正文块，排除图内标签与刻度。"""
    text = block["text"].strip()
    if block["type"] != "text" or len(text) < PROSE_MIN_CHARS:
        return False
    if block["bbox"][2] - block["bbox"][0] < width * PROSE_MIN_WIDTH:
        return False
    return sum(1 for char in text if char.isalpha()) >= PROSE_MIN_LETTERS


def _column_of(block: Block, width: float) -> str:
    """按页宽中线判左右栏，贴中线的算跨栏。"""
    middle = width / 2
    slack = width * COLUMN_SLACK
    if block["bbox"][2] <= middle + slack:
        return "L"
    if block["bbox"][0] >= middle - slack:
        return "R"
    return "S"


def _page_orders(doc: Doc) -> list[PageOrder]:
    """逐页算正文块的逆序对与换栏次数。"""
    grouped: dict[int, list[Block]] = {}
    for block in doc.blocks:
        grouped.setdefault(block["page"], []).append(block)

    orders: list[PageOrder] = []
    for page, blocks in sorted(grouped.items()):
        width = doc.page_sizes.get(page, (0.0, 0.0))[0]
        if width <= 0:
            continue
        body = [block for block in blocks if _is_prose(block, width)]
        columns = [_column_of(block, width) for block in body]
        left = columns.count("L")
        right = columns.count("R")
        two_column = left >= 2 and right >= 2 and left + right >= TWO_COLUMN_SHARE * len(body)
        # 右栏块出现在左栏块之前，就是一处跨栏逆序
        inversions = 0
        seen_right = 0
        for column in columns:
            if column == "R":
                seen_right += 1
            elif column == "L":
                inversions += seen_right
        compact = [column for column in columns if column != "S"]
        switches = sum(1 for a, b in itertools.pairwise(compact) if a != b)
        orders.append(PageOrder(page, two_column, inversions, switches, len(body)))
    return orders


def _order_stats(doc: Doc) -> OrderStats:
    """汇总一篇产物的双栏页、受影响页与最差页。"""
    orders = _page_orders(doc)
    two = [order for order in orders if order.two_column]
    worst = max(two, key=lambda order: order.inversions, default=None)
    return OrderStats(
        two_column_pages=len(two),
        affected_pages=[order.page for order in two if order.inversions > 0],
        inversions=sum(order.inversions for order in two),
        switches=sum(order.switches for order in two),
        worst_page=worst.page if worst else 0,
        worst_inversions=worst.inversions if worst else 0,
    )


def _page_order(doc: Doc, page: int) -> PageOrder | None:
    """取指定页的顺序指标。"""
    for order in _page_orders(doc):
        if order.page == page:
            return order
    return None


def _page_range(pages: list[int]) -> str:
    """把页号压成区间，如 2–5, 8。"""
    if not pages:
        return "无"
    spans: list[str] = []
    start = previous = pages[0]
    for page in pages[1:]:
        if page == previous + 1:
            previous = page
            continue
        spans.append(f"{start}" if start == previous else f"{start}–{previous}")
        start = previous = page
    spans.append(f"{start}" if start == previous else f"{start}–{previous}")
    return ", ".join(spans)


def _clip(text: str, limit: int = 42) -> str:
    """压成一行并截断，给报告里的样本用。"""
    flat = _clean(" ".join(text.split())).replace("|", "\\|").replace("`", "'")
    return flat if len(flat) <= limit else f"{flat[:limit]}…"


def _runs(columns: list[str]) -> str:
    """把左右栏序列压成 左×3 → 右×2。"""
    if not columns:
        return "（无正文块）"
    parts: list[str] = []
    current = columns[0]
    count = 1
    for column in columns[1:]:
        if column == current:
            count += 1
        else:
            parts.append(f"{COLUMN_NAME[current]}×{count}")
            current = column
            count = 1
    parts.append(f"{COLUMN_NAME[current]}×{count}")
    return " → ".join(parts)


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    """Markdown 表格。"""
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def _overview_section(docs: list[Doc], baselines: dict[str, Doc]) -> list[str]:
    """总览表：页数、块数、MinerU 块数与字符长度分位。"""
    lines = [
        "## 1. 总览",
        "",
        "块字符长度按去掉控制符后的 `len(text.strip())` 计，空文本块（多为 figure）记 0。",
        "",
    ]
    rows: list[list[str]] = []
    for doc in docs:
        lengths = [len(_clean(block["text"]).strip()) for block in doc.blocks]
        mineru = sum(1 for block in doc.blocks if block["content_source"] == "mineru")
        rows.append(
            [
                doc.alias,
                doc.label,
                str(doc.page_count),
                str(len(doc.blocks)),
                str(mineru),
                str(_percentile(lengths, 0.5)),
                str(_percentile(lengths, 0.9)),
                str(max(lengths, default=0)),
            ]
        )
    lines += _table(
        ["论文", "engine", "页数", "块数", "MinerU 块", "字符 P50", "P90", "Max"],
        rows,
    )

    formulas = sum(1 for doc in docs for block in doc.blocks if block["type"] == "formula")
    tables = [block for doc in docs for block in doc.blocks if block["type"] == "table"]
    with_cells = sum(1 for block in tables if block["cells"])
    cell_note = "全部有" if with_cells == len(tables) else f"其中 {with_cells} 块有"
    lines += [
        "",
        (
            f"- 导出侧：formula {formulas} 块按 LaTeX 写成 `$$...$$`；"
            f"table {len(tables)} 块{cell_note} `cells`，渲染成 Markdown 表格。"
        ),
    ]

    gaps: list[str] = []
    for alias in HYBRID_DOCS:
        hybrid = next(doc for doc in docs if doc.alias == alias)
        hybrid_titles = sum(1 for block in hybrid.blocks if block["type"] == "title")
        baseline_titles = sum(1 for block in baselines[alias].blocks if block["type"] == "title")
        if baseline_titles - hybrid_titles >= 5:
            gaps.append(f"{alias} {hybrid_titles}/{baseline_titles}")
    if gaps:
        lines.append(
            f"- hybrid 的 title 块少于 pymupdf（{'、'.join(gaps)}），"
            "导出的 Markdown 章节标题因此偏少；融合产物基于更早一批 PyMuPDF 产物。"
        )

    count_gaps: list[str] = []
    for alias in HYBRID_DOCS:
        hybrid = next(doc for doc in docs if doc.alias == alias)
        baseline = baselines[alias]
        if abs(len(hybrid.blocks) - len(baseline.blocks)) >= 20:
            count_gaps.append(f"{alias} {len(hybrid.blocks)}/{len(baseline.blocks)}")
    if count_gaps:
        lines.append(
            f"- 两份产物的块数也不同（{'、'.join(count_gaps)}），"
            "主要来自表格吞并正文与批次差异；下文比例按各自产物计。"
        )
    return lines


def _shape_section(docs: list[Doc]) -> list[str]:
    """块类型占比。"""
    lines = [
        "",
        "块类型占比，按全部块计；「其他」含 reference、list、aside 等。",
        "",
    ]
    rows: list[list[str]] = []
    for doc in docs:
        counts = Counter(block["type"] for block in doc.blocks)
        total = len(doc.blocks)
        other = total - sum(counts[kind] for kind in TYPE_ORDER)
        rows.append(
            [doc.alias, *(_share(counts[kind], total) for kind in TYPE_ORDER), _share(other, total)]
        )
    lines += _table(["论文", *TYPE_ORDER, "其他"], rows)
    return lines


def _affected_lines(hybrids: list[Doc]) -> list[str]:
    """列出 hybrid 里出现跨栏逆序的论文与页数。"""
    lines: list[str] = []
    for doc in hybrids:
        stats = _order_stats(doc)
        if not stats.affected_pages:
            continue
        lines.append(
            f"- `{doc.alias}`：第 {_page_range(stats.affected_pages)} 页，"
            f"共 {len(stats.affected_pages)} 页、{stats.inversions} 对逆序。"
        )
    return lines


def _order_example(hybrid: Doc, baseline: Doc, page: int, limit: int = 6) -> list[str]:
    """一篇论文的一页错乱片段，附 pymupdf 原始栏序对照。"""
    width = hybrid.page_sizes.get(page, (0.0, 0.0))[0]
    hybrid_blocks = [
        block for block in hybrid.blocks if block["page"] == page and _is_prose(block, width)
    ]
    baseline_blocks = [
        block for block in baseline.blocks if block["page"] == page and _is_prose(block, width)
    ]
    hybrid_order = _page_order(hybrid, page)
    baseline_order = _page_order(baseline, page)
    lines = [
        (
            f"#### {hybrid.alias} 第 {page} 页"
            f"（{len(hybrid_blocks)} 个正文块，hybrid 逆序 "
            f"{hybrid_order.inversions if hybrid_order else 0} 对，"
            f"pymupdf {baseline_order.inversions if baseline_order else 0} 对）"
        ),
        "",
    ]
    rows = [
        [
            str(index + 1),
            COLUMN_NAME[_column_of(block, width)],
            f"{block['bbox'][1]:.0f}",
            _clip(block["text"]),
        ]
        for index, block in enumerate(hybrid_blocks[:limit])
    ]
    lines += _table(["顺序", "栏", "y", "文本开头"], rows)
    lines += [
        "",
        f"hybrid 栏序：{_runs([_column_of(block, width) for block in hybrid_blocks])}",
        "",
        f"pymupdf 栏序：{_runs([_column_of(block, width) for block in baseline_blocks])}",
        "",
    ]
    return lines


def _order_section(hybrids: list[Doc], baselines: dict[str, Doc]) -> list[str]:
    """阅读顺序检查：口径、对比表、受影响页与典型片段。"""
    lines = [
        "",
        "## 2. 阅读顺序检查",
        "",
        (
            '只统计正文块：`type == "text"`、去空白后不少于 80 字符、块宽不小于页宽 20%，'
            "以避开图内标签与刻度。双栏页判据：按页宽中线分左右，两侧各至少 2 个正文块，"
            "且 80% 以上正文块落在单侧。跨栏逆序对指右栏块出现在左栏块之前；"
            "左栏读完再读右栏应为 0。列切换统计左右栏序列的相邻变化，理想整页只切一次。"
        ),
        "",
    ]
    rows: list[list[str]] = []
    for doc in hybrids:
        baseline = baselines[doc.alias]
        hybrid_stats = _order_stats(doc)
        baseline_stats = _order_stats(baseline)
        rows.append(
            [
                doc.alias,
                f"{hybrid_stats.two_column_pages} / {baseline_stats.two_column_pages}",
                f"{hybrid_stats.inversions} / {baseline_stats.inversions}",
                f"{len(hybrid_stats.affected_pages)} / {len(baseline_stats.affected_pages)}",
                f"{hybrid_stats.switches} / {baseline_stats.switches}",
                (
                    f"{hybrid_stats.worst_page} / {hybrid_stats.worst_inversions}"
                    if hybrid_stats.worst_page
                    else "—"
                ),
            ]
        )
    lines += _table(
        [
            "论文",
            "双栏页 hybrid / pymupdf",
            "跨栏逆序对 hybrid / pymupdf",
            "受影响页 hybrid / pymupdf",
            "列切换 hybrid / pymupdf",
            "最重一页 hybrid（页 / 对）",
        ],
        rows,
    )
    affected = _affected_lines(hybrids)
    lines += ["", "受影响的页（hybrid）：", "", *(affected or ["- 没有出现跨栏逆序的页。"]), ""]
    lines += ["### 典型双栏页栏序（对照 pymupdf）", ""]
    for alias in ("07-twocol", "08-figure", "09-short"):
        doc = next(item for item in hybrids if item.alias == alias)
        stats = _order_stats(doc)
        if stats.worst_page == 0:
            continue
        lines += _order_example(doc, baselines[alias], stats.worst_page)
    return lines[:-1] if lines and lines[-1] == "" else lines


def _path_stats(doc: Doc) -> PathStats:
    """空路径与 MinerU 块空路径的计数。"""
    mineru = [block for block in doc.blocks if block["content_source"] == "mineru"]
    return PathStats(
        total=len(doc.blocks),
        empty=sum(1 for block in doc.blocks if not block["section_path"]),
        mineru_total=len(mineru),
        mineru_empty=sum(1 for block in mineru if not block["section_path"]),
    )


def _path_pages(doc: Doc) -> list[PathPage]:
    """逐页按块顺序记路径末节点、页内标题顺序与切换点落在哪类块上。"""
    grouped: dict[int, list[Block]] = {}
    for block in doc.blocks:
        grouped.setdefault(block["page"], []).append(block)

    pages: list[PathPage] = []
    for page, blocks in sorted(grouped.items()):
        sections: list[str] = []
        headings: list[str] = []
        switches = heading_switches = stray = 0
        previous: tuple[str, ...] | None = None
        for block in blocks:
            path = tuple(block["section_path"])
            is_heading = block["type"] == "title" and bool(block["text"].strip())
            if is_heading:
                headings.append(_clip(block["text"], 24))
            if previous is not None and path != previous:
                switches += 1
                if is_heading:
                    heading_switches += 1
                else:
                    stray += 1
            previous = path
            leaf = path[-1] if path else ""
            if leaf and (not sections or sections[-1] != leaf):
                sections.append(leaf)
        pages.append(
            PathPage(page, tuple(sections), tuple(headings), switches, heading_switches, stray)
        )
    return pages


def _path_section(docs: list[Doc], hybrids: list[Doc]) -> list[str]:
    """section_path 体检：覆盖率、MinerU 空路径、同页多节与真实串台。"""
    lines = [
        "",
        "## 3. section_path 体检",
        "",
        (
            "空路径按各篇产物逐块统计；MinerU 块的路径单独看。路径只认标题块切换："
            "一页里出现第二节标题时，标题前的块仍归上一节，标题处才换路径。"
        ),
        "",
    ]
    rows: list[list[str]] = []
    for doc in docs:
        stats = _path_stats(doc)
        mineru = f"{stats.mineru_empty} / {stats.mineru_total}" if stats.mineru_total else "—"
        rows.append(
            [doc.alias, f"{stats.empty} / {stats.total}", _share(stats.empty, stats.total), mineru]
        )
    lines += _table(["论文", "空路径块 / 总块", "空路径占比", "MinerU 空 / 总"], rows)
    lines.append("")

    mineru_total = sum(_path_stats(doc).mineru_total for doc in hybrids)
    mineru_empty = sum(_path_stats(doc).mineru_empty for doc in hybrids)
    mineru_formulas = sum(
        1
        for doc in hybrids
        for block in doc.blocks
        if block["content_source"] == "mineru" and block["type"] == "formula"
    )
    mineru_tables = sum(
        1
        for doc in hybrids
        for block in doc.blocks
        if block["content_source"] == "mineru" and block["type"] == "table"
    )
    lines.append(
        f"- {len(hybrids)} 篇 hybrid 里 MinerU 块共 {mineru_total} 个"
        f"（formula {mineru_formulas} 个、table {mineru_tables} 个），空路径 {mineru_empty} 个。"
    )
    if mineru_empty:
        lines.append("- 空路径的 MinerU 块没有继承到正文路径，切块时要按相邻正文兜底。")
    else:
        lines.append("- 这些 MinerU 块都继承了正文路径（整块替换或就近锚定），没有空路径。")

    fully_empty = [
        doc.alias for doc in docs if doc.blocks and _path_stats(doc).empty == len(doc.blocks)
    ]
    if fully_empty:
        lines.append(f"- 整篇没有路径的论文：{'、'.join(fully_empty)}，这些 PDF 没有可用大纲。")

    multi_rows: list[list[str]] = []
    examples: list[str] = []
    multi_pages = switches = heading_switches = stray_blocks = cover_pages = 0
    for doc in hybrids:
        pages = _path_pages(doc)
        multi = [page for page in pages if len(page.sections) >= 2]
        cover_pages += sum(1 for page in multi if page.page == 1)
        switches += sum(page.switches for page in pages)
        heading_switches += sum(page.heading_switches for page in pages)
        stray_blocks += sum(page.stray for page in pages)
        multi_pages += len(multi)
        if not multi:
            continue
        multi_rows.append(
            [
                doc.alias,
                str(len(multi)),
                str(sum(page.switches for page in multi)),
                f"{sum(page.heading_switches for page in multi)} / {sum(page.stray for page in multi)}",
                f"第 {_page_range([page.page for page in multi])} 页",
            ]
        )
        # 样例优先取正文页，封面页的伪标题不算跨节样本
        first = next((page for page in multi if page.page != 1), multi[0])
        headings = " / ".join(first.headings) or "（无标题块）"
        examples.append(
            f"- `{doc.alias}` 第 {first.page} 页：{headings}；"
            f"路径 {' → '.join(first.sections)}，切换 {first.switches} 次。"
        )

    lines += [
        "",
        (
            f"同页多节指一页里出现两个以上 section_path 末节点：{len(hybrids)} 篇共 {multi_pages} 页，"
            f"页内路径切换 {switches} 次，其中 {heading_switches} 次落在标题块上、"
            f"{stray_blocks} 次落在正文块上（真实串台）。"
        ),
        "",
    ]
    lines += _table(["论文", "同页多节页数", "页内切换", "标题 / 非标题", "页码"], multi_rows)
    if not multi_rows:
        lines += ["", "- 没有同页多节页。"]
    if cover_pages:
        lines += [
            "",
            (
                f"- 其中 {cover_pages} 页是各篇第 1 页：作者、单位、日期被认成标题，"
                "切块时要把封面标题降级为正文，别让它们开新节。"
            ),
        ]
    if examples:
        lines += ["", "同页多节样例：", "", *examples]
    return lines


def _is_numeric(text: str) -> bool:
    """纯数字与符号块。"""
    body = text.strip()
    return bool(body) and NUMERIC.match(body) is not None


def _noise_section(docs: list[Doc]) -> list[str]:
    """短块与图内散字统计。"""
    lines = [
        "",
        "## 4. 短块与图内散字",
        "",
        (
            "短块指去空白后不足 10 字符；纯数字与符号块用正则匹配数字、标点和常见运算符；"
            "空文本块指去掉控制符后没有可见文字，多数是 figure 块。"
        ),
        "",
    ]
    rows: list[list[str]] = []
    samples: list[str] = []
    for doc in docs:
        texts = [_clean(block["text"]).strip() for block in doc.blocks]
        short = [text for text in texts if len(text) < SHORT_CHARS]
        numeric = [text for text in texts if _is_numeric(text)]
        empty = [text for text in texts if not text]
        rows.append(
            [
                doc.alias,
                str(len(short)),
                _share(len(short), len(doc.blocks)),
                str(len(numeric)),
                str(len(empty)),
            ]
        )
        freq = Counter(text for text in texts if 0 < len(text) < SHORT_CHARS)
        top = freq.most_common(3)
        sample = "、".join(f"`{_clip(text, 16)}`×{count}" for text, count in top) or "无"
        samples.append(f"- `{doc.alias}`：{sample}")
    lines += _table(["论文", "短块 <10", "占比", "纯数字/符号", "空文本块"], rows)
    lines += ["", "高频短块样本：", "", *samples]
    return lines


def _conclusion_section(hybrids: list[Doc], baselines: dict[str, Doc]) -> list[str]:
    """结论：把三类问题各压成一句。"""
    affected = sum(len(_order_stats(doc).affected_pages) for doc in hybrids)
    two_pages = sum(_order_stats(doc).two_column_pages for doc in hybrids)
    inversions = sum(_order_stats(doc).inversions for doc in hybrids)
    baseline_inversions = sum(_order_stats(baselines[doc.alias]).inversions for doc in hybrids)

    multi_pages = sum(1 for doc in hybrids for page in _path_pages(doc) if len(page.sections) >= 2)
    stray_blocks = sum(page.stray for doc in hybrids for page in _path_pages(doc))
    empty_blocks = sum(_path_stats(doc).empty for doc in hybrids)
    mineru_empty = sum(_path_stats(doc).mineru_empty for doc in hybrids)

    short_ratios = {
        doc.alias: sum(
            1 for block in doc.blocks if len(_clean(block["text"]).strip()) < SHORT_CHARS
        )
        / max(1, len(doc.blocks))
        for doc in hybrids
    }
    worst_short = sorted(short_ratios.items(), key=lambda item: item[1], reverse=True)[:2]
    short_text = "、".join(f"{alias}（{ratio:.1%}）" for alias, ratio in worst_short)

    if inversions:
        order_text = (
            f"- 阅读顺序仍有跨栏逆序：{two_pages} 个双栏页里有 {affected} 页出现逆序，"
            f"合计 {inversions} 对；同一批 PyMuPDF 原始顺序为 {baseline_inversions} 对。"
            "根因是 `merge.py` 按 `(bbox[1], bbox[0])` 排序，y 优先会把左右栏同一水平线的块交替取出。"
        )
    else:
        order_text = (
            f"- 阅读顺序没有残留跨栏逆序：{two_pages} 个双栏页全部是左栏读完再读右栏，"
            f"同一批 PyMuPDF 原始顺序也只有 {baseline_inversions} 对，融合没有把栏序弄乱。"
        )

    if stray_blocks:
        section_text = (
            f"- section_path 仍有串台：{empty_blocks} 个块没有路径（MinerU 块 {mineru_empty} 个），"
            f"{multi_pages} 页同页多节里有 {stray_blocks} 个块在非标题处跳节。"
        )
    else:
        section_text = (
            f"- section_path 没有串台：{empty_blocks} 个块没有路径（MinerU 块 {mineru_empty} 个），"
            f"{multi_pages} 页同页多节的路径切换全部落在标题块上。"
        )

    return [
        "",
        "## 5. 结论",
        "",
        order_text,
        section_text,
        f"- 短块噪声集中在图表密集的论文：{short_text}，以坐标轴刻度与图内标签为主。",
        "",
    ]


def _object_line(hybrids: list[Doc], docs: list[Doc]) -> str:
    """开头的对象说明，按实际产物来源写。"""
    legacy = [doc.alias for doc in docs if doc.label != "hybrid"]
    if legacy:
        return (
            f"对象：{len(hybrids)} 篇 hybrid 融合产物，外加 {len(legacy)} 篇 pymupdf-only 的 "
            f"{'、'.join(legacy)}。"
        )
    return f"对象：{len(hybrids)} 篇 hybrid 融合产物（含 Attention Is All You Need）。"


def _title_gap_note(hybrids: list[Doc], baselines: dict[str, Doc]) -> str:
    """title 块数量差异最大的一篇，两份产物本来就不同批。"""
    gaps: list[tuple[int, str, int, int]] = []
    for doc in hybrids:
        baseline = baselines.get(doc.alias)
        if baseline is None:
            continue
        own = sum(1 for block in doc.blocks if block["type"] == "title")
        other = sum(1 for block in baseline.blocks if block["type"] == "title")
        if own != other:
            gaps.append((abs(own - other), doc.alias, own, other))
    if not gaps:
        return "> hybrid 与 pymupdf 两份 run 的 title 块数量一致，阅读顺序按各自序列独立统计。"
    _, alias, own, other = max(gaps)
    return (
        "> hybrid 与 pymupdf 两份 run 的块切分与标题推断有差异"
        f"（例如 {alias} 的 title 块为 {own} 对 {other}），"
        "阅读顺序按各自序列独立统计，不做逐块对齐。"
    )


def build_summary(docs: list[Doc], baselines: dict[str, Doc]) -> str:
    """拼出 SUMMARY.md。"""
    hybrids = [doc for doc in docs if doc.label == "hybrid"]
    lines = [
        "# 解析产物体检报告",
        "",
        _object_line(hybrids, docs),
        "数字由 `eval/export_markdown.py` 现算，重跑即更新。",
        "",
        _title_gap_note(hybrids, baselines),
        "",
    ]
    lines += _overview_section(docs, baselines)
    lines += _shape_section(docs)
    lines += _order_section(hybrids, baselines)
    lines += _path_section(docs, hybrids)
    lines += _noise_section(docs)
    lines += _conclusion_section(hybrids, baselines)
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    """命令行入口：导出 9 份 Markdown 与 SUMMARY.md。"""
    parser = argparse.ArgumentParser(description="导出解析产物为 Markdown 并体检")
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="输出目录")
    args = parser.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    hybrids = [load_hybrid(alias) for alias in HYBRID_DOCS]
    baselines = {alias: load_baseline(alias) for alias in HYBRID_DOCS}
    attention = load_attention()
    docs = [*hybrids, attention]
    pymupdf_attention = RUNS / "pymupdf" / f"{ATTENTION_ALIAS}.json"
    if pymupdf_attention.is_file():
        baselines[ATTENTION_ALIAS] = load_baseline(ATTENTION_ALIAS)

    for doc in docs:
        (out_dir / f"{doc.alias}.md").write_text(render_doc(doc), encoding="utf-8")
    summary = build_summary(docs, baselines)
    (out_dir / "SUMMARY.md").write_text(summary, encoding="utf-8")
    print(f"导出 {len(docs)} 篇到 {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
