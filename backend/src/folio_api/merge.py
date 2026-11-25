"""把两路解析结果融成一份：正文与行框取 PyMuPDF，公式与表格取 MinerU。

为什么不是二选一。PyMuPDF 快、行框准，但公式是一串错位字符、表格是散开的字；
MinerU 有 LaTeX 与表格 HTML，但正文最细只到块，行级高亮全丢。两份合起来两头
都不缺，代价是多跑一次服务。

融合按块，不按页。整页替换会把该页正文也换成 MinerU 的段落块，行坐标一起没了。
"""

from typing import cast

from .blocks import Block, BlocksDoc, Line, new_block_id

# 只有这两类值得从 MinerU 取，其余一律用 PyMuPDF 的
HIT_TYPES = frozenset({"formula", "table"})

# 命中块被正文块包住的比例，到这个数才算「落在里面」
INSIDE = 0.9

# 命中块盖住正文块的比例，到这个数算「整块是它」
COVER = 0.5

# 表格盖住某块正文的比例，到这个数才把那块正文让出来。
# 方向与公式相反：一个表压着十几块正文行，只看「这块正文是不是几乎全在表里」
TABLE_COVER = 0.9

# 去掉公式文本后正文还剩多少，到这个数才值得拆成三段
REST_KEEP = 0.6

# 切开时上下各让 1pt，避免相邻行的框贴边误判
EDGE_SLACK = 1.0


def _area(bbox: list[float]) -> float:
    """矩形面积，退化成线时算 0。"""
    width = bbox[2] - bbox[0]
    height = bbox[3] - bbox[1]
    return max(0.0, width) * max(0.0, height)


def overlap(source: list[float], target: list[float]) -> float:
    """source 被 target 盖住的比例，用来判断谁包着谁。"""
    width = min(source[2], target[2]) - max(source[0], target[0])
    height = min(source[3], target[3]) - max(source[1], target[1])
    if width <= 0 or height <= 0:
        return 0.0
    return width * height / max(1e-6, _area(source))


def _squash(text: str) -> str:
    """去空白，比长度时不受断行影响。"""
    return "".join(text.split())


def _rest_ratio(body: str, hit: str) -> float:
    """正文去掉公式文本后剩下的比例。"""
    total = len(_squash(body))
    if total == 0:
        return 0.0
    return max(0.0, (total - len(_squash(hit))) / total)


def _union(boxes: list[list[float]]) -> list[float]:
    """一组矩形的并集外框。"""
    return [
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    ]


def _slice(block: Block, lines: list[Line], block_id: str) -> Block:
    """用一部分行复制出块，块框收窄到这些行。"""
    bbox = _union([line["bbox"] for line in lines])
    copy = dict(block)
    copy.update(
        {
            "id": block_id,
            "bbox": bbox,
            "rects": [bbox],
            "lines": lines,
            "text": "\n".join(line["text"] for line in lines),
        }
    )
    return cast(Block, copy)


def _split(block: Block, hit: Block) -> tuple[Block, Block] | None:
    """按命中块的上下沿把正文行切成两段。切不出两段就返回 None，交给兜底。"""
    top = hit["bbox"][1]
    bottom = hit["bbox"][3]
    head = [line for line in block["lines"] if line["bbox"][3] <= top + EDGE_SLACK]
    tail = [line for line in block["lines"] if line["bbox"][1] >= bottom - EDGE_SLACK]
    if not head or not tail:
        return None
    if len(head) + len(tail) != len(block["lines"]):
        # 公式压在某一行中间，行数对不上说明切的不是整行，不拆
        return None
    return _slice(block, head, block["id"]), _slice(block, tail, new_block_id())


def _adopt(hit: Block, source: Block) -> Block:
    """接管一个命中块，行框与几何取自被替换的正文块。

    内容来自 MinerU（LaTeX 或表格 HTML），坐标与行框来自 PyMuPDF。两个来源
    分开标，下游看到 geometry_source 是 pymupdf 就知道高亮能落到行。
    """
    copy = dict(hit)
    copy["replaced_block_ids"] = [source["id"]]
    if not hit["lines"] and source["lines"]:
        copy["lines"] = source["lines"]
        copy["geometry_source"] = "pymupdf"
    return cast(Block, copy)


def _best(block: Block, hits: list[Block], used: set[int]) -> tuple[int, Block] | None:
    """在这块正文里找盖得最多的命中块。"""
    best: tuple[int, Block] | None = None
    best_cover = 0.0
    for index, hit in enumerate(hits):
        if index in used:
            continue
        if hit["page"] != block["page"]:
            continue
        cover = overlap(hit["bbox"], block["bbox"])
        if cover > best_cover:
            best, best_cover = (index, hit), cover
    return best if best_cover > 0 else None


