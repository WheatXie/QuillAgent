"""只供客户端核对的提案差异。租约和整份工作副本绝不进入会话流。"""

import re
from typing import Literal

from pydantic import Field, field_validator

from quill_agent import schemas
from quill_agent.studio.operations import Review
from quill_agent.studio.research_focus import Focus
from quill_agent.studio.types import MAX_STEPS, Box, Draft, Ink, Key, Kind, Mark, Notes, Record

_MAX_TEXT = 280
_PATH = re.compile(
    r"(?:https?://|[A-Za-z]:[\\/]|(?:^|\s)[~/\\]|(?:/[^ /]+){2,}|<think>|reasoning_content)", re.I
)


class Change(Record):
    """由真实操作结果计算的定位，不接受模型直接生成的预览。"""

    group: int = Field(ge=0, lt=MAX_STEPS, strict=True)
    operation: Literal[
        "annotate",
        "draw",
        "illustrate",
        "diagram",
        "reply",
        "replace",
        "format",
        "layout",
        "insert_after",
    ]
    ids: list[Key] = Field(max_length=8)
    page: int | None = Field(ge=1)
    before: str = Field(max_length=_MAX_TEXT)
    after: str = Field(max_length=_MAX_TEXT)
    box: Box | None = None
    shape: Mark | None = None
    ink: Ink | None = None

    @field_validator("ids")
    @classmethod
    def clean_ids(cls, ids: list[str]) -> list[str]:
        """标记标识也可能是用户自定义数据。"""
        if any(schemas.contains_credential(i) for i in ids):
            raise ValueError("无法安全展示标记编号")
        return ids

    @field_validator("before", "after")
    @classmethod
    def safe(cls, value: str) -> str:
        """风险内容不做部分省略后继续批准，整份预演退回。"""
        if schemas.contains_credential(value) or _PATH.search(value):
            raise ValueError("无法安全展示差异")
        return value


class Receipt(Record):
    """只带序号和总数，可安全投影到执行回执。"""

    accepted_steps: list[int] = Field(min_length=1, max_length=MAX_STEPS, strict=True)
    total: int = Field(ge=1, le=MAX_STEPS, strict=True)

    def summary(self) -> str:
        """展示编号从一开始，审批协议从零开始。"""
        numbers = "、".join(str(i + 1) for i in self.accepted_steps)
        return (
            f"已采纳第 {numbers} 项（{len(self.accepted_steps)}/{self.total}），原 PDF 保持不变。"
        )


class Preview(Record):
    """业务审批明细。仅受信任的服务端编号可用于提交。"""

    proposal_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    file_id: Key
    version: int = Field(ge=1)
    kind: Kind
    expires_at: str = Field(pattern=r"^[0-9T:.+Z-]{16,40}$")
    steps: list[Change] = Field(min_length=1, max_length=8)


def build(file_id: str, version: int, review: Review) -> Preview:
    """几何范围由整组落点合并，手绘仅给轮廓框和笔画数。"""
    doc = review.content
    if not doc:
        raise ValueError("没有可用提议")
    steps = []
    for item in review.steps:
        change = Change.model_validate(item.model_dump() | {"ids": item.ids[:8]})
        if isinstance(doc, Notes):
            marks = [mark for mark in doc.items if mark.id in item.ids]
            if not marks:
                raise ValueError("无对应标注")
            change.shape, change.ink = marks[0].kind, marks[0].ink
            if item.operation == "annotate" and any(m.kind == "ellipse" for m in marks):
                change.shape = "ellipse"
            points = [p for m in marks for p in m.points]
            xs, ys = zip(*points, strict=True)
            change.box = (min(xs), min(ys), max(xs), max(ys))
            if item.operation == "illustrate":
                change.after = f"手绘，共 {len(marks)} 笔"
        elif isinstance(doc, Draft):
            origin = next((b.origin for b in doc.blocks if b.id in item.ids and b.origin), None)
            if origin:
                change.page, change.box = origin.page, origin.box
        steps.append(change)
    return Preview(
        file_id=file_id,
        version=version,
        kind=doc.kind,
        proposal_id=review.proposal_id,
        expires_at=review.expires_at,
        steps=steps,
    )


def matches(preview: Preview, focus: Focus) -> bool:
    """规划器的动作不得扩展用户选择的任务类别。"""
    allowed = {
        "annotate": {"annotate", "reply", "draw", "diagram"},
        "draw": {"draw", "diagram", "annotate"},
        "illustrate": {"illustrate"},
        "edit": {"replace", "format", "insert_after", "layout"},
    }[focus.action]
    if any(step.operation not in allowed for step in preview.steps):
        return False
    if not focus.intent and focus.action == "draw" and "框" in focus.question:
        return any(step.shape == "box" for step in preview.steps)
    if focus.intent and any(step.shape != focus.intent for step in preview.steps):
        return False
    if focus.action == "annotate" and re.search(r"回复|补充", focus.question) and focus.ids:
        return all(
            step.operation == "reply" and step.ids == list(focus.ids) for step in preview.steps
        )
    return True
