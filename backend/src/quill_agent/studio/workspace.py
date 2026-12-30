"""助手只能在本次读到的页或段落上提出操作。整组通过才返回一份预览。"""

from dataclasses import dataclass, field
from typing import Any

from quill_agent.errors import ApiError, ErrorCode

from . import operations as op
from . import passages, store
from .layout import Canvas
from .research_focus import Focus
from .search import search_draft
from .types import CONTENT, Annotation, Box, Content, Draft, Notes, Paragraph, Point

_FOCUS = 2800
_PASSAGE = 1600
_NEIGHBORS = 2
_LOOKUP_RESULTS = 4
_MARKS = 24


def _extent(points: list[Point]) -> Box:
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _describe(mark: Annotation) -> dict[str, Any]:
    return {
        "id": mark.id,
        "shape": mark.kind,
        "area": _extent(mark.points),
        "ink": mark.ink,
        "quote": mark.quote[:150],
        "text": mark.text[:180],
        "author": mark.author,
    }


def _focus(
    notes: Notes, page: passages.Page, selected: str | None, focus: Focus | None
) -> dict[str, Any]:
    marks = [m for m in notes.items if m.page == page.number]
    if focus:
        lookup = {m.id: m for m in marks}
        if any(key not in lookup for key in focus.ids):
            raise ApiError(ErrorCode.LAYER_INVALID, "请重新选择当前页的标记")
        marks = [lookup[key] for key in focus.ids]
    chosen = next((m for m in marks if m.id == selected), None)
    if selected and not chosen:
        raise ApiError(ErrorCode.LAYER_INVALID, "选中的批注不在当前页")
    return {
        "page": page.number,
        "page_size_pt": [page.width, page.height],
        "lines": passages.visible(page, _extent(chosen.points) if chosen else None),
        "selected": _describe(chosen) | {"text": chosen.text, "quote": chosen.quote}
        if chosen
        else None,
        "marks": [_describe(item) for item in marks[-_MARKS:] if item is not chosen],
    }


def _annotate(notes: Notes, action: op.Operation, canvas: Canvas, shown: dict[int, str]) -> op.Step:
    if isinstance(action, op.MarkText):
        marks = canvas.annotate(action, shown)
        description = action.text
        if any(m.page == canvas.page.number and m.regions == marks[0].regions for m in notes.items):
            raise op.RevisionError("原句已有批注，请避免叠加。要补充说明请选中该条后回复")
    elif isinstance(action, op.Diagram):
        marks = canvas.diagram(action)
        description = " → ".join(action.steps)
    elif isinstance(action, op.Illustration):
        marks, description = canvas.illustrate(action)
    elif isinstance(action, op.Draw):
        marks = canvas.draw(action)
        description = action.text
    else:
        raise op.RevisionError("只能为当前页批注或绘图")
    for mark in marks:
        if len(marks) > 1 or isinstance(action, op.Illustration):
            mark.group_id = marks[0].id
        notes.items.append(mark)
        canvas.reserve(mark)
    return op.Step(
        operation=action.op,
        ids=[m.id for m in marks],
        page=canvas.page.number,
        before=marks[0].quote,
        after=description or marks[0].kind,
    )


