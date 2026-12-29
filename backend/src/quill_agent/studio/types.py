"""阅读工作台的可移植协议。所有坐标按未旋转原页归一化，原点为左上。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

type Kind = Literal["notes", "draft"]
type PresetInk = Literal["azure", "jade", "iris", "ochre", "rose", "sea", "midnight", "coral"]
type Ink = (
    PresetInk
    | Annotated[str, Field(strict=True, min_length=7, max_length=7, pattern=r"^#[0-9A-Fa-f]{6}$")]
)
type Unit = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
type Point = tuple[Unit, Unit]
type Box = tuple[Unit, Unit, Unit, Unit]
type Key = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[a-zA-Z0-9_.:-]+$")]
type Mark = Literal["note", "highlight", "box", "ellipse", "arrow", "pen", "line", "label"]
type ParagraphKind = Literal[
    "title",
    "heading",
    "text",
    "quote",
    "formula",
    "table",
    "figure",
    "caption",
    "reference",
    "footnote",
    "list",
    "break",
]
type CreatedBy = Literal["user", "agent", "import", "restore"]
MAX_PARAS = 20000
MAX_NOTES = 2500
MAX_CHARS = 100000
PAIR_SIZE = 2


class Record(BaseModel):
    """协议扩展时通过 format 升级，避免旧客户端静默吞字段。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


MAX_STEPS = 8


class StepSelection(Record):
    """省略时沿用旧版整批批准，显式空值不能被当成同意全部。"""

    accepted_steps: list[Annotated[int, Field(strict=True, ge=0)]] | None = Field(
        default=None, min_length=1, max_length=MAX_STEPS
    )

    @field_validator("accepted_steps")
    @classmethod
    def distinct(cls, value: list[int] | None) -> list[int]:
        """编号按预演顺序处理，拒绝重复项。"""
        if value is None or len(value) != len(set(value)):
            raise ValueError("请明确选择不重复的修订项")
        return sorted(value)


class Annotation(Record):
    """形状的首尾点有方向，笔迹保留采样轨迹。每条标注均能附带一段话。"""

    id: Key
    kind: Mark
    page: int = Field(ge=1)
    points: list[Point] = Field(min_length=1, max_length=2048)
    pressures: list[Unit] | None = Field(default=None, max_length=2048)
    ink: Ink = "azure"
    text: str = Field(default="", max_length=2000)
    width: float = Field(default=2, ge=0.5, le=12)
    author: Literal["user", "agent"] = "user"
    group_id: Key | None = None
    stroke_style: Literal["precise", "hand"] = "precise"
    quote: str = Field(default="", max_length=1500)
    regions: list[Box] = Field(default_factory=list, max_length=48)
    # 连线的弧高占两端直线距离的比例，符号选择弯曲方向。旧稿仍用直线。
    bend: float | None = Field(default=None, ge=-0.4, le=0.4, allow_inf_nan=False)

    @model_validator(mode="after")
    def valid_pressure(self) -> Self:
        """每个笔迹点至多一份压力。旧稿和匀宽笔迹可省略。"""
        if self.pressures is not None and (
            self.kind != "pen" or len(self.points) != len(self.pressures)
        ):
            raise ValueError("压力须与笔迹采样点一一对应")
        return self

    @model_validator(mode="after")
    def valid_regions(self) -> Self:
        """跨行标注各行独立，与原句绑定，不能拖到另一个段落。"""
        if self.regions and (
            self.kind != "highlight"
            or not self.quote.strip()
            or any(x >= r or y >= b for x, y, r, b in self.regions)
        ):
            raise ValueError("逐行标注需要原句和有效行框")
        return self

    @model_validator(mode="after")
    def valid_mark(self) -> Self:
        """拒绝不可见的空标注、越界和异常形状。"""
        count = len(self.points)
        if self.kind in ("note", "label"):
            if count != 1 or not self.text.strip():
                raise ValueError("文字批注需要一个落点和正文")
        elif self.kind == "pen":
            if count < PAIR_SIZE:
                raise ValueError("至少留下两个采样点")
        elif count != PAIR_SIZE:
            raise ValueError("需要起点和终点")
        if self.kind not in ("pen", "note", "label"):
            a, b = self.points
            if a == b or (
                self.kind in ("box", "ellipse", "highlight") and (a[0] == b[0] or a[1] == b[1])
            ):
                raise ValueError("标记需要有可见的尺寸")
        return self


