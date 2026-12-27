"""批注曲线。预览和 PDF 的单位均为原始页面上的点，与 studio/nib.ts 对齐。"""

import math
from collections.abc import Callable

from .types import Annotation, Point

type Stroke = list[Point]
type Segment = Callable[[float], Point]
type Variation = Callable[[], float]
_TINY = 0.05


def _variation(mark_id: str) -> Variation:
    """按笔迹标识固定姿态，与 nib.ts 使用相同的 32 位无符号序列。"""
    seed = 2166136261
    for char in mark_id:
        seed = ((seed ^ ord(char)) * 16777619) & 0xFFFFFFFF

    def sample() -> float:
        nonlocal seed
        seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
        return seed / 2147483648 - 1

    return sample


def _mix(a: Point, b: Point, t: float) -> Point:
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


def _sample(steps: int, fn: Segment) -> Stroke:
    return [fn(i / steps) for i in range(steps + 1)]


def _quadratic(a: Point, b: Point, c: Point, count: int) -> Stroke:
    return _sample(count, lambda f: _mix(_mix(a, b, f), _mix(b, c, f), f))


def _box(x: float, y: float, r: float, b: float, vary: Variation) -> Stroke:
    cx, cy = (x + r) / 2, (y + b) / 2
    rx, ry = (r - x) / 2, (b - y) / 2
    d = min(rx * 0.52, ry * 0.52, 10.0) * (1 + 0.25 * vary())
    bow = min(ry * 0.085, rx * 0.065, 2.1)
    path: Stroke = [(x + d, y)]

    def nudge() -> float:
        return vary() * bow

    def draw(j: Point, k: Point, z: Point) -> None:
        a = path[-1]

        def sweep(f: float) -> Point:
            first = _mix(a, j, f)
            mid = _mix(j, k, f)
            end = _mix(k, z, f)
            return _mix(_mix(first, mid, f), _mix(mid, end, f), f)

        path.extend(_sample(9, sweep)[1:])

    draw((cx, y + nudge()), (cx, y + nudge()), (r - d, y))
    draw((r - 0.34 * d, y), (r, y + 0.42 * d), (r, y + d))
    draw((r + nudge(), cy), (r + nudge(), cy), (r, b - d))
    draw((r, b - 0.36 * d), (r - 0.34 * d, b), (r - d, b))
    draw((cx, b + nudge()), (cx, b + nudge()), (x + d, b))
    draw((x + 0.4 * d, b), (x, b - 0.4 * d), (x, b - d))
    draw((x + nudge(), cy), (x + nudge(), cy), (x, y + d))
    draw((x, y + 0.31 * d), (x + 0.4 * d, y), (x + d, y))
    return path


def _ellipse(x: float, y: float, r: float, b: float, vary: Variation) -> Stroke:
    cx, cy = (x + r) / 2, (y + b) / 2
    rx, ry = (r - x) / 2, (b - y) / 2
    seam = vary() * math.pi
    angle = math.pi * (2.076 + 0.048 * vary())
    skew = min(ry * 0.15, rx * 0.085, 3.2) * vary()
    drift = min(ry * 0.12, 1.8) * vary()
    bow = min(rx * 0.025, ry * 0.08, 2.8) * vary()

    def sweep(f: float) -> Point:
        q = seam + f * angle
        return (
            cx + math.cos(q) * (rx + bow * math.sin(3 * q + seam)),
            cy + ry * math.sin(q) - skew * math.cos(q) + drift * (f - 0.5),
        )

    return _sample(84, sweep)


def _lift(mark: Annotation, dist: float, vary: Variation) -> float:
    if mark.bend is not None:
        return mark.bend * dist
    if mark.stroke_style == "precise":
        return 0.0
    sign = -1 if vary() < 0 else 1
    base = min(dist * 0.112, 24.0) if mark.kind == "arrow" else min(dist * 0.014, 2.0)
    return sign * base * (1 + 0.42 * vary())


def _connector(
    mark: Annotation, a: Point, z: Point, clamp: Callable[[Point], Point]
) -> list[Stroke]:
    dist = math.dist(a, z)
    if dist < _TINY:
        return [[a, z]]
    dx, dy = (z[0] - a[0]) / dist, (z[1] - a[1]) / dist
    vary = _variation(mark.id)
    lift = _lift(mark, dist, vary)
    center = ((a[0] + z[0]) * 0.5 - 2 * dy * lift, (a[1] + z[1]) * 0.5 + 2 * dx * lift)
    shaft = [clamp(x) for x in _quadratic(a, center, z, 36)]
    if mark.kind != "arrow":
        return [shaft]
    tip = math.atan2(z[1] - shaft[-3][1], z[0] - shaft[-3][0])
    hand = mark.stroke_style == "hand" and mark.bend is None
    size = min(dist * 0.38, 22, 6 + mark.width * 3)

    def wing(offset: float) -> Stroke:
        angle = tip + offset + (vary() * 0.065 if hand else 0)
        reach = size * (1 + vary() * 0.12 if hand else 1)
        root = (z[0] - reach * math.cos(angle), z[1] - reach * math.sin(angle))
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
    return [[clamp(pt) for pt in draw(x, y, r, b, _variation(mark.id))]]
