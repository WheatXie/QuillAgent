"""业务错误码：HTTP 状态码说传输层怎么错，code 说产品上是什么情况，前端按 code 决定怎么呈现"""

from enum import StrEnum


class ErrorCode(StrEnum):
    """前端会拿这些值做判断，改名等于改接口"""

    PROJECT_MISSING = "project_missing"
    PROJECT_EXISTS = "project_exists"
    DIR_MISSING = "dir_missing"
    DIR_EXISTS = "dir_exists"
    DIR_NOT_EMPTY = "dir_not_empty"
    FILE_MISSING = "file_missing"
    FILE_MISSING_ON_DISK = "file_missing_on_disk"
    FILE_NAME_TAKEN = "file_name_taken"
    FILE_NOT_PDF = "file_not_pdf"
    PARSE_BUSY = "parse_busy"
    PARSE_INCOMPLETE = "parse_incomplete"
    NOTHING_TO_RESTORE = "nothing_to_restore"
    SESSION_MISSING = "session_missing"
    SESSION_BUSY = "session_busy"
    MODEL_NOT_CONFIGURED = "model_not_configured"
    SETTINGS_INVALID = "settings_invalid"
    SETTINGS_UNREADABLE = "settings_unreadable"
    PROVIDER_BAD_REQUEST = "provider_bad_request"
    PROVIDER_UNREACHABLE = "provider_unreachable"
    PROVIDER_REJECTED = "provider_rejected"
    PROVIDER_TIMEOUT = "provider_timeout"


class ApiError(Exception):
    """带错误码的业务异常，由 main.py 的统一处理器转成 {code, detail} 响应"""

    def __init__(self, code: ErrorCode, status: int, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.status = status
        self.detail = detail
