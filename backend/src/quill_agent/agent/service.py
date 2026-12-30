"""S2 的会话回合与单篇问答：读历史、检索、调模型、一轮两条消息一起落库。

模型请求期间不持有数据库事务；成功才写，失败不留半轮。同一会话的回合串行，
后到的请求直接回忙，不会把两条消息插到别人中间。
"""

import asyncio
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping, Sequence
from contextlib import aclosing, contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas, skills
from quill_agent.agent import (
    governance,
    pauses,
    procedure_review,
    reading,
    studio_tools,
    tracing,
    vision,
)
from quill_agent.agent.coverage import supplement
from quill_agent.agent.graph import (
    DEFAULT_MAX_STEPS,
    NO_EVIDENCE_REPLY,
    PROJECT_MAX_STEPS,
    UNVERIFIED_REPLY,
    AgentRunConfig,
    AgentState,
    CheckpointHooks,
    ResearchGraph,
    build_research_graph,
    stream_agent_run,
)
from quill_agent.agent.memory import MemoryPlan, read_memory
from quill_agent.agent.memory_selector import select_history
from quill_agent.agent.prompts import ANSWER_SYSTEM, ANSWER_USER_TEMPLATE
from quill_agent.agent.tools import NOTE_WRITE_FAILURES, ToolContext
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.config import DERIVED_DIR
from quill_agent.db.engine import SessionFactory
from quill_agent.db.models import File as FileRow
from quill_agent.db.models import Message, Project, ResearchPause, Session, new_id, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.markdown_source import is_markdown, paragraph_label
from quill_agent.model_providers.client import (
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
from quill_agent.model_providers.settings import ModelSettings, SettingsError, load_settings
from quill_agent.parse import load_blocks
from quill_agent.reading_doc import SourceLocator
from quill_agent.retrieval.hybrid import PgHybridRetriever, has_searchable_chunks
from quill_agent.retrieval.protocol import RetrievedChunk, SearchRequest, SearchResult
from quill_agent.studio import source

from . import retrieval

# 一次回合带多少条近期消息。20 条即 10 个完整轮，超出只保留最近这段
HISTORY_MESSAGE_LIMIT = 20

# 会话名取首轮用户文字的前 40 个字符
TITLE_LIMIT = 40

# 引用片段留多长。够人对着原文核一句，又不会把整段塞进 refs
SNIPPET_LIMIT = 160

# 单个候选块进提示词的上限，防止一个长块独占上下文
CANDIDATE_TEXT_LIMIT = 1200

# 混合检索（方案 D 父块展开）单条上下文进提示词的保护上限与总 Token 预算
HYBRID_CANDIDATE_TEXT_LIMIT = 2400
HYBRID_TOKEN_BUDGET = 2400

# 每会话一把进程内的锁。单进程够用，多进程部署要换成数据库行锁
_LOCKS: dict[str, asyncio.Lock] = {}

# 研究 Agent 挂起审批表：(session_id, approval_id) -> 审批裁决 Future
_PENDING_APPROVALS: dict[tuple[str, str], asyncio.Future[bool]] = {}

# 研究 Agent 需直接透传到 SSE 的运行期事件类型
_PASSTHROUGH_AGENT_EVENTS: frozenset[str] = frozenset(
    {"reasoning", "tool_call", "tool_result", "approval_resolved", "vision_reply"}
)

logger = logging.getLogger(__name__)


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


@dataclass(frozen=True, slots=True)
class _HybridTarget:
    """一次混合检索问答的范围上下文：所属项目与可选单篇文件。"""

    project_id: str
    file_id: str | None = None
    has_chunks: bool = True

    @property
    def file_ids(self) -> tuple[str, ...] | None:
        """单篇模式限定 file_ids，全项目模式返回 None。"""
        return (self.file_id,) if self.file_id is not None else None

    @property
    def user_refs(self) -> list[schemas.MessageRef]:
        """单篇模式在用户消息挂 file ref，全项目模式不锁单篇。"""
        if self.file_id is None:
            return []
        return [{"kind": "file", "file_id": self.file_id}]


@dataclass(frozen=True, slots=True)
class _FileCandidate:
    """全项目无索引回退路径下带文件元信息的单块候选。"""

    cid: str
    file_id: str
    file_name: str
    parse_revision: int
    candidate: retrieval.Candidate
    file_rank: int = 0


def _build_retriever() -> PgHybridRetriever:
    """构造线上混合检索器；单测可 monkeypatch 本函数注入离线检索器。"""
    return PgHybridRetriever()


def _build_agent_graph(tool_ctx: ToolContext, settings: ModelSettings) -> ResearchGraph:
    """构造 6 节点研究 Agent 状态图；单测可 monkeypatch 本函数注入离线假模型。"""
    return build_research_graph(tool_ctx=tool_ctx, settings=settings)


def submit_approval_decision(
    session_id: str,
    approval_id: str,
    *,
    approved: bool,
    accepted_steps: list[int] | None = None,
) -> schemas.ApprovalDecisionOut:
    """提交人工审批裁决并唤醒挂起中的研究 Agent 流。"""
    future = _PENDING_APPROVALS.get((session_id, approval_id))
    if future is None:
        raise ApiError(ErrorCode.APPROVAL_MISSING)
    if future.done() or (isinstance(future, _Approval) and future.inbox and future.inbox.stopping):
        raise ApiError(ErrorCode.APPROVAL_RESOLVED)
    if approved and isinstance(future, _Approval) and future.studio:
        future.studio.authorize(approval_id, accepted_steps)
    elif accepted_steps is not None:
        raise ApiError(ErrorCode.LAYER_INVALID, "只有工作台提议支持逐项采纳")
    future.set_result(approved)
    return {"ok": True, "approval_id": approval_id, "approved": approved}


def _resolve_qa_scope(
    file_id: str | None,
    scope: schemas.ChatScope | None,
) -> schemas.ChatScope | None:
    """按约定确定问答范围：scope=='project' 跨全项目；否则有 file_id 锁单篇；其余走普通聊天。"""
    if scope == "project":
        return "project"
    if file_id:
        return "file"
    if scope == "file":
        raise ApiError(ErrorCode.FILE_MISSING, "单篇模式需要先打开文献")
    return None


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
        if row.role == "assistant" and (
            row.memory_excluded
            or (
                row.research_context
                and (
                    row.research_context.get("reading_stamp")
                    or row.research_context.get("agreement_ids")
                    or not row.research_context["enabled"]
                )
            )
        ):
            # 普通聊天没有活动文件绑定，排除整对批注问答。
            if messages and messages[-1]["role"] == "user":
                messages.pop()
            continue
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


async def create_session(
    db: AsyncSession, project_id: str, form: schemas.MemorySettings | None = None
) -> Session:
    """在项目里新建一个空会话，首轮对话后再用用户文字命名。"""
    if await db.get(Project, project_id) is None:
        raise ApiError(ErrorCode.PROJECT_MISSING)
    row = Session(id=new_id(), project_id=project_id, title="新会话")
    if form is not None:
        row.memory = form.stored()
    db.add(row)
    await db.commit()
    return row


async def update_memory(db: AsyncSession, session_id: str, form: schemas.MemorySettings) -> Session:
    """替换用户亲自设置的会话记忆，已开始的回合沿用发问时的快照。"""
    session = await db.get(Session, session_id)
    if session is None:
        raise ApiError(ErrorCode.SESSION_MISSING)
    if schemas.memory_out(session) != form.stored():
        session.memory_epoch = Session.memory_epoch + 1
    session.memory = form.stored()
    await db.commit()
    return session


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


async def run_turn(
    session_id: str,
    content: str,
    *,
    file_id: str | None = None,
    scope: schemas.ChatScope | None = None,
) -> TurnResult:
    """跑一轮对话。同一会话已有回合在跑时立即回 409。"""
    lock = _lock_for(session_id)
    if lock.locked():
        raise ApiError(ErrorCode.SESSION_BUSY)
    qa_scope = _resolve_qa_scope(file_id, scope)
    async with lock:
        if qa_scope is None:
            return await _turn_locked(session_id, content)
        return await _qa_turn_locked(session_id, content, file_id=file_id, qa_scope=qa_scope)


async def _turn_locked(session_id: str, content: str) -> TurnResult:
    """拿到锁后的完整流程：读历史、读设置、调模型、落库。"""
    messages, first_turn = await _read_history(session_id)
    settings = _load_settings()
    messages.append({"role": "user", "content": content})
    reply = await _ask_model(settings, messages)
    _log_usage(session_id, reply.usage)
    return await _write_turn(
        session_id, content, reply.text, first_turn=first_turn, model_id=_model_id(settings)
    )


async def _qa_turn_locked(
    session_id: str,
    content: str,
    *,
    file_id: str | None,
    qa_scope: schemas.ChatScope,
) -> TurnResult:
    """非流式问答回合：优先走混合检索，单篇无索引时回退 blocks.json。"""
    target: _HybridTarget | None = None
    paper: BlocksDoc | None = None
    if qa_scope == "project":
        target = await _resolve_project_target(session_id)
    else:
        assert file_id is not None
        target = await _hybrid_target_for_file(session_id, file_id)
        if target is None:
            paper = await _load_paper(session_id, file_id)

    first_turn = await _is_first_turn(session_id)
    settings = _load_settings()
    user_refs: list[schemas.MessageRef]
    try:
        if target is not None:
            reply, refs = await _dispatch_hybrid_reply(session_id, settings, content, target)
            user_refs = target.user_refs
        else:
            assert paper is not None
            reply, refs = await _paper_reply(session_id, settings, content, paper)
            user_refs = [{"kind": "file", "file_id": paper["file_id"]}]
    except ProviderError as exc:
        raise _provider_api_error(exc) from exc
    return await _write_turn(
        session_id,
        content,
        reply,
        first_turn=first_turn,
        model_id=_model_id(settings, reply),
        user_refs=user_refs,
        assistant_refs=refs,
    )


def _load_settings() -> ModelSettings:
    """一次回合开始时读一次设置，之后不再看文件。"""
    try:
        settings = load_settings()
    except SettingsError as exc:
        raise ApiError(ErrorCode.SETTINGS_UNREADABLE, str(exc)) from exc
    if not settings.configured:
        raise ApiError(ErrorCode.MODEL_NOT_CONFIGURED)
    return settings


async def _is_first_turn(session_id: str) -> bool:
    """快速问答只需判断是否命名，不加载历史回答和引用。会话归属已由范围校验确认。"""
    async with SessionFactory() as db:
        existing = await db.scalar(
            select(Message.id).where(Message.session_id == session_id).limit(1)
        )
        return existing is None


async def _read_history(session_id: str) -> tuple[list[ChatMessage], bool]:
    """读最近一段历史，读完立刻结束事务，模型请求期间不占连接。

    注意：rollback 会让 ORM 对象过期，所以消息必须在事务内就转成普通字典。
    """
    async with SessionFactory() as db:
        row = await db.get(Session, session_id)
        if row is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
        if not await governance.enabled(db, row):
            first = await db.scalar(
                select(Message.id).where(Message.session_id == session_id).limit(1)
            )
            return [], first is None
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


def _provider_api_error(exc: ProviderError) -> ApiError:
    """把上游 ProviderError 映射为对应的 HTTP 业务错误。"""
    if isinstance(exc, ProviderConfigError):
        return ApiError(ErrorCode.PROVIDER_BAD_REQUEST, str(exc))
    if isinstance(exc, ProviderAuthError):
        return ApiError(ErrorCode.PROVIDER_REJECTED, str(exc))
    if isinstance(exc, ProviderTimeoutError):
        return ApiError(ErrorCode.PROVIDER_TIMEOUT, str(exc))
    return ApiError(ErrorCode.PROVIDER_UNREACHABLE, str(exc))


async def _ask_model(settings: ModelSettings, messages: list[ChatMessage]) -> Completion:
    """直接 await SDK 的异步请求，把上游错误换成对应的 HTTP 状态。"""
    try:
        return await complete(settings, messages, timeout_seconds=CHAT_TIMEOUT)
    except ProviderError as exc:
        raise _provider_api_error(exc) from exc


def _model_id(settings: ModelSettings, verified_reply: str | None = None) -> str | None:
    """检索与研究的本地兜底文案没有模型署名，普通聊天不按正文判断。"""
    if verified_reply in (NO_EVIDENCE_REPLY, UNVERIFIED_REPLY, *NOTE_WRITE_FAILURES.values()):
        return None
    model_id = schemas.public_model_id(settings.model)
    if not model_id or model_id in (settings.api_key, settings.base_url):
        return None
    return None if settings.api_key in model_id.split("/") else model_id


@tracing.span("save")
async def _write_turn(  # noqa: PLR0913  落库边界，参数各自独立
    session_id: str,
    content: str,
    reply: str,
    *,
    first_turn: bool,
    model_id: str | None,
    user_refs: Sequence[schemas.MessageRef] | None = None,
    assistant_refs: Sequence[schemas.MessageRef] | None = None,
    research_context: schemas.ResearchContext | None = None,
    pause_id: str | None = None,
    policy: governance.Policy | None = None,
    trace: list[dict[str, Any]] | None = None,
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
            refs=schemas.message_refs.validate_python(list(user_refs or []), strict=True),
            created_at=now,
        )
        assistant = Message(
            id=new_id(),
            session_id=session_id,
            role="assistant",
            model_id=model_id,
            content=reply,
            refs=schemas.message_refs.validate_python(list(assistant_refs or []), strict=True),
            research_context=schemas.research_receipt.validate_python(
                research_context, strict=True
            ),
            created_at=now + timedelta(microseconds=1),
        )
        if first_turn:
            row.title = _title_of(content)
        row.updated_at = assistant.created_at
        if pause_id is not None:
            await pauses.consume(db, session_id, pause_id)
        assistant.memory_excluded = bool(
            (policy and policy.checklist)
            or governance.declaration(content)
            or (research_context and not research_context["enabled"])
            or not await governance.enabled(db, row)
        )
        if policy and trace and not assistant.memory_excluded and policy.epoch == row.memory_epoch:
            assistant.procedure_receipt = procedure_review.capture(
                assistant.refs, trace, policy.generation, policy.epoch
            )
        db.add_all([user, assistant])
        if (
            policy
            and policy.proposal
            and assistant.research_context
            and assistant.research_context["enabled"]
        ):
            await db.flush()
            if candidate_id := await governance.record(db, row, user, policy):
                assistant.research_context = {
                    **assistant.research_context,
                    "candidate_id": candidate_id,
                }

        tracing.committing()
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


def _inline_keys(
    payload: AnswerPayload, candidates: Sequence[str]
) -> tuple[list[str], list[str], dict[str, str]]:
    """标题里的 E 序号仅在本轮有效。只连到 citations 里也明确列出的候选。"""
    aliases = {f"E{i}": cid for i, cid in enumerate(candidates, 1)}
    inline = set(re.findall(r"\[([Ee]\d+)\]", payload.answer.upper()))
    ids = list(
        dict.fromkeys(
            cid
            if cid in candidates
            else aliases.get(cid.upper(), cid)
            if cid.upper() in inline
            else cid
            for cid in payload.citations
        )
    )
    valid = [cid for cid in ids if cid in candidates]
    links = {cid: label for label, cid in aliases.items() if cid in valid and label in inline}
    return valid, [cid for cid in ids if cid not in candidates], links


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
    valid, missing, links = _inline_keys(payload, list(by_id))
    refs = [
        _evidence_ref(by_id[block_id], file_id=file_id, parse_revision=parse_revision)
        for block_id in valid
    ]
    for cid, ref in zip(valid, refs, strict=True):
        if cid in links:
            ref["evidence_ids"] = [links[cid]]
    refs.extend(
        _missing_ref(block_id, file_id=file_id, parse_revision=parse_revision)
        for block_id in missing
    )
    if not valid:
        return UNVERIFIED_REPLY, refs
    return payload.answer, refs


def _block_location(block: Block) -> str:
    """单块与项目回退共用位置单位。Markdown 的逻辑页不用于展示。"""
    if block["content_source"] == "markdown":
        return f"Markdown 第 {block['reading_order'] + 1} 段"
    return f"第 {block['page']} 页"


def _answer_prompt(question: str, candidates: tuple[retrieval.Candidate, ...]) -> str:
    """把问题与前几个候选块拼成一次结构化问答的提示。

    每个候选两行：带编号、位置、章节的抬头，和压成一行的正文。每行都带换行，
    候选与问题之间因此空一行，与 ANSWER_USER_TEMPLATE 的排版对齐。
    """
    lines: list[str] = []
    for index, candidate in enumerate(candidates, start=1):
        block = candidate.block
        section = " / ".join(block["section_path"])
        head = f"[E{index}] 块编号 {block['id']}｜{_block_location(block)}"
        if section:
            head += f"｜{section}"
        lines.append(head)
        lines.append(" ".join(block["text"].split())[:CANDIDATE_TEXT_LIMIT])
    blocks = "".join(f"{line}\n" for line in lines)
    return ANSWER_USER_TEMPLATE.format(candidates=blocks, question=question)


async def _ask_structured_prompt(
    session_id: str,
    settings: ModelSettings,
    prompt: str,
) -> AnswerPayload | None:
    """用拼好的用户提示发起非流式结构化问答，上游错误交给调用方处理。"""
    messages: list[ChatMessage] = [
        {"role": "system", "content": ANSWER_SYSTEM + settings.answer_instruction},
        {"role": "user", "content": prompt},
    ]
    async with tracing.span("model") as call:
        completion: Completion = await complete(settings, messages, timeout_seconds=CHAT_TIMEOUT)
        call.usage(completion.usage)
    _log_usage(session_id, completion.usage)
    return _parse_answer(completion.text)


async def _ask_structured(
    session_id: str,
    settings: ModelSettings,
    question: str,
    candidates: tuple[retrieval.Candidate, ...],
) -> AnswerPayload | None:
    """非流式生成一次结构化答案，上游错误交给调用方转成 SSE error。"""
    return await _ask_structured_prompt(session_id, settings, _answer_prompt(question, candidates))


def _page_label(locators: Sequence[SourceLocator]) -> str:
    """从 SourceLocator 列表提取页码标签，多页时输出起止页范围。"""
    pages = sorted({loc["page"] for loc in locators if loc["page"] > 0})
    if not pages:
        return ""
    if len(pages) == 1:
        return f"第 {pages[0]} 页"
    return f"第 {pages[0]}-{pages[-1]} 页"


def _hybrid_answer_prompt(
    question: str,
    hits: Sequence[RetrievedChunk],
    file_names: dict[str, str],
) -> str:
    """把混合检索命中的候选块拼成带文件名、页或段落、章节路径的结构化提示词。"""
    lines: list[str] = []
    for index, hit in enumerate(hits, start=1):
        parts = [f"[E{index}] 块编号 {hit.chunk_id}"]
        file_name = file_names.get(hit.file_id)
        if file_name:
            parts.append(f"文献 {file_name}")
        markdown = is_markdown(file_name or "") or (
            not file_name and any(loc["block_id"].startswith("md_") for loc in hit.source_locators)
        )
        location = (
            paragraph_label(loc["block_id"] for loc in hit.source_locators)
            if markdown
            else _page_label(hit.source_locators)
        )
        if location:
            parts.append(location)
        section = " / ".join(hit.section_path)
        if section:
            parts.append(section)
        lines.append("｜".join(parts))
        lines.append(" ".join(hit.context_text.split())[:HYBRID_CANDIDATE_TEXT_LIMIT])
    blocks = "".join(f"{line}\n" for line in lines)
    return ANSWER_USER_TEMPLATE.format(candidates=blocks, question=question)


def _locator_ref(loc: SourceLocator) -> schemas.MessageRef:
    """把精确 SourceLocator 映射为前端可跳页、可高亮精确行的 MessageRef。"""
    return {
        "kind": "evidence",
        "file_id": loc["file_id"],
        "parse_revision": loc["parse_revision"],
        "file_hash": loc["file_hash"],
        "block_id": loc["block_id"],
        "page": loc["page"],
        "line_start": loc["line_start"],
        "line_end": loc["line_end"],
        "snippet": " ".join(loc["quote"].split())[:SNIPPET_LIMIT],
        "locatable": True,
    }


def _missing_hybrid_ref(citation_id: str, *, file_id: str | None = None) -> schemas.MessageRef:
    """混合检索里模型伪造或未召回的编号只留编号并标不可定位。"""
    ref: schemas.MessageRef = {
        "kind": "evidence",
        "block_id": citation_id,
        "locatable": False,
    }
    if file_id:
        ref["file_id"] = file_id
    return ref


def _collect_locator_refs(
    cited_ids: Sequence[str],
    by_id: dict[str, RetrievedChunk],
    links: Mapping[str, str],
) -> list[schemas.MessageRef]:
    """把被模型引用的候选块展开为去重保序的精确行级 MessageRef 列表。"""
    refs: list[schemas.MessageRef] = []
    seen: dict[tuple[str, int, str, int, int | None, int | None], schemas.MessageRef] = {}
    for cid in cited_ids:
        for loc in by_id[cid].source_locators:
            key = (
                loc["file_id"],
                loc["parse_revision"],
                loc["block_id"],
                loc["page"],
                loc["line_start"],
                loc["line_end"],
            )
            if key not in seen:
                seen[key] = _locator_ref(loc)
                refs.append(seen[key])
            if cid in links:
                identifiers = seen[key].setdefault("evidence_ids", [])
                if links[cid] not in identifiers:
                    identifiers.append(links[cid])
    return refs


def _validated_hybrid_reply(
    payload: AnswerPayload | None,
    hits: Sequence[RetrievedChunk],
    *,
    single_file_id: str | None = None,
) -> tuple[str, list[schemas.MessageRef]]:
    """确定性校验混合检索引用：只接受本轮召回候选集合内的 ID，全伪造则回退 UNVERIFIED_REPLY。"""
    if payload is None:
        return UNVERIFIED_REPLY, []
    if payload.insufficient:
        return NO_EVIDENCE_REPLY, []
    if not payload.answer:
        return UNVERIFIED_REPLY, []

    by_id = {hit.chunk_id: hit for hit in hits}
    valid_ids, missing_ids, links = _inline_keys(payload, list(by_id))
    refs = _collect_locator_refs(valid_ids, by_id, links)
    has_valid = bool(refs)
    refs.extend(_missing_hybrid_ref(cid, file_id=single_file_id) for cid in missing_ids)
    if not has_valid:
        return UNVERIFIED_REPLY, refs
    return payload.answer, refs


async def _has_chunks_in_scope(
    db: AsyncSession,
    project_id: str,
    file_id: str | None = None,
) -> bool:
    """检查指定项目（或单篇文件）在数据库里是否已有可检索的子块索引。"""
    return await has_searchable_chunks(db, project_id, (file_id,) if file_id else None)


def _readable(name: str, status: str) -> bool:
    """Markdown 一次发布，PDF 快速版已可读，并兼容旧资料中的 done 状态。"""
    return status == "ready" if is_markdown(name) else status in {"ready", "enriching", "done"}


async def _hybrid_target_for_file(session_id: str, file_id: str) -> _HybridTarget | None:
    """单篇问答前检查该文件是否已建索引；无索引或离线单测未建库时返回 None 以回退 blocks.json。"""
    try:
        async with SessionFactory() as db:
            session_row = await db.get(Session, session_id)
            if session_row is None:
                return None
            file_row = await db.get(FileRow, file_id)
            if (
                file_row is None
                or file_row.deleted_at is not None
                or file_row.project_id != session_row.project_id
            ):
                return None
            if not _readable(file_row.name, file_row.status):
                raise ApiError(ErrorCode.PARSE_INCOMPLETE)
            project_id = session_row.project_id
            has_chunks = await _has_chunks_in_scope(db, project_id, file_id)
            await db.rollback()
            if not has_chunks:
                return None
            return _HybridTarget(project_id=project_id, file_id=file_id)
    except (SQLAlchemyError, OSError, RuntimeError):
        return None


async def _resolve_project_target(session_id: str) -> _HybridTarget:
    """校验会话存在并探测项目下是否已有混合检索索引。"""
    async with SessionFactory() as db:
        session_row = await db.get(Session, session_id)
        if session_row is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
        project_id = session_row.project_id
        has_chunks = await _has_chunks_in_scope(db, project_id)
        await db.rollback()
        return _HybridTarget(
            project_id=project_id,
            file_id=None,
            has_chunks=has_chunks,
        )


@tracing.span("retrieval")
async def _run_hybrid_search(
    target: _HybridTarget,
    query: str,
) -> tuple[SearchResult, dict[str, str]]:
    """执行混合检索并顺带查出命中文件的文件名；返回前结束只读事务。"""
    retriever = _build_retriever()
    request = SearchRequest(
        project_id=target.project_id,
        query=query,
        file_ids=target.file_ids,
        mode="rrf_rerank",
        token_budget=HYBRID_TOKEN_BUDGET,
    )
    async with SessionFactory() as db:
        result = await retriever.search(db, request)
        result = await supplement(db, request, result, DERIVED_DIR)
        hit_file_ids = {hit.file_id for hit in result.hits}
        current: dict[str, tuple[str, int]] = {}
        if hit_file_ids:
            rows = (
                await db.execute(
                    select(FileRow.id, FileRow.name, FileRow.parse_revision, FileRow.status).where(
                        FileRow.id.in_(hit_file_ids),
                        FileRow.project_id == target.project_id,
                        FileRow.deleted_at.is_(None),
                    )
                )
            ).all()
            current = {
                fid: (name, revision)
                for fid, name, revision, status in rows
                if _readable(name, status)
            }
        await db.rollback()
    # 重排期间原件可能被删除或换版。重新取文件名的同时核对可见性，避免把旧结果发给模型。
    hits = [
        hit
        for hit in result.hits
        if hit.file_id in current and current[hit.file_id][1] == hit.parse_revision
    ]
    return replace(result, hits=hits), {fid: meta[0] for fid, meta in current.items()}


async def _hybrid_reply(
    session_id: str,
    settings: ModelSettings,
    question: str,
    target: _HybridTarget,
) -> tuple[str, list[schemas.MessageRef]]:
    """走 PgHybridRetriever 混合检索、拼跨文献提示词、做确定性引用校验。"""
    result, file_names = await _run_hybrid_search(target, question)
    ranked = ",".join(f"{hit.chunk_id}:{hit.score:.3f}" for hit in result.hits)
    logger.info(
        "hybrid_retrieval session=%s project=%s file=%s mode=%s tokens=%d hits=%s",
        session_id,
        target.project_id,
        target.file_id or "*",
        result.mode_used,
        result.used_tokens,
        ranked or "-",
    )
    if not result.hits:
        return NO_EVIDENCE_REPLY, []

    prompt = _hybrid_answer_prompt(question, result.hits, file_names)
    payload = await _ask_structured_prompt(session_id, settings, prompt)
    async with tracing.span("verification") as step:
        reply = _validated_hybrid_reply(payload, result.hits, single_file_id=target.file_id)
        if reply[0] == UNVERIFIED_REPLY:
            step.status, step.reason = "failed", "unverified"
        return reply


@tracing.span("retrieval")
async def _load_project_block_candidates(
    project_id: str,
    question: str,
) -> tuple[_FileCandidate, ...]:
    """项目尚无 chunks 索引时，扫描活跃文件的 blocks.json 做平滑关键词回退。"""
    async with SessionFactory() as db:
        rows = (
            await db.execute(
                select(FileRow.id, FileRow.name, FileRow.parse_revision, FileRow.status)
                .where(FileRow.project_id == project_id, FileRow.deleted_at.is_(None))
                .order_by(FileRow.created_at, FileRow.id)
            )
        ).all()
        await db.rollback()

    collected: list[_FileCandidate] = []
    for fid, name, revision, status in rows:
        if not _readable(name, status):
            continue
        try:
            doc = await _read_current_blocks(fid, name, revision)
        except ApiError:
            continue
        found = await asyncio.to_thread(retrieval.retrieve, doc["blocks"], question)
        for rank, cand in enumerate(found.candidates):
            collected.append(
                _FileCandidate(
                    cid=f"{doc['file_id']}:{cand.block['id']}",
                    file_id=doc["file_id"],
                    file_name=name,
                    parse_revision=doc["parse_revision"],
                    candidate=cand,
                    file_rank=rank,
                )
            )
    # 各文献的关键词分数按篇计算。先比较每篇的首个命中，再填第二个，避免长文包下全部名额。
    collected.sort(
        key=lambda item: (
            item.file_rank,
            -item.candidate.score,
            item.file_id,
            item.candidate.block["page"],
            item.candidate.block["reading_order"],
            item.candidate.block["id"],
        )
    )
    return tuple(collected[: retrieval.TOP_K])


def _project_fallback_prompt(question: str, candidates: Sequence[_FileCandidate]) -> str:
    """拼全项目 blocks.json 回退路径的候选块提示词。"""
    lines: list[str] = []
    for index, item in enumerate(candidates, start=1):
        block = item.candidate.block
        parts = [
            f"[E{index}] 块编号 {item.cid}",
            f"文献 {item.file_name}",
            _block_location(block),
        ]
        section = " / ".join(block["section_path"])
        if section:
            parts.append(section)
        lines.append("｜".join(parts))
        lines.append(" ".join(block["text"].split())[:CANDIDATE_TEXT_LIMIT])
    blocks = "".join(f"{line}\n" for line in lines)
    return ANSWER_USER_TEMPLATE.format(candidates=blocks, question=question)


def _validated_project_fallback_reply(
    payload: AnswerPayload | None,
    candidates: Sequence[_FileCandidate],
) -> tuple[str, list[schemas.MessageRef]]:
    """校验全项目 blocks.json 回退路径的引用编号。"""
    if payload is None:
        return UNVERIFIED_REPLY, []
    if payload.insufficient:
        return NO_EVIDENCE_REPLY, []
    if not payload.answer:
        return UNVERIFIED_REPLY, []

    by_id = {item.cid: item for item in candidates}
    valid, missing, links = _inline_keys(payload, list(by_id))
    refs = [
        _evidence_ref(
            by_id[cid].candidate,
            file_id=by_id[cid].file_id,
            parse_revision=by_id[cid].parse_revision,
        )
        for cid in valid
    ]
    for cid, ref in zip(valid, refs, strict=True):
        if cid in links:
            ref["evidence_ids"] = [links[cid]]
    refs.extend(_missing_hybrid_ref(cid) for cid in missing)
    if not valid:
        return UNVERIFIED_REPLY, refs
    return payload.answer, refs


async def _project_blocks_fallback_reply(
    session_id: str,
    settings: ModelSettings,
    question: str,
    *,
    project_id: str,
) -> tuple[str, list[schemas.MessageRef]]:
    """全项目无索引回退：无可用 blocks.json 或无候选时直接返回 NO_EVIDENCE_REPLY。"""
    candidates = await _load_project_block_candidates(project_id, question)
    if not candidates:
        return NO_EVIDENCE_REPLY, []
    prompt = _project_fallback_prompt(question, candidates)
    payload = await _ask_structured_prompt(session_id, settings, prompt)
    async with tracing.span("verification") as step:
        reply = _validated_project_fallback_reply(payload, candidates)
        if reply[0] == UNVERIFIED_REPLY:
            step.status, step.reason = "failed", "unverified"
        return reply


async def _dispatch_hybrid_reply(
    session_id: str,
    settings: ModelSettings,
    question: str,
    target: _HybridTarget,
) -> tuple[str, list[schemas.MessageRef]]:
    """有 chunks 走混合检索，全项目无索引时走 blocks.json 平滑回退。"""
    if target.has_chunks:
        return await _hybrid_reply(session_id, settings, question, target)
    return await _project_blocks_fallback_reply(
        session_id,
        settings,
        question,
        project_id=target.project_id,
    )


async def _paper_reply(
    session_id: str,
    settings: ModelSettings,
    question: str,
    doc: BlocksDoc,
) -> tuple[str, list[schemas.MessageRef]]:
    """单篇问答：检索候选，必要时改写一次关键词，再让模型按候选作答。

    本轮所有检索与引用都基于传进来的同一份快照，候选不会跨文件。
    """
    async with tracing.span("retrieval"):
        result = retrieval.retrieve(doc["blocks"], question)
    rewritten = False
    if not result.valid_terms:
        # 触发规则：原问题在这篇文献里一个有效词都命中不了（典型是中文问英文论文）
        async with tracing.span("model", "rewrite") as call:
            rewrite = await retrieval.rewrite_query(settings, question)
            call.usage(rewrite.usage)
        _log_usage(session_id, rewrite.usage)
        rewritten = True
        if rewrite.terms:
            async with tracing.span("retrieval"):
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
    async with tracing.span("verification") as step:
        reply = _validated_reply(
            payload,
            result.candidates,
            file_id=doc["file_id"],
            parse_revision=doc["parse_revision"],
        )
        if reply[0] == UNVERIFIED_REPLY:
            step.status, step.reason = "failed", "unverified"
        return reply


async def _ensure_paper(session_id: str, file_id: str) -> tuple[str, int]:
    """校验单篇归属与可读性，返回当前文件名与版本。跨项目与不存在回同一个 404。"""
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
        if not _readable(file_row.name, file_row.status):
            raise ApiError(ErrorCode.PARSE_INCOMPLETE)
        return file_row.name, file_row.parse_revision


async def _read_current_blocks(file_id: str, name: str, revision: int) -> BlocksDoc:
    """解析失败后可能仍保留旧文件，禁止把它当成本次提问的可用依据。"""
    try:
        doc = await asyncio.to_thread(load_blocks, DERIVED_DIR / file_id)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ApiError(ErrorCode.PARSE_INCOMPLETE, "解析结果无法读取，请重新解析") from exc
    if (
        doc["file_id"] != file_id
        or doc["parse_revision"] != revision
        or is_markdown(name) != (doc["engine"] == "markdown")
    ):
        raise ApiError(ErrorCode.PARSE_INCOMPLETE, "原文版本已变化，请等待解析完成")
    if is_markdown(name) and any(
        b["parse_revision"] != revision or b["content_source"] != "markdown" for b in doc["blocks"]
    ):
        raise ApiError(ErrorCode.PARSE_INCOMPLETE, "段落版本已变化，请重新解析")
    return doc


async def _load_paper(session_id: str, file_id: str) -> BlocksDoc:
    """校验归属后读取当前单篇快照。"""
    name, revision = await _ensure_paper(session_id, file_id)
    return await _read_current_blocks(file_id, name, revision)


async def prepare_stream(
    session_id: str,
    file_id: str | None = None,
    *,
    scope: schemas.ChatScope | None = None,
    mode: schemas.ChatMode | None = None,
    reader: schemas.StreamTurn | None = None,
) -> reading.Snapshot | None:
    """流式开跑前的检查：会话还在、没人占用、模型已配置，单篇模式再查文件与产物或索引。

    检查放在返回 SSE 之前做，这样 404 / 409 / 412 走正常状态码，不会变成半截流。
    """
    async with SessionFactory() as db:
        session_row = await db.get(Session, session_id)
        if session_row is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
        project_id = session_row.project_id
        await db.rollback()
    if _lock_for(session_id).locked():
        raise ApiError(ErrorCode.SESSION_BUSY)
    qa_scope = _resolve_qa_scope(file_id, scope)
    logger.debug(
        "prepare_stream session=%s scope=%s mode=%s",
        session_id,
        qa_scope or "plain",
        mode or "rag",
    )
    snapshot = None
    if reader:
        async with SessionFactory() as db:
            snapshot = await reading.capture(db, project_id, reader)
        if snapshot and not qa_scope:
            raise ApiError(ErrorCode.LAYER_INVALID, "请指定单篇或全项目研究范围")
    if qa_scope == "file" and file_id:
        name, revision = await _ensure_paper(session_id, file_id)
        async with SessionFactory() as db:
            has_chunks = await _has_chunks_in_scope(db, project_id, file_id)
            await db.rollback()
        if not has_chunks:
            await _read_current_blocks(file_id, name, revision)
    _load_settings()
    return snapshot


def _turn_settings(model: str | None, effort: schemas.AnswerEffort) -> ModelSettings:
    """回答偏好只用在生成阶段，原始问题保留给搜索、记忆和会话标题。"""
    settings = _load_settings()
    instruction = {
        "fast": "\n回答时先给结论，尽量简短，保留必要依据。",
        "balanced": "",
        "deep": "\n回答时说明结论、关键依据与适用条件，必要时举例。",
    }[effort]
    return replace(
        settings,
        model=model or settings.model,
        supports_vision=settings.supports_vision and (model or settings.model) == settings.model,
        answer_instruction=instruction,
        expanded_context=effort == "deep",
    )


async def _hybrid_events(
    session_id: str,
    content: str,
    *,
    target: _HybridTarget,
    first_turn: bool,
    settings: ModelSettings,
) -> AsyncIterator[dict[str, object]]:
    """混合检索（单篇或全项目）的一轮：检索、生成、校验、发 text，落库后发 done。"""
    try:
        reply, refs = await _dispatch_hybrid_reply(session_id, settings, content, target)
    except ProviderError as exc:
        yield {"type": "error", "message": str(exc)}
        return
    yield {"type": "text", "delta": reply}
    result = await _write_turn(
        session_id,
        content,
        reply,
        first_turn=first_turn,
        model_id=_model_id(settings, reply),
        user_refs=target.user_refs,
        assistant_refs=refs,
    )
    yield {"type": "done", **schemas.turn_out(result.session, result.user, result.assistant)}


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
        model_id=_model_id(settings, reply),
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
) -> AsyncGenerator[dict[str, object]]:
    """普通聊天的一轮：逐段转发模型流，收尾落两条消息。"""
    parts: list[str] = []
    usage: TokenUsage | None = None
    events = stream_complete(settings, messages, timeout_seconds=CHAT_TIMEOUT)
    try:
        async with tracing.span("model") as call:
            async for event in events:
                if event["type"] == "usage":
                    usage = event["usage"]
                    call.usage(usage)
                    continue
                if event["type"] == "text":
                    parts.append(event["delta"])
                yield {"type": event["type"], "delta": event["delta"]}
            reply = "".join(parts).strip()
            if not reply:
                call.status, call.reason = "failed", "stream_error"
    except ProviderError as exc:
        yield {"type": "error", "message": str(exc)}
        return
    finally:
        # 浏览器断开时不留上游连接，关流由 client 里的 finally 接着做
        await events.aclose()

    _log_usage(session_id, usage)
    if not reply:
        yield {"type": "error", "message": "模型没有返回内容"}
        return
    result = await _write_turn(
        session_id, content, reply, first_turn=first_turn, model_id=_model_id(settings)
    )
    yield {"type": "done", **schemas.turn_out(result.session, result.user, result.assistant)}


