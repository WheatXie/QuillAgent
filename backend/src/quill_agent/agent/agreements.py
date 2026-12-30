"""项目约定的受限词表、来源核验和审阅事务。模型没有写入入口。"""

from hashlib import sha256
from typing import Literal, Self

from pydantic import Field, model_validator
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas
from quill_agent.agent import terminology
from quill_agent.db.models import Agreement, File, MemoryGate, Project, new_id
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.studio.types import Record

VALUES = {
    "pressure_unit": ("Pa", "kPa", "MPa"),
    "duration_unit": ("ms", "s"),
    "memory_unit": ("MB", "GB"),
    "language": ("中文", "英文"),
    "format": ("表格", "列表", "段落"),
}
MAX_ITEMS = 40


class Gate(Record):
    """全局开关和单调递增的审阅版本。"""

    enabled: bool = Field(strict=True)
    version: int = Field(strict=True, ge=0)


class Revision(Record):
    """客户端只回传当前视图的不透明版本。"""

    version: str = Field(pattern=r"^[a-f0-9]{64}$")


class Switch(Revision):
    """仅改变项目自身的设置。"""

    enabled: bool = Field(strict=True)


class Preference(Record):
    """只允许已知维度和对应选项。"""

    key: str = Field(max_length=64)
    value: str = Field(max_length=64)

    @property
    def identity(self) -> str:
        """同一项目内，名称大小写不能绕过冲突审阅。"""
        return self.key.casefold()

    @model_validator(mode="after")
    def known_pair(self) -> Self:
        """不同量纲的单位不能互换。"""
        if self.key not in VALUES:
            self.key, self.value = terminology.pair(self.key, self.value)
        elif self.value not in VALUES[self.key]:
            raise ValueError("请选择支持的偏好及取值")
        return self


class Add(Preference, Revision):
    """显式新增候选，文件版本由宿主读取。"""

    file_id: str | None = Field(default=None, min_length=1, max_length=32)


class Item(Preference):
    """来源指针与当前可用性。"""

    id: str
    confirmed: bool
    origin: Literal["manual", "extracted"]
    status: Literal["pending", "confirmed", "conflict", "stale"]
    session_id: str | None
    message_id: str | None
    file_id: str | None
    file_revision: int | None
    created_at: str


class View(Revision):
    """当前项目所有待审与已确认的约定。"""

    enabled: bool
    global_enabled: bool
    items: list[Item]

    @property
    def active(self) -> bool:
        """全局禁用优先于项目开启。"""
        return self.enabled and self.global_enabled


async def gate(db: AsyncSession, *, lock: bool = False) -> Gate:
    """读取唯一全局开关，缺失时拒绝使用记忆。"""
    record = await db.get(
        MemoryGate, 1, with_for_update={"read": True} if lock else None, populate_existing=True
    )
    if not record:
        raise ApiError(ErrorCode.MEMORY_DISABLED)
    return Gate(enabled=record.enabled, version=record.version)


async def switch_global(db: AsyncSession, form: Gate) -> Gate:
    """仅接受基于最新版本的修改。"""
    version = await db.scalar(
        update(MemoryGate)
        .where(MemoryGate.id == 1, MemoryGate.version == form.version)
        .values(enabled=form.enabled, version=MemoryGate.version + 1)
        .returning(MemoryGate.version)
    )
    if version is None:
        raise ApiError(ErrorCode.MEMORY_CONFLICT)
    await db.commit()
    return Gate(enabled=form.enabled, version=version)


def _item(row: Agreement, file: File | None) -> Item:
    stale = row.file_id is not None and (
        not file
        or file.deleted_at
        or file.parse_revision != row.file_revision
        or file.content_hash != row.file_hash
    )
    return Item(
        id=row.id,
        key=row.key,
        value=row.value,
        confirmed=row.confirmed,
        origin="extracted" if row.message_id else "manual",
        status="stale" if stale else "confirmed" if row.confirmed else "pending",
        session_id=row.session_id,
        message_id=row.message_id,
        file_id=row.file_id,
        file_revision=row.file_revision,
        created_at=schemas.iso(row.created_at),
    )


async def load(
    db: AsyncSession, project_id: str, *, lock: bool = False, session_enabled: bool | None = None
) -> tuple[View, int, Gate]:
    """版本同时绑定开关、项目、条目与来源有效性。读者不能用异项目的版本审阅。"""
    policy = await gate(db, lock=lock)
    project = await db.get(Project, project_id, with_for_update=lock, populate_existing=True)
    if not project:
        raise ApiError(ErrorCode.PROJECT_MISSING)
    digest = sha256(f"{policy.version}:{project_id}:{project.memory_version}".encode())
    # 仅显式审阅接口可以在停用后取回条目用于遗忘。
    if session_enabled is not None and not (
        session_enabled and policy.enabled and project.memory_enabled
    ):
        return (
            View(
                enabled=project.memory_enabled,
                global_enabled=policy.enabled,
                version=digest.hexdigest(),
                items=[],
            ),
            project.memory_version,
            policy,
        )
    rows = await db.execute(
        select(Agreement, File)
        .outerjoin(File, (File.id == Agreement.file_id) & (File.project_id == project_id))
        .where(Agreement.project_id == project_id)
        .order_by(Agreement.created_at, Agreement.id)
        .execution_options(populate_existing=True)
    )
    items = [_item(row, file) for row, file in rows]
    values: dict[str, set[str]] = {}
    for item in items:
        if item.status != "stale":
            values.setdefault(item.identity, set()).add(item.value)
    for item in items:
        if item.status != "stale" and len(values[item.identity]) > 1:
            item.status = "conflict"
        digest.update(item.model_dump_json().encode())
    return (
        View(
            enabled=project.memory_enabled,
            global_enabled=policy.enabled,
            version=digest.hexdigest(),
            items=items,
        ),
        project.memory_version,
        policy,
    )


