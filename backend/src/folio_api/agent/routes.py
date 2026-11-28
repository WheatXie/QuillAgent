"""S2.2 的 HTTP 接口：会话、消息、回合与模型设置。

路径都挂在 /api 下，返回结构与 schemas.py 一一对应。模型设置只支持一套
OpenAI Chat Completions，密钥不经过任何读取接口。
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from folio_api import schemas
from folio_api.db.engine import get_session
from folio_api.model_providers import client, settings

from . import service

router = APIRouter(prefix="/api")

type SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _settings_error(exc: settings.SettingsError) -> HTTPException:
    """设置错误分两类：用户填错 400，文件读写失败 500。"""
    if isinstance(exc, settings.SettingsInvalidError):
        return HTTPException(400, str(exc))
    return HTTPException(500, str(exc))


def _provider_error(exc: client.ProviderError) -> HTTPException:
    """上游错误分三类：配置问题 400、超时 504、其余 502。"""
    if isinstance(exc, client.ProviderConfigError):
        return HTTPException(400, str(exc))
    if isinstance(exc, client.ProviderTimeoutError):
        return HTTPException(504, str(exc))
    return HTTPException(502, str(exc))


@router.get("/projects/{project_id}/sessions")
async def list_sessions(project_id: str, db: SessionDep) -> list[schemas.SessionOut]:
    """项目下的会话列表，最近用过的在前。"""
    return [schemas.session_out(row) for row in await service.list_sessions(db, project_id)]


@router.post("/projects/{project_id}/sessions")
async def create_session(project_id: str, db: SessionDep) -> schemas.SessionOut:
    """新建一个空会话，首轮对话后自动用用户文字命名。"""
    return schemas.session_out(await service.create_session(db, project_id))


@router.get("/sessions/{session_id}/messages")
async def list_messages(session_id: str, db: SessionDep) -> list[schemas.MessageOut]:
    """会话的完整消息历史，按时间正序，UI 一次拉全。"""
    return [schemas.message_out(row) for row in await service.list_messages(db, session_id)]


@router.post("/sessions/{session_id}/turns")
async def create_turn(session_id: str, form: schemas.CreateTurn) -> schemas.TurnOut:
    """发一轮对话，同步等模型完整回复；用户与助手两条消息一起落库。"""
    result = await service.run_turn(session_id, form.content)
    return schemas.turn_out(result.session, result.user, result.assistant)


@router.get("/model-settings")
async def read_model_settings() -> schemas.ModelSettingsOut:
    """读模型设置，Key 只回一个是否已配置。"""
    try:
        current = settings.load_settings()
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    return schemas.model_settings_out(current)


@router.put("/model-settings")
async def save_model_settings(form: schemas.SaveModelSettings) -> schemas.ModelSettingsOut:
    """保存模型设置。换主机又没给新 Key 时，旧 Key 不会被沿用。"""
    try:
        current = settings.save_settings(
            base_url=form.base_url,
            model=form.model,
            api_key=form.api_key,
        )
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    return schemas.model_settings_out(current)


@router.post("/model-settings/test")
async def test_model_settings(
    form: schemas.TestModelSettings | None = None,
) -> schemas.ModelTestOut:
    """用当前或表单里的配置发一条短消息，确认推理通路。"""
    try:
        current = settings.resolve_test_settings(
            base_url=form.base_url if form else None,
            model=form.model if form else None,
            api_key=form.api_key if form else None,
        )
    except settings.SettingsError as exc:
        raise _settings_error(exc) from exc
    try:
        elapsed = await asyncio.to_thread(client.test_connection, current)
    except client.ProviderError as exc:
        raise _provider_error(exc) from exc
    return {"ok": True, "model": current.model, "latency_ms": elapsed}
