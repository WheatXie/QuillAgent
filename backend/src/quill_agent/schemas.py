"""接口契约：请求体模型与响应结构。

前端 `frontend/src/api.ts` 与这里一一对应，改字段必须两边同时改。
响应用 TypedDict 描述，FastAPI 按它做运行期校验，字段漏了会当场报错。
"""

import re
from datetime import UTC, datetime
from typing import Annotated, Literal, NotRequired, Self, TypedDict, cast

from pydantic import AfterValidator, BaseModel, Field, TypeAdapter, field_validator, model_validator

from .db.models import Dir, File, Message, Project, Session
from .model_providers.settings import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    MAX_EMBEDDING_DIMENSIONS,
    MIN_EMBEDDING_DIMENSIONS,
    ModelSettings,
    RetrievalSettings,
)
from .retrieval.protocol import IndexSummary
from .studio.types import Box, Key, Record, StepSelection


class CreateProject(BaseModel):
    """新建项目的请求体。名字清洗后为空时记为「未命名」。"""

    name: str = ""


class RenameProject(BaseModel):
    """改项目名的请求体。"""

    name: str = ""


class CreateDir(BaseModel):
    """新建文件夹的请求体。文件夹只有一层，不收层级字段。"""

    name: str = ""


class RenameDir(BaseModel):
    """改文件夹名的请求体。"""

    name: str = ""


class PatchFile(BaseModel):
    """改名或换文件夹的请求体，两个字段都可选。

    注意：判断字段有没有出现过要看 `model_fields_set`，不能看值是否为 None。
    `dir_id: null` 表示挪到项目根，字段缺席表示不动。
    """

    name: str | None = None
    dir_id: str | None = None


ChatScope = Literal["file", "project"]
ChatMode = Literal["rag", "agent"]
AnswerEffort = Literal["fast", "balanced", "deep"]


class CreateTurn(BaseModel):
    """发一轮对话的请求体。空白内容不收。"""

    content: str = Field(min_length=1, max_length=8000)
    file_id: str | None = Field(default=None, max_length=32)
    scope: ChatScope | None = None
    mode: ChatMode | None = None

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        """只有空白字符的内容不算提问。"""
        if not value.strip():
            raise ValueError("内容为空")
        return value


_MAX_MODEL_ID = 200


class SaveModelSettings(BaseModel):
    """保存模型设置的请求体。

    api_key 缺席表示沿用旧 Key，但只在协议、主机、端口都没变时沿用；换主机要
    重新给 Key。传空串表示清掉 Key。
    """

    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=_MAX_MODEL_ID)
    api_key: str | None = None
    supports_vision: bool | None = Field(default=None, strict=True)


class TestModelSettings(BaseModel):
    """测试连接的请求体，字段都可选，缺的用已保存值。"""

    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class UpdateEmbeddingSettings(BaseModel):
    """保存向量模型设置的请求体片段。"""

    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = None
    dimensions: int = Field(
        default=DEFAULT_EMBEDDING_DIMENSIONS,
        ge=MIN_EMBEDDING_DIMENSIONS,
        le=MAX_EMBEDDING_DIMENSIONS,
    )


class UpdateRerankerSettings(BaseModel):
    """保存重排模型设置的请求体片段；enabled 为假时地址与模型可留空。"""

    enabled: bool = False
    base_url: str = Field(default="", max_length=2048)
    model: str = Field(default="", max_length=200)
    api_key: str | None = None


class UpdateRetrievalSettings(BaseModel):
    """保存检索模型设置的请求体。"""

    embedding: UpdateEmbeddingSettings
    reranker: UpdateRerankerSettings | None = None


class ProbeEmbeddingInput(BaseModel):
    """测试向量模型连通性的覆盖字段，缺省用已保存值。"""

    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    dimensions: int | None = Field(
        default=None,
        ge=MIN_EMBEDDING_DIMENSIONS,
        le=MAX_EMBEDDING_DIMENSIONS,
    )


class ProbeRerankerInput(BaseModel):
    """测试重排模型连通性的覆盖字段，缺省用已保存值。"""

    enabled: bool | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class ProbeRetrievalRequest(BaseModel):
    """测试检索模型连通性的请求体，字段全可选，缺的回落已保存值。"""

    embedding: ProbeEmbeddingInput | None = None
    reranker: ProbeRerankerInput | None = None


