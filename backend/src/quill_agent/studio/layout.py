"""在原页行框以外找落笔空间。模型给语义、原句和关系，几何交给排版层。"""

import math
import unicodedata
from collections.abc import Iterator, Sequence
from itertools import pairwise
from typing import cast
from uuid import uuid4

from . import curves, illustration
from .operations import Diagram, Draw, Illustration, MarkText, RevisionError
from .passages import Page, Passage, locate
from .types import PAIR_SIZE, Annotation, Box, Ink, Mark, Point

_MAX_LABEL = 22
_MAX_OCCUPIED = 1600
_MARGIN = 12.0
_MIN_ARROW = 24
_MAX_ARROW = 175
_MAX_TRIES = 48
_MIN_LINE = 5.0
_DEFAULT_INK = 1.8


def _width(label: str) -> float:
    """预留两侧小空隙，按全角、半角估算标签宽度。"""
    return 20 + sum(
        13 if unicodedata.east_asian_width(char) in ("W", "F", "A") else 8 for char in label
    )


def _smooth(points: list[Point]) -> list[Point]:
    # 短笔画保首尾，分三轮切角。模型仅给关键点，不需要猜几十个中间像素。
    for _ in range(3):
        finer = [points[0]]
        for a, b in pairwise(points):
            for t in (0.25, 0.75):
                finer.append((a[0] * (1 - t) + b[0] * t, a[1] * (1 - t) + b[1] * t))
        finer.append(points[-1])
        points = finer
    return points


def _overlap(a: Box, b: Box, gap: float = 0.0) -> bool:
    return a[0] < b[2] + gap and a[2] > b[0] - gap and a[1] < b[3] + gap and a[3] > b[1] - gap


def _pad(rect: Box, x: float, y: float) -> Box:
    return (rect[0] - x, rect[1] - y, rect[2] + x, rect[3] + y)


def _bounds(points: Sequence[Point]) -> Box:
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