async def view(db: AsyncSession, project_id: str) -> View:
    """只返回指定项目的选项与版本。"""
    return (await load(db, project_id))[0]


class Review(Revision):
    """按标识确认或遗忘，不能夹带未审阅的新值。"""

    item_id: str
    action: Literal["confirm", "forget"]


async def _review(db: AsyncSession, project_id: str, current: View, form: Review) -> None:
    target = next((item for item in current.items if item.id == form.item_id), None)
    if not target or (form.action == "confirm" and target.status == "stale"):
        raise ApiError(ErrorCode.MEMORY_CONFLICT)
    owned = Agreement.project_id == project_id
    if form.action == "forget":
        await db.execute(delete(Agreement).where(owned, Agreement.id == target.id))
        return
    # 明示保留这一项。其他同键候选与旧确认一并遗忘，之后不再回弹。
    others = [
        item.id
        for item in current.items
        if item.identity == target.identity and item.id != target.id
    ]
    if others:
        await db.execute(delete(Agreement).where(owned, Agreement.id.in_(others)))
    await db.execute(
        update(Agreement).where(owned, Agreement.id == target.id).values(confirmed=True)
    )


async def candidate(db: AsyncSession, project_id: str, form: Add) -> Agreement:
    """从本项目有效文件绑定版本，排除异项目文件。"""
    row = Agreement(project_id=project_id, key=form.key, value=form.value)
    if form.file_id:
        file = await db.get(File, form.file_id, populate_existing=True)
        if not file or file.project_id != project_id or file.deleted_at:
            raise ApiError(ErrorCode.FILE_MISSING)
        row.file_id, row.file_revision, row.file_hash = (
            file.id,
            file.parse_revision,
            file.content_hash,
        )
    return row


def can_add(current: View, form: Add) -> bool:
    """同一取值不重复提议，旧来源失效时允许重新声明。"""
    if form.key not in VALUES:
        custom = {item.identity for item in current.items if item.key not in VALUES}
        if len(custom | {form.identity}) > terminology.MAX_KEYS:
            return False
    return len(current.items) < MAX_ITEMS and not any(
        item.identity == form.identity and item.value == form.value and item.status != "stale"
        for item in current.items
    )


async def advance(
    db: AsyncSession, project_id: str, version: int, policy: Gate, enabled: bool
) -> bool:
    # PostgreSQL 在 load 中锁定开关和项目。SQLite 由带旧版本条件的更新收口。
    """仅在项目及全局版本都未变时推进审阅版本。"""
    changed = await db.scalar(
        update(Project)
        .where(
            Project.id == project_id,
            Project.memory_version == version,
            select(MemoryGate.id)
            .where(MemoryGate.id == 1, MemoryGate.version == policy.version)
            .exists(),
        )
        .values(memory_enabled=enabled, memory_version=version + 1)
        .execution_options(synchronize_session=False)
        .returning(Project.id)
    )
    return changed is not None


async def change(db: AsyncSession, project_id: str, form: Add | Switch | Review) -> View:
    """以项目为原子审阅边界，版本不符时拒绝整个请求。"""
    current, version, policy = await load(db, project_id, lock=True)
    if form.version != current.version:
        raise ApiError(ErrorCode.MEMORY_CONFLICT)
    if not current.active and (
        isinstance(form, Add) or (isinstance(form, Review) and form.action == "confirm")
    ):
        raise ApiError(ErrorCode.MEMORY_DISABLED)
    enabled = form.enabled if isinstance(form, Switch) else current.enabled
    if not await advance(db, project_id, version, policy, enabled):
        raise ApiError(ErrorCode.MEMORY_CONFLICT)
    if isinstance(form, Add):
        if not can_add(current, form):
            raise ApiError(
                ErrorCode.MEMORY_CONFLICT, "条目重复，或已达到 8 个自定义名称、40 条记录上限"
            )
        db.add(await candidate(db, project_id, form))
    elif isinstance(form, Review):
        await _review(db, project_id, current, form)
    elif not enabled:
        # 关闭项目记忆使旧工具回执及审批失效。保留指针供重新打开后审阅和遗忘。
        project = await db.get_one(Project, project_id)
        if project.procedures:
            project.procedures = {**project.procedures, "generation": new_id()}
    await db.flush()
    result = await view(db, project_id)
    await db.commit()
    return result
