"""助手只按原页查句子。结合字形坐标处理跨行，禁止近似匹配后直接落笔。"""

import base64
import math
import unicodedata
from dataclasses import dataclass
from typing import Any, cast

import pymupdf

from quill_agent.errors import ApiError, ErrorCode
from quill_agent.pdf_io import serial_pdf

from . import paper
from .types import Box

MAX_LINES = 48
_MAX_GLYPHS = 80000
_MAX_TEXT_CHARS = 10500
_MAX_RASTER = 1440


class AmbiguousError(ValueError):
    """模型提议没有唯一依据，可让它选择明确的起始行重试。"""


@dataclass(frozen=True, slots=True)
class Line:
    """一条可见原文及逐字落点。"""

    number: int
    text: str
    box: Box
    glyphs: tuple[Box, ...]


@dataclass(frozen=True, slots=True)
class Passage:
    """逐行保留原文范围。"""

    text: str
    regions: list[Box]

    @property
    def area(self) -> Box:
        """返回用于跳页和定位的整段外框。"""
        return envelope(self.regions)


@dataclass(frozen=True, slots=True)
class Page:
    """只读原页。可选像素只在当前请求内存在。"""

    number: int
    width: float
    height: float
    lines: tuple[Line, ...]
    occupied: tuple[Box, ...]
    image: str | None = None


def envelope(boxes: list[Box]) -> Box:
    """合并可见字框。"""
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _normalized(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKC", text) if not c.isspace() and c != "\u00ad"
    )


def _coords(chunk: dict[str, Any], width: float, height: float) -> Box:
    x, y, r, b = chunk["bbox"]
    return max(0.0, x / width), max(0.0, y / height), min(1.0, r / width), min(1.0, b / height)


def _line(row: dict[str, Any], number: int, width: float, height: float) -> Line | None:
    text = []
    glyphs = []
    for span in row["spans"]:
        for ch in span["chars"]:
            box = _coords(ch, width, height)
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            text.extend(ch["c"])
            glyphs.extend([box] * len(ch["c"]))
    if not "".join(text).strip():
        return None
    return Line(number, "".join(text), envelope(glyphs), tuple(glyphs))


def _by_line(page: pymupdf.Page, width: float, height: float) -> tuple[Line, ...]:
    flags = pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    raw = cast(dict[str, Any], page.get_text("rawdict", flags=flags))
    lines: list[Line] = []
    count = 0
    for block in raw["blocks"]:
        for row in block.get("lines", []):
            line = _line(row, len(lines) + 1, width, height)
            if line:
                lines.append(line)
                count += len(line.text)
                if count > _MAX_GLYPHS:
                    raise ApiError(ErrorCode.LAYER_INVALID, "当前页文字过多，请在编辑稿里选段处理")
    return tuple(lines)


@serial_pdf
def extract(original: paper.Original, number: int, *, vision: bool = False) -> Page:
    """把文字和可选图像都放回未旋转纸面。只在本次打开的内存对象上去除旋转。"""
    with paper.opened(original) as pdf:
        if not 1 <= number <= len(pdf):
            raise ApiError(ErrorCode.LAYER_INVALID, "未找到请求的原页")
        page = pdf[number - 1]
        if page.rotation:
            page.set_rotation(0)
        width, height = page.rect.width, page.rect.height
        if min(width, height) <= 0 or not math.isfinite(width + height):
            raise ApiError(ErrorCode.LAYER_INVALID, "原页尺寸无效")
        lines = _by_line(page, width, height)
        occupied = [row.box for row in lines]
        for image in page.get_image_info():
            occupied.append(_coords(image, width, height))
        encoded = None
        if vision:
            scale = min(2.0, _MAX_RASTER / max(width, height))
            raw = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=False)
            encoded = base64.b64encode(raw.tobytes("png")).decode("ascii")
    return Page(number, width, height, lines, tuple(occupied), encoded)


def visible(page: Page, box: Box | None = None) -> list[dict[str, Any]]:
    """有圈选时优先给模型看圈内和附近的句子。页码从 1 开始，模型看不到其它页。"""
    rows = list(page.lines)
    if box:
        x, y, r, b = box
        rows.sort(
            key=lambda a: max(0, a.box[1] - b, y - a.box[3]) + max(0, x - a.box[2], a.box[0] - r)
        )
    result = []
    budget = _MAX_TEXT_CHARS
    for row in rows:
        if budget <= 0:
            break
        text = row.text[:budget]
        result.append({"line": row.number, "text": text, "box": [round(v, 4) for v in row.box]})
        budget -= len(text) + 42
    return sorted(result, key=lambda item: item["line"])


def _mapping(rows: tuple[Line, ...]) -> tuple[str, list[tuple[int, int]]]:
    text = []
    positions = []
    for row in rows:
        for char_index, char in enumerate(row.text):
            normalized = _normalized(char)
            text.append(normalized)
            positions.extend([(row.number, char_index)] * len(normalized))
    return "".join(text), positions


def _quote(
    lines: tuple[Line, ...],
    shown: dict[int, str] | None,
    first: tuple[int, int],
    last: tuple[int, int],
) -> Passage:
    boxes: list[Box] = []
    pieces = []
    for row in lines[first[0] - 1 : last[0]]:
        a = first[1] if row.number == first[0] else 0
        b = last[1] + 1 if row.number == last[0] else len(row.text)
        if shown is not None and len(shown.get(row.number, "")) < b:
            raise AmbiguousError("引用超出已读范围，请缩短原句或选择可见行")
        piece = row.text[a:b]
        if not piece.strip():
            continue
        pieces.append(piece.strip())
        boxes.append(envelope(list(row.glyphs[a:b])))
    return Passage("\n".join(pieces), boxes)


def locate(
    page: Page,
    quote: str,
    start: int | None = None,
    end: int | None = None,
    *,
    shown: dict[int, str] | None = None,
) -> Passage:
    """没给起始行就全页唯一匹配。给了起始行，仍要逐字匹配。"""

    if start is not None and not 1 <= start <= len(page.lines):
        raise AmbiguousError("起始行不在本页，请使用给出的 line")
    if end is not None and (
        not start or not start <= end <= len(page.lines) or end - start >= MAX_LINES
    ):
        raise AmbiguousError("结束行不合法，最多连续 48 行")
    if not quote.strip():
        if start is None:
            raise AmbiguousError("需要引用原句或指定 line")
        last = end or start
        return _quote(page.lines, shown, (start, 0), (last, len(page.lines[last - 1].text) - 1))
    rows = page.lines[start - 1 : end or start - 1 + MAX_LINES] if start else page.lines
    haystack, positions = _mapping(rows)
    needle = _normalized(quote)
    index = haystack.find(needle)
    if not needle or index < 0:
        raise AmbiguousError("未逐字匹配，请核对原句及起始行")
    limit = len(_normalized(rows[0].text)) if start else len(haystack)
    repeat = haystack.find(needle, index + 1)
    if index >= limit or 0 <= repeat < limit:
        raise AmbiguousError("引用有多处或起始行不符，请标出 line 或给更长的原句")
    first, last = positions[index], positions[index + len(needle) - 1]
    if last[0] - first[0] >= MAX_LINES or (end and last[0] != end):
        raise AmbiguousError("引用过长或结束行不对，请选 48 行以内的连续原文")
    return _quote(page.lines, shown, first, last)