async def _stream_qa_events(
    session_id: str,
    content: str,
    *,
    settings: ModelSettings,
    file_id: str | None,
    qa_scope: schemas.ChatScope,
) -> AsyncGenerator[dict[str, object]]:
    """流式问答分发：优先混合检索，单篇无索引时平滑回退 blocks.json。"""
    target: _HybridTarget | None = None
    paper: BlocksDoc | None = None
    if qa_scope == "project":
        target = await _resolve_project_target(session_id)
    else:
        assert file_id is not None
        target = await _hybrid_target_for_file(session_id, file_id)
        if target is None:
            paper = await _load_paper(session_id, file_id)

    first_turn = await _is_first_turn(session_id)
    if target is not None:
        async for event in _hybrid_events(
            session_id,
            content,
            target=target,
            first_turn=first_turn,
            settings=settings,
        ):
            yield event
        return
    assert paper is not None
    async for event in _paper_events(
        session_id,
        content,
        paper=paper,
        first_turn=first_turn,
        settings=settings,
    ):
        yield event


@dataclass(frozen=True, slots=True)
class _AgentRunContext:
    """单轮研究 Agent 流式执行所需的编译图、初始状态与落库元信息。"""

    graph: ResearchGraph
    thread_id: str
    initial_input: dict[str, Any]
    first_turn: bool
    user_refs: list[schemas.MessageRef]
    receipt: schemas.ResearchContext
    scope: pauses.RunScope
    studio: studio_tools.Session
    local_reply: str | None = None

    def action_scope(self) -> pauses.RunScope:
        """首次预演在原本无批注的文件上创建空层，校验时只认本次锁定的 v1。"""
        snapshot = self.scope.snapshot
        preview = self.studio.preview
        if (
            snapshot
            and snapshot.notes_version is None
            and preview
            and preview.file_id == snapshot.file_id
            and preview.kind == "notes"
            and preview.version == 1
        ):
            return replace(self.scope, snapshot=replace(snapshot, notes_version=1))
        return self.scope

    def checkpoints(self) -> CheckpointHooks:
        """断点随会话记忆开关启用。执行审批操作前始终核对来源。"""

        async def save_step(state: Mapping[str, Any]) -> None:
            if task := self.scope.pause:
                async with SessionFactory() as db:
                    await pauses.save(db, task, self.receipt, state)

        async def before_action() -> None:
            async with SessionFactory() as db:
                await pauses.prepare_action(db, self.action_scope())

        return CheckpointHooks(save_step, before_action, studio=self.studio)


