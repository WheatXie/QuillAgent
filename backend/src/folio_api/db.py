"""SQLite 访问层。

全项目只有这个文件直接跟 sqlite3 打交道。后面要换 Postgres + pgvector 做向量检索，
改动范围也就是这里的几个函数，上层代码不受影响。
"""

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DATA_DIR, DB_PATH, PDF_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    filename     TEXT NOT NULL,
    stored_path  TEXT NOT NULL,
    size_bytes   INTEGER NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_documents_workspace ON documents(workspace_id);
"""


def new_id() -> str:
    """生成短 id。文件按 id 命名，同名论文才不会互相覆盖。"""
    return uuid.uuid4().hex[:12]


def now() -> str:
    """统一用带时区的 ISO 时间，前端直接显示，不用再猜时区。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db() -> None:
    """建目录、建表。开发期每次启动都跑一遍，幂等。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """短连接，用完即关。单机 S1 的并发量不需要连接池。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # 打开外键约束，删项目时论文跟着走
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
