"""表模型：项目、虚拟目录、文件、切块、向量、会话、消息。

字段变更走 Alembic 迁移，不在这里建表。
"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    Connection,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from quill_agent.db.base import Base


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
    procedures: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    memory_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    memory_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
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

    注意：文件夹只有一层，直接挂在项目根下，磁盘上就是项目目录的同名子目录。
    """

    __tablename__ = "dirs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
    )
    # 文件夹名，同一级下不重名
    name: Mapped[str] = mapped_column(String(255))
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
    # 给用户看的一句话：成功时写页数、块数、耗时，失败时写原因
    error: Mapped[str] = mapped_column(String(500), default="")
    # 生成当前产物用的解析器：pymupdf / mineru / fused
    parse_engine: Mapped[str] = mapped_column(String(16), default="")
    # 解析版本号，重解析递增，用于判定切块与向量是否过期
    parse_revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # 检索索引状态：pending / indexing / ready / failed
    index_status: Mapped[str] = mapped_column(
        String(16),
        default="pending",
        server_default="pending",
        index=True,
    )
    # 删除时间，为空表示还在。撤回窗口过后才真正清掉
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="files")
    dir: Mapped[Dir | None] = relationship(back_populates="files")


class ChunkRow(Base):
    """文献切块记录（方案 D 父块与子块同表存储，由 is_parent 区分）。"""

    __tablename__ = "chunks"
    __table_args__ = (
        Index("ix_chunks_project_id_file_id", "project_id", "file_id"),
        Index("ix_chunks_project_id_is_parent", "project_id", "is_parent"),
    )

    # 确定性 chunk_id / parent_id
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
    )
    file_id: Mapped[str] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"),
        index=True,
    )
    parse_revision: Mapped[int] = mapped_column(Integer, default=1)
    strategy: Mapped[str] = mapped_column(String(8), default="D")
    is_parent: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    parent_id: Mapped[str | None] = mapped_column(String(128), default=None, index=True)
    start_offset: Mapped[int] = mapped_column(Integer)
    end_offset: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    search_text: Mapped[str] = mapped_column(Text)
    section_path_json: Mapped[list[str]] = mapped_column(JSON, default=list)
    block_type: Mapped[str] = mapped_column(String(24), default="prose")
    source_locators_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship()
    file: Mapped[File] = relationship()


class ChunkEmbeddingRow(Base):
    """切块向量记录，与 chunks 分表存储以便更换 Embedding 模型时独立重建。"""

    __tablename__ = "chunk_embeddings"

    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        index=True,
    )
    file_id: Mapped[str] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"),
        index=True,
    )
    model_id: Mapped[str] = mapped_column(String(128), index=True)
    dimensions: Mapped[int] = mapped_column(Integer)
    # 双库通用浮点 JSON 字符串载体；PostgreSQL 下由迁移额外建原生 vector(1024) 列与 HNSW 索引
    embedding_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    chunk: Mapped[ChunkRow] = relationship()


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
    memory_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    memory: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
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
    model_id: Mapped[str | None] = mapped_column(String(200))
    # 消息正文，Markdown 原文
    content: Mapped[str] = mapped_column(Text)
    # 这条消息引用了什么：文件 id、文字块 id、标注 id 组成的数组
    refs: Mapped[list[Any]] = mapped_column(JSON, default=list)
    memory_excluded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    procedure_receipt: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    research_context: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    session: Mapped[Session] = relationship(back_populates="messages")


class TraceRow(Base):
    """每次运行一条有界快照，列表只读摘要。与对话、断点分开清理。"""

    __tablename__ = "run_traces"
    __table_args__ = (
        Index("ix_run_traces_session_started", "session_id", "started_at"),
        Index("ix_run_traces_started", "started_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON)
    nodes: Mapped[list[dict[str, Any]]] = mapped_column(JSON)


class ResearchPause(Base):
    """研究回合最近一个完整工具批次。只用于未结束任务，提交回答时同事务删除。"""

    __tablename__ = "research_pauses"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    file_id: Mapped[str | None] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), nullable=True
    )
    question: Mapped[str] = mapped_column(Text)
    effort: Mapped[str] = mapped_column(String(16))
    stamp: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PaperLayer(Base):
    """同一 PDF 上彼此独立的批注和论文稿，只有源文件永久删除才级联。"""

    __tablename__ = "paper_layers"

    file_id: Mapped[str] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    source_revision: Mapped[int] = mapped_column(Integer)
    source_hash: Mapped[str] = mapped_column(String(64))
    page_count: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    changed_by: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    lease: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    proposal: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class PaperHistory(Base):
    """有限版本栈。旧稿压缩存放，恢复会创建新版本。"""

    __tablename__ = "paper_history"

    file_id: Mapped[str] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    changed_by: Mapped[str] = mapped_column(String(16))
    snapshot: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class DraftVector(Base):
    """仅在主动语义查找时填充。相同内容与模型的稿件片段可在本文件复用。"""

    __tablename__ = "draft_vectors"

    file_id: Mapped[str] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary)


class ProjectSkills(Base):
    """每个项目一份可审阅的指引清单。禁用和删除均通过版本校验。"""

    __tablename__ = "project_skills"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PaperExperiment(Base):
    """单篇文献上的一次方案或运行。方案只写一次，结果独立更新，重跑另建一行。"""

    __tablename__ = "paper_experiments"
    __table_args__ = (Index("ix_paper_experiments_file_created", "file_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    file_id: Mapped[str] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    state: Mapped[str] = mapped_column(String(16))
    fingerprint: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RunSteering(Base):
    """本机私有输入。仅显式继续同一断点时可读回已采用的约束。"""

    __tablename__ = "run_steering"
    __table_args__ = (UniqueConstraint("run_id", "client_id"),)

    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    pause_id: Mapped[str | None] = mapped_column(
        ForeignKey("research_pauses.id", ondelete="SET NULL", onupdate="CASCADE"), index=True
    )
    client_id: Mapped[str] = mapped_column(String(64))
    content: Mapped[str] = mapped_column(Text)
    step: Mapped[int | None] = mapped_column(Integer)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MemoryGate(Base):
    """全局开关仅有一条记录，创建表时初始化。"""

    __tablename__ = "memory_gate"
    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool]
    version: Mapped[int]


@event.listens_for(MemoryGate.__table__, "after_create")
def _seed_memory_gate(table: Table, connection: Connection, **_kwargs: Any) -> None:
    """直接建库与迁移 81afc0b3d720 对齐，不在应用启动或读写时补行。"""
    connection.execute(table.insert().values(id=1, enabled=True, version=0))


class Agreement(Base):
    """结构化候选，只保存枚举与来源指针，不复制用户原话。"""

    __tablename__ = "project_agreements"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(32))
    value: Mapped[str] = mapped_column(String(32))
    confirmed: Mapped[bool] = mapped_column(default=False)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    message_id: Mapped[str | None] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"))
    file_id: Mapped[str | None] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    file_revision: Mapped[int | None]
    file_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ParseJob(Base):
    """每份原件只留当前任务，手动重试时分配新任务 ID。"""

    __tablename__ = "parse_jobs"

    file_id: Mapped[str] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(String(32), unique=True, default=new_id)
    revision: Mapped[int]
    stage: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    priority: Mapped[int] = mapped_column(default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    backoff_seconds: Mapped[int] = mapped_column(default=0)
    retry_at: Mapped[datetime | None]
    reason: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