async def _resolve_agent_scope(
    session_id: str,
    file_id: str | None,
    qa_scope: schemas.ChatScope,
    question: str,
    choice: pauses.Continuation,
) -> tuple[str, FileRow | None, MemoryPlan, bool, pauses.RunScope, skills.Selection]:
    """检查文献归属，在同一个短事务内挑选该范围的历史。"""
    async with SessionFactory() as db:
        session_row = await db.get(Session, session_id)
        if session_row is None:
            raise ApiError(ErrorCode.SESSION_MISSING)
        project_id = session_row.project_id
        file_row: FileRow | None = None
        if qa_scope == "file":
            if not file_id:
                raise ApiError(ErrorCode.FILE_MISSING, "文件不在当前会话里")
            file_row = await db.get(FileRow, file_id)
            if (
                file_row is None
                or file_row.deleted_at is not None
                or file_row.project_id != project_id
            ):
                raise ApiError(ErrorCode.FILE_MISSING, "文件不在当前会话里")
        if choice.snapshot:
            label = "reading_context" if choice.snapshot.payload else "active_file"
            async with tracing.span("prepare", label) as step:
                await reading.recheck(db, project_id, choice.snapshot, file_id)
                if choice.snapshot.truncated:
                    step.reason = "over_limit"
        visual = choice.snapshot and choice.snapshot.visual
        selected = (
            skills.Selection()
            if visual
            else skills.choose(await skills.library_for(db, project_id), "research", question)
        )
        scope = await pauses.begin(
            db, session_row, question, file_id, replace(choice, skill_digest=selected.digest)
        )
        if visual:
            first_turn = not await db.scalar(
                select(Message.id).where(Message.session_id == session_id).limit(1)
            )
            memory = MemoryPlan(False)
        else:
            stamp = choice.snapshot.stamp if choice.snapshot else None
            memory, first_turn = await read_memory(
                db, session_row, file_id, question, reading_stamp=stamp, policy=scope.policy
            )
        return project_id, file_row, memory, first_turn, scope, selected


