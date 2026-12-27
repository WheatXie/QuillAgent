"""受控 Python 计算。应用只运行本地 Docker 镜像，不回退到宿主机。

显式的 subprocess 仅供离线开发测试。它限制进程资源，不提供文件与网络隔离。
"""

import asyncio
import contextlib
import json
import math
import os
import re
import signal
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore
from typing import Literal
from uuid import uuid4

SandboxBackend = Literal["docker", "subprocess"]
SandboxMode = Literal["auto", "docker", "subprocess"]

DEFAULT_SANDBOX_IMAGE = "python:3.13-slim"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_OUTPUT_BYTES = 16 * 1024
MAX_CODE_BYTES = 32 * 1024
MAX_DATA_BYTES = 256 * 1024
MAX_TIMEOUT_SECONDS = 30.0
# 复现实验和研究工具共享预算。拒绝过载，让调用方知道本次没有执行。
_ACTIVE = BoundedSemaphore(2)

_DOCKER_PROBE_TIMEOUT = 3.0
_CLEANUP_TIMEOUT = 3.0
_READ_CHUNK_BYTES = 4096
_SUBPROCESS_FSIZE_BYTES = 32 * 1024 * 1024
_SUBPROCESS_NOFILE = 64

_DOCKER_RUNNER = (
    "import json, sys\n"
    "_payload = json.loads(sys.stdin.read())\n"
    "_ns = {'__name__': '__main__', 'DATA': _payload.get('data')}\n"
    "exec(compile(_payload['code'], '<sandbox>', 'exec'), _ns, _ns)\n"
)

_SUBPROCESS_RUNNER = (
    "import json, resource, sys\n"
    "_payload = json.loads(sys.stdin.read())\n"
    "def _cap(res, val):\n"
    "    _soft, _hard = resource.getrlimit(res)\n"
    "    _h = val if _hard == resource.RLIM_INFINITY else min(val, _hard)\n"
    "    resource.setrlimit(res, (min(val, _h), _h))\n"
    "_cap(resource.RLIMIT_CPU, int(_payload['cpu_limit']))\n"
    "_cap(resource.RLIMIT_FSIZE, int(_payload['fsize_limit']))\n"
    "_cap(resource.RLIMIT_NOFILE, int(_payload['nofile_limit']))\n"
    "_ns = {'__name__': '__main__', 'DATA': _payload.get('data')}\n"
    "exec(compile(_payload['code'], '<sandbox>', 'exec'), _ns, _ns)\n"
)


@dataclass(frozen=True, slots=True)
class SandboxResult:
    """单次沙箱执行的结构化结果。"""

    ok: bool
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    truncated: bool
    backend: SandboxBackend
    duration_ms: int
    error: str | None = None
    image_id: str | None = None


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), timeout=_CLEANUP_TIMEOUT)


