"""架构护栏测试：路由契约（R03）、块与表列冻结（R09/R13）、撤回窗口（R10）、持久层边界（R11）、noqa 理由（R13）与 MinerU 脚本（R14）。"""

from __future__ import annotations

import ast
import asyncio
import os
import re
import types
import typing
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import get_args, get_origin

from fastapi import params as fastapi_params
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy import text
from starlette.responses import Response

from quill_agent.blocks import Block
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Dir
from quill_agent.main import PURGE_DELAY_SECONDS, app

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_SRC = REPO_ROOT / "backend" / "src" / "quill_agent"
FRONTEND_APP = REPO_ROOT / "frontend" / "src" / "App.tsx"
MINERU_SCRIPT = REPO_ROOT / "scripts" / "mineru.sh"

# 无 response_model 的显式响应路由白名单（按路径登记对应 Response 子类）
RAW_RESPONSE_WHITELIST: dict[str, type[Response]] = {
    "/api/files/{file_id}/raw": FileResponse,
    "/api/sessions/{session_id}/turns/stream": StreamingResponse,
}

FROZEN_DIR_COLUMNS = {"id", "project_id", "name", "created_at"}

FROZEN_BLOCK_FIELDS = {
    "id",
    "page",
    "source_order",
    "reading_order",
    "type",
    "level",
    "bbox",
    "rects",
    "lines",
    "text",
    "markup",
    "markup_format",
    "cells",
    "asset_ref",
    "section_path",
    "content_source",
    "geometry_source",
    "type_source",
    "replaced_block_ids",
    "parse_revision",
}

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
NOQA_TAIL_RE = re.compile(r"#\s*noqa(?::\s*[A-Z0-9,\s]+)?(.*)$", re.IGNORECASE)
DELETE_TOAST_DURATION_RE = re.compile(
    r'title:\s*"文件已删除".*?duration:\s*(\d+)',
    re.DOTALL,
)


def _iter_api_routes(routes: Sequence[object]) -> Iterator[APIRoute]:
    """递归展开主应用与 included router 下的全部 APIRoute。"""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        else:
            nested = getattr(route, "original_router", None)
            if nested is not None:
                yield from _iter_api_routes(nested.routes)


def _is_typed_response_annotation(annotation: object) -> bool:
    """判断返回注解是否为 BaseModel、TypedDict、Response 子类或它们的 list 容器。"""
    if annotation is None:
        return False
    origin = get_origin(annotation)
    if origin is list:
        args = get_args(annotation)
        return bool(args) and _is_typed_response_annotation(args[0])
    if isinstance(annotation, type) and issubclass(annotation, (BaseModel, Response)):
        return True
    return typing.is_typeddict(annotation)


def _unwrap_optional_type(annotation: object) -> object:
    """剥掉 Optional / T | None 外壳，返回核心参数类型。"""
    origin = get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        non_none = [arg for arg in get_args(annotation) if arg is not types.NoneType]
        if len(non_none) == 1:
            return non_none[0]
    return annotation


def test_routes_declare_explicit_response_and_body_types() -> None:
    """R03：每条 APIRoute 必须具备显式响应类型，JSON 请求体必须是 BaseModel。"""
    routes = list(_iter_api_routes(app.routes))
    assert routes, "未反射到任何 APIRoute"

    for route in routes:
        ret = typing.get_type_hints(route.endpoint).get("return")
        if route.path in RAW_RESPONSE_WHITELIST:
            expected = RAW_RESPONSE_WHITELIST[route.path]
            assert ret is expected, f"{route.path} 应显式返回 {expected.__name__}，实际为 {ret!r}"
        else:
            assert route.response_model is not None or _is_typed_response_annotation(ret), (
                f"{route.path} 缺少 response_model 或显式 BaseModel/TypedDict/Response 返回注解"
            )

        for body_param in route.dependant.body_params:
            # 文件上传与表单字段走 multipart，不要求包成 BaseModel
            if isinstance(body_param.field_info, (fastapi_params.File, fastapi_params.Form)):
                continue
            core_type = _unwrap_optional_type(body_param.field_info.annotation)
            assert isinstance(core_type, type) and issubclass(core_type, BaseModel), (
                f"{route.path} 请求体参数 {body_param.name} 不是 BaseModel：{core_type!r}"
            )


