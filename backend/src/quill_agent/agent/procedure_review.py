"""对话中的项目步骤审阅。项目约定和步骤共用乐观锁与记忆总开关。"""

from hashlib import sha256

from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas
from quill_agent.agent import agreements
from quill_agent.db.models import Project, Session, new_id
from quill_agent.errors import ApiError, ErrorCode


class View(agreements.Revision):
    """实验开关与当前会话可见的步骤。"""

    enabled: bool
    items: list[str]


async def review(db: AsyncSession, session_id: str, form: agreements.Switch | None = None) -> View:
    """不同项目、会话、版本间的审阅请求不可互换。"""
    session = await db.get(Session, session_id)
    if not session:
        raise ApiError(ErrorCode.SESSION_MISSING)
    current, version, gate = await agreements.load(db, session.project_id, lock=form is not None)
    project = await db.get(Project, session.project_id)
    if not project:
        raise ApiError(ErrorCode.PROJECT_MISSING)
    active = current.active and schemas.memory_out(session)["enabled"]
    token = sha256(f"{session.id}:{session.memory_epoch}:{current.version}".encode()).hexdigest()
    if not form:
        return View(version=token, enabled=bool(project.procedures and active), items=[])
    if not active:
        raise ApiError(ErrorCode.MEMORY_DISABLED)
    if token != form.version or not await agreements.advance(db, project.id, version, gate, True):
        raise ApiError(ErrorCode.MEMORY_CONFLICT)
    if bool(project.procedures) != form.enabled:
        project.procedures = {"generation": new_id()} if form.enabled else None
    await db.flush()
    view = await review(db, session_id)
    await db.commit()
    return view