async def _select_agent_history(
    memory: MemoryPlan, content: str, settings: ModelSettings
) -> MemoryPlan:
    if not memory.enabled or not memory.candidates:
        return memory
    async with tracing.span("model", "history") as call:
        memory = await select_history(memory, content, settings)
        call.tokens = memory.selection_tokens
        if memory.selection == "fallback":
            call.status, call.reason = "failed", "provider_unavailable"
        return memory


def _restore_questions(memory: MemoryPlan, ids: list[str]) -> list[str]:
    # 旧断点也只按已选 ID 取本轮范围内的历史，保持选择顺序，不重跑模型。
    candidates = {t.message_id: t.question for t in (*memory.recalled, *memory.candidates)}
    return [candidates[k] for k in ids if k in candidates]


def _attach_sources(
    initial: AgentState,
    receipt: schemas.ResearchContext,
    paper: FileRow | None,
    snapshot: reading.Snapshot | None,
) -> None:
    """模型只拿有界片段，持久回执只拿绑定摘要与计数。"""
    if paper:
        receipt["file_revision"] = paper.parse_revision
    if snapshot and snapshot.payload:
        if not snapshot.visual:
            initial["reading_payload"] = snapshot.payload
            initial["explain_marks"] = snapshot.explain
        receipt["reading_marks"] = snapshot.marks
        receipt["reading_stamp"] = snapshot.stamp
        receipt["reading_chars"] = len(snapshot.payload)
        receipt["reading_truncated"] = snapshot.truncated


