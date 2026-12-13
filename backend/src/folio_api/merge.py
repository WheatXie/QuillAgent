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


def _inherit(hit: Block, sources: list[Block]) -> Block:
    """接管命中块：行框取被替换的正文块，章节路径也跟过去。

    内容来自 MinerU（LaTeX 或表格 HTML），坐标与行框来自 PyMuPDF。两个来源
    分开标，下游看到 geometry_source 是 pymupdf 就知道高亮能落到行。
    """
    copy = dict(hit)
    copy["replaced_block_ids"] = [source["id"] for source in sources]
    lines = [line for source in sources for line in source["lines"]]
    if not hit["lines"] and lines:
        copy["lines"] = lines
        copy["geometry_source"] = "pymupdf"
    if not copy["section_path"]:
        for source in sources:
            if source["section_path"]:
                copy["section_path"] = list(source["section_path"])
                break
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


def _merge_formulas(
    pm_blocks: list[Block], hits: list[Block], placed: dict[int, list[Block]]
) -> list[Block]:
    """公式接进正文块：整块替换或拆成三段，都留在原下标。返回没接住的公式。"""
    used: set[int] = set()
    for index, block in enumerate(pm_blocks):
        if index in placed:
            # 这个位置已经被表格占住，公式够不着它
            continue
        found = _best(block, hits, used)
        if found is None:
            placed[index] = [block]
            continue
        hit_index, hit = found
        action = _decide_formula(block, hit)
        if action == "keep":
            placed[index] = [block]
            continue
        used.add(hit_index)
        if action == "replace":
            placed[index] = [_inherit(hit, [block])]
            continue
        halves = _split(block, hit)
        if halves is None:
            # 切不出整行就退回保正文，公式当作孤立块另找位置
            used.discard(hit_index)
            placed[index] = [block]
        else:
            placed[index] = [halves[0], _inherit(hit, [block]), halves[1]]
    return [hit for index, hit in enumerate(hits) if index not in used]


def _table_claims(pm_blocks: list[Block], tables: list[Block]) -> dict[str, list[int]]:
    """每张表盖住哪些正文块，按下标记。下标决定表格站在哪里。

    一个表通常压着十几块正文行，逐块判「谁包着谁」会把表格本身判丢，所以方向
    反过来算：表格盖住某块正文的比例够高，那块正文就让出来。
    """
    claims: dict[str, list[int]] = {}
    for index, block in enumerate(pm_blocks):
        for table in tables:
            if overlap(block["bbox"], table["bbox"]) >= TABLE_COVER:
                claims.setdefault(table["id"], []).append(index)
    return claims


def _place_tables(
    pm_blocks: list[Block], tables: list[Block]
) -> tuple[dict[int, list[Block]], list[Block]]:
    """表格站到它盖住的首个正文块原位，被吞掉的正文块不再单独出现。"""
    claims = _table_claims(pm_blocks, tables)
    placed: dict[int, list[Block]] = {}
    loose: list[Block] = []
    for table in tables:
        claimed = claims.get(table["id"], [])
        spot = next((index for index in claimed if index not in placed), None)
        if spot is None:
            # 没压住正文，或者整片都被前面的表吃掉了，当孤立块另找位置
            loose.append(table)
            continue
        placed[spot] = [_inherit(table, [pm_blocks[index] for index in claimed])]
        for index in claimed:
            if index != spot and index not in placed:
                # 被这张表吞掉的正文块让位，原位空出来
                placed[index] = []
    return placed, loose


def _y_center(bbox: list[float]) -> float:
    """矩形竖直中点，只用来判上下。"""
    return (bbox[1] + bbox[3]) / 2


def _gap(source: list[float], target: list[float]) -> float:
    """两个框在竖直方向的间距，上下重叠记 0。"""
    return max(0.0, max(source[1], target[1]) - min(source[3], target[3]))


def _insert_loose(seq: list[Block], loose: Block) -> None:
    """孤立公式或表格插到已排好的序列里，已有的块一个不动。

    先找水平投影重叠（同栏）里竖直最近的那块；同栏一块都没有，才退回全页最近的。
    """
    if not seq:
        seq.append(loose)
        return
    same_column = [
        (index, block)
        for index, block in enumerate(seq)
        if min(block["bbox"][2], loose["bbox"][2]) > max(block["bbox"][0], loose["bbox"][0])
    ]
    pool = same_column or list(enumerate(seq))
    index, anchor = min(pool, key=lambda pair: (_gap(loose["bbox"], pair[1]["bbox"]), pair[0]))
    if not loose["section_path"] and anchor["section_path"]:
        # 孤立公式或表格没替换任何正文块，章节路径跟身旁这块正文走
        loose["section_path"] = list(anchor["section_path"])
    if _y_center(loose["bbox"]) < _y_center(anchor["bbox"]):
        seq.insert(index, loose)
    else:
        seq.insert(index + 1, loose)


def _fuse_page(pm_blocks: list[Block], hits: list[Block]) -> list[Block]:
    """一页的块级融合：正文保持 PyMuPDF 原序，表格与公式就地替换或拆分。"""
    tables = [hit for hit in hits if hit["type"] == "table"]
    formulas = [hit for hit in hits if hit["type"] != "table"]
    placed, loose = _place_tables(pm_blocks, tables)
    loose.extend(_merge_formulas(pm_blocks, formulas, placed))

    out: list[Block] = []
    for index in range(len(pm_blocks)):
        # 被表格吞掉的正文块没有条目，自然跳过
        out.extend(placed.get(index, []))
    for orphan in sorted(loose, key=lambda item: (item["bbox"][1], item["bbox"][0])):
        _insert_loose(out, cast(Block, dict(orphan)))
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
