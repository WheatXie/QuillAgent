"""两路解析器的产物转成评测块。

转换本身在产品里：PyMuPDF 那路走 `quill_agent.blocks.upgrade_doc`，MinerU 那路走
`quill_agent.mineru.blocks_from_middle`。这里只做评测侧的收尾，类型收成六种、id
重编、零面积块剔除，都在 schema.to_eval 里。

一个来源差异仍在：PyMuPDF 直接给 pt 坐标，MinerU 给 0 到 1 的归一化值，换算是
产品在转块时按每页 width_pt、height_pt 做的，这里不再重算。
"""

from typing import Any, cast

from quill_agent.mineru import blocks_from_middle
from schema import Block as EvalBlock
from schema import RunPayload, from_raw, to_eval


def from_pymupdf(raw: dict[str, Any], doc: str, page_sizes: dict[str, list[float]]) -> RunPayload:
    """blocks.json 转评测格式。旧产物只有基础字段，upgrade_doc 会补齐。"""
    payload, blocks, notes = from_raw(raw, doc)
    return {
        "doc": doc,
        "engine": "pymupdf",
        "tier": "-",
        "page_count": int(payload["page_count"]),
        "page_sizes": page_sizes,
        "elapsed_ms": int(payload["elapsed_ms"]),
        "wall_ms": int(payload["elapsed_ms"]),
        "blocks": blocks,
        "notes": ["坐标原生 pt", "行框来自 span 聚合", "无公式表格结构化内容", *notes],
    }


def from_mineru(
    middle: dict[str, Any],
    doc: str,
    *,
    tier: str,
    elapsed_ms: int,
    wall_ms: int,
) -> RunPayload:
    """middle_json 转评测格式。题注拆块与坐标换算都在产品的 blocks_from_middle 里。"""
    pages, product_blocks = blocks_from_middle(middle, revision=1)
    blocks, notes = to_eval(product_blocks, doc)
    page_sizes = {str(page["page"]): [page["width"], page["height"]] for page in pages}
    mode = ((middle.get("extensions") or {}).get("mineru") or {}).get("parse_mode")
    return {
        "doc": doc,
        "engine": "mineru",
        "tier": tier,
        "page_count": len(pages),
        "page_sizes": page_sizes,
        "elapsed_ms": elapsed_ms,
        "wall_ms": wall_ms,
        "blocks": blocks,
        "notes": [
            f"解析模式 {mode or '未知'}",
            "坐标由归一化值按页尺寸换算成 pt",
            "无行级坐标，行框为空",
            *notes,
        ],
    }


def as_eval_blocks(payload: RunPayload) -> list[EvalBlock]:
    """取出块列表，方便调用方少写一层下标。"""
    return cast(list[EvalBlock], payload["blocks"])
