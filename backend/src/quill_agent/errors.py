"""业务错误码：前三位沿用 HTTP 状态码，后两位是同一状态码下的序号，前端按码决定怎么呈现"""

from enum import IntEnum


class ErrorCode(IntEnum):
    """数值即接口：改号等于改契约，新增只能往后加"""

    # 400 请求本身有问题
    SETTINGS_INVALID = 40001
    PROVIDER_BAD_REQUEST = 40002
    FILE_NOT_PDF = 40003
    LAYER_INVALID = 40004
    MARKDOWN_INVALID = 40005
    FILE_EXTENSION_CHANGED = 40006
    EXPERIMENT_INVALID = 40007

    MARKDOWN_TOO_LARGE = 41301

    # 404 找不到
    PROJECT_MISSING = 40401
    DIR_MISSING = 40402
    FILE_MISSING = 40403
    FILE_MISSING_ON_DISK = 40404
    SESSION_MISSING = 40405
    NOTHING_TO_RESTORE = 40406
    APPROVAL_MISSING = 40407
    LAYER_MISSING = 40408
    RUN_MISSING = 40409
    EXPERIMENT_MISSING = 40410

    # 409 当前状态不允许
    PROJECT_EXISTS = 40901
    DIR_EXISTS = 40902
    DIR_NOT_EMPTY = 40903
    FILE_NAME_TAKEN = 40904
    PARSE_BUSY = 40905
    PARSE_INCOMPLETE = 40906
    SESSION_BUSY = 40907
    APPROVAL_RESOLVED = 40908
    INDEX_BUSY = 40909
    INDEX_SUPERSEDED = 40910
    RESUME_EXPIRED = 40911
    LAYER_CONFLICT = 40912
    LAYER_BUSY = 40913
    LAYER_CHANGED = 40914
    SKILLS_CONFLICT = 40915
    PROPOSAL_EXPIRED = 40916
    EXPERIMENT_CONFLICT = 40917
    EXPERIMENT_STALE = 40918
    EXPERIMENT_LIMIT = 40919
    STEERING_CLOSED = 40941
    STEERING_CONFLICT = 40942
    STEERING_LIMIT = 40943
    STREAM_LIMIT = 40944
    RUN_SETTLING = 40945
    CONTEXT_LOST = 40946
    CONTEXT_FULL = 40947
    MEMORY_CONFLICT = 40948
    MEMORY_DISABLED = 40949
    PARSE_JOB_CLOSED = 40950
    STEERING_GAP = 40951
    ARXIV_CONSENT = 40955
    ARXIV_UNAVAILABLE = 40956
    ARXIV_LIMIT = 40957
    ARXIV_TIMEOUT = 40958
    ARXIV_EXPIRED = 40959

    MCP_DISABLED = 40965
    MCP_EXPIRED = 40966
    MCP_INVALID = 40967
    MCP_UNAVAILABLE = 40968
    MCP_LIMIT = 40969
    REVIEW_SELECTION = 40970

    # 412 前置条件没配好
    MODEL_NOT_CONFIGURED = 41201
    EXPERIMENT_OFFLINE = 41202

    # 5xx 服务端或上游
    SETTINGS_UNREADABLE = 50001
    PROVIDER_REJECTED = 50201
    PROVIDER_UNREACHABLE = 50202
    STEERING_UNAVAILABLE = 50341
    PROVIDER_TIMEOUT = 50401

    @property
    def status(self) -> int:
        """HTTP 状态码就是错误码的前三位"""
        return int(self) // 100


MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.SETTINGS_INVALID: "模型设置不合法",
    ErrorCode.PROVIDER_BAD_REQUEST: "模型服务不接受这个请求",
    ErrorCode.LAYER_MISSING: "找不到这份稿件或历史版本",
    ErrorCode.LAYER_INVALID: "内容格式不匹配",
    ErrorCode.LAYER_CONFLICT: "其他窗口已改动，请先保留本地改动再载入新版本",
    ErrorCode.REVIEW_SELECTION: "请按预演编号重新选择，同组修订需要一起采纳",
    ErrorCode.PROPOSAL_EXPIRED: "这次提议已停止或过期，请重新发起",
    ErrorCode.LAYER_BUSY: "助手正在操作这篇文献，请稍后再试",
    ErrorCode.SKILLS_CONFLICT: "指引已在别处更改，请先保留修改并重新载入",
    ErrorCode.LAYER_CHANGED: "原文件发生变化，已暂停在旧版本上的操作",
    ErrorCode.FILE_NOT_PDF: "请选择 PDF 或 Markdown（.md）文件",
    ErrorCode.MARKDOWN_INVALID: "请上传非空的 UTF-8 Markdown 文本",
    ErrorCode.FILE_EXTENSION_CHANGED: "改名时请保留文件扩展名",
    ErrorCode.MARKDOWN_TOO_LARGE: "Markdown 文件过大，请拆分后导入",
    ErrorCode.EXPERIMENT_INVALID: "请检查实验方案",
    ErrorCode.EXPERIMENT_MISSING: "找不到这份实验记录",
    ErrorCode.EXPERIMENT_CONFLICT: "实验状态已变化，请刷新记录",
    ErrorCode.EXPERIMENT_STALE: "原文已改变，请重新选择依据并审阅方案",
    ErrorCode.EXPERIMENT_LIMIT: "实验记录已满，请先导出并删除不再需要的记录",
    ErrorCode.STEERING_CLOSED: "本轮已无法接收追加指令，请保留文字",
    ErrorCode.STEERING_CONFLICT: "追加指令的标识、序号或排序方式冲突，请保留文字",
    ErrorCode.STEERING_GAP: "追加指令缺少前序，本轮已停止。待处理指令均未采用，请核对记录。",
    ErrorCode.STEERING_LIMIT: "本轮追加指令已达上限，请保留文字",
    ErrorCode.STREAM_LIMIT: "可续接的运行或订阅过多，请稍后重试",
    ErrorCode.RUN_SETTLING: "回答正在提交，请等待最终结果",
    ErrorCode.CONTEXT_LOST: "工具记录或原文定位已失效，无法核对证据。请检查文献版本并重新发起研究。",
    ErrorCode.CONTEXT_FULL: "保留研究要求、数值和来源后仍超出上下文预算。请缩小文献范围或拆分问题。",
    ErrorCode.EXPERIMENT_OFFLINE: "离线容器未就绪，请检查 Docker 和本地镜像",
    ErrorCode.MEMORY_CONFLICT: "约定或来源已变化，请重新载入后审阅",
    ErrorCode.PARSE_JOB_CLOSED: "解析任务状态已改变，请刷新后重试",
    ErrorCode.MEMORY_DISABLED: "记忆已关闭，无法新增或确认项目约定",
    ErrorCode.ARXIV_CONSENT: "请先确认本次检索或单条导入",
    ErrorCode.ARXIV_UNAVAILABLE: "arXiv 暂不可用，可继续使用本地资料",
    ErrorCode.ARXIV_LIMIT: "arXiv 请求过于频繁，请稍后再试",
    ErrorCode.ARXIV_TIMEOUT: "arXiv 检索超时，可继续使用本地资料",
    ErrorCode.ARXIV_EXPIRED: "候选已失效，请重新检索并确认",
    ErrorCode.MCP_DISABLED: "本机未启用此工具或未授权发现",
    ErrorCode.MCP_EXPIRED: "授权已失效或工具已变更，请重新发现并核对",
    ErrorCode.MCP_INVALID: "请核对工具名称和参数",
    ErrorCode.MCP_UNAVAILABLE: "本机外部服务不可用或协议不兼容，请先核对调用状态",
    ErrorCode.MCP_LIMIT: "外部服务超时或已达限额，请先核对调用状态",
    ErrorCode.PROJECT_MISSING: "项目不存在",
    ErrorCode.DIR_MISSING: "文件夹不存在",
    ErrorCode.FILE_MISSING: "文件不存在",
    ErrorCode.FILE_MISSING_ON_DISK: "文件在磁盘上已缺失",
    ErrorCode.SESSION_MISSING: "会话不存在",
    ErrorCode.NOTHING_TO_RESTORE: "没有可撤回的删除",
    ErrorCode.APPROVAL_MISSING: "审批请求不存在或已失效",
    ErrorCode.RUN_MISSING: "运行记录不存在或已清除",
    ErrorCode.PROJECT_EXISTS: "项目已存在",
    ErrorCode.DIR_EXISTS: "文件夹已存在",
    ErrorCode.DIR_NOT_EMPTY: "文件夹里还有内容",
    ErrorCode.FILE_NAME_TAKEN: "文件名重复",
    ErrorCode.PARSE_BUSY: "这份文件正在解析",
    ErrorCode.PARSE_INCOMPLETE: "解析还没完成",
    ErrorCode.RESUME_EXPIRED: "进度已使用或研究范围发生变化，请回到会话重新发起研究",
    ErrorCode.SESSION_BUSY: "上一轮还在生成",
    ErrorCode.APPROVAL_RESOLVED: "该审批请求已处理",
    ErrorCode.INDEX_BUSY: "这份文件正在建立检索索引",
    ErrorCode.INDEX_SUPERSEDED: "文献已更新或移除，已放弃旧版索引",
    ErrorCode.MODEL_NOT_CONFIGURED: "还没配置模型",
    ErrorCode.SETTINGS_UNREADABLE: "模型设置读不出来",
    ErrorCode.PROVIDER_REJECTED: "模型服务拒绝了这次请求",
    ErrorCode.PROVIDER_UNREACHABLE: "连不上模型服务",
    ErrorCode.STEERING_UNAVAILABLE: "追加指令暂时无法保存，请保留文字",
    ErrorCode.PROVIDER_TIMEOUT: "模型服务超时",
}


class ApiError(Exception):
    """带错误码的业务异常，由 main.py 的统一处理器转成 {code, message, detail}"""

    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        super().__init__(MESSAGES[code])
        self.code = code
        self.detail = detail

    @property
    def status(self) -> int:
        """响应状态码取错误码前三位，两边不会说岔"""
        return self.code.status

    @property
    def message(self) -> str:
        """码对应的标准说法，各处的 detail 只补这一条具体在哪儿出的问题"""
        return MESSAGES[self.code]


class ToolCallError(ApiError):
    """公开的独立工具失败回执，不传递上游异常和原始详情。"""

    def __init__(self, code: ErrorCode, run_id: str, duration_ms: int) -> None:
        super().__init__(code)
        self.run_id = run_id
        self.duration_ms = duration_ms
