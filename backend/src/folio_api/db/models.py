"""表模型：项目、虚拟目录、文件、会话、消息。

字段变更走 Alembic 迁移，不在这里建表。
"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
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


class Project(Base):
    """研究项目，磁盘上是 data/projects/<id>/ 一个真实目录。"""

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # 界面上显示的项目名，用户可改，磁盘目录名不跟着变
    name: Mapped[str] = mapped_column(String(200))
    # 磁盘目录的绝对路径，创建项目时按 DATA_DIR/projects/<id> 生成
    path: Mapped[str] = mapped_column(String(1024), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    dirs: Mapped[list["Dir"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    files: Mapped[list["File"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )


class Dir(Base):
    """项目里的虚拟文件夹。

    注意：文件夹只存在于数据库和磁盘目录两层，父子关系以 parent_id 为准。
    """

    __tablename__ = "dirs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
    )
    # 上一级文件夹，为空表示挂在项目根下
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("dirs.id", ondelete="CASCADE"),
        index=True,
        default=None,
    )
    # 文件夹名，同一级下不重名
    name: Mapped[str] = mapped_column(String(255))
    # 删除时间，为空表示还在。撤回窗口过后才真正清掉
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="dirs")
    files: Mapped[list["File"]] = relationship(back_populates="dir")


class File(Base):
    """项目里的一份文件，物理文件就在项目目录下，名字保持原名。

    解析产物放 data/derived/<id>/，与用户可见的目录分开。
    """

    __tablename__ = "files"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
    )
    # 所在文件夹，为空表示挂在项目根下
    dir_id: Mapped[str | None] = mapped_column(
        ForeignKey("dirs.id", ondelete="SET NULL"),
        index=True,
        default=None,
    )
    # 磁盘上的真实文件名，含扩展名
    name: Mapped[str] = mapped_column(String(255))
    # 文件字节数
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    # 内容 sha256，换文件时用来判断要不要重解析
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    # 解析状态：pending / parsing / ready / failed / stale
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # 解析进度百分比，只对 parsing 有意义
    progress: Mapped[int] = mapped_column(Integer, default=0)
    # 失败原因，给用户看的一句话
    error: Mapped[str] = mapped_column(String(500), default="")
    # 生成当前产物用的解析器：pymupdf / mineru / fused
    parse_engine: Mapped[str] = mapped_column(String(16), default="")
    # 删除时间，为空表示还在。撤回窗口过后才真正清掉
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="files")
    dir: Mapped[Dir | None] = relationship(back_populates="files")


class Session(Base):
    """一次对话，全局一份列表，归属一个项目。"""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # 会话属于哪个项目，决定检索范围与默认上下文
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
    )
    # 会话标题，首轮对话后自动生成，用户可改
    title: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 最后一条消息的时间，列表按它倒序
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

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