async def _graph_for_turn(
    initial: AgentState,
    project_id: str,
    snapshot: reading.Snapshot | None,
    settings: ModelSettings,
) -> tuple[ResearchGraph, str | None]:
    """授权不传给工具或协作者，未获授权的图像问题本地回答。"""
    tool_ctx = ToolContext(
        project_id=project_id,
        session_factory=SessionFactory,
        derived_dir=DERIVED_DIR,
        retriever_factory=_build_retriever,
        reading=None if snapshot and snapshot.visual else snapshot,
    )
    if not snapshot or not snapshot.visual:
        return _build_agent_graph(tool_ctx, settings), None
    if isinstance(snapshot.visual, str):
        return _build_agent_graph(tool_ctx, settings), snapshot.visual
    if not settings.supports_vision:
        return _build_agent_graph(tool_ctx, settings), vision.NO_CAPABILITY
    async with SessionFactory() as db:
        file = await reading.recheck(db, project_id, snapshot)
        path = await source.pdf_path(db, file)
    initial["explain_marks"] = "crop"
    initial["team"] = False
    graph = build_research_graph(
        tool_ctx=tool_ctx,
        settings=settings,
        model_caller=vision.Once(path, snapshot.source_hash, snapshot.visual),
    )
    return graph, None


@tracing.span("prepare")
async def _prepare_agent_run(
    session_id: str,
    content: str,
    *,
    settings: ModelSettings,
    scoped_file_id: str | None,
    choice: pauses.Continuation,
) -> _AgentRunContext:
    """校验范围、读取近期历史与设置，构造研究 Agent 状态图与初始输入。"""
    qa_scope: schemas.ChatScope = "file" if scoped_file_id else "project"
    project_id, paper, memory, first_turn, scope, selected = await _resolve_agent_scope(
        session_id, scoped_file_id, qa_scope, content, choice
    )
    if scope.pause:
        tracing.pause_available()
    # 选择器只收问题片段，在读取历史的事务结束后调用。
    restored = scope.pause.payload if scope.pause and choice.resume_id else {}
    dynamic = bool(restored.get("dynamic")) if choice.resume_id else choice.dynamic
    # 等预算的两臂均不另发历史选择模型请求。
    if not dynamic and "step" not in restored and not (choice.snapshot and choice.snapshot.visual):
        memory = await _select_agent_history(memory, content, settings)
    user_refs: list[schemas.MessageRef] = (
        [{"kind": "file", "file_id": scoped_file_id}] if scoped_file_id else []
    )
    team_enabled = bool(restored.get("team")) if choice.resume_id else choice.team
    cfg = AgentRunConfig(
        project_id=project_id,
        session_id=session_id,
        scope=qa_scope,
        file_id=scoped_file_id,
        file_name=paper.name if paper else None,
        max_steps=(
            PROJECT_MAX_STEPS
            if qa_scope == "project" and not dynamic and not team_enabled
            else DEFAULT_MAX_STEPS
        ),
    )
    initial = cfg.build_initial_state(content, memory.messages())
    # 接续遵循原研究的选择，客户端不能临时扩大委派范围。
    initial["team"] = team_enabled
    if dynamic and not (choice.snapshot and choice.snapshot.visual):
        initial["team_policy"] = "dynamic"
    initial.update(
        brief=memory.brief,
        answer_instruction=settings.answer_instruction + selected.prompt,
        expanded_context=settings.expanded_context,
        recalled_questions=[turn.question for turn in memory.recalled],
    )
    receipt = memory.receipt()
    if "step" in restored:
        receipt = cast(schemas.ResearchContext, dict(restored["receipt"]))
        initial["completed_step"] = restored["step"]
        initial["recalled_questions"] = _restore_questions(memory, receipt["recalled_ids"])
    _attach_sources(initial, receipt, paper, choice.snapshot)
    graph, local_reply = await _graph_for_turn(initial, project_id, choice.snapshot, settings)
    if selected.names:
        receipt["skills"] = list(selected.names)
    if selected.skipped:
        receipt["skipped_skills"] = list(selected.skipped)
    if choice.resume_id:
        receipt["resumed_steps"] = int(restored.get("step", {}).get("step_count", 0))
    return _AgentRunContext(
        studio=studio_tools.Session(SessionFactory, settings),
        graph=graph,
        local_reply=local_reply,
        thread_id=f"{session_id}:{new_id()}",
        initial_input=dict(initial),
        first_turn=first_turn,
        user_refs=user_refs,
        receipt=receipt,
        scope=scope,
    )


