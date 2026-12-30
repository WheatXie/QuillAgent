"""PDF 只读入口。图片按原页位置裁取，批注生成独立的标准 PDF 注释副本。"""

import asyncio
import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Annotated, cast

import pymupdf
from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.db.engine import get_session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.pdf_io import serial_pdf, verified_hash

from . import curves, source, store
from .types import Annotation, Box, Ink, Notes, Record, Unit, Version

type SessionDep = Annotated[AsyncSession, Depends(get_session)]
type RGB = tuple[float, float, float]
router = APIRouter(prefix="/api/files/{file_id}/studio")
_COLORS: dict[Ink, str] = {
    "azure": "1458b5",
    "jade": "00694c",
    "iris": "6943ae",
    "ochre": "94460a",
    "rose": "aa3460",
    "sea": "00657b",
    "midnight": "152747",
    "coral": "ff91a5",
}
_COL_SIZE = 10
_LATIN_MAX = 255
_LINE_HEIGHT = 14
_LINE_LIMIT = 3
_NOTE_SIZE = 18
_PAGE_MIN = 20
_OUTPUT_LIMIT = 2400


def _hex_color(ink: Ink) -> str:
    """自定色在协议入口已严格限为六位 RGB。纸面与导出不做主题转换。"""
    return ink[1:] if ink.startswith("#") else _COLORS[ink]


@dataclass(frozen=True, slots=True)
class Original:
    """传给 PDF 工作线程的不可变描述，不传整个数据库会话。"""

    path: Path
    fingerprint: str


class Crop(Record):
    """百分比始终相对原页，图像按 PDF 默认方向返回。"""

    page: int = Field(ge=1)
    x: Unit = 0
    y: Unit = 0
    r: Unit = 1
    b: Unit = 1
    width: int = Field(default=1080, ge=96, le=_OUTPUT_LIMIT)


async def original(db: AsyncSession, file_id: str) -> Original:
    """文件路径由项目和文献记录决定，调用方只传文献 ID。"""
    row = await store.active_file(db, file_id)
    return Original(await source.pdf_path(db, row), row.content_hash)


@contextmanager
def opened(data: Original) -> Iterator[pymupdf.Document]:
    """签名或表单不会被直接重写回原文件。"""
    verified_hash(data.path, data.fingerprint)
    try:
        with pymupdf.open(data.path) as pdf:
            if pdf.needs_pass:
                raise ApiError(ErrorCode.PARSE_INCOMPLETE, "无法读取加密 PDF")
            yield pdf
    except (ValueError, OSError, RuntimeError) as exc:
        raise ApiError(ErrorCode.PARSE_INCOMPLETE, "无法读取原始 PDF") from exc


def _rect(page: pymupdf.Page, box: Box) -> pymupdf.Rect:
    raw = page.rect * page.derotation_matrix
    x, y, r, b = box
    return pymupdf.Rect(x * raw.width, y * raw.height, r * raw.width, b * raw.height)


@serial_pdf
def raster(data: Original, area: Crop) -> bytes:
    """用像素上限约束输出，支持从旋转页提取论文图表。"""
    with opened(data) as pdf:
        return crop_pdf(pdf, area)


def rotated_box(page: pymupdf.Page, box: Box) -> pymupdf.Rect:
    """把 Studio 的未旋转原页框转到渲染坐标。"""
    return _rect(page, box) * page.rotation_matrix


def crop_pdf(pdf: pymupdf.Document, area: Crop) -> bytes:
    """在已打开的文档中取图，整稿导出只需读取一次源文件。"""
    if area.x >= area.r or area.y >= area.b:
        raise ApiError(ErrorCode.LAYER_INVALID)
    if area.page > pdf.page_count:
        raise ApiError(ErrorCode.LAYER_INVALID)
    page = pdf[area.page - 1]
    clip = rotated_box(page, (area.x, area.y, area.r, area.b))
    if clip.is_empty:
        raise ApiError(ErrorCode.LAYER_INVALID)
    scale = min(6.0, area.width / clip.width, _OUTPUT_LIMIT / clip.height)
    return page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False, annots=False
    ).tobytes("png")