class Origin(Record):
    """原始出处只用于回看，改写后的文字不作为 PDF 原话引用。"""

    block_id: Key
    page: int = Field(ge=1)
    box: Box | None = None

    @model_validator(mode="after")
    def valid_box(self) -> Self:
        """来源范围必须有面积。"""
        if self.box and (self.box[0] >= self.box[2] or self.box[1] >= self.box[3]):
            raise ValueError("来源框没有可见面积")
        return self


class Paragraph(Record):
    """稳定标识与位置分离。公式保留 LaTeX，表格保留 Markdown。"""

    id: Key
    kind: ParagraphKind = "text"
    level: int = Field(default=1, ge=1, le=6)
    text: str = Field(default="", max_length=MAX_CHARS)
    origin: Origin | None = None


class Layout(Record):
    """字号按 pt，页边距和段后距按 mm，字符间距与首行缩进按 em。"""

    preset: Literal["thesis", "journal", "plain"] = "thesis"
    paper: Literal["A4", "Letter"] = "A4"
    font: Literal["serif", "sans", "kai"] = "serif"
    size: float = Field(default=12, ge=8, le=22)
    line_height: float = Field(default=1.618, ge=1, le=3)
    spacing: float = Field(default=0, ge=-0.04, le=0.3)
    paragraph_gap: float = Field(default=2, ge=0, le=15)
    indent: float = Field(default=2, ge=0, le=4)
    top: float = Field(default=25, ge=12, le=50)
    bottom: float = Field(default=25, ge=12, le=50)
    left: float = Field(default=28, ge=10, le=50)
    right: float = Field(default=24, ge=10, le=50)
    header: str = Field(default="", max_length=96)
    footer: str = Field(default="", max_length=96)
    numbering: bool = True
    heading_numbers: bool = False


def _unique(items: list[Annotation] | list[Paragraph]) -> None:
    if len({item.id for item in items}) != len(items):
        raise ValueError("同一文档内的标识不可重复")


class Notes(Record):
    """批注只记录独立图层。"""

    format: Literal[1] = 1
    kind: Literal["notes"] = "notes"
    items: list[Annotation] = Field(default_factory=list, max_length=MAX_NOTES)

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        """重复标识会让助手把内容改到另一个位置。"""
        _unique(self.items)
        pages: dict[str, int] = {}
        for item in self.items:
            if item.group_id and pages.setdefault(item.group_id, item.page) != item.page:
                raise ValueError("同一组标记需要在同一页")
        return self


class Draft(Record):
    """经过重排的论文稿，可独立导出和恢复。"""

    format: Literal[1] = 1
    kind: Literal["draft"] = "draft"
    blocks: list[Paragraph] = Field(min_length=1, max_length=MAX_PARAS)
    layout: Layout = Field(default_factory=Layout)

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        """重复标识会让助手把内容改到另一个位置。"""
        _unique(self.blocks)
        return self


type Content = Annotated[Notes | Draft, Field(discriminator="kind")]
CONTENT = TypeAdapter(Content)


class Version(Record):
    """写前必须带上读取时的版本号。"""

    version: int = Field(ge=1)


class Save(Version):
    """来自手动编辑的工作副本。"""

    content: Content


class HistoryItem(Version):
    """旧版本的轻量索引。"""

    changed_by: CreatedBy
    updated_at: str


class Snapshot(HistoryItem):
    """用户可见的完整工作副本，不含临时编辑权限。"""

    file_id: str
    source_revision: int
    source_hash: str
    page_count: int
    content: Content
    busy: bool = False


class SearchRequest(Version):
    """只有显式的 semantic 才会访问向量模型。"""

    query: str = Field(min_length=1, max_length=500)
    mode: Literal["auto", "literal", "keywords", "semantic"] = "auto"
