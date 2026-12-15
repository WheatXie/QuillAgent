"""阶段 2 Schema、Alembic 双库迁移与方案 D 父块目标长度调优测试。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import block, line
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from quill_agent.blocks import BlocksDoc
from quill_agent.chunking import PARENT_TARGET_CHARS, chunk_reading_doc
from quill_agent.db.engine import build_engine
from quill_agent.db.models import ChunkEmbeddingRow, ChunkRow, Project, new_id
from quill_agent.db.models import File as FileRow
from quill_agent.reading_doc import build_reading_doc

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
STAGE1_HEAD_REV = "0f4d2c9b7a15"


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    """在 backend 目录下以指定连接串执行 Alembic 命令。"""
    env = {**os.environ, "QUILL_DATABASE_URL": db_url}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _make_cn_reading_doc(sentence_count: int = 120) -> BlocksDoc:
    """构造约 2400 字的中文单章节 BlocksDoc，用于验证父块目标长度拆分行为。"""
    lines = [
        line(
            i * 12.0,
            (i + 1) * 12.0,
            f"第{i:03d}句讨论跨文献检索召回与父块上下文窗口。",
        )
        for i in range(sentence_count)
    ]
    text = "\n".join(str(item["text"]) for item in lines)
    return {
        "file_id": "cn_paper",
        "parse_revision": 1,
        "engine": "hybrid",
        "page_count": 1,
        "pages": [
            {
                "page": 1,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            }
        ],
        "outline": [],
        "blocks": [
            block(
                id="b1",
                page=1,
                type="text",
                text=text,
                lines=lines,
                section_path=["1. 检索实验"],
            )
        ],
        "elapsed_ms": 5,
    }


async def _seed_files_and_chunks(
    session: AsyncSession,
    project_path: Path,
) -> tuple[str, str]:
    """写入 1 个项目、2 份文件及其父子切块与向量，返回 (待删文件 ID, 保留文件 ID)。"""
    pid, fid_drop, fid_keep = new_id(), new_id(), new_id()
    session.add(Project(id=pid, name="demo", path=str(project_path / pid)))
    f_drop = FileRow(id=fid_drop, project_id=pid, name="drop.pdf")
    f_keep = FileRow(id=fid_keep, project_id=pid, name="keep.pdf")
    session.add_all([f_drop, f_keep])
    await session.flush()
    assert f_drop.parse_revision == 1
    assert f_drop.index_status == "pending"

    parent_id = f"{fid_drop}:D:p0000"
    child_id = f"{fid_drop}:D:c0000"
    keep_child_id = f"{fid_keep}:D:c0000"
    session.add_all(
        [
            ChunkRow(
                id=parent_id,
                project_id=pid,
                file_id=fid_drop,
                is_parent=True,
                start_offset=0,
                end_offset=20,
                content="parent body content.",
                search_text="parent body content.",
                section_path_json=["1. Intro"],
                source_locators_json=[{"page": 1, "block_id": "b1"}],
            ),
            ChunkRow(
                id=child_id,
                project_id=pid,
                file_id=fid_drop,
                is_parent=False,
                parent_id=parent_id,
                start_offset=0,
                end_offset=10,
                content="parent bod",
                search_text="[1. Intro]\nparent bod",
                section_path_json=["1. Intro"],
                source_locators_json=[{"page": 1, "block_id": "b1"}],
            ),
            ChunkRow(
                id=keep_child_id,
                project_id=pid,
                file_id=fid_keep,
                is_parent=False,
                start_offset=0,
                end_offset=9,
                content="keep body",
                search_text="keep body",
            ),
        ]
    )
    session.add_all(
        [
            ChunkEmbeddingRow(
                chunk_id=child_id,
                project_id=pid,
                file_id=fid_drop,
                model_id="Qwen/Qwen3-Embedding-8B",
                dimensions=1024,
                embedding_json=json.dumps([0.1, 0.2, 0.3]),
            ),
            ChunkEmbeddingRow(
                chunk_id=keep_child_id,
                project_id=pid,
                file_id=fid_keep,
                model_id="Qwen/Qwen3-Embedding-8B",
                dimensions=1024,
                embedding_json=json.dumps([0.4, 0.5, 0.6]),
            ),
        ]
    )
    await session.commit()
    return fid_drop, fid_keep


async def _verify_schema_and_cascade(db_url: str, tmp_path: Path) -> str:
    """校验表结构、复合索引与删 File 外键级联行为，返回保留文件 ID。"""
    engine = build_engine(db_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.connect() as conn:
            tables, chunk_indexes = await conn.run_sync(
                lambda sync_conn: (
                    set(inspect(sync_conn).get_table_names()),
                    {idx["name"] for idx in inspect(sync_conn).get_indexes("chunks")},
                )
            )
        assert {"files", "chunks", "chunk_embeddings"} <= tables
        assert {
            "ix_chunks_project_id_file_id",
            "ix_chunks_project_id_is_parent",
        } <= chunk_indexes

        async with session_factory() as session:
            fid_drop, fid_keep = await _seed_files_and_chunks(session, tmp_path)

        async with session_factory() as session:
            target = await session.get(FileRow, fid_drop)
            assert target is not None
            await session.delete(target)
            await session.commit()

        async with session_factory() as session:
            rem_chunks = list((await session.scalars(select(ChunkRow))).all())
            rem_embs = list((await session.scalars(select(ChunkEmbeddingRow))).all())
            assert [row.id for row in rem_chunks] == [f"{fid_keep}:D:c0000"]
            assert [row.chunk_id for row in rem_embs] == [f"{fid_keep}:D:c0000"]
        return fid_keep
    finally:
        await engine.dispose()


async def _verify_existing_file_defaults_after_reupgrade(db_url: str, fid_keep: str) -> None:
    """降级再升级后，既有 File 行自动回填默认 parse_revision=1 与 index_status='pending'。"""
    engine = build_engine(db_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            kept = await session.get(FileRow, fid_keep)
            assert kept is not None
            assert kept.parse_revision == 1
            assert kept.index_status == "pending"
    finally:
        await engine.dispose()


def test_stage2_migration_schema_and_cascade_delete(tmp_path: Path) -> None:
    """验证 upgrade head 建表/索引、写入模型、删 File 级联清理，以及 downgrade/upgrade 可逆。"""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'stage2.db'}"
    up = _run_alembic(db_url, "upgrade", "head")
    assert up.returncode == 0, up.stderr

    fid_keep = asyncio.run(_verify_schema_and_cascade(db_url, tmp_path))

    down = _run_alembic(db_url, "downgrade", STAGE1_HEAD_REV)
    assert down.returncode == 0, down.stderr

    up_again = _run_alembic(db_url, "upgrade", "head")
    assert up_again.returncode == 0, up_again.stderr

    asyncio.run(_verify_existing_file_defaults_after_reupgrade(db_url, fid_keep))


def test_stage2_migration_postgresql_sql_emits_pgvector_and_hnsw() -> None:
    """离线 SQL 生成验证 PostgreSQL 分支包含 vector 扩展、vector(1024) 列与 HNSW 余弦索引。"""
    pg_url = "postgresql+asyncpg://quill:quill@127.0.0.1:5432/quill"
    up_sql = _run_alembic(pg_url, "upgrade", f"{STAGE1_HEAD_REV}:head", "--sql")
    assert up_sql.returncode == 0, up_sql.stderr
    assert "CREATE EXTENSION IF NOT EXISTS vector" in up_sql.stdout
    assert "ALTER TABLE chunk_embeddings ADD COLUMN embedding vector(1024)" in up_sql.stdout
    assert (
        "CREATE INDEX IF NOT EXISTS ix_chunk_embeddings_hnsw "
        "ON chunk_embeddings USING hnsw (embedding vector_cosine_ops)"
    ) in up_sql.stdout

    down_sql = _run_alembic(pg_url, "downgrade", f"head:{STAGE1_HEAD_REV}", "--sql")
    assert down_sql.returncode == 0, down_sql.stderr
    assert "DROP INDEX IF EXISTS ix_chunk_embeddings_hnsw" in down_sql.stdout


def test_strategy_d_default_parent_target_1000_and_override() -> None:
    """方案 D 默认使用 1000 字父块目标，且支持通过 parent_target_chars 参数灵活覆盖。"""
    assert PARENT_TARGET_CHARS == 1000
    reading = build_reading_doc(_make_cn_reading_doc(sentence_count=120))
    assert len(reading.markdown) > 2000

    default_res = chunk_reading_doc(reading, strategy="D", doc_title="中文检索评测")
    wide_res = chunk_reading_doc(
        reading,
        strategy="D",
        doc_title="中文检索评测",
        parent_target_chars=1800,
    )
    compact_res = chunk_reading_doc(
        reading,
        strategy="D",
        doc_title="中文检索评测",
        parent_target_chars=500,
    )

    assert all(len(parent.content) <= 1000 for parent in default_res.parents.values())
    assert all(len(parent.content) <= 1800 for parent in wide_res.parents.values())
    assert all(len(parent.content) <= 500 for parent in compact_res.parents.values())
    assert len(wide_res.parents) < len(default_res.parents) < len(compact_res.parents)

    with pytest.raises(ValueError, match="parent_target_chars"):
        chunk_reading_doc(reading, strategy="D", parent_target_chars=0)
