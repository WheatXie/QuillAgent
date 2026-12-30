"""对话中的项目步骤审阅。项目约定和步骤共用乐观锁与记忆总开关。"""

import re
from collections.abc import Sequence
from hashlib import sha256
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from quill_agent import schemas
from quill_agent.agent import agreements, procedures
from quill_agent.db.models import File, Message, Project, Session, new_id
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.studio.types import Record

type Behavior = Literal[
    "source_before_claim",
    "units_before_comparison",
    "surface_conflict",
    "check_sample_scope",
    "mark_evidence_limitations",
]
type Signal = Literal["correction", "confirmation", "conflict"]
LABELS = {
    "check_source": "下结论前核对原文出处",
    "check_units": "比较数值前核对单位和量纲",
    "compare_conflicts": "并列核对相互冲突的证据",
    "check_sample": "核对样本范围和适用条件",
    "mark_limitations": "说明证据的局限性",
}


class SignalRef(Record):
    """反馈只指向本会话已提交的回答，工具状态由宿主解析。"""

    message_id: str = Field(min_length=1, max_length=32)
    behavior: Behavior
    signal: Signal


class Feedback(SignalRef, agreements.Revision):
    """客户端不得提供本次观察时间或执行状态。"""


class Observation(SignalRef):
    """项目审阅版本作为逻辑时钟，不受系统时间回拨影响。"""

    at: int


class Decision(agreements.Revision):
    """审阅针对完整视图的一项，改动需另行审批。"""

    behavior: Behavior
    action: Literal["approve", "reject", "revoke", "forget"]


class Source(Record):
    """只展示可追溯指针，原文仍留在原消息里。"""

    session_id: str
    message_id: str
    signal: Signal
    tool: str
    evidence_id: str
    file_id: str
    file_revision: int
    block_id: str


class Item(Record):
    """一项研究步骤及其支持来源。"""

    behavior: Behavior
    action: str
    label: str
    status: Literal["observing", "pending", "approved", "conflict", "stale", "rejected", "revoked"]
    sources: list[Source]


class View(agreements.Revision):
    """实验开关与当前会话可见的步骤。"""

    enabled: bool
    items: list[Item]
    eligible_message_ids: list[str] = Field(default_factory=list)


class Consent(Record):
    """已审阅的具体步骤、来源及适用任务发生变化时必须重新征求同意。"""

    status: Literal["approved", "rejected", "revoked"]
    stamp: str


def _stamp(item: Item) -> str:
    tasks = sorted(name for name, actions in procedures.TASKS.items() if item.action in actions)
    payload = item.model_dump_json(exclude={"status"})
    return sha256(f"{tasks}:{payload}".encode()).hexdigest()


class Ledger(Record):
    """只保存反馈指针。关闭后重新启用会轮换代号。"""

    generation: str = Field(default_factory=new_id)
    signals: list[Observation] = Field(default_factory=list, max_length=procedures.MAX_SOURCES)
    decisions: dict[Behavior, Consent] = Field(default_factory=dict)


def capture(
    refs: Sequence[schemas.MessageRef], trace: list[dict[str, Any]], generation: str, epoch: int
) -> dict[str, Any] | None:
    """只登记纯只读回合中实际进入最终引用的第一个受控来源。"""
    if not generation or any(
        t.get("name") not in procedures.READ_TOOLS | {"list_files"} or t.get("ok") is not True
        for t in trace
    ):
        return None
    reads = {
        eid: t["name"]
        for t in trace
        if t["name"] in procedures.READ_TOOLS
        for eid in t.get("evidence_ids", [])
    }
    for ref in refs:
        if (
            not ref.get("locatable")
            or not ref.get("file_hash")
            or not ref.get("block_id")
            or not ref.get("file_id")
        ):
            continue
        for eid in ref.get("evidence_ids", []):
            if eid in reads:
                return {
                    "generation": generation,
                    "epoch": epoch,
                    "evidence_id": eid,
                    "tool": reads[eid],
                    "block_id": ref.get("block_id"),
                    "file_id": ref.get("file_id"),
                }
    return None


def _receipt(current: agreements.View, generation: str, answer: Message) -> dict[str, Any] | None:
    receipt = answer.procedure_receipt
    context = answer.research_context or {}
    live = {i.id for i in current.items if i.status == "confirmed"}
    if (
        not receipt
        or receipt["generation"] != generation
        or not set(context.get("agreement_ids", [])).issubset(live)
    ):
        return None
    return receipt


def _active(session: Session, receipt: dict[str, Any]) -> bool:
    return session.memory_epoch == receipt["epoch"] and schemas.memory_out(session)["enabled"]


