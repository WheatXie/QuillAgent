"""根据当前裁切页的实际画面保留图表区域，仅向排版器返回归一化框。"""

import math
from collections.abc import Iterator, Sequence
from statistics import median_low
from typing import cast

import pymupdf

from .types import Box

_SIDE = 56
_SAMPLE = 12 * _SIDE
_MAX_LINES = 480
_MAX_OBJECTS = 12000
_LARGE = 0.70
_LIGHT = 204
_SIMILAR = 5
_GRAPHICS = {"fill-image", "fill-path", "stroke-path", "fill-shade"}
_NEIGHBORS = [(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1) if x or y]
_FULL = (1 << _SIDE) - 1


def _mark(rows: list[int], box: Box) -> None:
    """每行一个位集，覆盖大量重合点或窄描边也不向排版器逐条传递。"""
    x, y, r, b = box
    left, top = int(x * _SIDE), int(y * _SIDE)
    mask = (1 << math.ceil(r * _SIDE)) - (1 << left)
    for i in range(top, math.ceil(b * _SIDE)):
        rows[i] |= mask


def _clip(bounds: Box, width: float, height: float, pad: float) -> Box | None:
    """与文字相同，图元外框相对当前未旋转的裁切框。"""
    x, y, r, b = bounds
    x, r = max(0.0, (x - pad) / width), min(1.0, (r + pad) / width)
    y, b = max(0.0, (y - pad) / height), min(1.0, (b + pad) / height)
    return (x, y, r, b) if x < r and y < b else None


def _objects(page: pymupdf.Page, rows: list[int]) -> bool:
    """只读取轻量图元外框。大面积填充及扫描件需另看实际画面。"""
    width, height = page.rect.width, page.rect.height
    commands = cast(list[tuple[str, Box]], page.get_bboxlog())
    if len(commands) > _MAX_OBJECTS:
        return True
    fills = [0] * _SIDE
    scan = False
    for kind, bounds in commands:
        if kind not in _GRAPHICS:
            continue
        if not all(map(math.isfinite, bounds)):
            return True
        # 给零宽发丝线保留物理厚度。
        box = _clip(bounds, width, height, 0.5 if kind == "stroke-path" else 0.0)
        if box is None:
            continue
        x, y, r, b = box
        if (r - x) * (b - y) >= _LARGE:
            scan = True
            continue
        _mark(rows if kind == "stroke-path" else fills, box)
    # 扫描件或底色可能按条带铺满，单个矩形不大，合计面积很大。
    if sum(row.bit_count() for row in fills) >= _SIDE * _SIDE * _LARGE:
        return True
    for i, row in enumerate(fills):
        rows[i] |= row
    return scan


def _background(pix: pymupdf.Pixmap, pixels: bytearray) -> bytes:
    """稀疏采样估计纸色。深底或无明显主色的照片按白底保守处理。"""
    step = max(1, pix.width // 24)
    sample = [
        pixels[i : i + 3]
        for y in range(0, pix.height, step)
        for i in range(y * pix.stride, (y + 1) * pix.stride, 3 * step)
    ]
    # 扫描纸上的细微噪点会使完全相同的 RGB 三元组很少出现。
    color = bytes(median_low(channel) for channel in zip(*sample, strict=True))
    if min(color) >= _LIGHT:
        same = sum(
            all(abs(a - b) <= _SIMILAR for a, b in zip(point, color, strict=True))
            for point in sample
        )
        if same * 2 >= len(sample):
            return color
    return b"\xff\xff\xff"


def _scan(page: pymupdf.Page, rows: list[int]) -> None:
    # 只为定位绘制一张固定上限的本地缩略图，无需还原纵横比，不复用视觉请求。
    matrix = pymupdf.Matrix(_SAMPLE / page.rect.width, _SAMPLE / page.rect.height)
    pix = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB, alpha=False, annots=False)
    data = bytearray(pix.samples)
    for channel, base in enumerate(_background(pix, data)):
        table = bytes(abs(i - base) > _SIMILAR for i in range(256))
        data[channel::3] = data[channel::3].translate(table)
    # 颜色比较在 bytes.translate 中完成。每次命中便跳到下一格，避免逐像素 Python 循环。
    for y in range(pix.height):
        row = y * _SIDE // pix.height
        start = offset = y * pix.stride
        while rows[row] != _FULL:
            i = data.find(1, offset, start + pix.stride)
            if i < 0:
                break
            x = (i - start) * _SIDE // pix.stride
            rows[row] |= 1 << x
            offset = start + math.ceil((x + 1) * pix.stride / _SIDE)


def _frame(rows: list[int]) -> Iterator[Box]:
    """将四边连续的满格纸边单独保留，避免边框把整页围成图表。"""
    if rows[0] != _FULL or rows[-1] != _FULL:
        return
    ys = [i for i, row in enumerate(rows) if row != _FULL]
    xs = [i for i in range(_SIDE) if not all(row & (1 << i) for row in rows)]
    left, right = xs[0], xs[-1] + 1
    if left == 0 or right == _SIDE:
        return
    top, bottom = ys[0], ys[-1] + 1
    yield 0.0, 0.0, 1.0, top / _SIDE
    yield 0.0, bottom / _SIDE, 1.0, 1.0
    yield 0.0, 0.0, left / _SIDE, 1.0
    yield right / _SIDE, 0.0, 1.0, 1.0
    inside = (1 << right) - (1 << left)
    for i, row in enumerate(rows):
        rows[i] = row & inside if top <= i < bottom else 0


def _clusters(rows: list[int]) -> Iterator[Box]:
    """连通的坐标轴、曲线和柱形共享保护框，避免把插画塞进图表内部。"""
    if all(row == _FULL for row in rows):
        yield 0.0, 0.0, 1.0, 1.0
        return
    yield from _frame(rows)
    cells = {(x, y) for y, row in enumerate(rows) if row for x in range(_SIDE) if row & (1 << x)}
    while cells:
        first = cells.pop()
        group = [first]
        for x, y in group:
            for dx, dy in _NEIGHBORS:
                point = x + dx, y + dy
                if point in cells:
                    cells.remove(point)
                    group.append(point)
        xs, ys = zip(*group, strict=True)
        yield min(xs) / _SIDE, min(ys) / _SIDE, (max(xs) + 1) / _SIDE, (max(ys) + 1) / _SIDE


def occupied(page: pymupdf.Page, lines: Sequence[Box]) -> tuple[Box, ...]:
    """普通页保留精确文字框。密集页合并相邻字框，原始逐字定位始终不变。"""
    rows = [0] * _SIDE
    try:
        if _objects(page, rows):
            _scan(page, rows)
    except (ValueError, OverflowError, RuntimeError, OSError):
        # 图形解析失败时仍能逐字定位，但不推测可用留白。
        return ((0.0, 0.0, 1.0, 1.0),)
    if len(lines) > _MAX_LINES:
        for box in lines:
            _mark(rows, box)
        return tuple(_clusters(rows))
    # 8 邻域下最多 28 × 28 个互不相邻的图形簇，给同页已有批注留出预算。
    return (*lines, *_clusters(rows))
