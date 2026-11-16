"""表模型：项目与文献。

字段变更走 Alembic 迁移，不在这里建表。
"""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from folio_api.db.base import Base


def new_id() -> str:
    """生成 12 位十六进制 id，够用且短。"""
    return uuid4().hex[:12]


def utcnow() -> datetime:
    """当前 UTC 时间。

    注意：SQLite 不保留时区，这里统一存不带时区的 UTC，读出后当 UTC 解释。
    """
    return datetime.now(UTC).replace(tzinfo=None)


class Workspace(Base):
    """研究项目，文献与后续会话都挂在它下面。"""

    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    documents: Mapped[list["Document"]] = relationship(
        back_populates="workspace",
        cascade="all, delete-orphan",
        order_by="Document.created_at",
    )


class Document(Base):
    """一篇文献，原文件落在 data/pdfs/<id>.pdf。"""

    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(1024))
    size_bytes: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    workspace: Mapped[Workspace] = relationship(back_populates="documents")
