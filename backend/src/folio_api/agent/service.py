"""S2.2 的会话回合：读历史、调模型、一轮两条消息一起落库。

模型请求期间不持有数据库事务；成功才写，失败不留半轮。同一会话的回合串行，
后到的请求直接回忙，不会把两条消息插到别人中间。
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from folio_api.db.engine import SessionFactory
from folio_api.db.models import Message, Project, Session, new_id, utcnow
from folio_api.model_providers.client import (
    CHAT_TIMEOUT,
    ChatMessage,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderTimeoutError,
    complete,
)
from folio_api.model_providers.settings import ModelSettings, SettingsError, load_settings

# 一次回合带多少条近期消息。20 条即 10 个完整轮，超出只保留最近这段
HISTORY_MESSAGE_LIMIT = 20

# 会话名取首轮用户文字的前 40 个字符
TITLE_LIMIT = 40

# 每会话一把进程内的锁。单进程够用，多进程部署要换成数据库行锁
_LOCKS: dict[str, asyncio.Lock] = {}


@dataclass(frozen=True, slots=True)
class TurnResult:
    """一轮成功后的三条记录：会话、用户消息、助手消息。"""

    session: Session
    user: Message
    assistant: Message


def _lock_for(session_id: str) -> asyncio.Lock:
    """取会话的锁，没有就建一把。"""
    return _LOCKS.setdefault(session_id, asyncio.Lock())


def _title_of(content: str) -> str:
    """首轮用户文字压成一行，超长截断。"""
    text = " ".join(content.split())
    if not text:
        return "新会话"
    return text if len(text) <= TITLE_LIMIT else text[:TITLE_LIMIT] + "…"


def _history_of(rows: Sequence[Message]) -> list[ChatMessage]:
    """把最近消息裁成完整轮：开头必须是用户，结尾不能是落单的用户。"""
    history = list(reversed(rows))
    while history and history[0].role != "user":
        history.pop(0)
    if history and history[-1].role == "user":
        history.pop()
    messages: list[ChatMessage] = []
    for row in history:
        if row.role in ("user", "assistant", "system"):
            messages.append({"role": row.role, "content": row.content})
    return messages


async def create_session(db: AsyncSession, project_id: str) -> Session:
    """在项目里新建一个空会话，首轮对话后再用用户文字命名。"""
    if await db.get(Project, project_id) is None:
        raise HTTPException(404, "项目不存在")
    row = Session(id=new_id(), project_id=project_id, title="新会话")
    db.add(row)
    await db.commit()
    return row


async def list_sessions(db: AsyncSession, project_id: str) -> list[Session]:
    """项目下的会话，最近用过的排前面。"""
    if await db.get(Project, project_id) is None:
        raise HTTPException(404, "项目不存在")
    rows = await db.scalars(
        select(Session)
        .where(Session.project_id == project_id)
        .order_by(Session.updated_at.desc(), Session.created_at.desc()),
    )
    return list(rows.all())


async def list_messages(db: AsyncSession, session_id: str) -> list[Message]:
    """会话的全部消息，按写入顺序。UI 用它一次拉完整历史。"""
    if await db.get(Session, session_id) is None:
        raise HTTPException(404, "会话不存在")
    rows = await db.scalars(
        select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.created_at, Message.id),
    )
    return list(rows.all())


async def run_turn(session_id: str, content: str) -> TurnResult:
    """跑一轮对话。同一会话已有回合在跑时立即回 409。"""
    lock = _lock_for(session_id)
    if lock.locked():
        raise HTTPException(409, "这个会话正在生成回复，等这一轮结束再发")
    async with lock:
        return await _turn_locked(session_id, content)


async def _turn_locked(session_id: str, content: str) -> TurnResult:
    """拿到锁后的完整流程：读历史、读设置、调模型、落库。"""
    messages, first_turn = await _read_history(session_id)
    settings = _load_settings()
    messages.append({"role": "user", "content": content})
    reply = await _ask_model(settings, messages)
    return await _write_turn(session_id, content, reply, first_turn=first_turn)


def _load_settings() -> ModelSettings:
    """一次回合开始时读一次设置，之后不再看文件。"""
    try:
        settings = load_settings()
    except SettingsError as exc:
        raise HTTPException(500, str(exc)) from exc
    if not settings.configured:
        raise HTTPException(412, "还没配置模型，先在设置里填 API 地址、模型和 Key")
    return settings


async def _read_history(session_id: str) -> tuple[list[ChatMessage], bool]:
    """读最近一段历史，读完立刻结束事务，模型请求期间不占连接。

    注意：rollback 会让 ORM 对象过期，所以消息必须在事务内就转成普通字典。
    """
    async with SessionFactory() as db:
        row = await db.get(Session, session_id)
        if row is None:
            raise HTTPException(404, "会话不存在")
        rows = (
            await db.scalars(
                select(Message)
                .where(Message.session_id == session_id)
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(HISTORY_MESSAGE_LIMIT),
            )
        ).all()
        messages = _history_of(rows)
        first_turn = len(rows) == 0
        await db.rollback()
        return messages, first_turn


async def _ask_model(settings: ModelSettings, messages: list[ChatMessage]) -> str:
    """在线程里发同步请求，把上游错误换成对应的 HTTP 状态。"""
    try:
        return await asyncio.to_thread(complete, settings, messages, timeout=CHAT_TIMEOUT)
    except ProviderConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ProviderAuthError as exc:
        raise HTTPException(502, str(exc)) from exc
    except ProviderTimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(502, str(exc)) from exc


async def _write_turn(
    session_id: str,
    content: str,
    reply: str,
    *,
    first_turn: bool,
) -> TurnResult:
    """把一轮的两条消息和会话状态放在一个事务里提交。"""
    now = utcnow()
    async with SessionFactory() as db:
        row = await db.get(Session, session_id)
        if row is None:
            raise HTTPException(404, "会话在生成期间被删掉了")
        user = Message(
            id=new_id(),
            session_id=session_id,
            role="user",
            content=content,
            refs=[],
            created_at=now,
        )
        assistant = Message(
            id=new_id(),
            session_id=session_id,
            role="assistant",
            content=reply,
            refs=[],
            created_at=now + timedelta(microseconds=1),
        )
        if first_turn:
            row.title = _title_of(content)
        row.updated_at = assistant.created_at
        db.add_all([user, assistant])
        await db.commit()
        return TurnResult(session=row, user=user, assistant=assistant)
