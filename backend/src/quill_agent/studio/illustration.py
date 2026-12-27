"""把有限的局部曲线采样为自由笔，按物理尺寸在当前页寻找不遮挡正文的留白。"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise

from . import sketchbook
from .operations import Illustration, NoIllustrationRoomError, PenCurve, RevisionError
from .types import Box, Ink, Point

_MIN_EDGE = 56.0
_MARGIN = 9.0
_GAP = 4.0
_MIN_EXTENT = 0.1
_MAX_OBSTACLES = 1600
_MOTIFS = {"cat": sketchbook.cat, "bird": sketchbook.bird}
_TITLES = {"cat": "手绘坐猫", "bird": "枝头小鸟"}


@dataclass(frozen=True, slots=True)
class Stroke:
    """同一笔的坐标、墨色和公称笔宽。"""

    points: list[Point]
    ink: Ink
    width: float


def _sample(curve: PenCurve, mirror: bool) -> list[Point]:
    data = curve.path
    points = [(data[0], data[1])]
    for i in range(2, len(data), 6):
        a, b = points[-1]
        c, d, e, f, g, h = data[i : i + 6]
        span = sum(math.dist(x, y) for x, y in pairwise(((a, b), (c, d), (e, f), (g, h))))
        count = min(40, max(6, math.ceil(span)))
        for j in range(1, count + 1):
            t = j / count
            u = 1 - t
            points.append(
                (
                    a * u**3 + 3 * c * u * u * t + 3 * e * u * t * t + g * t**3,
                    b * u**3 + 3 * d * u * u * t + 3 * f * u * t * t + h * t**3,
                )
            )
    if mirror:
        return [(100 - x, y) for x, y in points]
    return points


def _vertical(
    occupied: Sequence[Box], x: float, size: Point, target_y: float, bottom: float
) -> float | None:
    # 自上而下合并当前列的禁入带。每个剩余区间取最靠近指定中心的起点。
    width, height = size
    cursor = _MARGIN
    nearest = None
    distance = math.inf
    for left, top, right, base in occupied:
        if right + _GAP <= x or left - _GAP >= x + width:
            continue
        end = min(bottom, top - height - _GAP)
        if cursor <= end:
            y = max(cursor, min(target_y, end))
            if abs(y - target_y) < distance:
                nearest, distance = y, abs(y - target_y)
        cursor = max(cursor, base + _GAP)
        if cursor > bottom:
            return nearest
    y = max(cursor, min(target_y, bottom))
    return y if abs(y - target_y) < distance else nearest


def _place(occupied: Sequence[Box], page: Point, size: Point, target: Point) -> Point | None:
    width, height = size
    right, bottom = page[0] - width - _MARGIN, page[1] - height - _MARGIN
    if right < _MARGIN or bottom < _MARGIN:
        return None
    goal_x, goal_y = target[0] - width / 2, target[1] - height / 2
    xs = {_MARGIN, right, max(_MARGIN, min(right, goal_x))}
    for x, _, r, _ in occupied:
        xs.update((x - width - _GAP, r + _GAP))
    best = None
    distance = math.inf
    for x in sorted(xs, key=lambda x: (abs(x - goal_x), x)):
        if not _MARGIN <= x <= right:
            continue
        if abs(x - goal_x) >= distance:
            break
        y = _vertical(occupied, x, size, goal_y, bottom)
        if y is not None and (delta := math.hypot(x - goal_x, y - goal_y)) < distance:
            best, distance = (x, y), delta
    return best


def _fit(
    occupied: Sequence[Box], page: Point, ratio: Point, target: Point, desired: float
) -> tuple[Point, float]:
    if len(occupied) > _MAX_OBSTACLES:
        raise NoIllustrationRoomError("本页标记过于密集，无法安全放置插画。请换到留白较多的页。")
    ordered = sorted(occupied, key=lambda box: box[1])
    minimum = min(desired, _MIN_EDGE)
    edge = desired
    while True:
        point = _place(ordered, page, (ratio[0] * edge, ratio[1] * edge), target)
        if point is not None:
            return point, edge
        if edge <= minimum:
            raise NoIllustrationRoomError("等比缩小后仍会遮住页面内容。请换到留白较多的页再画。")
        edge = max(minimum, edge * 0.84)


def compose(action: Illustration, page: Point, occupied: Sequence[Box]) -> tuple[list[Stroke], str]:
    """原页磅数中保持横纵等比。手绘笔序、分组和可编辑性与普通 pen 一致。"""
    curves = _MOTIFS[action.motif](action) if action.motif else action.strokes
    lines = [_sample(curve, action.facing == "right") for curve in curves]
    xs, ys = zip(*(pt for line in lines for pt in line), strict=True)
    left, top = min(xs), min(ys)
    width, height = max(xs) - left, max(ys) - top
    extent = max(width, height)
    if extent < _MIN_EXTENT:
        raise RevisionError("插画过小，请在 0 至 100 局部坐标中给出有效曲线")
    desired = min(page) * action.size
    center = action.center or (0.74, 0.72)
    target = page[0] * center[0], page[1] * center[1]
    (x, y), edge = _fit(occupied, page, (width / extent, height / extent), target, desired)
    scale = edge / extent
    strokes = [
        Stroke(
            [(x + (u - left) * scale, y + (v - top) * scale) for u, v in line],
            curve.ink or action.ink,
            max(0.5, min(4.5, curve.width * edge / 100)),
        )
        for curve, line in zip(curves, lines, strict=True)
    ]
    name = _TITLES[action.motif] if action.motif else "手绘插画"
    summary = f"{name} · {len(lines)} 笔"
    if edge < desired:
        summary += f" · 按留白等比缩小至 {round(edge)} 磅"
    if action.center and math.dist(target, (x + width * scale / 2, y + height * scale / 2)) > 1:
        summary += " · 已移至附近留白"
    return strokes, summary
