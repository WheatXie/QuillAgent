"""阶段 2 检索表结构：files 加版本/索引状态列，建 chunks 与 chunk_embeddings 表

Revision ID: 9c3e5f8a2b14
Revises: 0f4d2c9b7a15
Create Date: 2026-12-15 14:45:00.000000

文本切块与向量分表存储：chunks 存原文、检索文本、章节与轻量定位；
chunk_embeddings 独立存向量，SQLite 使用 embedding_json 文本载体，
PostgreSQL 额外启用 pgvector 扩展、建原生 vector(1024) 列与 HNSW 余弦索引。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c3e5f8a2b14"
down_revision: str | Sequence[str] | None = "0f4d2c9b7a15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _is_postgresql() -> bool:
    """判断当前迁移方言是否为 PostgreSQL，兼容在线与离线（--sql）模式。"""
    ctx = op.get_context()
    if ctx.dialect is not None:
        return ctx.dialect.name == "postgresql"
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    """扩展 files 表并创建 chunks / chunk_embeddings 及其索引。"""
    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("parse_revision", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.add_column(
            sa.Column(
                "index_status",
                sa.String(length=16),
                nullable=False,
                server_default="pending",
            )
        )
        batch_op.create_index(batch_op.f("ix_files_index_status"), ["index_status"], unique=False)

    op.create_table(
        "chunks",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("file_id", sa.String(length=32), nullable=False),
        sa.Column("parse_revision", sa.Integer(), nullable=False),
        sa.Column("strategy", sa.String(length=8), nullable=False),
        sa.Column("is_parent", sa.Boolean(), nullable=False),
        sa.Column("parent_id", sa.String(length=128), nullable=True),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column("section_path_json", sa.JSON(), nullable=False),
        sa.Column("block_type", sa.String(length=24), nullable=False),
        sa.Column("source_locators_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_chunks_file_id_files"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_chunks_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chunks")),
    )
    with op.batch_alter_table("chunks", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_chunks_file_id"), ["file_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_chunks_is_parent"), ["is_parent"], unique=False)
        batch_op.create_index(batch_op.f("ix_chunks_parent_id"), ["parent_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_chunks_project_id"), ["project_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_chunks_project_id_file_id"),
            ["project_id", "file_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_chunks_project_id_is_parent"),
            ["project_id", "is_parent"],
            unique=False,
        )

    op.create_table(
        "chunk_embeddings",
        sa.Column("chunk_id", sa.String(length=128), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("file_id", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("embedding_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["chunk_id"],
            ["chunks.id"],
            name=op.f("fk_chunk_embeddings_chunk_id_chunks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["files.id"],
            name=op.f("fk_chunk_embeddings_file_id_files"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_chunk_embeddings_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("chunk_id", name=op.f("pk_chunk_embeddings")),
    )
    with op.batch_alter_table("chunk_embeddings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_chunk_embeddings_file_id"), ["file_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_chunk_embeddings_model_id"), ["model_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_chunk_embeddings_project_id"), ["project_id"], unique=False
        )

    if _is_postgresql():
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("ALTER TABLE chunk_embeddings ADD COLUMN embedding vector(1024)")
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_chunk_embeddings_hnsw "
            "ON chunk_embeddings USING hnsw (embedding vector_cosine_ops)"
        )


def downgrade() -> None:
    """回退 chunks / chunk_embeddings 表与 files 新增列。"""
    if _is_postgresql():
        op.execute("DROP INDEX IF EXISTS ix_chunk_embeddings_hnsw")

    with op.batch_alter_table("chunk_embeddings", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_chunk_embeddings_project_id"))
        batch_op.drop_index(batch_op.f("ix_chunk_embeddings_model_id"))
        batch_op.drop_index(batch_op.f("ix_chunk_embeddings_file_id"))
    op.drop_table("chunk_embeddings")

    with op.batch_alter_table("chunks", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_chunks_project_id_is_parent"))
        batch_op.drop_index(batch_op.f("ix_chunks_project_id_file_id"))
        batch_op.drop_index(batch_op.f("ix_chunks_project_id"))
        batch_op.drop_index(batch_op.f("ix_chunks_parent_id"))
        batch_op.drop_index(batch_op.f("ix_chunks_is_parent"))
        batch_op.drop_index(batch_op.f("ix_chunks_file_id"))
    op.drop_table("chunks")

    with op.batch_alter_table("files", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_files_index_status"))
        batch_op.drop_column("index_status")
        batch_op.drop_column("parse_revision")