async def _docker_info(*args: str) -> str | None:
    """只用于返回信息很短的探测与回收命令。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
    except OSError:
        return None
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), timeout=_DOCKER_PROBE_TIMEOUT)
    except TimeoutError:
        await _terminate(proc)
        return None
    except asyncio.CancelledError:
        await _terminate(proc)
        raise
    return data.decode("utf-8", "replace").strip() if proc.returncode == 0 else None


async def _image_id() -> str | None:
    """固定这次实际要用的本地镜像，标签后续变动不影响本次运行。"""
    identity = await _docker_info("image", "inspect", "--format", "{{.Id}}", DEFAULT_SANDBOX_IMAGE)
    return identity if identity and re.fullmatch(r"sha256:[a-f0-9]{64}", identity) else None


async def sandbox_ready() -> bool:
    """只检查本地镜像，不下载、不执行任何用户代码。"""
    return await _image_id() is not None


def _resolve_backend(mode: SandboxMode) -> SandboxBackend:
    """兼容离线脚本的显式选择。应用从不使用 auto 调起模型代码。"""
    test_mode = (
        mode == "auto" and os.environ.get("QUILL_SANDBOX_MODE", "").strip().lower() == "subprocess"
    )
    return "subprocess" if mode == "subprocess" or test_mode else "docker"


async def _read_stream_capped(
    stream: asyncio.StreamReader | None,
    limit: int,
) -> tuple[bytes, bool]:
    """按字节上限读取子进程输出流，超限后排空剩余字节以防管道阻塞。"""
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    kept = 0
    truncated = False
    while True:
        chunk = await stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        if kept < limit:
            take = limit - kept
            chunks.append(chunk[:take])
            kept += min(len(chunk), take)
            if len(chunk) > take:
                truncated = True
        else:
            truncated = True
    return b"".join(chunks), truncated


async def _feed_stdin(proc: asyncio.subprocess.Process, payload: bytes) -> None:
    """向子进程写入 JSON 载荷后立即关闭 stdin，忽略提前退出引发的断管。"""
    if proc.stdin is None:
        return
    try:
        proc.stdin.write(payload)
        await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        proc.stdin.close()


async def _kill_docker_container(container_name: str) -> None:
    """由应用生成的唯一名字。清理范围不包含其他任务的容器。"""
    await _docker_info("rm", "--force", container_name)


async def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """向受限子进程所在进程组发送 SIGKILL，清理派生子进程。"""
    if proc.pid is not None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)


def _decode(value: bytes, cap: int) -> str:
    # 中途截断多字节字符时，不能让替换字符重新超出上限。
    text = value.decode("utf-8", errors="replace")
    return text.encode("utf-8")[:cap].decode("utf-8", errors="ignore")


async def _stop_job(
    proc: asyncio.subprocess.Process, backend: SandboxBackend, stop: Callable[[], Awaitable[None]]
) -> None:
    # 先停 docker run 客户端，再按本次名称回收。测试用子进程还需清理整个进程组。
    if backend == "docker":
        await _terminate(proc)
    await stop()
    await _terminate(proc)


async def _run_process(  # noqa: PLR0913 沙箱公共执行器参数独立且清晰
    proc: asyncio.subprocess.Process,
    payload: bytes,
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    backend: SandboxBackend,
    on_timeout: Callable[[], Awaitable[None]],
    started: float,
    image_id: str | None = None,
) -> SandboxResult:
    """驱动子进程读写、超时强杀与字节截断，统一组装 SandboxResult。"""
    readers = tuple(
        asyncio.create_task(_read_stream_capped(stream, max_output_bytes))
        for stream in (proc.stdout, proc.stderr)
    )
    timed_out = False
    try:
        try:
            async with asyncio.timeout(timeout_seconds):
                # 向刚启动的容器写入数据的时间也要计入。
                await _feed_stdin(proc, payload)
                exit_code = await proc.wait()
        except TimeoutError:
            timed_out = True
            await _stop_job(proc, backend, on_timeout)
            exit_code = proc.returncode if proc.returncode is not None else -1
        (out_bytes, out_trunc), (err_bytes, err_trunc) = await asyncio.wait_for(
            asyncio.gather(*readers), _CLEANUP_TIMEOUT
        )
    except (asyncio.CancelledError, OSError, TimeoutError):
        await asyncio.shield(_stop_job(proc, backend, on_timeout))
        raise
    finally:
        for reader in readers:
            if not reader.done():
                reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)

    duration_ms = int((time.perf_counter() - started) * 1000)
    return SandboxResult(
        ok=(not timed_out and exit_code == 0),
        exit_code=int(exit_code),
        stdout=_decode(out_bytes, max_output_bytes),
        stderr=_decode(err_bytes, max_output_bytes),
        timed_out=timed_out,
        truncated=(out_trunc or err_trunc),
        backend=backend,
        duration_ms=duration_ms,
        image_id=image_id,
        error="timeout" if timed_out else ("execution_failed" if exit_code else None),
    )


def _docker_command(container_name: str, image_id: str) -> list[str]:
    """构造落齐六道硬边界的 docker run 命令行。"""
    return [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--log-driver=none",
        "-i",
        "--name",
        container_name,
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp:size=32m,nosuid,nodev,noexec",
        "--memory=256m",
        "--memory-swap=256m",
        "--cpus=0.5",
        "--pids-limit=64",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        "65534:65534",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "HOME=/tmp",
        "-e",
        "TMPDIR=/tmp",
        image_id,
        # 主服务意外退出，容器内还有独立于事件循环的最终截止时间。
        "timeout",
        "-s",
        "KILL",
        f"{int(MAX_TIMEOUT_SECONDS) + 2}s",
        "python",
        "-I",
        "-c",
        _DOCKER_RUNNER,
    ]


async def _run_docker(
    code: str,
    parsed_data: object,
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    started: float,
) -> SandboxResult:
    """在六重隔离 Docker 容器中执行用户代码。"""
    image_id = await _image_id()
    if not image_id:
        return _rejected(
            "docker",
            started,
            "sandbox_unavailable",
            "请启动 Docker，确认本地已有 python:3.13-slim 镜像。未执行代码。",
        )
    container_name = f"quill-sbx-{uuid4().hex[:12]}"
    payload = json.dumps({"code": code, "data": parsed_data}, ensure_ascii=False).encode("utf-8")
    proc = await asyncio.create_subprocess_exec(
        *_docker_command(container_name, image_id),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    return await _run_process(
        proc,
        payload,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
        backend="docker",
        image_id=image_id,
        on_timeout=lambda: _kill_docker_container(container_name),
        started=started,
    )


async def _run_subprocess(
    code: str,
    parsed_data: object,
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    started: float,
) -> SandboxResult:
    """在剥离环境与施加 RLIMIT 的临时目录子进程中执行用户代码。"""
    cpu_limit = max(1, math.ceil(timeout_seconds) + 1)
    payload = json.dumps(
        {
            "code": code,
            "data": parsed_data,
            "cpu_limit": cpu_limit,
            "fsize_limit": _SUBPROCESS_FSIZE_BYTES,
            "nofile_limit": _SUBPROCESS_NOFILE,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    with tempfile.TemporaryDirectory(prefix="quill-sbx-") as tmp_dir:
        tmp_path = str(await asyncio.to_thread(Path(tmp_dir).resolve))
        clean_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": tmp_path,
            "TMPDIR": tmp_path,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            _SUBPROCESS_RUNNER,
            cwd=tmp_path,
            env=clean_env,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return await _run_process(
            proc,
            payload,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            backend="subprocess",
            on_timeout=lambda: _kill_process_group(proc),
            started=started,
        )


def _rejected(backend: SandboxBackend, started: float, error: str, message: str) -> SandboxResult:
    return SandboxResult(
        ok=False,
        exit_code=-1,
        stdout="",
        stderr=message,
        timed_out=False,
        truncated=False,
        backend=backend,
        duration_ms=int((time.perf_counter() - started) * 1000),
        error=error,
    )


def _read_data(code: str, data_json: str | None) -> object:
    if not code.strip() or len(code.encode()) > MAX_CODE_BYTES:
        raise ValueError("请提供不超过 32 KiB 的 Python 代码")
    if not data_json:
        return None
    if len(data_json.encode()) > MAX_DATA_BYTES:
        raise ValueError("输入数据不得超过 256 KiB")
    if not data_json.strip():
        return None
    try:
        data = json.loads(data_json)
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
    except (ValueError, RecursionError) as exc:
        raise ValueError("data_json 解析失败，请使用有效 JSON 与有限数值") from exc
    return data


async def run_python_sandbox(
    code: str,
    *,
    data_json: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
    mode: SandboxMode = "auto",
) -> SandboxResult:
    """在隔离沙箱中执行一段 Python 代码，可选通过 DATA 注入 JSON 数据。"""
    started = time.perf_counter()
    backend = _resolve_backend(mode)
    timeout = min(MAX_TIMEOUT_SECONDS, max(0.1, float(timeout_seconds)))
    output_cap = min(MAX_OUTPUT_BYTES, max(0, int(max_output_bytes)))
    try:
        data = _read_data(code, data_json)
    except ValueError as exc:
        return _rejected(backend, started, "invalid_input", str(exc))
    if not _ACTIVE.acquire(blocking=False):
        return _rejected(backend, started, "sandbox_busy", "当前已有两项计算，请等待完成后再试。")
    try:
        run = _run_docker if backend == "docker" else _run_subprocess
        return await run(
            code, data, timeout_seconds=timeout, max_output_bytes=output_cap, started=started
        )
    except (OSError, TimeoutError):
        return _rejected(backend, started, "sandbox_unavailable", "计算环境不可用，未取得结果。")
    finally:
        _ACTIVE.release()