class ProjectOut(TypedDict):
    """项目的对外字段。"""

    id: str
    name: str
    path: str
    file_count: int
    created_at: str


class DirOut(TypedDict):
    """文件夹的对外字段。"""

    id: str
    name: str


class FileOut(TypedDict):
    """文件的对外字段。磁盘路径不出网。"""

    id: str
    name: str
    dir_id: str | None
    size_bytes: int
    status: str
    progress: int
    error: str
    engine: str
    parse_revision: int
    index_status: str
    created_at: str


class IndexFileOut(TypedDict):
    """单篇文献重建检索索引的响应结果。"""

    file_id: str
    parse_revision: int
    index_status: str
    strategy: str
    chunk_count: int
    parent_count: int
    embedded_count: int
    model_id: str


class TreeOut(TypedDict):
    """整棵树平铺，前端自己拼层级。"""

    dirs: list[DirOut]
    files: list[FileOut]


class OkOut(TypedDict):
    """只需要一个成功标记的响应。"""

    ok: bool


class HealthOut(TypedDict):
    """探活响应，带上数据目录便于排查配错的环境变量。"""

    ok: bool
    projects_dir: str


class MemorySettings(BaseModel):
    """研究 Agent 会话偏好，停用时保留用户写的约定但不带入下一轮。"""

    enabled: bool
    brief: str = Field(max_length=400)
    strategy: Literal["local", "model"] = "local"

    def stored(self) -> dict[str, object]:
        """默认策略保持旧版 JSON 形状。"""
        return {**self.model_dump(exclude_defaults=True), "brief": self.brief.strip()}


class MemoryOut(TypedDict):
    """会话记忆设置，SSE 和普通接口使用相同的 JSON 结构。"""

    enabled: bool
    brief: str
    strategy: NotRequired[Literal["local", "model"]]


def memory_out(row: Session) -> MemoryOut:
    """迁移前的会话默认开启历史，研究约定留空。"""
    return cast(MemoryOut, row.memory or {"enabled": True, "brief": ""})


TeamStatus = Literal["completed", "failed", "timeout", "unverified", "empty"]


class TeamLimits(TypedDict):
    """按轮或按分支的派发上限。输出 token 上限按单次请求计算。"""

    calls: int
    tools: int
    input_chars: int
    output_tokens: int
    seconds: float


class TeamMeter(TypedDict):
    """允许留空的模型用量和确定的本地派发计数。"""

    limits: TeamLimits
    calls: int
    tools: int
    input_chars: int
    tokens: int | None
    outputs: list[int | None]
    elapsed_ms: int
    stop: NotRequired[Literal["budget", "timeout"]]


TeamStrategy = Literal["single", "parallel", "dependent"]
TeamFallback = Literal["simple", "budget", "timeout", "steering", "unavailable", "stale"]


class BranchReport(TypedDict):
    """证据编号是主图重编的指针，不携带原句或模型输出。"""

    role: str
    status: TeamStatus
    depends_on: list[str]
    evidence_ids: list[int]
    meter: TeamMeter


class TeamReport(TypedDict):
    """协作核对回执，只保留各分支结果与总量。"""

    evidence_scout: TeamStatus
    claim_reviewer: TeamStatus
    registered: int
    calls: int
    tokens: int | None
    searches: int
    reads: int
    tool_errors: int
    strategy: NotRequired[TeamStrategy]
    fallback: NotRequired[TeamFallback]
    branches: NotRequired[list[BranchReport]]
    duplicates: NotRequired[int]
    conflicts: NotRequired[list[list[int]]]


