"""一次性数据迁移：把 SQLite 里的五张业务表搬进 PostgreSQL。

用法：
    uv run --project backend python scripts/migrate_sqlite_to_postgres.py \
        --target postgresql+asyncpg://quill:quill@127.0.0.1:5432/quill

源库只读打开并开事务，读到的是一致快照；目标库要求业务表全空，整批写入一个事务，
任何一步校验失败都回滚。主键、外键、软删时间、日期与 JSON 原样保留，路径列不做改写。
"""

import argparse
import asyncio
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import MetaData, Table, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE = ROOT / "data" / "quill.db"

# 写入顺序按外键依赖排，父表在前
TABLES: tuple[str, ...] = ("projects", "dirs", "files", "sessions", "messages")

# 显式列清单，源库多一列少一列都直接报错，不靠反射猜
COLUMNS: dict[str, tuple[str, ...]] = {
    "projects": ("id", "name", "path", "created_at", "updated_at"),
    "dirs": ("id", "project_id", "name", "created_at"),
    "files": (
        "id",
        "project_id",
        "dir_id",
        "name",
        "size_bytes",
        "content_hash",
        "status",
        "progress",
        "error",
        "parse_engine",
        "deleted_at",
        "created_at",
        "updated_at",
    ),
    "sessions": ("id", "project_id", "title", "created_at", "updated_at"),
    "messages": ("id", "session_id", "role", "content", "refs", "created_at"),
}

DATETIME_COLUMNS = frozenset({"created_at", "updated_at", "deleted_at"})
JSON_COLUMNS = frozenset({"refs"})

# 外键关系逐条数孤儿行，插入成功不代表语义对得上
ORPHAN_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "dirs.project_id",
        "SELECT count(*) FROM dirs d LEFT JOIN projects p ON p.id = d.project_id WHERE p.id IS NULL",
    ),
    (
        "files.project_id",
        "SELECT count(*) FROM files f LEFT JOIN projects p ON p.id = f.project_id WHERE p.id IS NULL",
    ),
    (
        "files.dir_id",
        "SELECT count(*) FROM files f LEFT JOIN dirs d ON d.id = f.dir_id WHERE f.dir_id IS NOT NULL AND d.id IS NULL",
    ),
    (
        "sessions.project_id",
        "SELECT count(*) FROM sessions s LEFT JOIN projects p ON p.id = s.project_id WHERE p.id IS NULL",
    ),
    (
        "messages.session_id",
        "SELECT count(*) FROM messages m LEFT JOIN sessions s ON s.id = m.session_id WHERE s.id IS NULL",
    ),
)


class MigrationError(Exception):
    """迁移前置条件不满足，或写入后的校验没通过。"""


def _convert(row: dict[str, Any]) -> dict[str, Any]:
    """把 sqlite3 读出的文本时间与 JSON 文本换成 Python 对象。"""
    for key, value in row.items():
        if value is None:
            continue
        if key in DATETIME_COLUMNS and isinstance(value, str):
            row[key] = datetime.fromisoformat(value)
        elif key in JSON_COLUMNS and isinstance(value, str):
            row[key] = json.loads(value)
    return row


def open_snapshot(path: Path) -> sqlite3.Connection:
    """只读打开源库并开事务，后续读取都落在同一个快照上。"""
    if not path.is_file():
        raise MigrationError(f"找不到 SQLite 文件：{path}")
    # as_uri() 处理路径里的中文与空格；mode=ro 保证迁移不会写源库
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("BEGIN")
    return connection


def read_source(path: Path) -> dict[str, list[dict[str, Any]]]:
    """一次读完五张表，关闭连接后快照即结束。"""
    connection = open_snapshot(path)
    try:
        data: dict[str, list[dict[str, Any]]] = {}
        for name in TABLES:
            columns = ", ".join(COLUMNS[name])
            rows = connection.execute(f"SELECT {columns} FROM {name} ORDER BY id").fetchall()
            data[name] = [_convert(dict(row)) for row in rows]
        return data
    finally:
        connection.close()