@dataclass(slots=True)
class Workspace:
    """工作副本不直接持有数据库连接。可见片段是模型允许替换的上限。"""

    base: Content
    page_count: int
    selected: str | None
    page: passages.Page | None = None
    illustration: bool = False
    focus: Focus | None = None
    _excerpts: dict[str, list[str]] = field(default_factory=dict, init=False)
    _shown: dict[int, str] = field(default_factory=dict, init=False)

    def _read(self, item: Paragraph, text: str) -> dict[str, Any]:
        self._excerpts.setdefault(item.id, []).append(text)
        return {
            "id": item.id,
            "kind": item.kind,
            "level": item.level,
            "text": text,
            "partial": len(text) < len(item.text),
        }

    def context(self) -> dict[str, Any]:
        """批注只读当前页，编辑先读选中段与相邻上下文。"""
        if isinstance(self.base, Notes):
            if self.page is None:
                raise op.RevisionError("缺少原页")
            data = _focus(self.base, self.page, self.selected, self.focus)
            if self.focus:
                self.focus.notes(data)
            self._shown = {row["line"]: row["text"] for row in data["lines"]}
            return data
        blocks = self.base.blocks
        if self.focus:
            targets = self.focus.paragraphs(self.base)
            self.selected = targets[0][0].id
            return {
                "selected": self.selected,
                "blocks": [self._read(b, text) for b, text in targets],
            }
        pos = next((i for i, b in enumerate(blocks) if b.id == self.selected), None)
        if self.selected and pos is None:
            raise ApiError(ErrorCode.LAYER_INVALID, "请重新选择段落")
        left = max(0, (pos or 0) - _NEIGHBORS)
        right = (pos or 0) + _NEIGHBORS + 1 if pos is not None else 5
        return {
            "selected": self.selected,
            "layout": self.base.layout.model_dump(),
            "total_blocks": len(blocks),
            "blocks": [
                self._read(b, b.text[: _FOCUS if b.id == self.selected else _PASSAGE])
                for b in blocks[left:right]
            ],
        }

    def lookup(self, query: str) -> list[dict[str, Any]]:
        """查当前编辑版，搜索返回的片段也需要原句精确匹配。"""
        if not isinstance(self.base, Draft):
            raise op.RevisionError("在批注模式不能搜索编辑稿")
        if self.focus:
            raise op.RevisionError("只能操作此次选中的段落")
        rows = {b.id: b for b in self.base.blocks if b.text}
        hits = search_draft([(b.id, b.text) for b in rows.values()], query, limit=_LOOKUP_RESULTS)
        return [self._read(rows[h["block_id"]], h["excerpt"]) for h in hits]

    def _check_focus(self, plan: op.Plan) -> None:
        if not self.focus or not plan.actions:
            return
        if len(self._excerpts) == 1 and not self.focus.text_only:
            if not self.focus.layout_requested and any(
                isinstance(a, op.Typeset) for a in plan.actions
            ):
                raise op.RevisionError("没有请求调整版式")
            return
        replacements = [a for a in plan.actions if isinstance(a, op.Replace) and a.old != a.text]
        if len(replacements) != len(plan.actions) or any(
            not any(a.id == key and a.old in text for a in replacements)
            for key, excerpts in self._excerpts.items()
            for text in excerpts
        ):
            raise op.RevisionError(
                "请仅用 replace 分别改写每个指定片段，无法全部完成时提交空 actions"
            )

    def _draft_step(self, draft: Draft, action: op.Operation) -> op.Step:
        if not isinstance(action, (op.Replace, op.Insert, op.FormatBlock, op.Typeset)):
            raise op.RevisionError("编辑稿只能改段落或版式")
        if isinstance(action, op.Replace) and not any(
            action.old in s for s in self._excerpts.get(action.id, [])
        ):
            if self.focus:
                raise op.RevisionError("只能逐字替换已展示的原句")
            raise op.RevisionError("请先用 draft_lookup 读取这句原文，再逐字指定 old")
        return op.edit(draft, action, set(self._excerpts))

    def _notes_steps(self, notes: Notes, plan: op.Plan) -> list[op.Step]:
        if self.page is None:
            raise op.RevisionError("缺少当前页")
        intent = self.focus.intent if self.focus else None
        if intent and plan.actions:
            for action in plan.actions:
                if isinstance(action, op.Draw) and action.shape == intent:
                    continue
                if (
                    intent == "ellipse"
                    and isinstance(action, op.MarkText)
                    and action.style == "circle"
                ):
                    continue
                raise op.RevisionError(
                    f"请用 draw 的 shape={intent}，说明放入 text，不能替换为其他形状。"
                )
        canvas = Canvas(self.page, notes.items)
        return [
            op.reply(notes, a, self.selected, self.page.number)
            if isinstance(a, op.Reply)
            else _annotate(notes, a, canvas, self._shown)
            for a in plan.actions
        ]

    def propose(self, plan: op.Plan) -> tuple[Content, list[op.Step]]:
        """失败时整批放弃。重试用初始副本，避免先前的成功步骤重复。"""
        doc = self.base.model_copy(deep=True)
        if isinstance(doc, Notes):
            steps = self._notes_steps(doc, plan)
            if self.focus and self.focus.intent == "ellipse":
                # 原句圈注在空间不足时会自动退化为框或线，核对实际轮廓。
                circles = {m.id for m in doc.items if m.kind == "ellipse"}
                if any(circles.isdisjoint(step.ids) for step in steps):
                    raise op.RevisionError("此处无法放下圆形批注，请用 draw 的 shape=ellipse。")
        else:
            self._check_focus(plan)
            steps = [self._draft_step(doc, a) for a in plan.actions]
        checked = CONTENT.validate_python(doc.model_dump())
        store.validate(checked, self.base.kind, self.page_count)
        if checked == self.base and steps:
            raise op.RevisionError("提议与当前版本相同，可直接用空 actions 说明")
        return checked, steps
