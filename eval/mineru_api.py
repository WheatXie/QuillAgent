"""MinerU 服务的任务制接口。

服务是 4.x 的任务制：先建任务拿上传地址，PUT 上传，轮询到终态，
再从 /v1/files/{file_id}/content 拿一个 zip。这里只用标准库，
评测脚本在哪个虚拟环境里都能跑。
"""

import io
import json
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

DEFAULT_BASE = "http://127.0.0.1:8010"

# 轮询间隔，服务端是秒级推进，2 秒足够密
POLL_INTERVAL = 2.0


class MinerUError(RuntimeError):
    """服务返回了失败状态或超时。"""


def _request(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    raw: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> tuple[int, dict[str, str], bytes]:
    """发一个请求，返回状态码、响应头和响应体。"""
    if not url.startswith("http"):
        url = DEFAULT_BASE + url
    data = (
        raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    )
    merged = {"Content-Type": "application/json"} if payload is not None else {}
    merged.update(headers or {})
    request = urllib.request.Request(url, data=data, method=method, headers=merged)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, dict(response.headers), response.read()


def health() -> dict[str, Any]:
    """服务健康状态，顺便确认版本。"""
    _, _, body = _request("GET", "/v1/health", timeout=10)
    return json.loads(body)


def parse_pdf(
    pdf_path: Path,
    *,
    tier: str = "basic",
    page_range: str = "",
    timeout: float = 900.0,
) -> tuple[bytes, int]:
    """跑一篇，返回 zip 字节与端到端墙钟毫秒。

    page_range 用服务端语法（`1-5,8`，1 基含端点），留空表示整篇。
    """
    started = time.perf_counter()

    status, _, body = _request(
        "POST",
        "/v1/tasks",
        payload={
            "tier": tier,
            "page_range": page_range,
            "files": [{"file_name": pdf_path.name, "bytes": pdf_path.stat().st_size}],
        },
    )
    if status not in (200, 201, 202):
        raise MinerUError(f"建任务失败 HTTP {status}: {body[:200]!r}")

    job = json.loads(body)
    task_id = job["task_id"]
    upload = job["files"][0]["upload"]
    if upload is None:
        raise MinerUError(f"任务 {task_id} 没有返回上传地址")

    status, _, body = _request(
        "PUT",
        upload["url"],
        raw=pdf_path.read_bytes(),
        headers=upload.get("headers") or {},
        timeout=300.0,
    )
    if status != 200:
        raise MinerUError(f"上传失败 HTTP {status}: {body[:200]!r}")

    file_id = json.loads(body)["file_id"]
    detail = _wait(task_id, timeout)
    parse_info = detail["files"][0].get("parse") or {}

    status, _, blob = _request("GET", f"/v1/files/{file_id}/content", timeout=300.0)
    if status != 200:
        raise MinerUError(f"取产物失败 HTTP {status}")

    wall_ms = int((time.perf_counter() - started) * 1000)
    # 服务端自己记的解析耗时更干净，缺就退回墙钟
    return blob, int(parse_info.get("duration_ms") or wall_ms)


def _wait(task_id: str, timeout: float) -> dict[str, Any]:
    """轮询到终态。失败状态直接抛，把服务端的错误原文带出来。"""
    started = time.perf_counter()
    while True:
        _, _, body = _request("GET", f"/v1/tasks/{task_id}", timeout=30.0)
        detail = json.loads(body)
        status = detail["status"]
        if status == "completed":
            return detail
        if status in ("failed", "canceled"):
            raise MinerUError(f"任务 {task_id} 状态 {status}: {detail.get('error')}")
        if time.perf_counter() - started > timeout:
            raise MinerUError(f"任务 {task_id} 超过 {timeout:.0f} 秒未完成，停在 {status}")
        time.sleep(POLL_INTERVAL)


def unpack(blob: bytes, out_dir: Path) -> dict[str, Path]:
    """把 zip 解到目录，返回文件名到路径的映射。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(_as_stream(blob)) as archive:
        archive.extractall(out_dir)
        return {name: out_dir / name for name in archive.namelist() if not name.endswith("/")}


def _as_stream(blob: bytes):
    """zipfile 要一个 file-like。"""
    return io.BytesIO(blob)
