"""解析产物的块结构。

评测脚本与产品共用这一份定义，字段不再在两处各长一套。
坐标统一 pt、左上原点、y 向下，与 PyMuPDF 的 page.rect 同一个空间。
"""

import re
import uuid
from typing import Any, Literal, TypedDict, cast

# 块类型。前六种两路解析器都能产出，其余靠 MinerU 的版面类型或本地推断
BlockType = Literal[
    "title",
    "text",
    "formula",
    "table",
    "figure",
    "caption",
    "reference",
    "list",
    "aside",
    "footnote",
    "header",
    "page_number",
]

BLOCK_TYPES: tuple[str, ...] = (
    "title",
    "text",
    "formula",
    "table",
    "figure",
    "caption",
    "reference",
    "list",
    "aside",
    "footnote",
    "header",
    "page_number",
)

# 内容与坐标来自哪一路。融合块两者可以不同，比如正文取自 PyMuPDF、公式结构取自 MinerU
SourceEngine = Literal["pymupdf", "mineru", "markdown"]

# 一次解析产物的引擎，融合产物单独记
Engine = Literal["pymupdf", "mineru", "hybrid", "markdown"]

# markup 字段的写法。LaTeX 给公式，HTML 给表格
MarkupFormat = Literal["latex", "html"]

# 类型是解析器给的还是本地推断的。parser 不等于正确，inferred 不等于不可靠
BlockOrigin = Literal["parser", "inferred"]

# 所有 bbox 共用的坐标系，前端按它换算到屏幕
CoordinateSpace = Literal["page_pt_top_left"]

# 重解析复用身份时比对文本的字符数
MATCH_PREFIX = 40

# 无编号标题按字号定级的两个分界，相对正文字号
LEVEL_ONE_RATIO = 1.6
LEVEL_TWO_RATIO = 1.25

_WS = re.compile(r"\s+")


class Line(TypedDict):
    """块内的一行。行框是引用落到具体行的唯一依据。"""

    bbox: list[float]
    text: str


class Block(TypedDict):
    """一个内容块。

    id 是身份，终身不变；source_order 是解析器给的位置，同一份产物里固定；
    reading_order 是合并之后重算的阅读顺序，可以变。三者分开，插入新块才不会
    把已有块的 id 顶掉。

    text 存纯文本，供检索与引用卡片展示；markup 存原始写法，供前端渲染。
    两者分开是因为检索要纯文本、渲染要结构化写法，挤在一个字段里只能二选一。
    """

    id: str
    page: int
    source_order: int
    reading_order: int
    type: BlockType
    level: int
    bbox: list[float]
    rects: list[list[float]]
    lines: list[Line]
    text: str
    markup: str
    markup_format: MarkupFormat | None
    cells: list[list[str]] | None
    asset_ref: str | None
    section_path: list[str]
    content_source: SourceEngine
    geometry_source: SourceEngine
    type_source: BlockOrigin
    replaced_block_ids: list[str]
    parse_revision: int


class PageMeta(TypedDict):
    """一页的尺寸与朝向，坐标换算的前提。"""

    page: int
    width: float
    height: float
    rotation: int
    coordinate_space: CoordinateSpace


class OutlineItem(TypedDict):
    """PDF 自带大纲的一条，page 从 1 开始。"""

    level: int
    title: str
    page: int


class BlocksDoc(TypedDict):
    """一次解析的完整产物，落盘后原样给前端。"""

    file_id: str
    parse_revision: int
    engine: Engine
    page_count: int
    pages: list[PageMeta]
    outline: list[OutlineItem]
    blocks: list[Block]
    elapsed_ms: int


class ParseSummary(TypedDict):
    """解析完成后写进文件行的摘要。"""

    page_count: int
    block_count: int
    elapsed_ms: int


def new_block_id() -> str:
    """生成一个块身份。首次建块给一次，此后跟着块走。"""
    return f"blk_{uuid.uuid4().hex[:8]}"


def squash(text: str) -> str:
    """去掉全部空白。两路解析器断行方式不同，比对前先抹平。"""
    return _WS.sub("", text)


def _engine_of(item: dict[str, object], fallback: Engine) -> SourceEngine:
    """块级来源，缺省时沿用产物引擎。融合产物没有块级来源时退回 PyMuPDF。"""
    value = item.get("content_source") or item.get("geometry_source")
    if value in ("pymupdf", "mineru", "markdown"):
        return cast(SourceEngine, value)
    return "pymupdf" if fallback == "hybrid" else cast(SourceEngine, fallback)


def match_key(block: Block) -> tuple[int, str, str]:
    """重解析时复用身份的三键：页、去空白文本的前缀、类型。

    同引擎重解析很稳；换引擎会因文本写法不同而大量落空，那时靠 parse_revision
    退回按版本定位，不拿这个键硬凑。
    """
    return block["page"], squash(block["text"])[:MATCH_PREFIX], block["type"]


NUMBER_HEAD = re.compile(r"^\s*(\d+(?:\.\d+)*)\.?\s")

# 页边编号与出处行。字号往往比正文大，两路解析都会把它认成标题，
# 所以判定放在这一处，谁产出的块都过一遍。
META_LINE = re.compile(r"^\s*(arxiv|doi|issn|isbn|https?://)\b", re.IGNORECASE)


