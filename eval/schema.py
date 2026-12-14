"""评测用的块格式，直接复用产品的定义。

两路解析器与人工标准答案都转成 `quill_agent.blocks.Block`，打分脚本只认这一种，
不再各留一份。评测侧唯一改动是 id 重编成 `{doc}:p{page}:b{index}`：产品那边
`blk_` 加随机后缀是跨版本身份，评测要的是可读可对齐的键，两者目的不同。
"""

import json
import re
import sys
from pathlib import Path
from typing import Any, TypedDict, cast

_BACKEND = Path(__file__).resolve().parent.parent / "backend" / "src"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from quill_agent.blocks import (  # noqa: E402
    Block,
    BlocksDoc,
    BlockType,
    Line,
    upgrade_doc,
)

# 参与打分的六类。产品那边另有一批产品专属类型，评测时按下面两张表处理
EVAL_TYPES: tuple[str, ...] = ("title", "text", "formula", "table", "figure", "caption")

# 归并成正文的类型：参考文献、列表、页边注、脚注，以前统一算 text
AS_TEXT = frozenset({"reference", "list", "aside", "footnote"})

# 直接丢弃的类型：页眉与页码会在全文一致率里当噪声
DROP = frozenset({"header", "page_number"})

# 图注与表注的起头。产品那边不判图注，评测需要单独一类来看有没有分离干净
_CAPTION_HEAD = re.compile(r"^(figure|fig\.|table|图|表)\s*[0-9]+", re.IGNORECASE)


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
    source: str = "pymupdf",
) -> Block:
    """造一个块，id 按评测约定拼，其余字段取产品默认值。"""
    if type not in EVAL_TYPES:
        raise ValueError(f"未知块类型 {type!r}，可选 {EVAL_TYPES}")
    box = [round(v, 2) for v in bbox]
    return {
        "id": f"{doc}:p{page}:b{index}",
        "page": page,
        "source_order": index,
        "reading_order": index,
        "type": cast(BlockType, type),
        "level": 0,
        "bbox": box,
        "rects": [box],
        "lines": lines or [],
        "text": text,
        "markup": "",
        "markup_format": None,
        "cells": None,
        "asset_ref": None,
        "section_path": [section] if section else [],
        "content_source": cast(Any, source),
        "geometry_source": cast(Any, source),
        "type_source": "parser",
        "replaced_block_ids": [],
        "parse_revision": 1,
    }


def to_eval(blocks: list[Block], doc: str) -> tuple[list[Block], list[str]]:
    """产品块转评测块：类型收成六种，id 重编，页内从 0 连续编号。

    reference、aside 这些在产品里分得细，评测只关心正文有没有读对，所以并回
    text；页眉与页码丢掉，它们在全文一致率里只是噪声。
    """
    out: list[Block] = []
    counters: dict[int, int] = {}
    dropped = 0
    folded = 0
    for block in blocks:
        box = block["bbox"]
        if len(box) != 4 or box[2] - box[0] <= 0 or box[3] - box[1] <= 0:
            dropped += 1
            continue
        kind = str(block["type"])
        if kind in DROP:
            dropped += 1
            continue
        if kind == "text":
            head = block["text"].strip()[:40]
            if len(block["text"]) <= 400 and _CAPTION_HEAD.match(head):
                kind = "caption"
        if kind in AS_TEXT:
            kind = "text"
            folded += 1
        if kind not in EVAL_TYPES:
            dropped += 1
            continue
        page = int(block["page"])
        index = counters.get(page, 0)
        counters[page] = index + 1
        copy = dict(block)
        copy.update(
            {
                "id": f"{doc}:p{page}:b{index}",
                "source_order": index,
                "reading_order": index,
                "type": kind,
            }
        )
        out.append(cast(Block, copy))
    notes = [f"归并为正文 {folded} 块", f"丢弃页眉页码 {dropped} 块"]
    return out, notes


def from_raw(raw: dict[str, Any], doc: str) -> tuple[BlocksDoc, list[Block], list[str]]:
    """旧产物或新产物都行：upgrade_doc 补齐缺的字段再转。"""
    payload = upgrade_doc(raw)
    blocks, notes = to_eval(payload["blocks"], doc)
    return payload, blocks, notes


def read_json(path: Path) -> dict[str, Any]:
    """读一个 JSON 文件，约定顶层是对象。"""
    return cast(dict[str, Any], json.loads(path.read_text()))


def read_run(path: Path) -> RunPayload:
    """读一份跑批产物。"""
    return cast(RunPayload, json.loads(path.read_text()))


def write_run(path: Path, payload: RunPayload) -> None:
    """写一份跑批产物，父目录不存在就建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1))


def validate(payload: RunPayload) -> list[str]:
    """查产物里的硬伤。返回问题列表，空列表表示没问题。"""
    problems: list[str] = []
    seen: set[str] = set()
    for block in payload["blocks"]:
        box = block["bbox"]
        if len(box) != 4:
            problems.append(f"{block['id']} bbox 不是四元组")
            continue
        if box[2] - box[0] <= 0 or box[3] - box[1] <= 0:
            problems.append(f"{block['id']} 面积为 0")
        if block["id"] in seen:
            problems.append(f"{block['id']} id 重复")
        seen.add(block["id"])
        if not 1 <= block["page"] <= payload["page_count"]:
            problems.append(f"{block['id']} 页码越界")
    return problems


def summarize(payload: RunPayload) -> str:
    """一行摘要，跑批时打日志用。"""
    return (
        f"{payload['doc']} {payload['engine']} "
        f"{len(payload['blocks'])} 块 {payload['elapsed_ms']}ms"
    )
