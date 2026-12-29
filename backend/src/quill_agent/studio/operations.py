"""助手给出可验证的小操作，文稿仍由应用按已读版本修改。"""

from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from . import pen_path
from .types import (
    MAX_STEPS,
    PAIR_SIZE,
    Annotation,
    Content,
    Draft,
    Ink,
    Key,
    Layout,
    Notes,
    Paragraph,
    Point,
    Record,
    StepSelection,
    Version,
)

type Text = Annotated[str, Field(min_length=1, max_length=3000)]
type Caption = Annotated[str, Field(min_length=1, max_length=22)]
type Editable = Literal[
    "title",
    "heading",
    "text",
    "list",
    "quote",
    "reference",
    "footnote",
    "formula",
    "table",
    "caption",
]


class MarkText(Record):
    """在原文上写带说明的批注。"""

    op: Literal["annotate"]
    quote: str = Field(default="", max_length=1500)
    line: int | None = Field(default=None, ge=1)
    through: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1, max_length=1500)
    ink: Ink = "azure"
    style: Literal["highlight", "underline", "circle", "callout"] = "highlight"
    caption: Caption | None = None


class Draw(Record):
    """原页百分比的小笔画。"""

    op: Literal["draw"]
    shape: Literal["pen", "ellipse", "line", "arrow", "box", "note", "label"]
    points: list[Point] = Field(min_length=1, max_length=60)
    width: float = Field(default=1.8, ge=0.75, le=5)
    ink: Ink = "azure"
    bend: float | None = Field(default=None, ge=-0.4, le=0.4)
    text: str = Field(default="", max_length=500)


type Coordinate = Annotated[float, Field(ge=0, le=100, strict=True)]
_CUBIC = 6
_MAX_CURVES = 96


class PenCurve(Record):
    """一笔只接局部起点和连续的三次贝塞尔段，不接受路径字符串。"""

    path: list[Coordinate] = Field(min_length=8, max_length=98)
    width: float = Field(default=1.1, ge=0.42, le=3.0)
    ink: Ink | None = None

    @model_validator(mode="after")
    def segments(self) -> Self:
        """每段提供两处控制点和终点，下一段从上一段的终点继续。"""
        if (len(self.path) - 2) % _CUBIC:
            raise ValueError("path 用起点两个数，之后每段追加六个数")
        if len(set(zip(self.path[::2], self.path[1::2], strict=True))) < PAIR_SIZE:
            raise ValueError("每一笔都要有长度")
        return self


