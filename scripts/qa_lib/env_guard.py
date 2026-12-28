"""隔离运行环境构造：临时库、临时数据目录、禁用 dotenv 与一次性 PG 检测。"""

from __future__ import annotations

import os
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from qa_lib.catalog import DEFAULT_SANDBOX_IMAGE, LOCAL_CORPUS_PDFS, REPO_ROOT

# 统一清除宿主机模型/在线服务环境变量，避免测试意外触达外部 API
STRIPPED_ENV_KEYS: tuple[str, ...] = (
    "QUILL_DATABASE_URL",
    "QUILL_DATA_DIR",
    "QUILL_PROJECTS_DIR",
    "QUILL_PARSER_URL",
    "QUILL_TEST_PG_URL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "DEEPSEEK_API_KEY",
    "SILICONFLOW_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
)

SITECUSTOMIZE_SOURCE = '''"""QA 隔离钩子：当 QUILL_QA_NO_DOTENV=1 时屏蔽 dotenv.load_dotenv。"""

from __future__ import annotations

import os

if os.environ.get("QUILL_QA_NO_DOTENV") == "1":
    try:
        import dotenv

        def _blocked_load_dotenv(*_args: object, **_kwargs: object) -> bool:
            return False

        dotenv.load_dotenv = _blocked_load_dotenv  # type: ignore[assignment]
    except ImportError:
        pass
'''


@dataclass(frozen=True)
class PgCheckResult:
    """显式传入一次性 PostgreSQL 测试库的检查结果。"""

    requested: bool
    usable: bool
    status: str
    reason: str
    sanitized_url: str | None = None


def sanitize_db_url(url: str) -> str:
    """遮蔽连接串中的密码，避免写入报告或日志。"""
    parsed = urlparse(url)
    if not parsed.password:
        return url
    host_part = parsed.hostname or ""
    if parsed.port:
        host_part = f"{host_part}:{parsed.port}"
    user_part = f"{parsed.username}:***@" if parsed.username else ""
    return f"{parsed.scheme}://{user_part}{host_part}{parsed.path}"


def check_pg_url(pg_url: str | None, timeout_seconds: float = 1.5) -> PgCheckResult:
    """校验并探测一次性 PostgreSQL 测试库，不可达时诚实标明跳过。"""
    if not pg_url or not pg_url.strip():
        return PgCheckResult(
            requested=False,
            usable=False,
            status="skipped",
            reason="未传入 --pg-url，真实 PostgreSQL 集成测试将按默认跳过",
        )
    raw = pg_url.strip()
    parsed = urlparse(raw)
    safe = sanitize_db_url(raw)
    if not parsed.scheme.startswith("postgresql"):
        return PgCheckResult(
            requested=True,
            usable=False,
            status="skipped",
            reason=f"--pg-url 必须为 postgresql 连接串：{safe}",
            sanitized_url=safe,
        )
    db_name = parsed.path.lstrip("/")
    if db_name in ("", "quill", "postgres"):
        return PgCheckResult(
            requested=True,
            usable=False,
            status="skipped",
            reason=f"拒绝使用默认/生产库名 '{db_name or '(空)'}'，请传入独立一次性测试库名",
            sanitized_url=safe,
        )
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=timeout_seconds):
            return PgCheckResult(
                requested=True,
                usable=True,
                status="ready",
                reason=f"一次性 PG 测试库 TCP 可达（{host}:{port}/{db_name}）",
                sanitized_url=safe,
            )
    except OSError as exc:
        return PgCheckResult(
            requested=True,
            usable=False,
            status="skipped",
            reason=f"PostgreSQL 服务不可达（{host}:{port}：{exc}），相关集成用例将跳过",
            sanitized_url=safe,
        )


def check_local_pdfs(root: Path = REPO_ROOT) -> list[str]:
    """检查平级目录 ../论文合集 下缺失的公开 PDF 样本。"""
    corpus_dir = root.parent / "论文合集"
    return [
        f"../论文合集/{name}" for name in LOCAL_CORPUS_PDFS if not (corpus_dir / name).is_file()
    ]


def check_docker_sandbox(image: str = DEFAULT_SANDBOX_IMAGE) -> tuple[bool, str]:
    """探测本机 Docker 守护进程与沙箱镜像是否存在（不下载镜像）。"""
    try:
        info = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Docker 不可用：{exc}"
    if info.returncode != 0 or not info.stdout.strip():
        return False, f"本机缺少 Docker 守护进程或沙箱镜像 {image}（禁止联网拉取）"
    return True, f"Docker 镜像 {image} 就绪"


def build_isolated_env(
    sandbox_root: Path,
    *,
    repo_root: Path = REPO_ROOT,
    pg_url: str | None = None,
    eval_out_dir: Path | None = None,
) -> dict[str, str]:
    """构造完全隔离的子进程环境变量：临时数据目录/SQLite、禁 dotenv、清外部密钥。"""
    data_dir = sandbox_root / "data"
    projects_dir = data_dir / "projects"
    hook_dir = sandbox_root / "pyhooks"
    for folder in (data_dir, projects_dir, hook_dir):
        folder.mkdir(parents=True, exist_ok=True)
    (hook_dir / "sitecustomize.py").write_text(SITECUSTOMIZE_SOURCE, encoding="utf-8")

    env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV_KEYS}
    db_path = data_dir / "qa_isolated.db"
    env["QUILL_DATA_DIR"] = str(data_dir)
    env["QUILL_PROJECTS_DIR"] = str(projects_dir)
    env["QUILL_DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    env["QUILL_PARSER_URL"] = "http://127.0.0.1:1"
    env["QUILL_QA_NO_DOTENV"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    py_paths = [
        str(hook_dir),
        str(repo_root / "backend" / "src"),
        str(repo_root / "eval"),
        str(repo_root / "scripts"),
    ]
    if env.get("PYTHONPATH"):
        py_paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    if pg_url:
        env["QUILL_TEST_PG_URL"] = pg_url
    if eval_out_dir is not None:
        eval_out_dir.mkdir(parents=True, exist_ok=True)
        env["QUILL_EVAL_OUT_DIR"] = str(eval_out_dir)
    return env
