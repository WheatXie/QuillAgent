"""MinerU 4.x 的客户端与产物转换。

服务是任务制：建任务拿上传地址，PUT 上传，轮询到终态，再从
/v1/files/{file_id}/content 取一个 zip。zip 里 middle_json.json 是版面结果，
坐标是 0 到 1 的归一化值，页尺寸在 extensions.docvortex_layout 里。

只用标准库发请求，不为这一件事再引依赖。
"""

import io
import json
import time
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast

from .blocks import (
    Block,
    BlockType,
    MarkupFormat,
    PageMeta,
    assign_reading_order,
    is_meta_line,
    new_block_id,
    title_level,
)

DEFAULT_BASE = "http://127.0.0.1:8010"

# 轮询间隔，服务端秒级推进，2 秒足够密
POLL_INTERVAL = 2.0

OK = 200

# 一个矩形框的坐标个数
BBOX_LEN = 4

# 服务的默认页尺寸，middle_json 缺页信息时退回 A4 附近的常规值
FALLBACK_SIZE = [612.0, 792.0]

# MinerU 的版面类型到我们十二类的映射。ref_text 是参考文献条目，aside_text 是
# 页边注，这两类以前都并进正文，分开之后检索可以按类型加权
TYPE_MAP: dict[str, BlockType] = {
    "doc_title": "title",
    "paragraph_title": "title",
    "text": "text",
    "ref_text": "reference",
    "aside_text": "aside",
    "page_footnote": "footnote",
    "page_number": "page_number",
    "equation": "formula",
    "interline_equation": "formula",
    "table": "table",
    "chart": "figure",
    "image": "figure",
}

# 带 markup 的类型对应的写法
MARKUP_OF: dict[str, MarkupFormat] = {"formula": "latex", "table": "html"}


class MinerUError(RuntimeError):
    """服务返回了失败状态或超时。"""


