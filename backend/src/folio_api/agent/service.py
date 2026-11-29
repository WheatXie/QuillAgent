"""S2.2 的会话回合：读历史、调模型、一轮两条消息一起落库。

模型请求期间不持有数据库事务；成功才写，失败不留半轮。同一会话的回合串行，
后到的请求直接回忙，不会把两条消息插到别人中间。
"""

import asyncio
import threading
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from folio_api import schemas
from folio_api.db.engine import SessionFactory
from folio_api.db.models import Message, Project, Session, new_id, utcnow
from folio_api.errors import ApiError, ErrorCode
from folio_api.model_providers.client import (
    CHAT_TIMEOUT,
    ChatMessage,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderTimeoutError,
    StreamEvent,
    complete,
    stream_complete,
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
        raise ApiError(ErrorCode.PROJECT_MISSING, 404, "项目不存在")
    row = Session(id=new_id(), project_id=project_id, title="新会话")
    db.add(row)
    await db.commit()
    return row


async def list_sessions(db: AsyncSession, project_id: str) -> list[Session]:
    """项目下的会话，最近用过的排前面。"""
    if await db.get(Project, project_id) is None:
        raise ApiError(ErrorCode.PROJECT_MISSING, 404, "项目不存在")
    rows = await db.scalars(
        select(Session)
        .where(Session.project_id == project_id)
        .order_by(Session.updated_at.desc(), Session.created_at.desc()),
    )
    return list(rows.all())


async def list_messages(db: AsyncSession, session_id: str) -> list[Message]:
    """会话的全部消息，按写入顺序。UI 用它一次拉完整历史。"""
    if await db.get(Session, session_id) is None:
        raise ApiError(ErrorCode.SESSION_MISSING, 404, "会话不存在")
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
        raise ApiError(ErrorCode.SESSION_BUSY, 409, "上一轮未完成")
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
        raise ApiError(ErrorCode.SETTINGS_UNREADABLE, 500, str(exc)) from exc
    if not settings.configured:
        raise ApiError(ErrorCode.MODEL_NOT_CONFIGURED, 412, "未配置模型")
    return settings


async def _read_history(session_id: str) -> tuple[list[ChatMessage], bool]:
    """读最近一段历史，读完立刻结束事务，模型请求期间不占连接。

    注意：rollback 会让 ORM 对象过期，所以消息必须在事务内就转成普通字典。
    """
    async with SessionFactory() as db:
        row = await db.get(Session, session_id)
        if row is None:
            raise ApiError(ErrorCode.SESSION_MISSING, 404, "会话不存在")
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
        raise ApiError(ErrorCode.PROVIDER_BAD_REQUEST, 400, str(exc)) from exc
    except ProviderAuthError as exc:
        raise ApiError(ErrorCode.PROVIDER_REJECTED, 502, str(exc)) from exc
    except ProviderTimeoutError as exc:
        raise ApiError(ErrorCode.PROVIDER_TIMEOUT, 504, str(exc)) from exc
    except ProviderError as exc:
        raise ApiError(ErrorCode.PROVIDER_UNREACHABLE, 502, str(exc)) from exc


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
            raise ApiError(ErrorCode.SESSION_MISSING, 404, "会话不存在")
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


async def prepare_stream(session_id: str) -> None:
    """流式开跑前的检查：会话还在、没人占用、模型已配置。

    检查放在返回 SSE 之前做，这样 404 / 409 / 412 走正常状态码，不会变成半截流。
    """
    async with SessionFactory() as db:
        if await db.get(Session, session_id) is None:
            raise ApiError(ErrorCode.SESSION_MISSING, 404, "会话不存在")
    if _lock_for(session_id).locked():
        raise ApiError(ErrorCode.SESSION_BUSY, 409, "上一轮未完成")
    _load_settings()


def _start_pump(
    settings: ModelSettings,
    messages: list[ChatMessage],
    loop: asyncio.AbstractEventLoop,
) -> tuple[asyncio.Queue[tuple[str, object]], threading.Event]:
    """起一个线程读上游，把事件丢回事件循环的队列。"""
    queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
    stop = threading.Event()

    def pump() -> None:
        """线程里读上游，把每段事件交回事件循环。"""
        try:
            for event in stream_complete(
                settings,
                messages,
                timeout=CHAT_TIMEOUT,
                should_stop=stop.is_set,
            ):
                loop.call_soon_threadsafe(queue.put_nowait, ("event", event))
        except ProviderError as exc:
            loop.call_soon_threadsafe(queue.put_nowait, ("error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - 线程里的意外不能让队列卡住
            loop.call_soon_threadsafe(queue.put_nowait, ("error", f"上游中断：{exc}"))
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, ("end", None))

    threading.Thread(target=pump, name="folio-stream", daemon=True).start()
    return queue, stop


async def _prepare(
    session_id: str, content: str, model: str | None
) -> tuple[list[ChatMessage], bool, ModelSettings]:
    """取历史、定模型、把这一句用户输入接到最后。"""
    messages, first_turn = await _read_history(session_id)
    settings = _load_settings()
    if model:
        settings = replace(settings, model=model)
    messages.append({"role": "user", "content": content})
    return messages, first_turn, settings


async def _relay(
    queue: asyncio.Queue[tuple[str, object]],
) -> AsyncIterator[dict[str, object] | str]:
    """把队列交出去：事件转成 SSE 字典，出错时交出一条消息串，结束就返回。"""
    while True:
        kind, payload = await queue.get()
        if kind == "end":
            return
        if kind == "error":
            yield str(payload)
            return
        event = cast(StreamEvent, payload)
        yield {"type": event["type"], "delta": event["delta"]}


async def stream_turn(
    session_id: str,
    content: str,
    *,
    model: str | None = None,
) -> AsyncIterator[dict[str, object]]:
    """跑一轮流式对话，边生成边推事件，结束时两条消息一起落库。

    事件形状：{type: reasoning|text, delta}、{type: error, message}、{type: done, session, user, assistant}。
    思考与正文先到前端，落库在收尾那一步；中途断开不写半轮。
    """
    lock = _lock_for(session_id)
    if lock.locked():
        raise ApiError(ErrorCode.SESSION_BUSY, 409, "上一轮未完成")
    async with lock:
        messages, first_turn, settings = await _prepare(session_id, content, model)
        queue, stop = _start_pump(settings, messages, asyncio.get_running_loop())

        parts: list[str] = []
        failure: str | None = None
        try:
            async for item in _relay(queue):
                if isinstance(item, str):
                    failure = item
                    break
                if item["type"] == "text":
                    parts.append(cast(str, item["delta"]))
                yield item
        finally:
            stop.set()

        if failure is not None:
            yield {"type": "error", "message": failure}
            return
        reply = "".join(parts).strip()
        if not reply:
            yield {"type": "error", "message": "模型没有返回内容"}
            return
        result = await _write_turn(session_id, content, reply, first_turn=first_turn)
        yield {"type": "done", **schemas.turn_out(result.session, result.user, result.assistant)}
