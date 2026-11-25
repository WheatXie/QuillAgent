"""快速解析：用 PyMuPDF 抽出文字块、行坐标和大纲。

产物写到 data/derived/<file_id>/blocks.json，前端按坐标画高亮和列表。
"""

import json
import time
from pathlib import Path
from typing import Any, cast

import pymupdf

from .schemas import BlockOut, BlocksOut, LineOut, OutlineItemOut, ParseSummary

# 判定标题的两条线：字号不小于正文字号的 1.3 倍（10pt 正文即 13pt），且不超过两行
TITLE_MIN_SIZE = 13
TITLE_MAX_LINES = 2


def _kind_of(block: dict[str, Any]) -> str:
    """把 PyMuPDF 的文字块分成标题或正文。

    字号明显大于正文、且行数不超过两行，按标题处理；其余一律正文。
    """
    lines = block.get("lines") or []
    if not lines:
        return "text"
    size = max(span.get("size", 0) for line in lines for span in line.get("spans", []))
    if size >= TITLE_MIN_SIZE and len(lines) <= TITLE_MAX_LINES:
        return "title"
    return "text"


def _block_out(block: dict[str, Any], page_no: int, index: int, section: str) -> BlockOut:
    """把一个 PyMuPDF 块转成我们的结构。

    坐标是左上原点、单位 pt，与 MinerU 的归一化坐标换算后一致。
    图片块没有行，text 留空，文字由 MinerU 或图注补。
    """
    bbox = [round(value, 2) for value in block["bbox"]]
    if block.get("type") == 1:
        return {
            "id": f"p{page_no}_b{index}",
            "page": page_no,
            "type": "figure",
            "bbox": bbox,
            "text": "",
            "lines": [],
            "section": section,
        }

    lines: list[LineOut] = []
    for line in block.get("lines") or []:
        text = "".join(span.get("text", "") for span in line.get("spans", []))
        if not text.strip():
            continue
        lines.append({"bbox": [round(value, 2) for value in line["bbox"]], "text": text})
    return {
        "id": f"p{page_no}_b{index}",
        "page": page_no,
        "type": _kind_of(block),
        "bbox": bbox,
        "text": "\n".join(line["text"] for line in lines),
        "lines": lines,
        "section": section,
    }


def load_blocks(out_dir: Path) -> BlocksOut:
    """读回 blocks.json。文件不在就抛，由调用方决定怎么报。"""
    return cast(BlocksOut, json.loads((out_dir / "blocks.json").read_text(encoding="utf-8")))


def fast_parse(pdf_path: Path, out_dir: Path) -> ParseSummary:
    """抽全文、块坐标、大纲，写出 blocks.json。

    15 页的论文通常一两秒内完成，够阅读器和列表先用起来。
    """
    started = time.perf_counter()
    with pymupdf.open(pdf_path) as doc:
        # 没有大纲的 PDF 返回空列表
        outline: list[OutlineItemOut] = [
            {"level": level, "title": title.strip(), "page": page}
            for level, title, page in doc.get_toc(simple=True)
            if title.strip()
        ]

        blocks: list[BlockOut] = []
        for page_index in range(doc.page_count):
            page = doc[page_index]
            page_no = page_index + 1
            # 当前页所属章节：取页码不超过本页的最后一条大纲
            section = ""
            for item in outline:
                if item["page"] <= page_no:
                    section = item["title"]
            # get_text("dict") 的重载把返回值写成 union，按 blocks 取用时显式收窄
            page_dict = cast(dict[str, Any], page.get_text("dict"))
            for index, block in enumerate(page_dict["blocks"]):
                if block.get("type") not in (0, 1):
                    continue
                data = _block_out(block, page_no, index, section)
                if data["type"] == "figure" or data["text"].strip():
                    blocks.append(data)

        page_size = (
            [round(doc[0].rect.width, 2), round(doc[0].rect.height, 2)]
            if doc.page_count
            else [0.0, 0.0]
        )
        payload: BlocksOut = {
            "engine": "pymupdf",
            "page_count": doc.page_count,
            "page_size": page_size,
            "outline": outline,
            "blocks": blocks,
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "blocks.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {
        "page_count": payload["page_count"],
        "block_count": len(blocks),
        "elapsed_ms": payload["elapsed_ms"],
    }
