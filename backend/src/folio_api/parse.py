"""快速解析：用 PyMuPDF 抽出文字块、行坐标和大纲。

产物写到 data/derived/<file_id>/blocks.json，前端按坐标画高亮和列表。
"""

import json
import time
from pathlib import Path
from typing import Any

import pymupdf

# 归一到我们可以检索的几类块
TEXT_TYPES = {"text", "title", "formula", "table", "figure", "other"}


def _kind_of(block: dict[str, Any]) -> str:
    """把 PyMuPDF 的块类型翻成我们的类型。"""
    if block.get("type") == 1:
        return "figure"
    # 字号明显大于正文，且行数不超过两行，按标题处理
    lines = block.get("lines") or []
    if not lines:
        return "text"
    size = max(span.get("size", 0) for line in lines for span in line.get("spans", []))
    if size >= 13 and len(lines) <= 2:
        return "title"
    return "text"


def _block_json(block: dict[str, Any], page_no: int, index: int, section: str) -> dict[str, Any]:
    """把一个文字块转成我们自己的结构。

    坐标是左上原点、单位 pt，与 MinerU 的归一化坐标换算后一致。
    """
    lines = []
    for line in block.get("lines") or []:
        text = "".join(span.get("text", "") for span in line.get("spans", []))
        if not text.strip():
            continue
        lines.append(
            {
                "bbox": [round(v, 2) for v in line["bbox"]],
                "text": text,
            }
        )
    text = "\n".join(line["text"] for line in lines)
    kind = _kind_of(block)
    return {
        "id": f"p{page_no}_b{index}",
        "page": page_no,
        "type": kind if kind in TEXT_TYPES else "text",
        "bbox": [round(v, 2) for v in block["bbox"]],
        "text": text,
        "lines": lines,
        "section": section,
    }


def fast_parse(pdf_path: Path, out_dir: Path) -> dict[str, Any]:
    """抽全文、块坐标、大纲，写出 blocks.json。

    15 页的论文通常一两秒内完成，够阅读器和列表先用起来。
    """
    started = time.perf_counter()
    doc = pymupdf.open(pdf_path)

    # 大纲：层级、标题、页码。没有大纲的 PDF 返回空列表
    outline = [
        {"level": level, "title": title.strip(), "page": page}
        for level, title, page in doc.get_toc(simple=True)
        if title.strip()
    ]

    blocks: list[dict[str, Any]] = []
    for page_index, page in enumerate(doc):
        page_no = page_index + 1
        # 当前页所属章节：取页码不超过本页的最后一条大纲
        section = ""
        for item in outline:
            if item["page"] <= page_no:
                section = item["title"]
        index = 0
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") not in (0, 1):
                continue
            if block.get("type") == 1:
                # 图片块只要坐标，文字由 MinerU 或图注补
                blocks.append(
                    {
                        "id": f"p{page_no}_b{index}",
                        "page": page_no,
                        "type": "figure",
                        "bbox": [round(v, 2) for v in block["bbox"]],
                        "text": "",
                        "lines": [],
                        "section": section,
                    }
                )
            else:
                data = _block_json(block, page_no, index, section)
                if data["text"].strip():
                    blocks.append(data)
            index += 1

    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "engine": "pymupdf",
        "page_count": doc.page_count,
        "page_size": [round(doc[0].rect.width, 2), round(doc[0].rect.height, 2)]
        if doc.page_count
        else [0, 0],
        "outline": outline,
        "blocks": blocks,
        "elapsed_ms": round((time.perf_counter() - started) * 1000),
    }
    (out_dir / "blocks.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    doc.close()
    return {
        "page_count": payload["page_count"],
        "block_count": len(blocks),
        "elapsed_ms": payload["elapsed_ms"],
    }
