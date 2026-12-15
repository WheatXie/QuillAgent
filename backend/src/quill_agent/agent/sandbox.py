"""受控 Python 执行沙箱：优先 Docker 六重隔离，离线/无容器环境自动降级受限子进程。

默认在 `python:3.13-slim` 容器内执行，落齐六道硬边界：断网、只读根文件系统与 32 MB
tmpfs、内存/CPU/进程数配额、零特权非 root、stdin 注入数据且不挂宿主机目录与密钥、
超时立刻 `docker kill` 强杀并按字节截断输出。
"""

import asyncio
import contextlib
import json
import math
import os
import signal
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

SandboxBackend = Literal["docker", "subprocess"]
SandboxMode = Literal["auto", "docker", "subprocess"]

DEFAULT_SANDBOX_IMAGE = "python:3.13-slim"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_OUTPUT_BYTES = 16 * 1024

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


async def _is_docker_ready(image: str = DEFAULT_SANDBOX_IMAGE) -> bool:
    """探测本机 Docker daemon 是否可达且已拉取目标沙箱镜像。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "image",
            "inspect",
            image,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        code = await asyncio.wait_for(proc.wait(), timeout=_DOCKER_PROBE_TIMEOUT)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return False
    return code == 0


async def _resolve_backend(mode: SandboxMode) -> SandboxBackend:
    """按参数与环境变量 QUILL_SANDBOX_MODE 确定实际执行的沙箱后端。"""
    requested = mode
    if requested == "auto":
        env_mode = os.environ.get("QUILL_SANDBOX_MODE", "").strip().lower()
        if env_mode == "docker":
            requested = "docker"
        elif env_mode == "subprocess":
            requested = "subprocess"
    if requested == "docker":
        return "docker"
    if requested == "subprocess":
        return "subprocess"
    return "docker" if await _is_docker_ready() else "subprocess"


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
    """立即对超时容器执行 docker kill，确保容器内进程彻底回收。"""
    try:
        killer = await asyncio.create_subprocess_exec(
            "docker",
            "kill",
            container_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(killer.wait(), timeout=_CLEANUP_TIMEOUT)
    except (OSError, TimeoutError):
        pass


async def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """向受限子进程所在进程组发送 SIGKILL，清理派生子进程。"""
    if proc.pid is not None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)


async def _collect_after_kill(
    proc: asyncio.subprocess.Process,
    stdout_task: asyncio.Task[tuple[bytes, bool]],
    stderr_task: asyncio.Task[tuple[bytes, bool]],
) -> tuple[bytes, bool, bytes, bool]:
    """强杀子进程后短暂回收管道残余输出并确保协程不泄漏。"""
    try:
        await asyncio.wait_for(proc.wait(), timeout=_CLEANUP_TIMEOUT)
    except TimeoutError:
        proc.kill()
        await proc.wait()
    try:
        out_res, err_res = await asyncio.wait_for(
            asyncio.gather(stdout_task, stderr_task),
            timeout=_CLEANUP_TIMEOUT,
        )
        return out_res[0], out_res[1], err_res[0], err_res[1]
    except TimeoutError:
        stdout_task.cancel()
        stderr_task.cancel()
        await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
        return b"", False, b"", False


async def _run_process(  # noqa: PLR0913 沙箱公共执行器参数独立且清晰
    proc: asyncio.subprocess.Process,
    payload: bytes,
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    backend: SandboxBackend,
    on_timeout: Callable[[], Awaitable[None]],
    started: float,
) -> SandboxResult:
    """驱动子进程读写、超时强杀与字节截断，统一组装 SandboxResult。"""
    stdout_task = asyncio.create_task(_read_stream_capped(proc.stdout, max_output_bytes))
    stderr_task = asyncio.create_task(_read_stream_capped(proc.stderr, max_output_bytes))
    await _feed_stdin(proc, payload)

    timed_out = False
    try:
        exit_code = await asyncio.wait_for(proc.wait(), timeout=timeout_seconds)
    except TimeoutError:
        timed_out = True
        await on_timeout()
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        exit_code = -1

    out_bytes, out_trunc, err_bytes, err_trunc = await _collect_after_kill(
        proc, stdout_task, stderr_task
    )
    if timed_out and proc.returncode is not None:
        exit_code = proc.returncode

    duration_ms = int((time.perf_counter() - started) * 1000)
    return SandboxResult(
        ok=(not timed_out and exit_code == 0),
        exit_code=int(exit_code),
        stdout=out_bytes.decode("utf-8", errors="replace"),
        stderr=err_bytes.decode("utf-8", errors="replace"),
        timed_out=timed_out,
        truncated=(out_trunc or err_trunc),
        backend=backend,
        duration_ms=duration_ms,
    )


def _docker_command(container_name: str) -> list[str]:
    """构造落齐六道硬边界的 docker run 命令行。"""
    return [
        "docker",
        "run",
        "--rm",
        "-i",
        "--name",
        container_name,
        "--network=none",
        "--read-only",
        "--tmpfs",
        "/tmp:size=32m",
        "--memory=256m",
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
        DEFAULT_SANDBOX_IMAGE,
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
    container_name = f"quill-sbx-{uuid4().hex[:12]}"
    payload = json.dumps({"code": code, "data": parsed_data}, ensure_ascii=False).encode("utf-8")
    proc = await asyncio.create_subprocess_exec(
        *_docker_command(container_name),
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
    backend = await _resolve_backend(mode)
    timeout = max(0.1, float(timeout_seconds))
    output_cap = max(0, int(max_output_bytes))

    parsed_data: object = None
    if data_json is not None and data_json.strip():
        try:
            parsed_data = json.loads(data_json)
        except json.JSONDecodeError as exc:
            return SandboxResult(
                ok=False,
                exit_code=2,
                stdout="",
                stderr=f"data_json 解析失败：{exc}",
                timed_out=False,
                truncated=False,
                backend=backend,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )

    if backend == "docker":
        return await _run_docker(
            code,
            parsed_data,
            timeout_seconds=timeout,
            max_output_bytes=output_cap,
            started=started,
        )
    return await _run_subprocess(
        code,
        parsed_data,
        timeout_seconds=timeout,
        max_output_bytes=output_cap,
        started=started,
    )
