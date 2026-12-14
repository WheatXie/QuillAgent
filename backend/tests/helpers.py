"""测试里造块的小工具。字段填全，免得每个用例各写一遍。"""

from typing import Any, cast

from quill_agent.blocks import Block, new_block_id


def block(**overrides: Any) -> Block:
    """按默认值造一个块，传入的字段覆盖默认值。"""
    base: dict[str, Any] = {
        "id": new_block_id(),
        "page": 1,
        "source_order": 0,
        "reading_order": 0,
        "type": "text",
        "level": 0,
        "bbox": [0.0, 0.0, 100.0, 20.0],
        "rects": [],
        "lines": [],
        "text": "",
        "markup": "",
        "markup_format": None,
        "cells": None,
        "asset_ref": None,
        "section_path": [],
        "content_source": "pymupdf",
        "geometry_source": "pymupdf",
        "type_source": "parser",
        "replaced_block_ids": [],
        "parse_revision": 1,
    }
    base.update(overrides)
    if not base["rects"]:
        base["rects"] = [base["bbox"]]
    return cast(Block, base)


def line(y0: float, y1: float, text: str = "一行正文") -> dict[str, Any]:
    """造一行，x 从 46 到 300，像正文的版心。"""
    return {"bbox": [46.0, y0, 300.0, y1], "text": text}
