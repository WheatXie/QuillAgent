"""评测用的统一块格式。

两路解析器与人工标准答案都转成这一种形状，打分脚本只认这一种。
坐标统一 pt、左上原点、y 向下，与 PyMuPDF 的 page.get_text("dict") 和
MinerU 的 middle.json 都能直接对上，不做多余的换算。
"""

import json
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

# 我们能检索并且要分别打分的块类型
BlockType = Literal["title", "text", "formula", "table", "figure", "caption"]

BLOCK_TYPES: tuple[str, ...] = ("title", "text", "formula", "table", "figure", "caption")


class Line(TypedDict):
    """块内的一行。行框是 HL 指标的唯一依据。"""

    bbox: list[float]
    text: str


class Block(TypedDict):
    """一个文字块。

    id 在评测里用 `{doc}:p{page}:b{index}`，与产品里的 `f{file_id}:p{page}:b{index}`
    同构，换前缀即可。lines 与 section 恒定存在，缺失时给空值，避免下游到处判空。
    """

    id: str
    page: int
    bbox: list[float]
    type: BlockType
    text: str
    lines: list[Line]
    section: str


class RunPayload(TypedDict):
    """一次解析的完整产物。

    elapsed_ms 是解析器自己报告的耗时，wall_ms 是脚本从发出到拿到结果的墙钟时间，
    两者都记：前者排除排队与传输，后者才是用户会等的时间。
    """

    doc: str
    engine: str
    tier: str
    page_count: int
    page_sizes: dict[str, list[float]]
    elapsed_ms: int
    wall_ms: int
    blocks: list[Block]
    notes: list[str]


def make_line(bbox: list[float], text: str) -> Line:
    """造一行，坐标保留两位小数。"""
    return {"bbox": [round(v, 2) for v in bbox], "text": text}


def make_block(
    *,
    doc: str,
    page: int,
    index: int,
    bbox: list[float],
    type: str,
    text: str,
    lines: list[Line] | None = None,
    section: str = "",
) -> Block:
    """造一个块，id 按评测约定拼。"""
    if type not in BLOCK_TYPES:
        raise ValueError(f"未知块类型 {type!r}，可选 {BLOCK_TYPES}")
    return {
        "id": f"{doc}:p{page}:b{index}",
        "page": page,
        "bbox": [round(v, 2) for v in bbox],
        "type": type,  # type: ignore[typeddict-item]
        "text": text,
        "lines": lines or [],
        "section": section,
    }


def write_run(path: Path, payload: RunPayload) -> None:
    """写产物，目录不存在就建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def read_json(path: Path) -> Any:  # noqa: ANN401  JSON 的形状由调用方判断
    """读任意 JSON 产物，形状由调用方判断。"""
    return json.loads(path.read_text(encoding="utf-8"))


def read_run(path: Path) -> RunPayload:
    """读一次解析的产物，形状不合约定由 validate 拦。"""
    return cast(RunPayload, read_json(path))


def validate(payload: RunPayload, *, bbox_tolerance: float = 2.0) -> list[str]:
    """检查产物结构，返回问题列表，空列表表示通过。

    宁可在这里拦住空块、越界坐标和重复 id，也不要让打分脚本读到脏数据后
    给出一个看起来正常的分数。
    """
    problems: list[str] = []
    for key in (
        "doc",
        "engine",
        "tier",
        "page_count",
        "page_sizes",
        "elapsed_ms",
        "wall_ms",
        "blocks",
    ):
        if key not in payload:
            problems.append(f"缺少字段 {key}")
    if problems:
        return problems

    page_count = payload["page_count"]
    sizes = {int(k): v for k, v in payload["page_sizes"].items()}
    if page_count <= 0:
        problems.append(f"page_count 为 {page_count}")
    if not payload["blocks"]:
        problems.append("blocks 为空，解析可能整篇失败")

    seen: set[str] = set()
    for i, block in enumerate(payload["blocks"]):
        where = f"blocks[{i}]"
        for key in ("id", "page", "bbox", "type", "text"):
            if key not in block:
                problems.append(f"{where} 缺少 {key}")
                break
        else:
            bid = block["id"]
            if bid in seen:
                problems.append(f"{where} id 重复 {bid}")
            seen.add(bid)

            page = block["page"]
            if not 1 <= page <= page_count:
                problems.append(f"{where} 页码 {page} 越界（共 {page_count} 页）")

            bbox = block["bbox"]
            if len(bbox) != 4:
                problems.append(f"{where} bbox 长度 {len(bbox)}")
            else:
                x0, y0, x1, y1 = bbox
                if x1 - x0 <= 0 or y1 - y0 <= 0:
                    problems.append(f"{where} bbox 面积为 0：{bbox}")
                size = sizes.get(page)
                if size:
                    w, h = size
                    if x1 > w + bbox_tolerance or y1 > h + bbox_tolerance or x0 < -bbox_tolerance:
                        problems.append(f"{where} bbox {bbox} 超出页面 {size}")

            if block["type"] not in BLOCK_TYPES:
                problems.append(f"{where} 未知类型 {block['type']!r}")
            if not isinstance(block["text"], str):
                problems.append(f"{where} text 不是字符串")

    return problems


def summarize(payload: RunPayload) -> str:
    """一行摘要，跑批时打日志用。"""
    counts: dict[str, int] = {}
    for block in payload["blocks"]:
        counts[block["type"]] = counts.get(block["type"], 0) + 1
    detail = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    return (
        f"{payload['doc']} {payload['engine']}({payload['tier']}) "
        f"{payload['page_count']}页 {len(payload['blocks'])}块 "
        f"{payload['elapsed_ms']}ms {detail}"
    )