def _label(page: pymupdf.Page, pt: pymupdf.Point, mark: Annotation, color: RGB) -> pymupdf.Annot:
    raw = page.rect * page.derotation_matrix
    width = min(max(60, min(220, len(mark.text) * _COL_SIZE + 14)), raw.width)
    length = sum(2 if ord(c) > _LATIN_MAX else 1 for c in mark.text)
    lines = min(
        _LINE_LIMIT, max(1, mark.text.count("\n") + 1, math.ceil(length * 5.5 / max(width - 4, 1)))
    )
    height = min(raw.height, lines * _LINE_HEIGHT + 5)
    x = max(0, min(raw.width - width, pt.x - width / 2))
    y = max(0, min(raw.height - height, pt.y - height / 2))
    box = pymupdf.Rect(x, y, x + width, y + height)
    background = tuple(0.92 + 0.08 * c for c in color)
    # 普通 FreeText 的默认西文字体会漏画部分汉字，即使读取 /Contents 完整。
    # 让 MuPDF 的富文本排版器嵌入备用字形，用户输入只作为已转义的文字。
    caption = escape(mark.text).replace("\n", "<br/>")
    spacing = "1.85" if lines == 1 else "1.4"
    return page.add_freetext_annot(
        box,
        "<p>" + caption + "</p>",
        fontsize=10,
        fill_color=background,
        richtext=True,
        style=(
            "font-family:sans-serif; font-size:10pt; text-align:center; "
            f"line-height:{spacing}; color:#{_hex_color(mark.ink)};"
        ),
    )


def _shape(page: pymupdf.Page, mark: Annotation, color: RGB) -> pymupdf.Annot:
    raw = page.rect * page.derotation_matrix
    if min(raw.width, raw.height) < _PAGE_MIN:
        raise ApiError(ErrorCode.LAYER_INVALID, "原页尺寸过小")
    points = [pymupdf.Point(x * raw.width, y * raw.height) for x, y in mark.points]
    pt = points[0]
    if mark.kind == "note":
        x = max(0, min(raw.width - _NOTE_SIZE, pt.x - _NOTE_SIZE / 2))
        y = max(0, min(raw.height - _NOTE_SIZE, pt.y - _NOTE_SIZE / 2))
        return page.add_text_annot((x, y), mark.text, icon="Comment")
    if mark.kind == "label":
        return _label(page, pt, mark, color)
    if mark.kind == "pen":
        return page.add_ink_annot([[(p.x, p.y) for p in points]])
    if mark.kind != "highlight" and (mark.stroke_style == "hand" or mark.bend is not None):
        return page.add_ink_annot(curves.trace(mark, raw.width, raw.height))
    return _geometric(page, mark, pt, points[1])


def _geometric(
    page: pymupdf.Page, mark: Annotation, pt: pymupdf.Point, end: pymupdf.Point
) -> pymupdf.Annot:
    if mark.kind in ("line", "arrow"):
        line = page.add_line_annot(pt, end)
        if mark.kind == "arrow":
            line.set_line_ends(0, pymupdf.PDF_ANNOT_LE_OPEN_ARROW)
        return line
    box = pymupdf.Rect(pt, end)
    box.normalize()
    if mark.kind == "highlight":
        area = page.add_highlight_annot([_rect(page, region) for region in mark.regions] or [box])
    else:
        area = page.add_circle_annot(box) if mark.kind == "ellipse" else page.add_rect_annot(box)
    return area


@serial_pdf
def annotated_copy(data: Original, notes: Notes) -> bytes:
    """使用标准 Text、Ink、Circle、Line 等对象，读者可用其它阅读器继续处理。"""
    with opened(data) as pdf:
        for mark in notes.items:
            if mark.page > pdf.page_count:
                raise ApiError(ErrorCode.LAYER_CHANGED)
            page = pdf[mark.page - 1]
            color = cast(RGB, tuple(n / 255 for n in bytes.fromhex(_hex_color(mark.ink))))
            annot = _shape(page, mark, color)
            annot.set_info(
                title="QuillAgent" if mark.author == "agent" else "Reader", content=mark.text
            )
            if mark.kind == "label":
                # 设置正文后立即重建显示内容。最后一条若等到下一次访问再更新，导出的文字会被裁掉。
                annot.update()
            else:
                annot.set_colors(stroke=color)
                if mark.kind not in ("note", "highlight"):
                    annot.set_border({"width": mark.width})
                annot.update(opacity=0.23 if mark.kind == "highlight" else 1.0)
        return pdf.tobytes(garbage=3, deflate=True)


@router.get("/figure")
async def figure(file_id: str, area: Annotated[Crop, Query()], db: SessionDep) -> Response:
    """为独立稿件按原件位置提供图片。"""
    data = await original(db, file_id)
    await db.rollback()
    image = await asyncio.to_thread(raster, data, area)
    return Response(
        content=image, media_type="image/png", headers={"Cache-Control": "private, max-age=300"}
    )


@router.post("/notes/pdf")
async def notes_pdf(file_id: str, body: Version, db: SessionDep) -> Response:
    """导出指定版本，禁止把尚未接受的标注提议混入。"""
    current = await store.layer(db, store.Target(file_id, "notes"), body.version)
    notes = Notes.model_validate(current.payload)
    data = await original(db, file_id)
    await db.rollback()
    result = await asyncio.to_thread(annotated_copy, data, notes)
    return Response(
        content=result,
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": "attachment; filename=annotated.pdf",
        },
    )
