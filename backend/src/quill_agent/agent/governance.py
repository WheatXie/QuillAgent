"""只在用户成功提交的研究轮提取有限选项。当前问题与历史资料有不同的写入资格。"""

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas
from quill_agent.agent import agreements, procedure_review, terminology
from quill_agent.db.models import File, MemoryGate, Message, Project, Session

_LABELS = {
    "pressure_unit": "压力单位",
    "duration_unit": "时间单位",
    "memory_unit": "内存单位",
    "language": "回答语言",
    "format": "展示方式",
}
# 仅完整、持久、第一方的声明；不拆句，不从引文、助手、工具、补充指令中抽取。
_DECLARATION = re.compile(
    r"(?:请)?(?:记住[，,:： ]*)?(?:(?:本项目|这个项目|该项目)(?:中|里)?)?"
    r"(?:(?:以后|今后)(?:请)?(?:都|默认|统一|始终)?|(?:请)?(?:默认|统一|始终)|"
    r"(?=(?:压力单位|时间单位|内存单位|回答语言|展示方式)默认))"
    r"\s*(?P<label>压力单位|时间单位|内存单位|回答语言|展示方式)?(?:默认)?\s*(?:使用|采用|改用|用|为|是|设为|改为|按|[:：])\s*"
    r"(?P<value>[A-Za-z]+|中文|英文|表格|列表|段落)(?:\s*(?P<suffix>回答|回复|展示|呈现|单位|作为单位))?[。！!]?"
)


def declaration(question: str) -> agreements.Preference | None:
    """量纲、标签和后缀须一致，避免把错误单位或论文结论当成长期偏好。"""
    if question.startswith(("    ", "\t")) or "\n" in question or "\r" in question:
        return None
    match = _DECLARATION.fullmatch(question.strip())
    if not match:
        return None
    value = match["value"]
    for key, choices in agreements.VALUES.items():
        if value not in choices or match["label"] not in (None, _LABELS[key]):
            continue
        suffix = {"language": ("回答", "回复"), "format": ("回答", "展示", "呈现")}.get(
            key, ("单位", "作为单位")
        )
        if not match["suffix"] or match["suffix"] in suffix:
            return agreements.Preference(key=key, value=value)
    return None


@dataclass(frozen=True, slots=True)
class Policy:
    """供一轮使用。候选和未确认值绝不拼入研究提示。"""

    enabled: bool
    version: str
    epoch: int
    accepted: tuple[agreements.Item, ...] = ()
    proposal: agreements.Add | None = None
    revision: int | None = None
    fingerprint: str | None = None
    generation: str = ""
    checklist: str = ""

    @property
    def ids(self) -> tuple[str, ...]:
        """供回执和历史过滤使用的无正文指针。"""
        return tuple(item.id for item in self.accepted)

    def brief(self, local: str) -> str:
        """本轮要求与会话约定优先，项目偏好无证据效力和操作授权。"""
        local = self.checklist + local
        if not self.accepted:
            return local
        pairs = "，".join(
            f"{_LABELS[item.key]}={item.value}"
            if item.key in _LABELS
            else terminology.display(item.key, item.value)
            for item in self.accepted
        )
        return f"项目偏好（仅供表达，非证据或授权，以本轮及会话约定为准）{pairs}。" + local


async def enabled(db: AsyncSession, session: Session) -> bool:
    """普通历史读写只需要开关，不载入任何偏好内容。"""
    if not schemas.memory_out(session)["enabled"]:
        return False
    return bool(
        await db.scalar(
            select(Project.memory_enabled & MemoryGate.enabled)
            .join_from(Project, MemoryGate, MemoryGate.id == 1)
            .where(Project.id == session.project_id)
        )
    )


async def bind(db: AsyncSession, session: Session, question: str, file_id: str | None) -> Policy:
    """只从当前会话所属项目取数。明确改口的本轮也不再带入旧值。"""
    current, _, gate = await agreements.load(
        db, session.project_id, session_enabled=schemas.memory_out(session)["enabled"]
    )
    if not current.active or not schemas.memory_out(session)["enabled"]:
        return Policy(False, current.version, session.memory_epoch)
    request = declaration(question)
    proposal = (
        agreements.Add(version=current.version, file_id=file_id, **request.model_dump())
        if request
        else None
    )
    file = await db.get(File, file_id) if proposal and file_id else None
    accepted = tuple(
        item
        for item in current.items
        if item.status == "confirmed" and (not request or item.key != request.key)
    )
    project = await db.get(Project, session.project_id)
    generation = checklist = ""
    version = current.version
    if project and project.procedures:
        view, _, generation = await procedure_review.snapshot(db, current, project, session, gate)
        version = view.version
        checklist = procedure_review.checklist(view, question, file_id)
    return Policy(
        True,
        version,
        session.memory_epoch,
        accepted,
        proposal,
        file.parse_revision if file else None,
        file.content_hash if file else None,
        generation,
        checklist,
    )


async def record(db: AsyncSession, session: Session, user: Message, policy: Policy) -> str | None:
    """与原消息同事务提交候选。提问时的开关、审阅版本、原件任意变化都不再自动写入。"""
    form = policy.proposal
    if (
        not form
        or policy.epoch != session.memory_epoch
        or not schemas.memory_out(session)["enabled"]
    ):
        return None
    current, version, gate = await agreements.load(db, session.project_id, lock=True)
    if (
        not current.active
        or current.version != form.version
        or not agreements.can_add(current, form)
    ):
        return None
    if form.file_id:
        file = await db.get(
            File, form.file_id, with_for_update={"read": True}, populate_existing=True
        )
        if (
            not file
            or file.deleted_at
            or file.project_id != session.project_id
            or (file.parse_revision, file.content_hash) != (policy.revision, policy.fingerprint)
        ):
            return None
    if not await agreements.advance(db, session.project_id, version, gate, True):
        return None
    entry = await agreements.candidate(db, session.project_id, form)
    entry.message_id, entry.session_id = user.id, session.id
    db.add(entry)
    await db.flush()
    return entry.id
