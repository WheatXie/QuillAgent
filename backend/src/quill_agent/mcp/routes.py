"""外部工具授权仅来自独立 HTTP 入口，不接受模型调用。"""

import asyncio
import math
import os
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from quill_agent.agent import service, tracing
from quill_agent.db.models import Session
from quill_agent.errors import ApiError, ErrorCode

from .catalog import NAME, Definition, Tool, catalog, valid_arguments
from .protocol import connect

_TTL = 120


@asynccontextmanager
async def _lifespan(_app: object) -> AsyncIterator[None]:
    try:
        yield
    finally:
        _grants.clear()


router = APIRouter(
    prefix="/api/projects/{project_id}/sessions/{session_id}/mcp", lifespan=_lifespan
)
_MIN_PORT, _MAX_PORT = 1024, 65535


@dataclass(frozen=True)
class Policy:
    """端口和工具均由本机操作者固定，缺一关闭。"""

    port: int
    names: frozenset[str]


def _policy() -> Policy:
    port = os.getenv("QUILL_MCP_PORT", "")
    names = frozenset(item.strip() for item in os.getenv("QUILL_MCP_READ_TOOLS", "").split(","))
    if (
        not re.fullmatch(r"[0-9]{4,5}", port)
        or not _MIN_PORT <= int(port) <= _MAX_PORT
        or not all(NAME.fullmatch(name) for name in names)
    ):
        raise ApiError(ErrorCode.MCP_DISABLED)
    return Policy(int(port), names)


async def _scope(project_id: str, session_id: str) -> tuple[str, str]:
    async with service.SessionFactory() as db:
        row = await db.get(Session, session_id)
        if not row or row.project_id != project_id:
            raise ApiError(ErrorCode.SESSION_MISSING)
    return project_id, session_id


type Scope = Annotated[tuple[str, str], Depends(_scope)]


class Consent(BaseModel, strict=True, extra="forbid"):
    """只授权列出工具。"""

    allow_external: bool = False


class Receipt(BaseModel):
    """与本地运行快照使用同一编号和计时。"""

    run_id: str
    status: str
    duration_ms: int


class Discovery(Receipt):
    """会话临时目录。"""

    discovery_id: str
    expires_in: int
    tools: list[Tool]


class Proposal(BaseModel, strict=True, extra="forbid"):
    """未来建议入口也只能提交待预览参数。"""

    discovery_id: str
    tool: str
    arguments: dict[str, object]


class Snapshot(BaseModel):
    """实际发送的全部参数。"""

    approval_id: str
    expires_in: int
    tool: str
    arguments: dict[str, object]


class Preview(Snapshot, Receipt):
    """单次批准快照和预览回执。"""


class Decision(BaseModel, strict=True, extra="forbid"):
    """只可接受或拒绝已有快照，不能附带参数。"""

    approval_id: str
    approve: bool


class Outcome(Receipt):
    """外部未核验纯文本，不写入历史。"""

    text: str | None


@dataclass
class Grant:
    """同一会话只保留最新一次授权。"""

    policy: Policy
    token: str
    deadline: float
    tools: dict[str, Definition]
    pending: Snapshot | None = None
    revision: int = 0


_MAX_GRANTS = 64
_grants: dict[tuple[str, str], Grant] = {}


def _grant(scope: tuple[str, str]) -> Grant:
    grant = _grants.get(scope)
    if not grant or monotonic() >= grant.deadline:
        _grants.pop(scope, None)
        raise ApiError(ErrorCode.MCP_EXPIRED)
    try:
        if _policy() != grant.policy:
            raise ApiError(ErrorCode.MCP_EXPIRED)
    except ApiError:
        _grants.pop(scope, None)
        raise
    return grant


def _expire(scope: tuple[str, str], token: str) -> None:
    grant = _grants.get(scope)
    if grant and grant.token == token:
        del _grants[scope]


async def _discover(form: Consent, scope: Scope) -> Grant:
    """显式授权此会话拉取目录。"""
    _grants.pop(scope, None)
    if not form.allow_external:
        raise ApiError(ErrorCode.MCP_DISABLED)
    policy = _policy()
    for key, grant in list(_grants.items()):
        if grant.deadline <= monotonic():
            del _grants[key]
    if len(_grants) >= _MAX_GRANTS:
        raise ApiError(ErrorCode.MCP_LIMIT)
    token = secrets.token_hex(16)
    current = Grant(policy, token, monotonic() + _TTL, {})
    _grants[scope] = current
    try:
        async with connect(policy.port) as connection:
            tools = await catalog(connection, policy.names)
        if _grant(scope) is not current:
            raise ApiError(ErrorCode.MCP_EXPIRED)
    except BaseException:
        _expire(scope, token)
        raise
    current.tools = tools
    current.deadline = monotonic() + _TTL
    asyncio.get_running_loop().call_later(_TTL, _expire, scope, token)
    return current


def _preview(form: Proposal, scope: Scope) -> Snapshot:
    """新预览替换同会话旧审批。"""
    grant = _grant(scope)
    if grant.token != form.discovery_id:
        raise ApiError(ErrorCode.MCP_EXPIRED)
    grant.pending = None
    grant.revision += 1
    definition = grant.tools.get(form.tool)
    if not definition:
        raise ApiError(ErrorCode.MCP_DISABLED)
    if not valid_arguments(definition.tool, form.arguments):
        raise ApiError(ErrorCode.MCP_INVALID)
    grant.pending = Snapshot(
        approval_id=secrets.token_hex(16),
        expires_in=math.ceil(grant.deadline - monotonic()),
        tool=form.tool,
        arguments=form.arguments,
    )
    return grant.pending


async def _decide(form: Decision, scope: Scope) -> str | None:
    """无等待地取走一次审批，失败或取消也不重放。"""
    grant = _grant(scope)
    pending = grant.pending
    if not pending or pending.approval_id != form.approval_id:
        raise ApiError(ErrorCode.MCP_EXPIRED)
    grant.pending = None
    if not form.approve:
        return None
    revision = grant.revision
    async with connect(grant.policy.port) as connection:
        fresh = await catalog(connection, grant.policy.names)
        await _scope(*scope)
        if (
            _grant(scope) is not grant
            or revision != grant.revision
            or fresh.get(pending.tool) != grant.tools[pending.tool]
        ):
            raise ApiError(ErrorCode.MCP_EXPIRED)
        return await connection.call(pending.tool, pending.arguments)


@router.post("/discover")
async def discover(form: Consent, scope: Scope) -> Discovery:
    """发现当前配置允许的本机工具。"""
    async with tracing.standalone_tool(service.SessionFactory, scope[1], "mcp_discover") as run:
        grant = await _discover(form, scope)
    return Discovery.model_validate(
        {
            **run,
            "discovery_id": grant.token,
            "expires_in": _TTL,
            "tools": [d.tool for d in grant.tools.values()],
        }
    )


@router.post("/preview")
async def preview(form: Proposal, scope: Scope) -> Preview:
    """获得一次性批准编号。"""
    async with tracing.standalone_tool(service.SessionFactory, scope[1], "mcp_preview") as run:
        snapshot = _preview(form, scope)
    return Preview.model_validate({**run, **snapshot.model_dump()})


@router.post("/decide")
async def decide(form: Decision, scope: Scope) -> Outcome:
    """根据批准结果受控执行或丢弃快照。"""
    name = "mcp_call" if form.approve else "mcp_reject"
    async with tracing.standalone_tool(service.SessionFactory, scope[1], name) as run:
        text = await _decide(form, scope)
    return Outcome.model_validate({**run, "text": text})
