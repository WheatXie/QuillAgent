"""两路解析器的产物转成统一块格式。

PyMuPDF 那路来自 `folio_api.parse.fast_parse` 写的 blocks.json；
MinerU 那路来自服务返回 zip 里的 middle_json.json。

两个来源的坐标空间不一样：PyMuPDF 直接用 pt，MinerU 用 0 到 1 的归一化值，
换算靠每页的 width_pt、height_pt。转换之后所有块都在 pt、左上原点、y 向下。
"""

import re
from typing import Any

from schema import Block, RunPayload, make_block, make_line

# 图注与表注的起头，两路都靠它把 caption 从正文里分出来
_CAPTION_HEAD = re.compile(r"^(figure|fig\.|table|图|表)\s*[0-9]+", re.IGNORECASE)

# MinerU 的块类型到我们六类的映射
_MINERU_TYPE = {
    "doc_title": "title",
    "paragraph_title": "title",
    "equation": "formula",
    "interline_equation": "formula",
    "table": "table",
    "chart": "figure",
    "image": "figure",
    "text": "text",
    "ref_text": "text",
    "aside_text": "text",
    "page_footnote": "text",
    "page_number": "text",
}


def _caption_kind(text: str) -> str | None:
    """判断一段文字是不是图注或表注。是就返回 caption，否则 None。"""
    head = text.strip()[:40]
    if not head or len(text) > 400:
        return None
    if _CAPTION_HEAD.match(head):
        return "caption"
    return None


def from_pymupdf(raw: dict[str, Any], doc: str, page_sizes: dict[str, list[float]]) -> RunPayload:
    """blocks.json 转统一格式。

    块 id 在这里重编成 `{doc}:p{page}:b{index}`，页内从 0 连续编号。
    原来的 id 里 index 有空洞，用来对应原文位置可以，做评测键不好用。
    """
    blocks: list[Block] = []
    counters: dict[int, int] = {}
    skipped = 0
    for item in raw["blocks"]:
        page = int(item["page"])
        # 零面积块没法定位，留着只会把行定位指标拉低
        bbox = item["bbox"]
        if len(bbox) != 4 or bbox[2] - bbox[0] <= 0 or bbox[3] - bbox[1] <= 0:
            skipped += 1
            continue
        index = counters.get(page, 0)
        counters[page] = index + 1
        text = item.get("text") or ""
        kind = _caption_kind(text) or item.get("type", "text")
        if kind == "figure":
            kind = "figure"
        lines = [make_line(line["bbox"], line["text"]) for line in item.get("lines") or []]
        blocks.append(
            make_block(
                doc=doc,
                page=page,
                index=index,
                bbox=item["bbox"],
                type=kind,
                text=text,
                lines=lines,
                section=item.get("section") or "",
            )
        )

    return {
        "doc": doc,
        "engine": "pymupdf",
        "tier": "-",
        "page_count": int(raw["page_count"]),
        "page_sizes": page_sizes,
        "elapsed_ms": int(raw["elapsed_ms"]),
        "wall_ms": int(raw["elapsed_ms"]),
        "blocks": blocks,
        "notes": [
            "坐标原生 pt",
            "行框来自 span 聚合",
            "无公式表格结构化内容",
            f"跳过零面积块 {skipped} 个",
        ],
    }


def _mineru_text(content: object) -> str:
    """从 MinerU 的 content 取纯文本或结构化内容。

    字符串就直接用，表格是 HTML、公式是 LaTeX，都原样保留。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if not isinstance(item, dict):
                continue
            inner = item.get("content")
            if isinstance(inner, str):
                parts.append(inner)
            elif isinstance(inner, list):
                parts.append(_mineru_text(inner))
        return "\n".join(p for p in parts if p)
    return ""


def _mineru_pages(middle: dict[str, Any]) -> dict[str, list[float]]:
    """每页的 pt 尺寸，MinerU 把它放在 extensions 里。"""
    sizes: dict[str, list[float]] = {}
    layout = (middle.get("extensions") or {}).get("docvortex_layout") or {}
    for page in layout.get("pages") or []:
        idx = int(page["page_idx"]) + 1
        sizes[str(idx)] = [float(page["width_pt"]), float(page["height_pt"])]
    return sizes


def _scale_bbox(bbox: list[float], size: list[float]) -> list[float]:
    """归一化坐标乘页面尺寸，换回 pt。"""
    w, h = size
    x0, y0, x1, y1 = bbox
    return [x0 * w, y0 * h, x1 * w, y1 * h]


def from_mineru(
    middle: dict[str, Any],
    doc: str,
    *,
    tier: str,
    elapsed_ms: int,
    wall_ms: int,
) -> RunPayload:
    """middle_json 转统一格式。

    表格与图表的 caption 从父块里拆出来单独成块，这样两路的 caption 都能和正文
    分开计分，整块混在一起就没法判断图注有没有被正确分离。
    """
    page_sizes = _mineru_pages(middle)
    blocks: list[Block] = []
    page_count = len(middle.get("pages") or [])

    for page in middle.get("pages") or []:
        page_no = int(page["page_idx"]) + 1
        size = page_sizes.get(str(page_no)) or [612.0, 792.0]
        index = 0

        for block in page.get("blocks") or []:
            raw_type = block.get("type", "text")
            content = block.get("content")
            has_captions = isinstance(content, list) and any(
                isinstance(item, dict) and str(item.get("type", "")).endswith("_caption")
                for item in content
            )

            if has_captions:
                # 先放 caption，再放主体，阅读顺序与原文一致
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    item_type = str(item.get("type", ""))
                    if not item_type.endswith("_caption"):
                        continue
                    text = _mineru_text(item.get("content"))
                    if not text.strip():
                        continue
                    bbox = _scale_bbox(item.get("bbox") or block.get("bbox"), size)
                    blocks.append(
                        make_block(
                            doc=doc, page=page_no, index=index, bbox=bbox, type="caption", text=text
                        )
                    )
                    index += 1
                body = next(
                    (
                        i
                        for i in content
                        if isinstance(i, dict) and str(i.get("type", "")).endswith("_body")
                    ),
                    None,
                )
                kind = _MINERU_TYPE.get(raw_type, "text")
                if kind in ("table", "figure"):
                    text = _mineru_text((body or {}).get("content"))
                    bbox = _scale_bbox((body or {}).get("bbox") or block.get("bbox"), size)
                    blocks.append(
                        make_block(
                            doc=doc, page=page_no, index=index, bbox=bbox, type=kind, text=text
                        )
                    )
                    index += 1
                continue

            text = _mineru_text(content)
            kind = _MINERU_TYPE.get(raw_type)
            if kind is None:
                kind = _caption_kind(text) or "text"
            if not text.strip() and kind not in ("figure", "table"):
                continue
            bbox = _scale_bbox(block.get("bbox") or [0, 0, 1, 1], size)
            blocks.append(
                make_block(doc=doc, page=page_no, index=index, bbox=bbox, type=kind, text=text)
            )
            index += 1

    mode = ((middle.get("extensions") or {}).get("mineru") or {}).get("parse_mode")
    return {
        "doc": doc,
        "engine": "mineru",
        "tier": tier,
        "page_count": page_count,
        "page_sizes": page_sizes,
        "elapsed_ms": elapsed_ms,
        "wall_ms": wall_ms,
        "blocks": blocks,
        "notes": [
            f"解析模式 {mode or '未知'}",
            "坐标由归一化值按页尺寸换算成 pt",
            "无行级坐标，行框为空",
        ],
    }