def _request(
    method: str,
    url: str,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> tuple[int, dict[str, str], bytes]:
    """发一个请求，返回状态码、响应头和响应体。"""
    if not url.startswith("http"):
        url = DEFAULT_BASE + url
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, dict(response.headers), response.read()


def health(timeout: float = 10.0) -> dict[str, Any]:
    """服务健康状态，顺便确认版本。

    二次解析前会用很短的超时探一次，服务没开着就不该让用户等十秒。
    """
    _, _, body = _request("GET", "/v1/health", timeout=timeout)
    return cast(dict[str, Any], json.loads(body))


def parse_pdf(pdf_path: Path, *, tier: str = "basic", timeout: float = 900.0) -> tuple[bytes, int]:
    """跑一篇，返回 zip 字节与服务端记的解析毫秒。

    整篇交给服务，不按页拆。实测按页反而更慢：02-formula 取 8 页要 42.4 秒，
    整篇 14 页只要 34.7 秒，渲染与版面模型有与页数无关的固定开销。
    """
    started = time.perf_counter()
    payload = {
        "tier": tier,
        "files": [{"file_name": pdf_path.name, "bytes": pdf_path.stat().st_size}],
    }
    status, _, body = _request(
        "POST",
        "/v1/tasks",
        json.dumps(payload).encode(),
        {"Content-Type": "application/json"},
    )
    if status not in (200, 201, 202):
        raise MinerUError(f"建任务失败 HTTP {status}: {body[:200]!r}")

    job = cast(dict[str, Any], json.loads(body))
    task_id = str(job["task_id"])
    upload = cast(dict[str, Any], job["files"][0]["upload"])
    # upload.url 是绝对地址，不能拼 BASE
    status, _, body = _request(
        "PUT",
        str(upload["url"]),
        pdf_path.read_bytes(),
        cast(dict[str, str], upload.get("headers") or {}),
        timeout=300.0,
    )
    if status != OK:
        raise MinerUError(f"上传失败 HTTP {status}: {body[:200]!r}")

    file_id = str(cast(dict[str, Any], json.loads(body))["file_id"])
    detail = _wait(task_id, timeout)
    parse_info = cast(dict[str, Any], cast(list[Any], detail["files"])[0].get("parse") or {})

    status, _, blob = _request("GET", f"/v1/files/{file_id}/content", timeout=300.0)
    if status != OK:
        raise MinerUError(f"取产物失败 HTTP {status}")

    # 服务端自己记的解析耗时更干净，缺就退回墙钟
    wall_ms = int((time.perf_counter() - started) * 1000)
    return blob, int(parse_info.get("duration_ms") or wall_ms)


def _wait(task_id: str, timeout: float) -> dict[str, Any]:
    """轮询到终态。失败状态直接抛，把服务端的错误原文带出来。"""
    started = time.perf_counter()
    while True:
        _, _, body = _request("GET", f"/v1/tasks/{task_id}", timeout=30.0)
        detail = cast(dict[str, Any], json.loads(body))
        status = str(detail["status"])
        if status == "completed":
            return detail
        if status in ("failed", "canceled"):
            raise MinerUError(f"任务 {task_id} 状态 {status}: {detail.get('error')}")
        if time.perf_counter() - started > timeout:
            raise MinerUError(f"任务 {task_id} 超过 {timeout:.0f} 秒未完成，停在 {status}")
        time.sleep(POLL_INTERVAL)


def unpack(blob: bytes, out_dir: Path) -> dict[str, Path]:
    """把 zip 解到目录，返回文件名到路径的映射。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        archive.extractall(out_dir)
        return {name: out_dir / name for name in archive.namelist() if not name.endswith("/")}


class _HTMLTable(HTMLParser):
    """把表格 HTML 摊成二维文本，colspan 展开成重复格。

    只做一件事：让每个数据落在正确的列上。合并单元格没法在二维数组里表达，
    所以被合并覆盖的位置放同一份文本，下游按格子取用不会错位。
    """

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._colspan = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name == "tr":
            self._row = []
        elif name in ("td", "th") and self._row is not None:
            self._cell = []
            self._colspan = int(dict(attrs).get("colspan") or 1)
        elif name == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in ("td", "th") and self._cell is not None and self._row is not None:
            text = " ".join("".join(self._cell).split())
            self._row.extend([text] * self._colspan)
            self._cell = None
        elif name == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def cells_of(html: str) -> list[list[str]] | None:
    """表格 HTML 转二维文本。解析不出内容返回 None，不硬凑空表。"""
    if "<t" not in html.lower():
        return None
    parser = _HTMLTable()
    parser.feed(html)
    rows = [row for row in parser.rows if any(cell.strip() for cell in row)]
    return rows or None


def _text_of(content: object) -> str:
    """从 content 取纯文本。字符串直接用，子项数组按顺序拼起来。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(_text_of(cast(dict[str, Any], item).get("content")))
        return "\n".join(part for part in parts if part)
    return ""


def _page_sizes(middle: dict[str, Any]) -> dict[int, list[float]]:
    """每页 pt 尺寸，MinerU 放在 extensions.docvortex_layout.pages 里。"""
    sizes: dict[int, list[float]] = {}
    extensions = cast(dict[str, Any], middle.get("extensions") or {})
    layout = cast(dict[str, Any], extensions.get("docvortex_layout") or {})
    for item in cast(list[Any], layout.get("pages") or []):
        row = cast(dict[str, Any], item)
        page = int(row.get("page_idx") or 0) + 1
        sizes[page] = [
            float(row.get("width_pt") or FALLBACK_SIZE[0]),
            float(row.get("height_pt") or FALLBACK_SIZE[1]),
        ]
    return sizes


def _scale(bbox: object, size: list[float]) -> list[float]:
    """归一化坐标换 pt，保留两位。"""
    values = [float(v) for v in cast(list[Any], bbox or [0, 0, 1, 1])]
    if len(values) != BBOX_LEN:
        return [0.0, 0.0, 0.0, 0.0]
    width, height = size
    return [
        round(values[0] * width, 2),
        round(values[1] * height, 2),
        round(values[2] * width, 2),
        round(values[3] * height, 2),
    ]


def _block(part: dict[str, Any], *, page: int, order: int, revision: int) -> Block:
    """建一个 MinerU 来源的块。公式带 LaTeX，表格带 HTML 与简化二维视图。"""
    kind = cast(BlockType, part["kind"])
    text = str(part["text"])
    markup = text if kind in MARKUP_OF else ""
    cells = cells_of(markup) if kind == "table" else None
    plain = text or ("" if cells is None else " ".join(" ".join(row) for row in cells))
    bbox = cast(list[float], part["bbox"])
    return {
        "id": new_block_id(),
        "page": page,
        "source_order": order,
        "reading_order": order,
        "type": kind,
        "level": 0,
        "bbox": bbox,
        "rects": [bbox],
        "lines": [],
        "text": plain,
        "markup": markup,
        "markup_format": MARKUP_OF.get(kind),
        "cells": cells,
        "asset_ref": str(part.get("asset") or "") or None,
        "section_path": [],
        "content_source": "mineru",
        "geometry_source": "mineru",
        "type_source": "parser",
        "replaced_block_ids": [],
        "parse_revision": revision,
    }


def _parts(raw: dict[str, Any], size: list[float]) -> list[dict[str, Any]]:
    """拆出一个 MinerU 块里的全部内容，题注与主体分开，按 y 排。"""
    kind = TYPE_MAP.get(str(raw.get("type") or "text"), "text")
    content = raw.get("content")
    if not isinstance(content, list):
        return [{"kind": kind, "text": _text_of(content), "bbox": _scale(raw.get("bbox"), size)}]

    parts: list[dict[str, Any]] = []
    for item in cast(list[Any], content):
        sub = cast(dict[str, Any], item)
        sub_type = str(sub.get("type") or "")
        bbox = _scale(sub.get("bbox") or raw.get("bbox"), size)
        text = _text_of(sub.get("content"))
        if sub_type.endswith("_caption"):
            parts.append({"kind": "caption", "text": text, "bbox": bbox, "asset": ""})
        elif sub_type.endswith("_body"):
            parts.append(
                {
                    "kind": kind,
                    "text": text,
                    "bbox": bbox,
                    "asset": str(sub.get("image_path") or ""),
                }
            )
    return parts or [
        {"kind": kind, "text": _text_of(content), "bbox": _scale(raw.get("bbox"), size)}
    ]


def _blocks_of(
    raw: dict[str, Any],
    *,
    page: int,
    size: list[float],
    start: int,
    revision: int,
) -> list[Block]:
    """一个 MinerU 块可能拆成多个：题注单独成块，主体单独成块。"""
    out: list[Block] = []
    for part in _parts(raw, size):
        kind = cast(BlockType, part["kind"])
        if not str(part["text"]).strip() and kind not in ("figure", "table"):
            continue
        out.append(_block(part, page=page, order=start + len(out), revision=revision))
    return out


def blocks_from_middle(
    middle: dict[str, Any],
    *,
    revision: int = 1,
) -> tuple[list[PageMeta], list[Block]]:
    """middle_json 转页信息与块。

    正文块没有行坐标，服务最细只到块，平均三到五行。行级高亮只能靠 PyMuPDF，
    这也是融合时正文一律取 PyMuPDF 的原因。
    """
    sizes = _page_sizes(middle)
    pages: list[PageMeta] = []
    blocks: list[Block] = []

    for item in cast(list[Any], middle.get("pages") or []):
        row = cast(dict[str, Any], item)
        page = int(row.get("page_idx") or 0) + 1
        size = sizes.get(page) or list(FALLBACK_SIZE)
        pages.append(
            {
                "page": page,
                "width": size[0],
                "height": size[1],
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            }
        )
        for raw in cast(list[Any], row.get("blocks") or []):
            blocks.extend(
                _blocks_of(
                    cast(dict[str, Any], raw),
                    page=page,
                    size=size,
                    start=len(blocks),
                    revision=revision,
                )
            )

    body = [block for block in blocks if block["type"] == "text" and block["text"].strip()]
    if body:
        counts: dict[int, int] = {}
        for block in body:
            counts[len(block["text"])] = counts.get(len(block["text"]), 0) + 1
        # MinerU 不给字号，正文基准取块文本长度的中位数，只用来给标题定级
        base = float(sorted(len(block["text"]) for block in body)[len(body) // 2])
        for block in blocks:
            if block["type"] != "title":
                continue
            # arXiv 编号一类排在页边的行，版面模型也当标题，先纠正再定级
            if is_meta_line(block["text"]):
                block["type"] = "text"
                block["level"] = 0
                continue
            block["level"] = title_level(block["text"], float(len(block["text"])), base)
    assign_reading_order(blocks)
    return pages, blocks
