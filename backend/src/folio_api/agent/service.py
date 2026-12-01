"""S2 的会话回合与单篇问答：读历史、检索、调模型、一轮两条消息一起落库。

模型请求期间不持有数据库事务；成功才写，失败不留半轮。同一会话的回合串行，
后到的请求直接回忙，不会把两条消息插到别人中间。
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from importlib import resources
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from folio_api import schemas
from folio_api.blocks import Block, BlocksDoc
from folio_api.config import DERIVED_DIR
from folio_api.db.engine import SessionFactory
from folio_api.db.models import File as FileRow
from folio_api.db.models import Message, Project, Session, new_id, utcnow
from folio_api.errors import ApiError, ErrorCode
from folio_api.model_providers.client import (
    CHAT_TIMEOUT,
    ChatMessage,
    Completion,
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderTimeoutError,
    TokenUsage,
    complete,
    stream_complete,
)
from folio_api.model_providers.settings import ModelSettings, SettingsError, load_settings
from folio_api.parse import load_blocks

from . import retrieval

# 一次回合带多少条近期消息。20 条即 10 个完整轮，超出只保留最近这段
HISTORY_MESSAGE_LIMIT = 20

# 会话名取首轮用户文字的前 40 个字符
TITLE_LIMIT = 40

# 引用片段留多长。够人对着原文核一句，又不会把整段塞进 refs
SNIPPET_LIMIT = 160

# 单个候选块进提示词的上限，防止一个长块独占上下文
CANDIDATE_TEXT_LIMIT = 1200

# 检索不到候选时直接拒答；相关但撑不住时也走这句，不拿常识补
NO_EVIDENCE_REPLY = "文献证据不足，无法回答。"

# 模型给了回答却对应不到候选块，答案不能当可引用结论提交
UNVERIFIED_REPLY = "无法核实答案来源。"

# 每会话一把进程内的锁。单进程够用，多进程部署要换成数据库行锁
_LOCKS: dict[str, asyncio.Lock] = {}

logger = logging.getLogger(__name__)


def _prompt(name: str) -> str:
    """读同包 prompts 下的静态提示词。文件末尾留一个换行，读入时去掉。"""
    return (
        resources.files("folio_api.agent")
        .joinpath("prompts", name)
        .read_text(encoding="utf-8")
        .removesuffix("\n")
    )


# 问答的静态指令在同包的 prompts/answer.txt，改文案不用动代码
ANSWER_SYSTEM = _prompt("answer.txt")

# 用户消息的骨架，占位符只有 candidates 与 question 两个，候选与问题的内容由业务层拼
ANSWER_USER_TEMPLATE = _prompt("answer_user.txt")


@dataclass(frozen=True, slots=True)
class TurnResult:
    """一轮成功后的三条记录：会话、用户消息、助手消息。"""

    session: Session
    user: Message
    assistant: Message


@dataclass(frozen=True, slots=True)
class AnswerPayload:
    """模型给的结构化答案。证据不足时 answer 与 citations 都允许为空。"""

    answer: str
    citations: tuple[str, ...]
    insufficient: bool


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
        if row.role == "assistant":
            messages.append({"role": "assistant", "content": row.content})
        elif row.role == "system":
            messages.append({"role": "system", "content": row.content})
        elif row.role == "user":
            messages.append({"role": "user", "content": row.content})
    return messages


def _log_usage(session_id: str, usage: TokenUsage | None) -> None:
    """只记三个 token 数，不记内容、请求正文与凭据；上游没给就不写。"""
    if usage is None:
        return
    logger.info(
        "usage session=%s prompt=%d completion=%d total=%d",
        session_id,
        usage["prompt_tokens"],
        usage["completion_tokens"],
        usage["total_tokens"],
    )


async def create_session(db: AsyncSession, project_id: str) -> Session:
    """在项目里新建一个空会话，首轮对话后再用用户文字命名。"""
    if await db.get(Project, project_id) is None:
        raise ApiError(ErrorCode.PROJECT_MISSING)
    row = Session(id=new_id(), project_id=project_id, title="新会话")
    db.add(row)
    await db.commit()
    return row


async def list_sessions(db: AsyncSession, project_id: str) -> list[Session]:
    """项目下的会话，最近用过的排前面。"""
    if await db.get(Project, project_id) is None:
        raise ApiError(ErrorCode.PROJECT_MISSING)
    rows = await db.scalars(
        select(Session)
        .where(Session.project_id == project_id)
        .order_by(Session.updated_at.desc(), Session.created_at.desc()),
    )
    return list(rows.all())


async def list_messages(db: AsyncSession, session_id: str) -> list[Message]:
    """会话的全部消息，按写入顺序。UI 用它一次拉完整历史。"""
    if await db.get(Session, session_id) is None:
        raise ApiError(ErrorCode.SESSION_MISSING)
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
        raise ApiError(ErrorCode.SESSION_BUSY)
    async with lock:
        return await _turn_locked(session_id, content)


async def _turn_locked(session_id: str, content: str) -> TurnResult:
    """拿到锁后的完整流程：读历史、读设置、调模型、落库。"""
    messages, first_turn = await _read_history(session_id)
    settings = _load_settings()
    messages.append({"role": "user", "content": content})
    reply = await _ask_model(settings, messages)
    _log_usage(session_id, reply.usage)
    return await _write_turn(session_id, content, reply.text, first_turn=first_turn)


def _load_settings() -> ModelSettings:
    """一次回合开始时读一次设置，之后不再看文件。"""
    try:
        settings = load_settings()
    except SettingsError as exc:
        raise ApiError(ErrorCode.SETTINGS_UNREADABLE, str(exc)) from exc
    if not settings.configured:
        raise ApiError(ErrorCode.MODEL_NOT_CONFIGURED)
    return settings


async def _read_history(session_id: str) -> tuple[list[ChatMessage], bool]:
    """读最近一段历史，读完立刻结束事务，模型请求期间不占连接。

    注意：rollback 会让 ORM 对象过期，所以消息必须在事务内就转成普通字典。
    """
    async with SessionFactory() as db:
        row = await db.get(Session, session_id)
        if row is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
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


async def _ask_model(settings: ModelSettings, messages: list[ChatMessage]) -> Completion:
    """直接 await SDK 的异步请求，把上游错误换成对应的 HTTP 状态。"""
    try:
        return await complete(settings, messages, timeout_seconds=CHAT_TIMEOUT)
    except ProviderConfigError as exc:
        raise ApiError(ErrorCode.PROVIDER_BAD_REQUEST, str(exc)) from exc
    except ProviderAuthError as exc:
        raise ApiError(ErrorCode.PROVIDER_REJECTED, str(exc)) from exc
    except ProviderTimeoutError as exc:
        raise ApiError(ErrorCode.PROVIDER_TIMEOUT, str(exc)) from exc
    except ProviderError as exc:
        raise ApiError(ErrorCode.PROVIDER_UNREACHABLE, str(exc)) from exc


async def _write_turn(  # noqa: PLR0913  落库边界，参数各自独立
    session_id: str,
    content: str,
    reply: str,
    *,
    first_turn: bool,
    user_refs: Sequence[schemas.MessageRef] | None = None,
    assistant_refs: Sequence[schemas.MessageRef] | None = None,
) -> TurnResult:
    """把一轮的两条消息和会话状态放在一个事务里提交。"""
    now = utcnow()
    async with SessionFactory() as db:
        row = await db.get(Session, session_id)
        if row is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
        user = Message(
            id=new_id(),
            session_id=session_id,
            role="user",
            content=content,
            refs=list(user_refs or []),
            created_at=now,
        )
        assistant = Message(
            id=new_id(),
            session_id=session_id,
            role="assistant",
            content=reply,
            refs=list(assistant_refs or []),
            created_at=now + timedelta(microseconds=1),
        )
        if first_turn:
            row.title = _title_of(content)
        row.updated_at = assistant.created_at
        db.add_all([user, assistant])
        await db.commit()
        return TurnResult(session=row, user=user, assistant=assistant)


def _snippet(block: Block) -> str:
    """从块里取一段可核对的原文，压掉换行并截断。"""
    text = block["text"]
    if not text and block["lines"]:
        text = " ".join(line["text"] for line in block["lines"])
    return " ".join(text.split())[:SNIPPET_LIMIT]


def _evidence_ref(
    candidate: retrieval.Candidate,
    *,
    file_id: str,
    parse_revision: int,
) -> schemas.MessageRef:
    """由一个候选块造最小证据信息：文件、快照、块、页、可核对片段。"""
    block = candidate.block
    return {
        "kind": "evidence",
        "file_id": file_id,
        "parse_revision": parse_revision,
        "block_id": block["id"],
        "page": block["page"],
        "snippet": _snippet(block),
        "locatable": True,
    }


def _missing_ref(block_id: str, *, file_id: str, parse_revision: int) -> schemas.MessageRef:
    """模型编出来的编号只留编号并标不可定位，不附页码和片段。"""
    return {
        "kind": "evidence",
        "file_id": file_id,
        "parse_revision": parse_revision,
        "block_id": block_id,
        "locatable": False,
    }


def _parse_answer(raw: str) -> AnswerPayload | None:
    """从模型回复里取结构化答案，取不出来就返回 None，不猜。"""
    payload = retrieval.json_payload(raw, "{", "}")
    if not isinstance(payload, dict):
        return None
    data = cast(dict[str, Any], payload)
    answer = data.get("answer", "")
    citations = data.get("citations", [])
    if not isinstance(answer, str):
        return None
    if not isinstance(citations, list):
        citations = []
    insufficient = data.get("evidence_insufficient")
    if isinstance(insufficient, str):
        insufficient = insufficient.lower() == "true"
    ids = tuple(
        dict.fromkeys(
            item.strip()
            for item in cast(list[Any], citations)
            if isinstance(item, str) and item.strip()
        )
    )
    return AnswerPayload(
        answer=answer.strip(),
        citations=ids,
        insufficient=insufficient is True,
    )


def _validated_reply(
    payload: AnswerPayload | None,
    candidates: tuple[retrieval.Candidate, ...],
    *,
    file_id: str,
    parse_revision: int,
) -> tuple[str, list[schemas.MessageRef]]:
    """校验引用编号，只把落在本轮候选里的编号变成可引用证据。

    相关但撑不住时模型自己报证据不足；编号全是编的或压根没编号时，答案作废，
    伪造的编号仍记进 refs 并标不可定位，方便排查模型行为。
    """
    if payload is None:
        return UNVERIFIED_REPLY, []
    if payload.insufficient:
        return NO_EVIDENCE_REPLY, []
    if not payload.answer:
        return UNVERIFIED_REPLY, []

    by_id = {candidate.block["id"]: candidate for candidate in candidates}
    valid = [block_id for block_id in payload.citations if block_id in by_id]
    missing = [block_id for block_id in payload.citations if block_id not in by_id]
    refs = [
        _evidence_ref(by_id[block_id], file_id=file_id, parse_revision=parse_revision)
        for block_id in valid
    ]
    refs.extend(
        _missing_ref(block_id, file_id=file_id, parse_revision=parse_revision)
        for block_id in missing
    )
    if not valid:
        return UNVERIFIED_REPLY, refs
    return payload.answer, refs


def _answer_prompt(question: str, candidates: tuple[retrieval.Candidate, ...]) -> str:
    """把问题与前几个候选块拼成一次结构化问答的提示。

    每个候选两行：带编号、页码、章节的抬头，和压成一行的正文。每行都带换行，
    候选与问题之间因此空一行，与 prompts/answer_user.txt 的排版对齐。
    """
    lines: list[str] = []
    for index, candidate in enumerate(candidates, start=1):
        block = candidate.block
        section = " / ".join(block["section_path"])
        head = f"[{index}] 块编号 {block['id']}｜第 {block['page']} 页"
        if section:
            head += f"｜{section}"
        lines.append(head)
        lines.append(" ".join(block["text"].split())[:CANDIDATE_TEXT_LIMIT])
    blocks = "".join(f"{line}\n" for line in lines)
    return ANSWER_USER_TEMPLATE.format(candidates=blocks, question=question)


async def _ask_structured(
    session_id: str,
    settings: ModelSettings,
    question: str,
    candidates: tuple[retrieval.Candidate, ...],
) -> AnswerPayload | None:
    """非流式生成一次结构化答案，上游错误交给调用方转成 SSE error。"""
    messages: list[ChatMessage] = [
        {"role": "system", "content": ANSWER_SYSTEM},
        {"role": "user", "content": _answer_prompt(question, candidates)},
    ]
    completion: Completion = await complete(settings, messages, timeout_seconds=CHAT_TIMEOUT)
    _log_usage(session_id, completion.usage)
    return _parse_answer(completion.text)


async def _paper_reply(
    session_id: str,
    settings: ModelSettings,
    question: str,
    doc: BlocksDoc,
) -> tuple[str, list[schemas.MessageRef]]:
    """单篇问答：检索候选，必要时改写一次关键词，再让模型按候选作答。

    本轮所有检索与引用都基于传进来的同一份快照，候选不会跨文件。
    """
    result = retrieval.retrieve(doc["blocks"], question)
    rewritten = False
    if not result.valid_terms:
        # 触发规则：原问题在这篇文献里一个有效词都命中不了（典型是中文问英文论文）
        rewrite = await retrieval.rewrite_query(settings, question)
        _log_usage(session_id, rewrite.usage)
        rewritten = True
        if rewrite.terms:
            result = retrieval.retrieve(doc["blocks"], question, extra_terms=rewrite.terms)

    ranked = ",".join(f"{item.block['id']}:{item.score:.2f}" for item in result.candidates)
    logger.info(
        "retrieval session=%s file=%s rewritten=%s terms=%s candidates=%s",
        session_id,
        doc["file_id"],
        rewritten,
        ",".join(result.terms) or "-",
        ranked or "-",
    )
    if not result.candidates:
        return NO_EVIDENCE_REPLY, []

    payload = await _ask_structured(session_id, settings, question, result.candidates)
    return _validated_reply(
        payload,
        result.candidates,
        file_id=doc["file_id"],
        parse_revision=doc["parse_revision"],
    )


async def _ensure_paper(session_id: str, file_id: str) -> None:
    """确认文件没被删、属于会话所在项目。跨项目与不存在回同一个 404，不泄露存在性。"""
    async with SessionFactory() as db:
        row = await db.get(Session, session_id)
        if row is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
        file_row = await db.get(FileRow, file_id)
        if (
            file_row is None
            or file_row.deleted_at is not None
            or file_row.project_id != row.project_id
        ):
            raise ApiError(ErrorCode.FILE_MISSING, "文件不在当前会话里")


async def _load_paper(session_id: str, file_id: str) -> BlocksDoc:
    """校验归属并读一次解析快照。产物不在或读不出来按解析未完成报。"""
    await _ensure_paper(session_id, file_id)
    out_dir = DERIVED_DIR / file_id
    if not (out_dir / "blocks.json").is_file():
        raise ApiError(ErrorCode.PARSE_INCOMPLETE, "文件还没有解析完成")
    try:
        return await asyncio.to_thread(load_blocks, out_dir)
    except (OSError, ValueError) as exc:
        raise ApiError(ErrorCode.PARSE_INCOMPLETE, "解析结果无法读取，请重新解析") from exc


async def prepare_stream(session_id: str, file_id: str | None = None) -> None:
    """流式开跑前的检查：会话还在、没人占用、模型已配置，带文件时再查文件与产物。

    检查放在返回 SSE 之前做，这样 404 / 409 / 412 走正常状态码，不会变成半截流。
    """
    async with SessionFactory() as db:
        if await db.get(Session, session_id) is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
    if _lock_for(session_id).locked():
        raise ApiError(ErrorCode.SESSION_BUSY)
    if file_id:
        await _ensure_paper(session_id, file_id)
        if not (DERIVED_DIR / file_id / "blocks.json").is_file():
            raise ApiError(ErrorCode.PARSE_INCOMPLETE, "文件还没有解析完成")
    _load_settings()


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


async def _paper_events(
    session_id: str,
    content: str,
    *,
    paper: BlocksDoc,
    first_turn: bool,
    settings: ModelSettings,
) -> AsyncIterator[dict[str, object]]:
    """单篇问答的一轮：检索、生成、校验、发 text，落库后发 done。"""
    try:
        reply, refs = await _paper_reply(session_id, settings, content, paper)
    except ProviderError as exc:
        yield {"type": "error", "message": str(exc)}
        return
    yield {"type": "text", "delta": reply}
    result = await _write_turn(
        session_id,
        content,
        reply,
        first_turn=first_turn,
        user_refs=[{"kind": "file", "file_id": paper["file_id"]}],
        assistant_refs=refs,
    )
    yield {"type": "done", **schemas.turn_out(result.session, result.user, result.assistant)}


async def _plain_events(
    session_id: str,
    content: str,
    *,
    messages: list[ChatMessage],
    first_turn: bool,
    settings: ModelSettings,
) -> AsyncIterator[dict[str, object]]:
    """普通聊天的一轮：逐段转发模型流，收尾落两条消息。"""
    parts: list[str] = []
    usage: TokenUsage | None = None
    events = stream_complete(settings, messages, timeout_seconds=CHAT_TIMEOUT)
    try:
        async for event in events:
            if event["type"] == "usage":
                usage = event["usage"]
                continue
            if event["type"] == "text":
                parts.append(event["delta"])
            yield {"type": event["type"], "delta": event["delta"]}
    except ProviderError as exc:
        yield {"type": "error", "message": str(exc)}
        return
    finally:
        # 浏览器断开时不留上游连接，关流由 client 里的 finally 接着做
        await events.aclose()

    _log_usage(session_id, usage)
    reply = "".join(parts).strip()
    if not reply:
        yield {"type": "error", "message": "模型没有返回内容"}
        return
    result = await _write_turn(session_id, content, reply, first_turn=first_turn)
    yield {"type": "done", **schemas.turn_out(result.session, result.user, result.assistant)}


async def stream_turn(
    session_id: str,
    content: str,
    *,
    model: str | None = None,
    file_id: str | None = None,
) -> AsyncIterator[dict[str, object]]:
    """跑一轮流式对话，结束时两条消息一起落库。

    带 file_id 走单篇问答：先检索候选、校验引用，再把整段答案作为一次 text 推出；
    不带 file_id 仍是原来的普通聊天，逐段推模型流。
    事件形状：{type: reasoning|text, delta}、{type: error, message}、{type: done, session, user, assistant}。
    落库在收尾那一步；中途断开或上游报错都不写半轮。
    """
    lock = _lock_for(session_id)
    if lock.locked():
        raise ApiError(ErrorCode.SESSION_BUSY)
    async with lock:
        paper = await _load_paper(session_id, file_id) if file_id else None
        messages, first_turn, settings = await _prepare(session_id, content, model)
        if paper is not None:
            async for event in _paper_events(
                session_id,
                content,
                paper=paper,
                first_turn=first_turn,
                settings=settings,
            ):
                yield event
            return
        async for event in _plain_events(
            session_id,
            content,
            messages=messages,
            first_turn=first_turn,
            settings=settings,
        ):
            yield event
