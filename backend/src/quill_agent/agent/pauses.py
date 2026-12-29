"""断点只保存完整的研究步骤。模型连接、思考流、待审批请求和授权永不重放。"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Any, cast

from pydantic import TypeAdapter
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas, skills
from quill_agent.agent import governance
from quill_agent.agent.reading import Snapshot, recheck
from quill_agent.db.models import File, Message, ResearchPause, Session, new_id, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import ToolChatMessage

MAX_PAUSES = 5
MAX_BYTES = 3 * 1024 * 1024
VERSION = 1
_MESSAGES = TypeAdapter(list[ToolChatMessage])

# 明确列出可落盘的状态。审批与 reasoning 只能存在于当前连接。
_FIELDS = (
    "messages",
    "evidence_registry",
    "tool_trace",
    "step_count",
    "compressed_count",
    "window",
    "read_signature",
    "identical_batches",
    "usage",
    "force_final",
    "team_report",
    "turn_budget",
    "team_notes",
)


@dataclass(frozen=True)
class Continuation:
    """客户端只能选择已有进度，不能提交工具消息或证据表。"""

    effort: schemas.AnswerEffort
    resume_id: str | None = None
    skill_digest: str = ""
    team: bool = False
    dynamic: bool = False
    snapshot: Snapshot | None = None


@dataclass(frozen=True, slots=True)
class RunScope:
    """仅本轮使用的审批依据。关闭记忆时不创建持久断点。"""

    session_id: str
    file_id: str | None
    question: str
    stamp: str
    policy: governance.Policy
    pause: ResearchPause | None = None
    snapshot: Snapshot | None = None


def _resumable(task: ResearchPause, stamp: str) -> bool:
    return (
        task.stamp == stamp
        and task.payload.get("format") == VERSION
        and not task.payload.get("action_unconfirmed")
    )


async def _stamp(  # noqa: PLR0913  文件范围、阅读选择与记忆版本分别冻结
    db: AsyncSession,
    session: Session,
    file_id: str | None,
    skill_digest: str,
    snapshot: Snapshot | None = None,
    *,
    policy: governance.Policy | None = None,
) -> str:
    """单篇只核对这篇。全项目对全部活跃来源取版本指纹，换文献后要求重查。"""
    query = (
        select(File.id, File.name, File.content_hash, File.parse_revision, File.status)
        .where(File.project_id == session.project_id, File.deleted_at.is_(None))
        .order_by(File.id)
    )
    if file_id:
        query = query.where(File.id == file_id)
    sources = [list(row) for row in await db.execute(query)]
    # 首次打开 Studio 会给旧文件补登记原件哈希。仅以本轮已从磁盘核实的值补空位。
    if snapshot and snapshot.payload:
        for row in sources:
            if row[0] == snapshot.file_id and not row[2]:
                row[2] = snapshot.source_hash
    last_id = await db.scalar(
        select(Message.id)
        .where(Message.session_id == session.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
    )
    policy = policy or await governance.bind(db, session, "", None)
    scope = [session.project_id, schemas.memory_out(session), last_id, sources]
    # 迁移前未改过任何开关、没有项目约定的会话仍沿用原断点戳。
    baseline = sha256(f"0:{session.project_id}:0".encode()).hexdigest()
    if policy.version != baseline or session.memory_epoch:
        scope.extend((policy.version, session.memory_epoch))
    if skill_digest:
        scope.append(skill_digest)
    return sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()


async def begin(
    db: AsyncSession,
    session: Session,
    question: str,
    file_id: str | None,
    choice: Continuation,
) -> RunScope:
    """新回合先放入问题。继续时轮换 id，过期的第二次点击没有机会提交答案。"""
    policy = await governance.bind(
        db, session, question, choice.snapshot.file_id if choice.snapshot else file_id
    )
    stamp = await _stamp(db, session, file_id, choice.skill_digest, choice.snapshot, policy=policy)
    scope = RunScope(session.id, file_id, question, stamp, policy, snapshot=choice.snapshot)
    if not policy.enabled:
        if choice.resume_id:
            raise ApiError(ErrorCode.RESUME_EXPIRED)
        return scope
    if choice.resume_id:
        row = await db.get(ResearchPause, choice.resume_id)
        if (
            row is None
            or row.session_id != session.id
            or row.question != question
            or row.file_id != file_id
            or row.effort != choice.effort
            or row.payload.get("reading_stamp")
            != (choice.snapshot.stamp if choice.snapshot else None)
            or not _resumable(row, stamp)
        ):
            raise ApiError(ErrorCode.RESUME_EXPIRED)
        next_id = new_id()
        claimed = await db.scalar(
            update(ResearchPause)
            .where(ResearchPause.id == row.id, ResearchPause.session_id == session.id)
            .values(id=next_id, updated_at=utcnow())
            .returning(ResearchPause.id)
            .execution_options(synchronize_session=False)
        )
        if not claimed:
            raise ApiError(ErrorCode.RESUME_EXPIRED)
        current = await db.get(ResearchPause, next_id)
        await db.commit()
        return replace(scope, pause=current)

    # 每个会话最多保留最近五个未完成任务，成功回答不占名额。
    old = (
        select(ResearchPause.id)
        .where(ResearchPause.session_id == session.id)
        .order_by(ResearchPause.updated_at.desc(), ResearchPause.id.desc())
        .offset(MAX_PAUSES - 1)
    )
    await db.execute(delete(ResearchPause).where(ResearchPause.id.in_(old)))
    row = ResearchPause(
        session_id=session.id,
        question=question,
        file_id=file_id,
        stamp=stamp,
        effort=choice.effort,
        payload={
            "format": VERSION,
            **({"team": True} if choice.team else {}),
            **({"dynamic": True} if choice.dynamic else {}),
            **({"reading_stamp": choice.snapshot.stamp} if choice.snapshot else {}),
        },
    )
    db.add(row)
    await db.commit()
    return replace(scope, pause=row)


async def check_action(db: AsyncSession, scope: RunScope) -> None:
    """仅核验冻结的来源。重连或审批预检不得写入执行标记。"""
    session = await db.get(Session, scope.session_id)
    if session is None:
        raise ApiError(ErrorCode.RESUME_EXPIRED)
    library = await skills.library_for(db, session.project_id)
    digest = skills.choose(library, "research", scope.question).digest
    if scope.stamp != await _stamp(db, session, scope.file_id, digest, scope.snapshot):
        raise ApiError(ErrorCode.RESUME_EXPIRED)
    if scope.snapshot:
        await recheck(db, session.project_id, scope.snapshot, scope.file_id)


async def prepare_action(db: AsyncSession, scope: RunScope) -> None:
    """审批可能等很久。执行前再核对来源，并阻止崩溃后退回写入前的断点。"""
    await check_action(db, scope)
    task = scope.pause
    if not task:
        return
    current = await db.scalar(
        select(ResearchPause)
        .where(ResearchPause.id == task.id, ResearchPause.session_id == task.session_id)
        .with_for_update()
    )
    if current is None:
        raise ApiError(ErrorCode.RESUME_EXPIRED)
    # 同批可能有多项操作。仅完整保存整批结果后才撤销标记，超限回退也须保留。
    current.payload = {**current.payload, "action_unconfirmed": True}
    await db.commit()


async def save(
    db: AsyncSession,
    task: ResearchPause,
    receipt: schemas.ResearchContext,
    state: Mapping[str, Any],
) -> None:
    """仅写本轮工具请求和已配对的完整结果。系统提示词与已完成的旧回答不做副本。"""
    step = {k: state[k] for k in _FIELDS if k in state}
    messages = step.get("messages", [])
    cut = max((i + 1 for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
    step["messages"] = _MESSAGES.validate_python(messages[cut:], strict=True)
    for msg in step["messages"]:
        if msg.get("role") == "tool" and msg.get("name") == "read_annotations":
            msg["content"] = "标记资料仅本轮可用，请按需重新读取。"
    if "tool_trace" in step:
        step["tool_trace"] = [
            {
                key: value
                for key, value in call.items()
                if key in {"call_id", "name", "ok", "error", "evidence_ids"}
            }
            for call in step["tool_trace"]
        ]
    payload: dict[str, Any] = {
        "format": VERSION,
        **({"team": True} if task.payload.get("team") else {}),
        **({"dynamic": True} if task.payload.get("dynamic") else {}),
        **(
            {"reading_stamp": task.payload["reading_stamp"]}
            if task.payload.get("reading_stamp")
            else {}
        ),
        "receipt": schemas.research_receipt.validate_python(receipt, strict=True),
        "step": step,
    }
    # 异常大的批次不能拖垮会话持久化，保留此前的完整进度。
    if len(json.dumps(payload, ensure_ascii=False).encode()) > MAX_BYTES:
        # 回调逐轮创建数据库会话，task 是开头的快照，不能拿它覆盖后来已经保存的步骤。
        previous = await db.scalar(
            select(ResearchPause.payload)
            .where(ResearchPause.id == task.id, ResearchPause.session_id == task.session_id)
            .with_for_update()
        )
        if previous is None:
            raise ApiError(ErrorCode.RESUME_EXPIRED)
        payload = {**previous, "limited": True}
    saved = await db.scalar(
        update(ResearchPause)
        .where(ResearchPause.id == task.id, ResearchPause.session_id == task.session_id)
        .values(payload=payload, updated_at=utcnow())
        .returning(ResearchPause.id)
    )
    if not saved:
        raise ApiError(ErrorCode.RESUME_EXPIRED)
    await db.commit()


async def pending(db: AsyncSession, session_id: str) -> list[schemas.PausedResearch]:
    """每一组来源只核对一次，存储中的工具参数不通过这个接口下发。"""
    session = await db.get(Session, session_id)
    if not session:
        raise ApiError(ErrorCode.SESSION_MISSING)
    rows = await db.scalars(
        select(ResearchPause)
        .where(ResearchPause.session_id == session_id)
        .order_by(ResearchPause.updated_at.desc())
        .limit(MAX_PAUSES)
    )
    result: list[schemas.PausedResearch] = []
    stamps: dict[tuple[str | None, str], str] = {}
    library = await skills.library_for(db, session.project_id)
    policy = await governance.bind(db, session, "", None)
    for row in rows:
        digest = skills.choose(library, "research", row.question).digest
        key = (row.file_id, digest)
        if key not in stamps:
            stamps[key] = await _stamp(db, session, row.file_id, digest, policy=policy)
        step = row.payload.get("step", {})
        result.append(
            {
                "id": row.id,
                "question": row.question,
                "file_id": row.file_id,
                "effort": cast(schemas.AnswerEffort, row.effort),
                "steps": step.get("step_count", 0),
                "evidence": len(step.get("evidence_registry", {}).get("entries", [])),
                "limited": bool(row.payload.get("limited")),
                "resumable": policy.enabled and _resumable(row, stamps[key]),
                "updated_at": schemas.iso(row.updated_at),
            }
        )
        if row.payload.get("team"):
            result[-1]["team"] = True
        if row.payload.get("action_unconfirmed"):
            result[-1]["action_unconfirmed"] = True
    return result


async def consume(db: AsyncSession, session_id: str, task_id: str) -> None:
    """调用方事务同时提交两条完整消息和断点删除，失败时一起回滚。"""
    removed = await db.scalar(
        delete(ResearchPause)
        .where(ResearchPause.session_id == session_id, ResearchPause.id == task_id)
        .returning(ResearchPause.id)
    )
    if not removed:
        raise ApiError(ErrorCode.RESUME_EXPIRED)
