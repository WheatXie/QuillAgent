"""表模型：根目录、文件索引、会话、消息。

字段变更走 Alembic 迁移，不在这里建表。
"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text, UniqueConstraint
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


class Root(Base):
    """用户打开过的一个工作目录，文件树以它为根。"""

    __tablename__ = "roots"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # 目录的绝对路径，同一个目录只登记一次
    path: Mapped[str] = mapped_column(String(1024), unique=True)
    # 界面上显示的名字，默认取目录名，用户可以改
    name: Mapped[str] = mapped_column(String(200))
    # 最近一次打开的时间，用来排最近使用列表
    last_opened_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    files: Mapped[list["File"]] = relationship(
        back_populates="root",
        cascade="all, delete-orphan",
    )
    sessions: Mapped[list["Session"]] = relationship(
        back_populates="root",
        cascade="all, delete-orphan",
    )


class File(Base):
    """根目录下的一个文件，是解析产物、标注、引用的挂载点。"""

    __tablename__ = "files"
    __table_args__ = (
        # 同一目录下路径唯一，重复扫描按它做 upsert
        UniqueConstraint("root_id", "rel_path", name="uq_files_root_id_rel_path"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    root_id: Mapped[str] = mapped_column(
        ForeignKey("roots.id", ondelete="CASCADE"),
        index=True,
    )
    # 相对根目录的路径，统一用 / 分隔，不存绝对路径
    rel_path: Mapped[str] = mapped_column(String(1024))
    # 文件类型，决定用哪个阅读器打开：pdf / markdown / text / image / other
    kind: Mapped[str] = mapped_column(String(16))
    # 文件字节数
    size_bytes: Mapped[int]
    # 文件内容的 sha256，用来判重和判断是否需要重新解析
    content_hash: Mapped[str] = mapped_column(String(64))
    # 文件自身的修改时间，与磁盘保持同步
    modified_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    root: Mapped[Root] = relationship(back_populates="files")


class Session(Base):
    """一次对话，全局一份列表，归属一个根目录。"""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # 会话属于哪个目录，决定检索范围与默认上下文
    root_id: Mapped[str] = mapped_column(
        ForeignKey("roots.id", ondelete="CASCADE"),
        index=True,
    )
    # 会话标题，首轮对话后自动生成，用户可改
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 最后一条消息的时间，列表按它倒序
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    root: Mapped[Root] = relationship(back_populates="sessions")
    messages: Mapped[list["Message"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )


class Message(Base):
    """会话里的一条消息，焦点跟着消息走，不放在会话上。"""

    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"),
        index=True,
    )
    # 角色：user / assistant / system
    role: Mapped[str] = mapped_column(String(16))
    # 消息正文，Markdown 原文
    content: Mapped[str] = mapped_column(Text)
    # 这条消息引用了什么：文件 id、文字块 id、标注 id 组成的数组
    refs: Mapped[list[Any]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session: Mapped[Session] = relationship(back_populates="messages")