def _decide_formula(block: Block, hit: Block) -> str:
    """公式与正文块的关系：整块替换、拆三段，还是各占一处。"""
    covered = overlap(hit["bbox"], block["bbox"])
    rest = _rest_ratio(block["text"], hit["text"])
    if covered >= COVER and rest < 1.0 - REST_KEEP:
        return "replace"
    if covered >= INSIDE and rest >= REST_KEEP:
        return "split"
    # 剩下两种都放弃替换：宁可公式没结构，也不丢正文
    return "keep"


def _append_rest(out: list[Block], hits: list[Block], used: set[int]) -> None:
    """没被正文块接走的命中块补在后面，位置交给最后的排序。"""
    for index, hit in enumerate(hits):
        if index not in used:
            out.append(hit)


def _merge_formulas(pm_blocks: list[Block], hits: list[Block]) -> list[Block]:
    """公式先试着接进正文块，接不住的按独立块补在后面。"""
    used: set[int] = set()
    out: list[Block] = []
    for block in pm_blocks:
        found = _best(block, hits, used)
        if found is None:
            out.append(block)
            continue
        index, hit = found
        action = _decide_formula(block, hit)
        if action == "keep":
            out.append(block)
            continue
        used.add(index)
        if action == "replace":
            out.append(_adopt(hit, block))
            continue
        halves = _split(block, hit)
        if halves is None:
            # 切不出整行就退回保正文，公式当作独立块补在后面
            used.discard(index)
            out.append(block)
        else:
            out.extend((halves[0], _adopt(hit, block), halves[1]))
    _append_rest(out, hits, used)
    return out


def _take_tables(pm_blocks: list[Block], tables: list[Block]) -> tuple[list[Block], list[Block]]:
    """表格进来，被它盖住的正文块让位。返回留下的正文与接管完的表格。

    一个表通常压着十几块正文行，逐块判「谁包着谁」会把表格本身判丢，所以方向
    反过来算：表格盖住某块正文的比例够高，那块正文就让出来。
    """
    claims: dict[str, list[str]] = {}
    kept: list[Block] = []
    for block in pm_blocks:
        owners = [table for table in tables if overlap(block["bbox"], table["bbox"]) >= TABLE_COVER]
        if not owners:
            kept.append(block)
            continue
        for table in owners:
            claims.setdefault(table["id"], []).append(block["id"])

    adopted: list[Block] = []
    for table in tables:
        copy = dict(table)
        copy["replaced_block_ids"] = claims.get(table["id"], [])
        lines = [
            line
            for block in pm_blocks
            if block["id"] in claims.get(table["id"], [])
            for line in block["lines"]
        ]
        if not table["lines"] and lines:
            copy["lines"] = lines
            copy["geometry_source"] = "pymupdf"
        adopted.append(cast(Block, copy))
    return kept, adopted


def _fuse_page(pm_blocks: list[Block], hits: list[Block]) -> list[Block]:
    """一页的块级融合。表格与公式分开处理，最后一起按位置排。"""
    tables = [hit for hit in hits if hit["type"] == "table"]
    formulas = [hit for hit in hits if hit["type"] != "table"]
    kept, adopted = _take_tables(pm_blocks, tables)
    out = [*adopted, *_merge_formulas(kept, formulas)]
    out.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    return out


def fuse(primary: BlocksDoc, secondary: BlocksDoc) -> BlocksDoc:
    """把 secondary 的公式与表格融进 primary，正文与行框一律保留 primary 的。"""
    pages: dict[int, list[Block]] = {}
    for block in primary["blocks"]:
        pages.setdefault(block["page"], []).append(block)
    hits: dict[int, list[Block]] = {}
    for block in secondary["blocks"]:
        if block["type"] in HIT_TYPES:
            hits.setdefault(block["page"], []).append(block)

    merged: list[Block] = []
    for page in sorted(pages):
        merged.extend(_fuse_page(pages[page], hits.get(page, [])))
    for index, block in enumerate(merged):
        block["reading_order"] = index

    return {
        "file_id": primary["file_id"],
        "parse_revision": primary["parse_revision"],
        "engine": "hybrid",
        "page_count": primary["page_count"],
        "pages": primary["pages"],
        "outline": primary["outline"],
        "blocks": merged,
        "elapsed_ms": primary["elapsed_ms"] + secondary["elapsed_ms"],
    }