class ResearchContext(TypedDict):
    """研究回合的使用记录。仅保存消息 ID 和用量，原文仍只在历史中存一份。"""

    enabled: bool
    used_brief: bool
    response_origin: NotRequired[Literal["local"]]
    file_revision: NotRequired[int]
    recent_ids: list[str]
    recalled_ids: list[str]
    history_chars: int
    compressed_count: int
    steps: int
    total_tokens: int | None
    team: NotRequired[TeamReport]
    turn_budget: NotRequired[TeamMeter]
    searches: NotRequired[int]
    reads: NotRequired[int]
    registered: NotRequired[int]
    tool_errors: NotRequired[int]
    selection: NotRequired[Literal["model", "fallback"]]
    selection_ms: NotRequired[int]
    selection_tokens: NotRequired[int]
    reading_marks: NotRequired[int]
    reading_chars: NotRequired[int]
    reading_truncated: NotRequired[bool]
    reading_stamp: NotRequired[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]]
    agreement_ids: NotRequired[list[str]]
    candidate_id: NotRequired[str]
    resumed_steps: NotRequired[int]
    skills: NotRequired[list[str]]
    skipped_skills: NotRequired[list[str]]


class SessionOut(TypedDict):
    """会话的对外字段。消息不在这里，单独按会话拉。"""

    id: str
    project_id: str
    title: str
    memory: MemoryOut
    created_at: str
    updated_at: str


_CREDENTIAL = re.compile(
    r"""(?i)\b(?:sk-[\w-]{6,}|bearer\s+\S+|(?:api[_-]?key|password|access_token|secret)["']?\s*[:=]\s*\S+)"""
)


def contains_credential(value: str) -> bool:
    """对仍需展示的引用短摘与审批预览，拦截常见凭据形态。"""
    return bool(_CREDENTIAL.search(value))


def public_model_id(value: str | None) -> str | None:
    """只允许已知供应商使用一层命名空间，避免把相对路径当作模型。"""
    if not value or len(value) > _MAX_MODEL_ID or ".." in value:
        return None
    provider, separator, slug = value.rpartition("/")
    if separator and provider not in {"openai", "google", "qwen", "mistralai"}:
        return None
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]*", slug):
        return None
    return None if contains_credential(provider) or contains_credential(slug) else value


def evidence_labels(values: list[object]) -> list[str]:
    """消息引用与实时工具进展只能关联本轮 E 编号。"""
    return [x for x in values if isinstance(x, str) and re.fullmatch(r"E[1-9][0-9]{0,5}", x)]


def _excerpt(value: str) -> str:
    return "" if contains_credential(value) else value[:160]


class MessageRef(TypedDict, total=False):
    """消息指向的一条来源。

    file 只记文件 id；evidence 记到块与可选精确行范围，locatable 为假表示模型给了
    本轮候选中不存在的编号，只留下编号本身，不造页码与片段。
    """

    kind: Literal["file", "evidence"]
    file_id: str
    parse_revision: int
    file_hash: str | None
    block_id: str
    page: int
    line_start: int | None
    line_end: int | None
    snippet: Annotated[str, AfterValidator(_excerpt)]
    locatable: bool
    evidence_ids: Annotated[list[str], AfterValidator(evidence_labels)]


message_refs = TypeAdapter(list[MessageRef])
research_receipt = TypeAdapter(ResearchContext | None)


class MessageOut(TypedDict):
    """一条消息的对外字段。refs 是这条消息指向的文件与文字块。"""

    id: str
    session_id: str
    role: str
    content: str
    refs: list[MessageRef]
    model_id: NotRequired[str]
    research_context: ResearchContext | None
    created_at: str


class TurnOut(TypedDict):
    """一轮成功后的完整回执，用户与助手两条消息都在。"""

    session: SessionOut
    user: MessageOut
    assistant: MessageOut


class PausedResearch(TypedDict):
    """只把继续研究需要的元数据交给 UI。"""

    id: str
    question: str
    file_id: str | None
    effort: AnswerEffort
    steps: int
    evidence: int
    resumable: bool
    limited: bool
    action_unconfirmed: NotRequired[bool]
    updated_at: str
    team: NotRequired[bool]


class ReaderSelection(Record):
    """单页临时选区。框使用 Studio 未旋转原页归一化坐标。"""

    page: int = Field(ge=1, strict=True)
    quote: str = Field(default="", max_length=600)
    box: Box | None = None

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        """文字或区域至少有一个有效。"""
        if not self.quote.strip() and self.box is None:
            raise ValueError("选区为空，请重新划选")
        if self.box and (self.box[0] >= self.box[2] or self.box[1] >= self.box[3]):
            raise ValueError("选区需要有效面积")
        return self


