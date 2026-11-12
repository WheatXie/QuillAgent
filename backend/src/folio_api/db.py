"""SQLite 访问层。全项目只有这个文件直接使用 sqlite3。

时间统一存 UTC 的 ISO 字符串，id 统一是 12 位十六进制，连接一次请求一个。
"""

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DATA_DIR, DB_PATH, PDF_DIR

# 每次启动执行一遍，全部 IF NOT EXISTS。加字段直接改这里，重灌数据即可
SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id          TEXT PRIMARY KEY,      -- 12 位十六进制，见 new_id()
    name        TEXT NOT NULL,         -- 展示名，可重名
    created_at  TEXT NOT NULL          -- UTC ISO 时间
);

CREATE TABLE IF NOT EXISTS documents (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    filename     TEXT NOT NULL,        -- 上传时的原文件名
    stored_path  TEXT NOT NULL,        -- 绝对路径，data/pdfs/<id>.pdf
    size_bytes   INTEGER NOT NULL,     -- 实际写入字节数
    created_at   TEXT NOT NULL
);

-- 列表接口按项目取论文
CREATE INDEX IF NOT EXISTS idx_documents_workspace ON documents(workspace_id);
"""


def new_id() -> str:
    """12 位十六进制 id。论文文件按 id 命名，同名不会互相覆盖。"""
    return uuid.uuid4().hex[:12]


def now() -> str:
    """当前时间的 UTC ISO 字符串，精确到秒。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db() -> None:
    """建数据目录和表，幂等。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """一次请求一个连接，退出 with 块时提交并关闭。

    注意：SQLite 的外键约束默认关闭，每条连接都要单独打开。
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