def _log_agent_usage(session_id: str, raw_usage: object) -> None:
    """当研究 Agent 累计 total_tokens 大于 0 时写入 token 用量日志。"""
    if not isinstance(raw_usage, Mapping):
        return
    usage_map = cast(Mapping[str, Any], raw_usage)
    usage: TokenUsage = {
        "prompt_tokens": int(usage_map.get("prompt_tokens", 0)),
        "completion_tokens": int(usage_map.get("completion_tokens", 0)),
        "total_tokens": int(usage_map.get("total_tokens", 0)),
    }
    if usage["total_tokens"] > 0:
        _log_usage(session_id, usage)


class _Approval(asyncio.Future[bool]):
    def __init__(self, scope: pauses.RunScope, studio: studio_tools.Session | None) -> None:
        super().__init__()
        self.scope = scope
        self.studio = studio
        self.inbox = tracing.current_inbox()

    async def verify(self, approval_id: str) -> None:
        """核验来源、断点及工作副本。仅使失效的预演结束，不批准任何操作。"""
        try:
            async with SessionFactory() as db:
                await pauses.check_action(db, self.scope)
                if task := self.scope.pause:
                    current = await db.get(ResearchPause, task.id)
                    if (
                        not current
                        or current.session_id != self.scope.session_id
                        or current.stamp != task.stamp
                    ):
                        raise ApiError(ErrorCode.RESUME_EXPIRED)
                if self.studio:
                    await self.studio.verify(db, approval_id)
        except ApiError:
            # 过期的卡不再等待下一次点击。唤醒原生产者，让它释放自己的租约。
            if self.studio and not self.done():
                self.studio.expired = True
                self.set_result(False)
            raise