class Illustration(Record):
    """一组有序的自由笔迹。本地线稿与自主曲线共用落笔和避让规则。"""

    op: Literal["illustrate"]
    motif: Literal["cat", "bird"] | None = None
    strokes: list[PenCurve] = Field(default_factory=list, max_length=40)
    center: Point | None = None
    size: float = Field(default=0.30, ge=0.10, le=0.72)
    facing: Literal["left", "right"] = "left"
    expression: Literal["curious", "sleepy", "wink"] = "curious"
    ink: Ink
    accent: Ink

    @model_validator(mode="before")
    @classmethod
    def palette(cls, value: object) -> object:
        """主色由作者决定。只点名一种颜色时，细节亦用它；不强加第二种颜色。"""
        if not isinstance(value, dict):
            return value
        source = dict(value)
        strokes = source.get("strokes")
        if "ink" not in source and isinstance(strokes, list):
            for stroke in strokes:
                if isinstance(stroke, dict) and stroke.get("ink"):
                    source["ink"] = stroke["ink"]
                    break
        if "ink" not in source:
            raise ValueError("请为本幅画选主色 ink，使用六位 #RRGGBB")
        source.setdefault("accent", source["ink"])
        return source

    @field_validator("strokes", mode="before")
    @classmethod
    def expand(cls, value: object) -> object:
        """支持多笔共用同一种墨色和粗细。"""
        return pen_path.expand(value)

    @model_validator(mode="after")
    def source(self) -> Self:
        """限制单动作复杂度，未知对象必须有作者提供的真实曲线。"""
        if bool(self.motif) == bool(self.strokes):
            raise ValueError("motif 和 strokes 请仅提供一种")
        if sum((len(item.path) - 2) // _CUBIC for item in self.strokes) > _MAX_CURVES:
            raise ValueError("一幅插画最多使用 96 个曲线段")
        return self


class Diagram(Record):
    """模型提供逻辑顺序，应用寻找空白并排版。"""

    op: Literal["diagram"]
    steps: list[Annotated[str, Field(min_length=1, max_length=10)]] = Field(
        min_length=2, max_length=5
    )
    ink: Ink = "azure"


class Reply(Record):
    """只允许回复当前用户选中的标记。"""

    op: Literal["reply"]
    id: Key
    text: str = Field(min_length=1, max_length=1200)


class Replace(Record):
    """只替换当前段中唯一存在的原句。"""

    op: Literal["replace"]
    id: Key
    old: Text
    text: Text


class Insert(Record):
    """在明确的段落后新增段落。"""

    op: Literal["insert_after"]
    id: Key
    text: Text
    kind: Editable = "text"
    level: int = Field(default=1, ge=1, le=6)


class FormatBlock(Record):
    """调整段落种类，不改变出处。"""

    op: Literal["format"]
    id: Key
    kind: Editable
    level: int = Field(default=1, ge=1, le=6)


class Typeset(Record):
    """只更新明确列出的版式字段。"""

    op: Literal["layout"]
    fields: dict[str, str | float | bool] = Field(min_length=1, max_length=16)


type Edit = Replace | Insert | FormatBlock | Typeset
# 直接列出各动作。嵌套命名联合会把一笔错误展开成所有动作的报错，模型收不到真正的原因。
type Operation = Annotated[
    Replace | Insert | FormatBlock | Typeset | MarkText | Draw | Illustration | Diagram | Reply,
    Field(discriminator="op"),
]


class Plan(Record):
    """先生成完整提议；没有可靠操作时只返回说明。"""

    summary: str = Field(min_length=1, max_length=1200)
    actions: list[Operation] = Field(max_length=MAX_STEPS)


class Step(Record):
    """预览时按 ID 找原文，指针只跟随真实落点移动。"""

    group: int = 0
    operation: str
    ids: list[str] = Field(default_factory=list)
    page: int | None = None
    before: str = ""
    after: str = ""


class Job(Version):
    """持有本次写操作的权利，绑定版本与图层。"""

    lease: Key


class Request(Job):
    """用户主动发起，图像需要另行选中。"""

    instruction: str = Field(min_length=1, max_length=2400)
    page: int = Field(ge=1)
    selected: Key | None = None
    vision: bool = False
    illustration: bool = False


class Confirm(Job, StepSelection):
    """只能提交服务端已经验证的那份提案。"""

    proposal_id: Key


class Review(Record):
    """原版对照副本与确认凭据，客户端不能上传替代内容。"""

    proposal_id: str
    summary: str
    steps: list[Step]
    content: Content | None
    skills: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    vision: bool = False
    model: str = ""
    expires_at: str = ""


class RevisionError(ValueError):
    """记录可向模型解释的校验错误。"""


class NoIllustrationRoomError(RevisionError):
    """页面没有可用留白，改写曲线路径也无法解决。"""


def _layout(draft: Draft, action: Typeset) -> Step:
    old = draft.layout.model_dump()
    draft.layout = Layout.model_validate(old | action.fields)
    delta = {k: v for k, v in draft.layout.model_dump().items() if old[k] != v}
    if not delta:
        raise RevisionError("版式与当前相同")
    return Step(
        operation=action.op,
        before=" · ".join(f"{k} {old[k]}" for k in delta),
        after=" · ".join(f"{k} {v}" for k, v in delta.items()),
    )


def edit(draft: Draft, action: Edit, visible: set[str]) -> Step:
    """原文缺失或不唯一时终止整份提议，不自动猜另一个段落。"""
    if isinstance(action, Typeset):
        return _layout(draft, action)
    if action.id not in visible:
        raise RevisionError("段落不在本次已读范围，请先查找后再改")
    pos = next(i for i, b in enumerate(draft.blocks) if b.id == action.id)
    row = draft.blocks[pos]
    step = Step(operation=action.op, ids=[row.id], page=row.origin.page if row.origin else None)
    if isinstance(action, Insert):
        new = Paragraph(id=uuid4().hex, kind=action.kind, text=action.text, level=action.level)
        draft.blocks.insert(pos + 1, new)
        step.ids.append(new.id)
        step.after = action.text
    elif isinstance(action, Replace):
        if row.text.count(action.old) != 1 or not action.old.strip() or not action.text.strip():
            raise RevisionError("old 需要在指定段落逐字且唯一出现，改写不可为空")
        row.text = row.text.replace(action.old, action.text, 1)
        step.before, step.after = action.old, action.text
    else:
        if row.kind in ("figure", "break"):
            raise RevisionError("不改变原图或分页符的种类")
        step.before = f"{row.kind} {row.level}"
        row.kind, row.level = action.kind, action.level
        step.after = f"{row.kind} {row.level}"
    return step


def reply(notes: Notes, item: Reply, selected: str | None, page: int) -> Step:
    """在原批注下追加回复，保留读者最初的文字。"""
    mark = next((m for m in notes.items if m.id == item.id and m.page == page), None)
    if not mark or mark.id != selected:
        raise RevisionError("只能回复本次点选的批注")
    if mark.kind == "label":
        raise RevisionError("行内标签过短，请用带说明的原文高亮")
    text = (mark.text + "\n\n" if mark.text else "") + "Agent · " + item.text
    updated = Annotation.model_validate(mark.model_dump() | {"text": text})
    notes.items[notes.items.index(mark)] = updated
    return Step(operation=item.op, ids=[mark.id], page=page, before=mark.text, after=text)