def _matches(file: File, answer: Message, receipt: dict[str, Any]) -> bool:
    return (
        not file.deleted_at
        and file.updated_at <= answer.created_at
        and file.status in ("ready", "enriching", "done")
        and any(
            ref.get("file_id") == file.id
            and ref.get("block_id") == receipt["block_id"]
            and ref.get("parse_revision") == file.parse_revision
            and ref.get("file_hash") == file.content_hash
            and receipt["evidence_id"] in ref.get("evidence_ids", [])
            and ref.get("locatable")
            for ref in answer.refs
        )
    )


async def _eligible_ids(
    db: AsyncSession, current: agreements.View, session: Session, generation: str
) -> list[str]:
    """只在显式审阅时检查本会话最近 40 份回执，不读取回答正文。"""
    if not generation:
        return []
    answers = (
        await db.scalars(
            select(Message)
            .options(defer(Message.content))
            .where(
                Message.session_id == session.id,
                Message.role == "assistant",
                Message.memory_excluded.is_(False),
                Message.procedure_receipt.is_not(None),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(40)
        )
    ).all()
    candidates = [
        (answer, receipt)
        for answer in answers
        if (receipt := _receipt(current, generation, answer)) and _active(session, receipt)
    ]
    ids = {receipt["file_id"] for _, receipt in candidates}
    if not ids:
        return []
    files = await db.scalars(
        select(File).where(File.project_id == session.project_id, File.id.in_(ids))
    )
    by_id = {f.id: f for f in files}
    return [
        answer.id
        for answer, receipt in candidates
        if (file := by_id.get(receipt["file_id"])) and _matches(file, answer, receipt)
    ]


async def _source(
    db: AsyncSession, current: agreements.View, project: Project, generation: str, signal: SignalRef
) -> Source | None:
    answer = await db.scalar(
        select(Message)
        .options(defer(Message.content))
        .join(Session)
        .where(
            Message.id == signal.message_id,
            Session.project_id == project.id,
            Message.role == "assistant",
            Message.memory_excluded.is_(False),
        )
    )
    if not answer:
        return None
    receipt = _receipt(current, generation, answer)
    if not receipt:
        return None
    session = await db.get(Session, answer.session_id)
    if not session or session.project_id != project.id or not _active(session, receipt):
        return None
    file = await db.get(File, receipt["file_id"])
    if not file or file.project_id != project.id or not _matches(file, answer, receipt):
        return None
    return Source(
        session_id=session.id,
        message_id=answer.id,
        signal=signal.signal,
        tool=receipt["tool"],
        evidence_id=receipt["evidence_id"],
        file_id=file.id,
        file_revision=file.parse_revision,
        block_id=receipt["block_id"],
    )


def _item(project: Project, key: Behavior, ledger: Ledger, sources: list[Source]) -> Item:
    action = procedures.ACTIONS[key]
    observed = {s.message_id: s.at for s in ledger.signals}
    events = [
        procedures.Event(
            project.id,
            s.session_id,
            observed[s.message_id],
            key,
            s.signal,
            s.message_id,
            s.tool,
            True,
        )
        for s in sources
    ]
    task = next(name for name, actions in procedures.TASKS.items() if action in actions)
    item = Item(
        behavior=key, action=action, label=LABELS[action], status="observing", sources=sources
    )
    if len(sources) != sum(s.behavior == key for s in ledger.signals):
        item.status = "stale"
    elif any(s.signal == "conflict" for s in sources):
        item.status = "conflict"
    elif procedures.derive(
        events, project_id=project.id, cutoff=project.memory_version + 1, task=task
    ):
        decision = ledger.decisions.get(key)
        item.status = decision.status if decision and decision.stamp == _stamp(item) else "pending"
    return item


async def _items(
    db: AsyncSession, current: agreements.View, project: Project, ledger: Ledger, generation: str
) -> list[Item]:
    groups: dict[Behavior, list[Source]] = {}
    for signal in ledger.signals:
        group = groups.setdefault(signal.behavior, [])
        if source := await _source(db, current, project, generation, signal):
            group.append(source)
    return [_item(project, key, ledger, sources) for key, sources in groups.items()]


def _decide(ledger: Ledger, view: View, form: Decision) -> None:
    key = form.behavior
    item = next((i for i in view.items if i.behavior == key), None)
    if not item:
        raise ApiError(ErrorCode.MEMORY_CONFLICT)
    if form.action == "forget":
        ledger.signals = [s for s in ledger.signals if s.behavior != key]
        ledger.decisions.pop(key, None)
    elif item.status == "pending" and form.action in ("approve", "reject"):
        ledger.decisions[key] = Consent(
            status="approved" if form.action == "approve" else "rejected", stamp=_stamp(item)
        )
    elif item.status == "approved" and form.action == "revoke":
        ledger.decisions[key] = Consent(status="revoked", stamp=_stamp(item))
    else:
        raise ApiError(ErrorCode.MEMORY_CONFLICT)


def _record(ledger: Ledger, form: Feedback, at: int) -> None:
    previous = next((s for s in ledger.signals if s.message_id == form.message_id), None)
    if previous:
        ledger.signals.remove(previous)
        ledger.decisions.pop(previous.behavior, None)
    if len(ledger.signals) >= procedures.MAX_SOURCES:
        raise ApiError(ErrorCode.MEMORY_CONFLICT, "已有五条来源，请先遗忘不再需要的步骤")
    ledger.decisions.pop(form.behavior, None)
    ledger.signals.insert(
        0,
        Observation(at=at, message_id=form.message_id, signal=form.signal, behavior=form.behavior),
    )


async def snapshot(
    db: AsyncSession,
    current: agreements.View,
    project: Project,
    session: Session,
    gate: agreements.Gate,
) -> tuple[View, Ledger | None, str]:
    """审阅、回执及研究提示依赖同一批核验后的来源。"""
    active = current.active and schemas.memory_out(session)["enabled"]
    ledger = Ledger.model_validate(project.procedures) if project.procedures and active else None
    generation = f"{gate.version}:{ledger.generation}" if ledger else ""
    items = await _items(db, current, project, ledger, generation) if ledger else []
    token = sha256(
        f"{session.id}:{session.memory_epoch}:{current.version}:{[(i.status, _stamp(i)) for i in items]}".encode()
    ).hexdigest()
    view = View(version=token, enabled=bool(ledger), items=items)
    return view, ledger, generation


async def review(
    db: AsyncSession, session_id: str, form: agreements.Switch | Feedback | Decision | None = None
) -> View:
    """不同项目、会话、版本间的审阅请求不可互换。"""
    session = await db.get(Session, session_id)
    if not session:
        raise ApiError(ErrorCode.SESSION_MISSING)
    current, version, gate = await agreements.load(db, session.project_id, lock=form is not None)
    project = await db.get_one(Project, session.project_id)
    view, ledger, generation = await snapshot(db, current, project, session, gate)
    if not form:
        view.eligible_message_ids = await _eligible_ids(db, current, session, generation)
        return view
    if (
        not current.active
        or not schemas.memory_out(session)["enabled"]
        or (not ledger and not isinstance(form, agreements.Switch))
    ):
        raise ApiError(ErrorCode.MEMORY_DISABLED)
    if view.version != form.version or not await agreements.advance(
        db, project.id, version, gate, True
    ):
        raise ApiError(ErrorCode.MEMORY_CONFLICT)
    if isinstance(form, agreements.Switch):
        ledger = (ledger or Ledger()) if form.enabled else None
    elif ledger and isinstance(form, Feedback):
        source = await _source(db, current, project, generation, form)
        if not source or source.session_id != session_id:
            raise ApiError(ErrorCode.MEMORY_CONFLICT)
        _record(ledger, form, version + 1)
    elif ledger and isinstance(form, Decision):
        _decide(ledger, view, form)
    project.procedures = ledger.model_dump() if ledger else None
    await db.flush()
    result = await review(db, session_id)
    await db.commit()
    return result


def _task(question: str) -> str:
    if re.search(
        r"不(?:要|必|用|再)|别再|禁止|无需|写入|保存|运行|执行|[“”`「」]|\b(?:not|never|save|run)\b",
        question,
        re.I,
    ):
        return ""
    if re.search(r"冲突|矛盾|不一致|conflict", question, re.I):
        return "paper_conflict_review"
    if re.search(r"局限|证据不足|证据边界|limitations?", question, re.I):
        return "evidence_limit_review"
    if re.search(r"比较|对比|compare", question, re.I):
        numeric = re.search(
            r"数值|单位|加速比|速度|延迟|内存|压力|耗时|吞吐|准确率|指标|latency|units?|speed|memory",
            question,
            re.I,
        )
        return "numeric_research_comparison" if numeric else "research_comparison"
    return ""


def checklist(view: View, question: str, file_id: str | None) -> str:
    """只选择本轮适用的固定短语，历史和工具输出均不参与任务判定。"""
    actions = procedures.TASKS.get(_task(question), set())
    labels = [
        item.label
        for item in view.items
        if item.status == "approved"
        and item.action in actions
        and (not file_id or all(s.file_id == file_id for s in item.sources))
    ]
    if not labels:
        return ""
    return "只读核对建议（以本轮要求为准，不提供证据或操作授权）" + "、".join(labels) + "。"