async def approval_available(session_id: str, approval_id: str, run_id: str | None = None) -> bool:
    """只读检查当前挂起请求。完成、停用或轮换后的旧记录没有审批能力。"""
    future = _PENDING_APPROVALS.get((session_id, approval_id))
    if future is None and run_id is None:
        raise ApiError(ErrorCode.APPROVAL_MISSING)
    if future is None or future.done():
        return False
    if not isinstance(future, _Approval):
        return run_id is None
    if run_id and (not future.inbox or future.inbox.run_id != run_id):
        return False
    await future.verify(approval_id)
    if future.inbox and not await future.inbox.allow_action():
        return False
    return not future.done()


@contextmanager
def _pending_approval(
    scope: pauses.RunScope, approval_id: str, studio: studio_tools.Session | None = None
) -> Iterator[asyncio.Future[bool]]:
    """登记待人工审批 Future，并在恢复或客户端取消断开时立即清理。"""
    key = (scope.session_id, approval_id)
    future = _Approval(scope, studio)
    _PENDING_APPROVALS[key] = future
    if inbox := tracing.current_inbox():
        inbox.watch_approval(future)
    try:
        yield future
    finally:
        _PENDING_APPROVALS.pop(key, None)
        if inbox:
            inbox.approval = None


async def _emit_agent_final(
    session_id: str,
    content: str,
    ctx: _AgentRunContext,
    final_event: Mapping[str, Any],
) -> AsyncGenerator[dict[str, object]]:
    """处理研究 Agent final 事件：先原子落库，再发 text 和 done。"""
    _log_agent_usage(session_id, final_event.get("usage"))
    reply = str(final_event.get("answer", ""))
    refs = cast(list[schemas.MessageRef], list(final_event.get("refs") or []))
    receipt = ctx.receipt.copy()
    if ctx.local_reply:
        receipt["response_origin"] = "local"
    receipt.update(
        compressed_count=int(final_event.get("compressed_count", 0)),
        steps=int(final_event.get("steps", 0)),
    )
    trace = cast(list[dict[str, Any]], final_event.get("tool_trace") or [])
    if ctx.scope.snapshot and any(t.get("name") == "read_annotations" for t in trace):
        receipt["reading_stamp"] = ctx.scope.snapshot.stamp
    receipt["searches"] = sum(t.get("name") == "search_project" for t in trace)
    receipt["reads"] = sum(t.get("name") == "read_file" for t in trace)
    receipt["registered"] = len({eid for t in trace for eid in t.get("evidence_ids", [])})
    receipt["tool_errors"] = sum(
        t.get("ok") is False and t.get("approved") is not False for t in trace
    )
    if team := cast(schemas.TeamReport | None, final_event.get("team_report")):
        receipt["team"] = team
        receipt["registered"] += team["registered"]
        receipt["searches"] += team["searches"]
        receipt["reads"] += team["reads"]
        receipt["tool_errors"] += team["tool_errors"]
    receipt["total_tokens"] = (final_event.get("usage") or {}).get("total_tokens") or None
    if receipt["total_tokens"] is not None:
        receipt["total_tokens"] += receipt.get("selection_tokens", 0)
    if meter := final_event.get("turn_budget"):
        receipt["turn_budget"] = meter
        receipt["total_tokens"] = meter["tokens"]
    result = await _write_turn(
        session_id,
        content,
        reply,
        first_turn=ctx.first_turn,
        model_id=None if ctx.local_reply else _model_id(ctx.studio.model, reply),
        user_refs=ctx.user_refs,
        assistant_refs=refs,
        research_context=receipt,
        pause_id=ctx.scope.pause.id if ctx.scope.pause else None,
        policy=ctx.scope.policy,
        trace=trace,
    )
    yield {"type": "text", "delta": reply}
    yield {"type": "done", **schemas.turn_out(result.session, result.user, result.assistant)}


