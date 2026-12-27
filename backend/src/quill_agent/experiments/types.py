"""实验方案、引用与运行报告的输入输出契约。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

type State = Literal[
    "review",
    "missing",
    "running",
    "passed",
    "mismatch",
    "invalid",
    "failed",
    "timeout",
    "cancelled",
    "interrupted",
]
type Scope = Literal["recalculate", "sample"]
type Number = Annotated[float, Field(ge=-1e100, le=1e100)]
MAX_CODE = 32 * 1024
MAX_DATA = 256 * 1024
MAX_LOG = 16 * 1024
TIMEOUT = 30
MAX_RECORDS = 20
LIMIT_NOTE = (
    "符合判据仅表示代码输出落在预设误差内，仍需核对样本来源和计算方法。"
    "本次只核对指定指标或小样本，无法据此认定完整训练、整篇论文或其他环境的结果得到复现。"
)


class Strict(BaseModel):
    """只接受明确声明的字段，防止模型或客户端覆盖执行状态。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, frozen=True)


class Source(Strict):
    """必须在指定版本的同一个块里找到用户选定的连续原文。"""

    revision: int = Field(ge=1)
    block_id: str = Field(min_length=1, max_length=128)
    quote: str = Field(min_length=1, max_length=4000)


class Evidence(Source):
    """原文路径、指纹和位置由服务器核验后填入。"""

    file_id: str
    file_name: str
    file_hash: str
    location: str
    section: str
    engine: str


class Plan(Strict):
    """输入和参数用 JSON 原稿保存，批准后交给沙箱的变量只有 DATA。"""

    scope: Scope = "recalculate"
    claim: str = Field(min_length=1, max_length=600)
    metric: str = Field(default="value", pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
    unit: str = Field(default="", max_length=32)
    expected: Number | None = None
    tolerance: float = Field(default=0.01, ge=0, le=1e100)
    seed: int = Field(default=42, ge=0, le=4_294_967_295)
    params_json: str = Field(default="{}", max_length=8192)
    input_json: str = Field(default="", max_length=MAX_DATA)
    code: str = Field(default="", max_length=MAX_CODE)
    missing: str = Field(default="", max_length=800)


class Submission(Strict):
    """保存一个新版本。基于模型草案修改时引用同篇文献的原记录。"""

    source: Source
    plan: Plan
    base_id: str | None = Field(default=None, max_length=32)


class Suggestion(Strict):
    """模型仅接收主动选定的原文与目标，无法调用任何工具。"""

    source: Source
    claim: str = Field(default="", max_length=600)


class Approval(Strict):
    """只有本次显示的完整方案指纹和明确批准才启动容器。"""

    approved: StrictBool
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class Snapshot(Strict):
    """执行前冻结的全部证据、代码、数据与判据。"""

    source: Evidence
    plan: Plan
    model: str | None = None
    base_id: str | None = None
    image: str
    timeout_seconds: int = TIMEOUT
    limit_note: str = LIMIT_NOTE


class Result(Strict):
    """原始输出、执行环境、独立判定和缺口说明。"""

    reason: str
    measured: Number | None = None
    difference: float | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    image_id: str | None = None
    backend: str | None = None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    error: str | None = None


class Progress(Strict):
    """轮询只关心状态，结束后再获取结果和全部实验输入。"""

    state: State


class Summary(Strict):
    """历史列表只传摘要，避免把多次实验的完整输入一起下载。"""

    id: str
    state: State
    claim: str
    revision: int
    stale: bool
    created_at: str
    updated_at: str


class Record(Summary):
    """可下载的完整实验记录，不依赖在线模型或原文件重建代码与参数。"""

    fingerprint: str
    approved_at: str | None
    snapshot: Snapshot
    result: Result | None


class Overview(Strict):
    """单篇实验入口返回当前容量和本地容器可用性。"""

    ready: bool
    image: str
    limit: int
    items: list[Summary]