class VisualConsent(Record):
    """授权仅适用于同一请求的单个选框、PDF 原生旋转角和像素/点。"""

    allow_once: bool = Field(strict=True)
    rotation: int = Field(strict=True, ge=0, le=270, multiple_of=90)
    scale: float = Field(strict=True, ge=0.5, le=3)


class ReadingContext(Record):
    """客户端仅提交当前视口、瞬时选区与已选标识，批注内容由服务端解析。"""

    source_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    notes_version: int | None = Field(default=None, ge=1, strict=True)
    page: int | None = Field(default=None, ge=1, strict=True)
    selection: ReaderSelection | None = None
    visual: VisualConsent | None = None
    selected_ids: tuple[Key, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def validate_version(self) -> Self:
        """避免换稿后把同名标识当作旧批注。"""
        if (self.selection or self.selected_ids) and not self.source_hash:
            raise ValueError("请绑定选区对应的原件版本")
        if self.selected_ids and not self.notes_version:
            raise ValueError("请选择同一版本的批注")
        if (
            self.visual
            and self.visual.allow_once
            and (not self.selection or not self.selection.box or self.selection.page != self.page)
        ):
            raise ValueError("请在当前页框选要发送的单个区域")
        if len(set(self.selected_ids)) != len(self.selected_ids):
            raise ValueError("选择的批注重复")
        return self


class StreamTurn(CreateTurn):
    """流式回合的请求体：内容照旧，可以临时换一个模型。

    file_id 有值且 scope != "project" 时锁单篇；scope == "project" 时跨全项目检索；
    两者均为空时走普通聊天。mode == "agent" 且具备问答范围时走 6 节点研究 Agent。
    """

    model: str | None = None
    effort: AnswerEffort = "balanced"
    resume_id: str | None = Field(default=None, min_length=1, max_length=32)
    show_reasoning: bool = Field(default=False, deprecated=True)  # 兼容旧请求，不授予私有流权限
    team: bool = Field(default=False, strict=True)
    team_policy: Literal["dynamic"] | None = None

    active_file_id: str | None = Field(
        default=None, min_length=1, max_length=32, pattern=r"^[a-zA-Z0-9_.:-]+$"
    )
    reading_context: ReadingContext | None = None

    @model_validator(mode="after")
    def validate_reader(self) -> Self:
        """有选区时不能用检索范围猜测来源。"""
        if (
            self.reading_context
            and self.reading_context.visual
            and (self.resume_id or self.mode == "rag")
        ):
            raise ValueError("局部读图只适用于新研究回合")
        if self.reading_context and not self.active_file_id:
            raise ValueError("请指定活动文件")
        return self


class ApprovalDecision(StepSelection):
    """人工审批工具执行的裁决请求体。"""

    approved: bool = Field(strict=True)

    @model_validator(mode="after")
    def explicit_approval(self) -> Self:
        """拒绝不允许同时提交采纳项。"""
        if not self.approved and self.accepted_steps is not None:
            raise ValueError("拒绝时不能选择修订项")
        return self


class ApprovalDecisionOut(TypedDict):
    """人工审批裁决回执。"""

    ok: bool
    approval_id: str
    approved: bool


class ModelSettingsOut(TypedDict):
    """模型设置的读取结果。Key 不出网，只回是否已配置。"""

    base_url: str
    model: str
    has_api_key: bool
    supports_vision: bool


class ModelTestOut(TypedDict):
    """连接测试结果，latency_ms 是整条请求的墙钟耗时。"""

    ok: bool
    model: str
    latency_ms: int
    reply: str


class EmbeddingSettingsOut(TypedDict):
    """向量模型设置的对外字段，Key 只回是否已配置。"""

    base_url: str
    model: str
    dimensions: int
    has_api_key: bool
    configured: bool


class RerankerSettingsOut(TypedDict):
    """重排模型设置的对外字段，Key 只回是否已配置。"""

    enabled: bool
    base_url: str
    model: str
    has_api_key: bool
    configured: bool


class RetrievalSettingsOut(TypedDict):
    """检索模型设置的读取结果，密钥不出网。"""

    embedding: EmbeddingSettingsOut
    reranker: RerankerSettingsOut


class ProbeEmbeddingOut(TypedDict):
    """向量模型探针结果。"""

    ok: bool
    model: str
    dimensions: int
    latency_ms: int


class ProbeRerankerOut(TypedDict):
    """重排模型探针结果。"""

    ok: bool
    model: str
    result_count: int
    latency_ms: int


class ProbeRetrievalOut(TypedDict):
    """检索模型连通性测试结果，未开启重排时 reranker 为 None。"""

    ok: bool
    embedding: ProbeEmbeddingOut
    reranker: ProbeRerankerOut | None


def iso(moment: datetime) -> str:
    """库里的时间是不带时区的 UTC，出网前补上时区并截到秒。"""
    return moment.replace(tzinfo=UTC).isoformat(timespec="seconds")


def project_out(row: Project, file_count: int = 0) -> ProjectOut:
    """拼项目的对外字段。"""
    return {
        "id": row.id,
        "name": row.name,
        "path": row.path,
        "file_count": file_count,
        "created_at": iso(row.created_at),
    }


def dir_out(row: Dir) -> DirOut:
    """拼文件夹的对外字段。"""
    return {"id": row.id, "name": row.name}


def file_out(row: File) -> FileOut:
    """拼文件的对外字段。"""
    return {
        "id": row.id,
        "name": row.name,
        "dir_id": row.dir_id,
        "size_bytes": row.size_bytes,
        "status": row.status,
        "progress": row.progress,
        "error": row.error,
        "engine": row.parse_engine,
        "parse_revision": int(row.parse_revision if row.parse_revision is not None else 1),
        "index_status": row.index_status or "pending",
        "created_at": iso(row.created_at),
    }


def index_file_out(summary: IndexSummary, *, index_status: str) -> IndexFileOut:
    """拼单篇文献重建索引的响应字段。"""
    return {
        "file_id": summary.file_id,
        "parse_revision": summary.parse_revision,
        "index_status": index_status,
        "strategy": summary.strategy,
        "chunk_count": summary.chunk_count,
        "parent_count": summary.parent_count,
        "embedded_count": summary.embedded_count,
        "model_id": summary.model_id,
    }


def session_out(row: Session) -> SessionOut:
    """拼会话的对外字段。"""
    return {
        "id": row.id,
        "project_id": row.project_id,
        "title": row.title,
        "memory": memory_out(row),
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }


def message_out(row: Message) -> MessageOut:
    """拼消息的对外字段。"""
    message: MessageOut = {
        "id": row.id,
        "session_id": row.session_id,
        "role": row.role,
        "content": row.content,
        "refs": message_refs.validate_python(row.refs or [], strict=True),
        "research_context": research_receipt.validate_python(row.research_context, strict=True),
        "created_at": iso(row.created_at),
    }
    if row.role == "assistant" and (model_id := public_model_id(row.model_id)):
        message["model_id"] = model_id
    return message


def turn_out(session: Session, user: Message, assistant: Message) -> TurnOut:
    """拼一轮对话的回执。"""
    return {
        "session": session_out(session),
        "user": message_out(user),
        "assistant": message_out(assistant),
    }


def model_settings_out(current: ModelSettings) -> ModelSettingsOut:
    """拼模型设置的读取结果，Key 只折成布尔值。"""
    return {
        "base_url": current.base_url,
        "model": current.model,
        "has_api_key": bool(current.api_key),
        "supports_vision": current.supports_vision,
    }


def retrieval_settings_out(current: RetrievalSettings) -> RetrievalSettingsOut:
    """拼检索模型设置的读取结果，Key 只折成布尔值。"""
    return {
        "embedding": {
            "base_url": current.embedding.base_url,
            "model": current.embedding.model,
            "dimensions": current.embedding.dimensions,
            "has_api_key": bool(current.embedding.api_key),
            "configured": current.embedding.configured,
        },
        "reranker": {
            "enabled": current.reranker.enabled,
            "base_url": current.reranker.base_url,
            "model": current.reranker.model,
            "has_api_key": bool(current.reranker.api_key),
            "configured": current.reranker.configured,
        },
    }