@dataclass(slots=True)
class _SegmentResult:
    """单段 stream_agent_run 的收尾标记：待续跑裁决、最终结果或已上报错误。"""

    next_resume: dict[str, bool] | None = None
    final_event: dict[str, Any] | None = None
    errored: bool = False


def _record_denial(step: tracing.Step, studio: studio_tools.Session) -> None:
    inbox = tracing.current_inbox()
    if studio.expired:
        step.status, step.reason = "failed", "invalid_input"
    elif inbox and inbox.pending:
        step.status, step.reason = "interrupted", "cancelled"
    else:
        step.status, step.reason = "rejected", "user_rejected"


async def _run_agent_segment(
    ctx: _AgentRunContext,
    *,
    initial_input: Mapping[str, Any] | None,
    resume_decision: Mapping[str, Any] | None,
    outcome: _SegmentResult,
) -> AsyncGenerator[dict[str, object]]:
    """执行单段研究 Agent 流，透传过程事件并处理审批暂停或上游报错。"""

    run_gen = cast(
        AsyncGenerator[dict[str, Any]],
        stream_agent_run(
            ctx.graph,
            thread_id=ctx.thread_id,
            initial_input=initial_input,
            resume_decision=resume_decision,
            checkpoints=ctx.checkpoints(),
        ),
    )
    async with aclosing(run_gen) as run_stream:
        try:
            async for event in run_stream:
                ev_type = str(event.get("type", ""))
                if ev_type in _PASSTHROUGH_AGENT_EVENTS:
                    yield event
                elif ev_type == "approval_required":
                    with _pending_approval(
                        ctx.action_scope(),
                        str(event.get("approval_id", "")),
                        ctx.studio if event.get("tool") == studio_tools.NAME else None,
                    ) as future:
                        async with tracing.span("approval", str(event.get("tool", ""))) as step:
                            yield event
                            approved = await ctx.studio.wait(future)
                            if not approved:
                                _record_denial(step, ctx.studio)
                            outcome.next_resume = {"approved": approved}
                    return
                elif ev_type == "final":
                    outcome.final_event = event
        except ProviderError as exc:
            outcome.errored = True
            yield {"type": "error", "message": str(exc)}


async def _drive_agent_loop(
    session_id: str,
    content: str,
    ctx: _AgentRunContext,
) -> AsyncGenerator[dict[str, object]]:
    """驱动 stream_agent_run，支持同连接内一次或多次人工审批挂起与恢复。"""
    if ctx.local_reply:
        async with aclosing(
            _emit_agent_final(session_id, content, ctx, {"answer": ctx.local_reply})
        ) as events:
            async for event in events:
                yield event
        return
    initial_input: Mapping[str, Any] | None = ctx.initial_input
    resume_decision: Mapping[str, Any] | None = None

    while True:
        outcome = _SegmentResult()
        async with aclosing(
            _run_agent_segment(
                ctx,
                initial_input=initial_input,
                resume_decision=resume_decision,
                outcome=outcome,
            )
        ) as segment:
            async for event in segment:
                yield event
        if outcome.errored:
            return
        if outcome.next_resume is not None:
            initial_input = None
            resume_decision = outcome.next_resume
            continue
        if outcome.final_event is None:
            yield {"type": "error", "message": "研究助手未返回最终结果"}
            return
        async with aclosing(
            _emit_agent_final(session_id, content, ctx, outcome.final_event)
        ) as final_events:
            async for event in final_events:
                yield event
        return


async def _agent_stream_events(
    session_id: str,
    content: str,
    *,
    settings: ModelSettings,
    scoped_file_id: str | None,
    choice: pauses.Continuation,
) -> AsyncGenerator[dict[str, object]]:
    """研究 Agent 流式回合：准备状态图、驱动工具与审批事件并最终落库。"""
    try:
        ctx = await _prepare_agent_run(
            session_id,
            content,
            settings=settings,
            scoped_file_id=scoped_file_id,
            choice=choice,
        )
        # 纯读图只允许本次提问的一次请求，没有可采用追加指令的后续决策。
        if not (choice.snapshot and choice.snapshot.visual) and (
            inbox := tracing.open_inbox(SessionFactory)
        ):
            inbox.pause_id = ctx.scope.pause.id if ctx.scope.pause else None
            if choice.resume_id and inbox.pause_id:
                await inbox.resume()
        try:
            async with aclosing(_drive_agent_loop(session_id, content, ctx)) as stream:
                async for event in stream:
                    yield event
        finally:
            await ctx.studio.close()
    except ApiError as exc:
        yield {"type": "error", "message": exc.message}


async def stream_turn(  # noqa: PLR0913  流式回合公开入口，参数均为独立可选维度
    session_id: str,
    content: str,
    *,
    model: str | None = None,
    effort: schemas.AnswerEffort = "balanced",
    file_id: str | None = None,
    scope: schemas.ChatScope | None = None,
    mode: schemas.ChatMode | None = None,
    resume_id: str | None = None,
    team: bool = False,
    team_policy: str | None = None,
    snapshot: reading.Snapshot | None = None,
) -> AsyncGenerator[dict[str, object]]:
    """跑一轮流式对话，结束时两条消息一起落库。

    scope == "project" 走跨全项目问答；file_id 有值且非全项目走单篇问答；
    当具备问答范围且 mode == "agent" 时走 6 节点研究 Agent 流式执行（含人工审批恢复），
    否则沿用 Stage 2 混合检索或 blocks.json 回退；两者均为空仍是普通聊天。
    落库在收尾那一步；中途断开或上游报错都不写半轮。
    """
    lock = _lock_for(session_id)
    if lock.locked():
        raise ApiError(ErrorCode.SESSION_BUSY)
    qa_scope = _resolve_qa_scope(file_id, scope)
    if resume_id is not None and (mode != "agent" or qa_scope is None):
        yield {"type": "error", "message": ApiError(ErrorCode.RESUME_EXPIRED).message}
        return
    async with lock:
        settings = _turn_settings(model, effort)
        if qa_scope is not None:
            events = (
                _agent_stream_events(
                    session_id,
                    content,
                    settings=settings,
                    scoped_file_id=file_id if qa_scope == "file" else None,
                    choice=pauses.Continuation(
                        effort,
                        resume_id,
                        team=team,
                        dynamic=team_policy == "dynamic",
                        snapshot=snapshot,
                    ),
                )
                if mode == "agent"
                else _stream_qa_events(
                    session_id,
                    content,
                    settings=settings,
                    file_id=file_id,
                    qa_scope=qa_scope,
                )
            )
            async with aclosing(events) as stream:
                async for event in stream:
                    yield event
            return
        messages, first_turn = await _read_history(session_id)
        if settings.answer_instruction:
            messages.insert(0, {"role": "system", "content": settings.answer_instruction.strip()})
        messages.append({"role": "user", "content": content})
        async with aclosing(
            _plain_events(
                session_id,
                content,
                messages=messages,
                first_turn=first_turn,
                settings=settings,
            )
        ) as stream:
            async for event in stream:
                yield event


async def pending_research(session_id: str) -> list[schemas.PausedResearch]:
    """正在运行的进度不展示为已暂停。"""
    if _lock_for(session_id).locked():
        return []
    async with SessionFactory() as db:
        return await pauses.pending(db, session_id)


async def forget_research(session_id: str, task_id: str) -> None:
    """仅允许丢弃未运行的进度，既有对话保留。"""
    lock = _lock_for(session_id)
    if lock.locked():
        raise ApiError(ErrorCode.SESSION_BUSY)
    async with lock, SessionFactory() as db:
        await pauses.consume(db, session_id, task_id)
        await db.commit()
