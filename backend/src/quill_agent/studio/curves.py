"""批注曲线。预览和 PDF 的单位均为原始页面上的点，与 studio/nib.ts 对齐。"""

import math
from collections.abc import Callable

from .types import Annotation, Point

type Stroke = list[Point]
type Segment = Callable[[float], Point]
_TINY = 0.05


def _mix(a: Point, b: Point, t: float) -> Point:
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


def _sample(steps: int, fn: Segment) -> Stroke:
    return [fn(i / steps) for i in range(steps + 1)]


def _quadratic(a: Point, b: Point, c: Point, count: int) -> Stroke:
    return _sample(count, lambda f: _mix(_mix(a, b, f), _mix(b, c, f), f))


def _box(x: float, y: float, r: float, b: float) -> Stroke:
    cx, cy = (x + r) / 2, (y + b) / 2
    rx, ry = (r - x) / 2, (b - y) / 2
    d = min(rx * 0.52, ry * 0.52, 10.0)
    e = min(ry * 0.06, rx * 0.04, 1.1)
    path: Stroke = [(x + d, y)]

    def draw(j: Point, k: Point, z: Point) -> None:
        a = path[-1]

        def sweep(f: float) -> Point:
            first = _mix(a, j, f)
            mid = _mix(j, k, f)
            end = _mix(k, z, f)
            return _mix(_mix(first, mid, f), _mix(mid, end, f), f)

        path.extend(_sample(9, sweep)[1:])

    draw((cx, y + e), (cx, y - e * 2), (r - d, y))
    draw((r - 0.34 * d, y), (r, y + 0.42 * d), (r, y + d))
    draw((r + e, cy), (r - e, cy), (r, b - d))
    draw((r, b - 0.36 * d), (r - 0.34 * d, b), (r - d, b))
    draw((cx, b - e), (cx, b + e * 1.8), (x + d, b))
    draw((x + 0.4 * d, b), (x, b - 0.4 * d), (x, b - d))
    draw((x - e, cy), (x + e, cy), (x, y + d))
    draw((x, y + 0.31 * d), (x + 0.4 * d, y), (x + d, y))
    return path


def _ellipse(x: float, y: float, r: float, b: float) -> Stroke:
    cx, cy = (x + r) / 2, (y + b) / 2
    rx, ry = (r - x) / 2, (b - y) / 2
    skew = min(ry * 0.13, rx * 0.08, 2.8)

    def sweep(f: float) -> Point:
        q = (f * 2.055 - 0.61) * math.pi
        return (
            cx + rx * math.cos(q) * (1 + 0.012 * math.sin(3 * q)),
            cy + ry * math.sin(q) - skew * math.cos(q) + min(1.5, ry * 0.12) * (f - 0.5),
        )

    return _sample(84, sweep)


def _lift(mark: Annotation, dist: float) -> float:
    if mark.bend is not None:
        return mark.bend * dist
    if mark.stroke_style == "precise":
        return 0.0
    return min(dist * 0.113, 25.0) if mark.kind == "arrow" else min(dist * 0.014, 2.2)


def _connector(
    mark: Annotation, a: Point, z: Point, clamp: Callable[[Point], Point]
) -> list[Stroke]:
    dist = math.dist(a, z)
    if dist < _TINY:
        return [[a, z]]
    dx, dy = (z[0] - a[0]) / dist, (z[1] - a[1]) / dist
    lift = _lift(mark, dist)
    center = ((a[0] + z[0]) * 0.5 - 2 * dy * lift, (a[1] + z[1]) * 0.5 + 2 * dx * lift)
    shaft = [clamp(x) for x in _quadratic(a, center, z, 36)]
    if mark.kind != "arrow":
        return [shaft]
    tip = math.atan2(z[1] - shaft[-3][1], z[0] - shaft[-3][0])
    size = min(dist * 0.38, 22, 6 + mark.width * 3)

    def wing(offset: float) -> Stroke:
        angle = tip + offset
        root = (z[0] - size * math.cos(angle), z[1] - size * math.sin(angle))
        knee = _mix(root, z, 0.45)
        inset = math.copysign(size * 0.085, offset) if mark.stroke_style == "hand" else 0
        elbow = (knee[0] + math.sin(angle) * inset, knee[1] - math.cos(angle) * inset)
        return [clamp(x) for x in _quadratic(root, elbow, z, 7)]

    return [shaft, wing(0.48) + wing(-0.48)[-2::-1]]


def trace(mark: Annotation, width: float, height: float) -> list[Stroke]:
    """将自然形状变成可独立删除的 PDF Ink 笔画，不把图烙在原文上。"""

    def clamp(p: Point) -> Point:
        return max(0, min(width, p[0])), max(0, min(height, p[1]))

    a, z = [(x * width, y * height) for x, y in mark.points]
    if mark.kind in ("line", "arrow"):
        return _connector(mark, a, z, clamp)
    x, r = sorted([a[0], z[0]])
    y, b = sorted([a[1], z[1]])
    draw = _box if mark.kind == "box" else _ellipse
    return [[clamp(pt) for pt in draw(x, y, r, b)]]