def test_persistence_forbids_create_all_and_timezone_true() -> None:
    """R11：backend/src/quill_agent/ 禁止调用 create_all 与使用 timezone=True。"""
    violations: list[str] = []
    for py_file in sorted(BACKEND_SRC.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                callee = node.func
                if (isinstance(callee, ast.Name) and callee.id == "create_all") or (
                    isinstance(callee, ast.Attribute) and callee.attr == "create_all"
                ):
                    violations.append(f"{rel}:{node.lineno} 禁止调用 create_all")
            if (
                isinstance(node, ast.keyword)
                and node.arg == "timezone"
                and isinstance(node.value, ast.Constant)
                and node.value.value is True
            ):
                violations.append(f"{rel}:{node.lineno} 禁止设置 timezone=True")
    assert violations == []


def test_sqlite_engine_enforces_required_pragmas(tmp_path: Path) -> None:
    """R11：SQLite 临时库实连后必须开启 WAL、foreign_keys=1 与 busy_timeout=5000。"""
    db_file = tmp_path / "pragma_check.db"

    async def query_pragmas() -> tuple[str, int, int]:
        test_engine = build_engine(f"sqlite+aiosqlite:///{db_file}")
        try:
            async with test_engine.connect() as conn:
                journal = str((await conn.execute(text("PRAGMA journal_mode"))).scalar_one())
                fk = int((await conn.execute(text("PRAGMA foreign_keys"))).scalar_one())
                timeout = int((await conn.execute(text("PRAGMA busy_timeout"))).scalar_one())
                return journal.lower(), fk, timeout
        finally:
            await test_engine.dispose()

    journal_mode, foreign_keys, busy_timeout = asyncio.run(query_pragmas())
    assert journal_mode == "wal"
    assert foreign_keys == 1
    assert busy_timeout == 5000


def test_noqa_comments_carry_inline_chinese_reason() -> None:
    """R13：backend/src/ 下所有 # noqa 行必须在同行附带中文理由说明。"""
    missing_reason: list[str] = []
    for py_file in sorted(BACKEND_SRC.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        for line_no, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), 1):
            match = NOQA_TAIL_RE.search(line)
            if match is None:
                continue
            if not CJK_RE.search(match.group(1)):
                missing_reason.append(f"{rel}:{line_no}: {line.strip()}")
    assert missing_reason == []


def test_dir_table_columns_frozen() -> None:
    """R13：dirs 表列集合冻结在当前 4 列，防止无意识恢复层级或软删列。"""
    actual = {column.name for column in Dir.__table__.columns}
    assert actual == FROZEN_DIR_COLUMNS


def test_block_schema_fields_frozen() -> None:
    """R09：blocks.json 的 Block 模型严格冻结为 20 字段物理真相。"""
    actual = set(Block.__annotations__)
    assert len(actual) == 20
    assert actual == FROZEN_BLOCK_FIELDS


def test_purge_delay_exceeds_frontend_undo_toast_duration() -> None:
    """R10：后端撤回延迟必须严格大于前端删除撤回 toast 展示时长。"""
    app_source = FRONTEND_APP.read_text(encoding="utf-8")
    match = DELETE_TOAST_DURATION_RE.search(app_source)
    assert match is not None, "未在 frontend/src/App.tsx 中匹配到文件删除撤回 toast 的 duration"
    toast_ms = int(match.group(1))
    assert toast_ms < PURGE_DELAY_SECONDS * 1000


def test_mineru_launch_script_pins_mineru_home() -> None:
    """R14：MinerU 启动脚本必须存在、可执行且写死 MINERU_HOME 指向 tools/mineru。"""
    assert MINERU_SCRIPT.is_file(), "缺少 scripts/mineru.sh"
    assert os.access(MINERU_SCRIPT, os.X_OK), "scripts/mineru.sh 必须具备可执行权限"
    content = MINERU_SCRIPT.read_text(encoding="utf-8")
    assert 'MINERU_HOME="$ROOT/tools/mineru"' in content