class Canvas:
    """工作台的临时图层。计算中使用磅，落库前才归一化。"""

    def __init__(self, page: Page, marks: Sequence[Annotation]):
        self.page = page
        self.w = page.width
        self.h = page.height
        self.blocked = [self.abs_box(b) for b in page.occupied]
        for m in marks:
            if m.page == page.number:
                self.reserve(m)

    def abs_box(self, box: Box) -> Box:
        """把相对尺寸变成绘制单位。"""
        x, y, r, b = box
        return x * self.w, y * self.h, r * self.w, b * self.h

    def reserve(self, item: Annotation) -> None:
        """既有批注也占用空间，避免后续说明互相覆盖。"""
        box = self.abs_box(_bounds(item.points))
        if item.kind == "label":
            box = _pad(box, _width(item.text) * 0.5, 13)
        elif item.kind == "note":
            box = _pad(box, 10, 10)
        self.blocked.append(box)

    def _point(self, pt: Point) -> Point:
        return max(0, min(1, pt[0] / self.w)), max(0, min(1, pt[1] / self.h))

    def mark(
        self,
        kind: Mark,
        points: Sequence[Point],
        ink: Ink,
        *,
        bend: float | None = None,
        width: float = _DEFAULT_INK,
    ) -> Annotation:
        """创建稳定标识，统一笔触。"""
        return Annotation(
            id=uuid4().hex,
            kind=kind,
            page=self.page.number,
            author="agent",
            stroke_style="hand",
            ink=ink,
            width=width,
            bend=bend,
            points=[self._point(p) for p in points],
        )

    def _caption(self, position: Point, text: str, ink: Ink, *, bubble: bool = False) -> Annotation:
        return Annotation(
            id=uuid4().hex,
            kind="note" if bubble else "label",
            page=self.page.number,
            author="agent",
            ink=ink,
            text=text,
            points=[self._point(position)],
        )

    def _vacant(self, box: Box, gap: float = 2) -> bool:
        x, y, r, b = box
        return (
            x >= _MARGIN
            and y >= _MARGIN
            and r <= self.w - _MARGIN
            and b <= self.h - _MARGIN
            and not any(_overlap(box, used, gap) for used in self.blocked)
        )

    def _positions(self, width: float, height: float, target: Point) -> Iterator[Box]:
        """候选位置先按就近排序，再依次查冲突。限定候选密度，避免稠密页面拖慢交互。"""
        if len(self.blocked) > _MAX_OCCUPIED:
            return
        dx, dy = max(8.0, self.w / 52), max(7.0, self.h / 84)
        nx = math.floor((self.w - width - 2 * _MARGIN) / dx)
        ny = math.floor((self.h - height - 2 * _MARGIN) / dy)
        options = [
            (_MARGIN + ix * dx, _MARGIN + iy * dy) for ix in range(nx + 1) for iy in range(ny + 1)
        ]
        for x, y in sorted(
            options,
            key=lambda a: math.hypot(a[0] + width / 2 - target[0], a[1] + height / 2 - target[1]),
        ):
            box = x, y, x + width, y + height
            if self._vacant(box, 4):
                yield box

    def _guide(self, box: Box, source: Box, ink: Ink) -> Annotation | None:
        """从说明边缘到目标最近边的曲线，避开其它行。"""
        x, y, r, b = box
        cx, cy = (x + r) / 2, (y + b) / 2
        left, t, u, v = source
        qx, qy = min(max(cx, left), u), min(max(cy, t), v)
        sx, sy = min(max(qx, x), r), min(max(qy, y), b)
        distance = math.hypot(sx - qx, sy - qy)
        if distance < _MIN_ARROW or distance > _MAX_ARROW:
            return None
        dx, dy = (sx - qx) / distance, (sy - qy) / distance
        ends = [(sx - 2 * dx, sy - 2 * dy), (qx + 4 * dx, qy + 4 * dy)]
        corridor = _pad(_bounds(ends), distance * 0.23 + 5, distance * 0.23 + 5)
        nearby = [area for area in self.blocked if _overlap(area, corridor)]
        for bend in (0.105, -0.105, 0.0, 0.20, -0.20):
            segment = self.mark("arrow", ends, ink, bend=bend, width=1.55)
            paths = curves.trace(segment, self.w, self.h)
            if all(
                not _overlap((a, c, a, c), avoid, 1.65)
                for path in paths
                for a, c in path
                for avoid in nearby
            ):
                return segment
        return None

    def _callout(self, anchor: Passage, caption: str, ink: Ink) -> list[Annotation]:
        label_width = _width(caption)
        left, t, u, v = self.abs_box(anchor.regions[-1])
        for index, box in enumerate(self._positions(label_width, 25, (u, (t + v) / 2))):
            if index > _MAX_TRIES:
                break
            arrow = self._guide(box, (left, t, u, v), ink)
            if arrow:
                center = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
                return [arrow, self._caption(center, caption, ink)]
        return []

    def _outline(self, region: Box, ink: Ink) -> Annotation:
        rect = self.abs_box(region)
        left, t, u, v = rect
        # 椭圆最窄处在两端。若包住字框会擦到邻行，换成更贴合的圆角框。
        for shape, x, y in (
            ("ellipse", (u - left) * 0.19 + 6, (v - t) * 0.18 + 3),
            ("box", 4.0, 2.0),
        ):
            a, c, r, b = _pad(rect, x, y)
            if self._vacant_except((a, c, r, b), rect):
                return self.mark(cast(Mark, shape), [(a, c), (r, b)], ink, width=1.65)
        return self.mark("line", [(left, v - 1), (u, v - 1)], ink, width=1.35, bend=0.0)

    def _vacant_except(self, box: Box, region: Box) -> bool:
        return not any(
            _overlap(box, other, 1) for other in self.blocked if not _overlap(other, region)
        )

    def annotate(self, action: MarkText, shown: dict[int, str] | None = None) -> list[Annotation]:
        """每条说明绑定精确原文。页面放不下外标时，保留原句悬停说明。"""
        hit = locate(self.page, action.quote, action.line, action.through, shown=shown)
        left, top, right, bottom = hit.area
        highlight = Annotation(
            id=uuid4().hex,
            kind="highlight",
            page=self.page.number,
            author="agent",
            width=1.5,
            ink=action.ink,
            text=action.text,
            quote=hit.text,
            regions=hit.regions,
            points=[(left, top), (right, bottom)],
        )
        result = [highlight]
        if action.style == "callout" and action.caption:
            result.extend(self._callout(hit, action.caption, action.ink))
        if action.style == "circle":
            result.append(self._outline(hit.regions[0], action.ink))
        if action.style == "underline":
            for region in hit.regions:
                left, _, r, b = self.abs_box(region)
                if r - left >= _MIN_LINE:
                    result.append(
                        self.mark(
                            "line", [(left, b - 1), (r, b - 1)], action.ink, bend=0.005, width=1.3
                        )
                    )
        return result

    def draw(self, action: Draw) -> list[Annotation]:
        """处理模型自主画笔。行内小标签放不下时换成可展开的气泡。"""
        points = action.points
        if action.shape == "pen" and len(set(points)) < PAIR_SIZE:
            raise RevisionError("自由笔需要至少两个不同的点")
        if action.shape == "pen":
            points = _smooth(points)
        mark = Annotation(
            id=uuid4().hex,
            kind=action.shape,
            page=self.page.number,
            points=points,
            ink=action.ink,
            text=action.text,
            author="agent",
            width=action.width,
            bend=action.bend,
            stroke_style="hand",
        )
        if mark.kind == "label":
            frame = _pad(self.abs_box(_bounds(points)), _width(mark.text) / 2, 13)
            if len(mark.text) > _MAX_LABEL or not self._vacant(frame):
                mark.kind = "note"
        return [mark]

    def illustrate(self, action: Illustration) -> tuple[list[Annotation], str]:
        """线稿统一排版，生成顺序与笔尖移动顺序相同的手写轨迹。"""
        strokes, description = illustration.compose(action, (self.w, self.h), self.blocked)
        marks = [
            self.mark("pen", stroke.points, stroke.ink, width=stroke.width) for stroke in strokes
        ]
        # 保护线稿中的留白，后续动作也不能把说明或另一张图塞入轮廓内。
        self.blocked.append(_bounds([pt for stroke in strokes for pt in stroke.points]))
        return marks, description

    def diagram(self, action: Diagram) -> list[Annotation]:
        """以能否放进留白为准选择横向或纵向布局。空间不够时降级成一条说明。"""
        size = max(map(_width, action.steps)) + 10
        height = 32.0
        count = len(action.steps)
        gap = 35.0
        focus = (self.w * 0.55, self.h * 0.55)
        for vertical in (False, True):
            dx, dy = (0.0, height + gap) if vertical else (size + gap, 0.0)
            spot = next(
                self._positions(size + dx * (count - 1), height + dy * (count - 1), focus), None
            )
            if not spot:
                continue
            result = []
            for i, text in enumerate(action.steps):
                x = spot[0] + dx * i
                y = spot[1] + dy * i
                if i:
                    end = (x + size / 2, y - 4) if vertical else (x - 4, y + height / 2)
                    start = (end[0], y - gap + 4) if vertical else (x - gap + 4, end[1])
                    result.append(
                        self.mark("arrow", [start, end], action.ink, width=1.35, bend=0.038)
                    )
                result.append(
                    self.mark("box", [(x, y), (x + size, y + height)], action.ink, width=1.4)
                )
                result.append(self._caption((x + size / 2, y + height / 2), text, action.ink))
            return result
        free = next(self._positions(23, 23, focus), None)
        if not free:
            raise RevisionError("原页面积不足，换用原句批注，不要覆盖文字")
        return [
            self._caption(
                (free[0] + 11, free[1] + 11), " → ".join(action.steps), action.ink, bubble=True
            )
        ]