async def _reflect(metadata: MetaData, connection: Any) -> None:
    """按目标库实际结构反射表，迁移脚本不自己定义列。"""
    await connection.run_sync(lambda sync_conn: metadata.reflect(bind=sync_conn, only=TABLES))


async def _assert_target_empty(metadata: MetaData, connection: Any) -> None:
    """目标库必须全空，避免把同一批数据追加第二遍。"""
    counts: dict[str, int] = {}
    for name in TABLES:
        table = metadata.tables[name]
        counts[name] = (
            await connection.execute(select(func.count()).select_from(table))
        ).scalar_one()
    if any(counts.values()):
        raise MigrationError(f"目标库业务表不是空的：{counts}。脚本不覆盖已有数据，要重来先清库。")


async def _copy(
    metadata: MetaData,
    connection: Any,
    data: dict[str, list[dict[str, Any]]],
) -> None:
    """按外键顺序插入，再把每张表整表读回来和源数据逐行对。"""
    for name in TABLES:
        rows = data[name]
        if not rows:
            continue
        table: Table = metadata.tables[name]
        # 主键冲突直接跳过，即使目标库被别的进程写进同 id 行，重跑也不会多出一份
        statement = pg_insert(table).on_conflict_do_nothing(index_elements=["id"])
        await connection.execute(statement, rows)

    for name in TABLES:
        table = metadata.tables[name]
        target_rows = [
            dict(row._mapping)
            for row in (await connection.execute(select(table).order_by(table.c.id))).all()
        ]
        if target_rows != data[name]:
            raise MigrationError(
                f"{name} 写回后与源库不一致（源 {len(data[name])} 行，目标 {len(target_rows)} 行）"
            )

    for label, sql in ORPHAN_CHECKS:
        orphans = (await connection.execute(text(sql))).scalar_one()
        if orphans:
            raise MigrationError(f"{label} 有 {orphans} 行指向不存在的父记录")


def _report(data: dict[str, list[dict[str, Any]]]) -> None:
    """打印每张表行数与两条样本，交付时直接引用。"""
    print("迁移完成，逐表行数：")
    for name in TABLES:
        print(f"  {name:<9} {len(data[name])}")
    if data["projects"]:
        sample = data["projects"][0]
        print(f"项目样本：{sample['id']} {sample['name']} created_at={sample['created_at']}")
    if data["files"]:
        sample = data["files"][0]
        print(
            "文件样本："
            f"{sample['id']} project={sample['project_id']} dir={sample['dir_id']} "
            f"status={sample['status']} deleted_at={sample['deleted_at']} created_at={sample['created_at']}"
        )
    if data["messages"]:
        sample = data["messages"][0]
        print(f"消息样本：{sample['id']} refs={sample['refs']!r}")


async def migrate(sqlite_path: Path, target_url: str) -> None:
    """读源库快照，在目标库一个事务里完成空库校验、写入与逐行回读校验。"""
    if not target_url.startswith("postgresql+asyncpg://"):
        raise MigrationError("--target 必须是 postgresql+asyncpg:// 开头的地址")

    data = read_source(sqlite_path)
    if not any(data.values()):
        raise MigrationError("源库五张业务表都是空的，没有可迁移的数据")

    engine = create_async_engine(target_url)
    try:
        async with engine.begin() as connection:
            metadata = MetaData()
            await _reflect(metadata, connection)
            await _assert_target_empty(metadata, connection)
            await _copy(metadata, connection, data)
    finally:
        await engine.dispose()

    _report(data)


def parse_args() -> argparse.Namespace:
    """命令行参数：源 SQLite 文件与目标 PostgreSQL 地址。"""
    parser = argparse.ArgumentParser(description="把 QuillAgent 的 SQLite 业务表迁到 PostgreSQL")
    parser.add_argument("--sqlite", type=Path, default=DEFAULT_SQLITE, help="源 SQLite 文件")
    parser.add_argument("--target", required=True, help="目标库，形如 postgresql+asyncpg://...")
    return parser.parse_args()


def main() -> int:
    """入口：跑迁移，失败时打印原因并返回非零。"""
    args = parse_args()
    try:
        asyncio.run(migrate(args.sqlite, args.target))
    except MigrationError as error:
        print(f"迁移中止：{error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