def is_meta_line(text: str) -> bool:
    """这行是不是页边编号、DOI 一类不该当标题的内容。"""
    return bool(META_LINE.match(text))


def title_level(text: str, size: float, body_size: float) -> int:
    """估一个标题的层级，最深到六层。

    先数编号里的点号，编号比字号可靠，论文层级几乎都写在编号里。没有编号的
    标题（摘要、致谢、参考文献）才退回字号相对正文的比例。
    """
    match = NUMBER_HEAD.match(text)
    if match:
        return min(6, match.group(1).count(".") + 1)
    if body_size <= 0:
        return 1
    ratio = size / body_size
    if ratio >= LEVEL_ONE_RATIO:
        return 1
    if ratio >= LEVEL_TWO_RATIO:
        return 2
    # 与正文同号的不当标题，宁可漏也不要给正文加层级
    return 0


def assign_reading_order(blocks: list[Block]) -> None:
    """把 source_order 抄进 reading_order，暂不做双栏重排。

    实测这批样本分不开：09-short 是单栏，并排块占比 0.72；07-twocol 是真双栏，
    0.54 到 0.73。两个区间完全重叠，按此重排会把单栏页拆乱。PyMuPDF 的内容流
    顺序在双栏论文上本来就是左栏读完再右栏，07-twocol 的 RO 有 0.991 起，说明
    重排解决的是不存在的问题。
    """
    for block in blocks:
        block["reading_order"] = block["source_order"]


def _default_pages(page_count: int, page_size: object) -> list[PageMeta]:
    """旧产物只存首页尺寸，按它铺满全部页码。多页尺寸不同的文件读进来会有偏差，重解析即可修正。"""
    size = cast(list[Any], page_size) if isinstance(page_size, list) else [0.0, 0.0]
    width = float(size[0]) if size else 0.0
    height = float(size[1]) if len(size) > 1 else 0.0
    return [
        {
            "page": page,
            "width": width,
            "height": height,
            "rotation": 0,
            "coordinate_space": "page_pt_top_left",
        }
        for page in range(1, page_count + 1)
    ]


def _upgrade_block(row: dict[str, Any], order: int, engine: Engine, revision: int) -> Block:
    """补一个块缺的字段，已有的值一律不改。"""
    bbox = [float(v) for v in cast(list[Any], row.get("bbox") or [0.0, 0.0, 0.0, 0.0])]
    section = row.get("section")
    path = cast(list[str] | None, row.get("section_path"))
    return {
        "id": str(row.get("id") or new_block_id()),
        "page": int(row.get("page") or 1),
        "source_order": int(row["source_order"]) if "source_order" in row else order,
        "reading_order": int(row["reading_order"]) if "reading_order" in row else order,
        "type": cast(BlockType, row.get("type") or "text"),
        "level": int(row.get("level") or 0),
        "bbox": bbox,
        "rects": cast(
            list[list[float]], row.get("rects") or ([] if engine == "markdown" else [bbox])
        ),
        "lines": cast(list[Line], row.get("lines") or []),
        "text": str(row.get("text") or ""),
        "markup": str(row.get("markup") or ""),
        "markup_format": cast(MarkupFormat | None, row.get("markup_format")),
        "cells": cast(list[list[str]] | None, row.get("cells")),
        "asset_ref": cast(str | None, row.get("asset_ref")),
        "section_path": path or ([section] if isinstance(section, str) and section else []),
        "content_source": _engine_of(row, engine),
        "geometry_source": _engine_of(row, engine),
        "type_source": cast(BlockOrigin, row.get("type_source") or "parser"),
        "replaced_block_ids": cast(list[str], row.get("replaced_block_ids") or []),
        "parse_revision": int(row.get("parse_revision") or revision),
    }


def upgrade_doc(raw: dict[str, Any]) -> BlocksDoc:
    """把旧版产物补齐成当前结构。

    旧 blocks.json 只有 id/page/type/bbox/text/lines/section 和首页尺寸，直接给
    前端会缺字段。这里就地补，缺失的按「原始顺序」与「来源即引擎」推断，已有
    值不动，所以同一个文件读两次结果一致。
    """
    engine_name = str(raw.get("engine") or "pymupdf")
    engine: Engine = (
        engine_name if engine_name in ("pymupdf", "mineru", "hybrid", "markdown") else "pymupdf"
    )
    page_count = int(raw.get("page_count") or 0)
    revision = int(raw.get("parse_revision") or 1)
    stored = cast(list[PageMeta] | None, raw.get("pages"))
    rows = cast(list[Any], raw.get("blocks") or [])
    return {
        "file_id": str(raw.get("file_id") or ""),
        "parse_revision": revision,
        "engine": engine,
        "page_count": page_count,
        "pages": stored or _default_pages(page_count, raw.get("page_size")),
        "outline": cast(list[OutlineItem], raw.get("outline") or []),
        "blocks": [
            _upgrade_block(cast(dict[str, Any], row), order, engine, revision)
            for order, row in enumerate(rows)
        ],
        "elapsed_ms": int(raw.get("elapsed_ms") or 0),
    }
