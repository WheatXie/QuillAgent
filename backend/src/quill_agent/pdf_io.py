"""PyMuPDF 不能在多个线程上同时操作。解析和导出共用这个很小的临界区。"""

from collections.abc import Callable
from functools import wraps
from hashlib import file_digest
from pathlib import Path
from threading import RLock

from quill_agent.errors import ApiError, ErrorCode

_LOCK = RLock()


def serial_pdf[**P, R](job: Callable[P, R]) -> Callable[P, R]:
    """同步处理 PDF，在工作线程里使用。锁内不触发模型请求或数据库写入。"""

    @wraps(job)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        with _LOCK:
            return job(*args, **kwargs)

    return run


def verified_hash(path: Path, expected: str) -> str:
    """旧文件在初次建立编辑副本时补登记；不会覆盖已经存在的原件指纹。"""
    try:
        with path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise ApiError(ErrorCode.FILE_MISSING_ON_DISK) from exc
    if expected and digest != expected:
        raise ApiError(ErrorCode.LAYER_CHANGED, "请恢复原 PDF，或将新文件单独导入")
    return digest
