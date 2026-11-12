"""SQLite 访问层。

全项目只有这个文件直接跟 sqlite3 打交道。后面要换 Postgres + pgvector 做向量检索，
改动范围也就是这里的几个函数，上层代码不受影响。

约定：
- 时间统一存 UTC 的 ISO 字符串，读出来直接进 JSON，不经过 datetime 对象。
- id 统一是 12 位十六进制字符串，由 new_id() 生成，业务表不自增。
- 连接是一请求一短连接，用完即关，不做连接池。
"""

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DATA_DIR, DB_PATH, PDF_DIR

# 建表语句。每次启动执行一遍，全部带 IF NOT EXISTS，重复跑不会出错。
# 加字段时在这里追加，不做增量迁移脚本：S1 阶段数据可以随时重灌。
SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id          TEXT PRIMARY KEY,      -- 12 位十六进制，见 new_id()
    name        TEXT NOT NULL,         -- 展示名，允许重名
    created_at  TEXT NOT NULL          -- UTC ISO 时间，用于排序
);

CREATE TABLE IF NOT EXISTS documents (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    filename     TEXT NOT NULL,        -- 用户上传时的原始文件名，只用于展示
    stored_path  TEXT NOT NULL,        -- 落盘的绝对路径，形如 data/pdfs/<id>.pdf
    size_bytes   INTEGER NOT NULL,     -- 实际写入的字节数，不是客户端声明的长度
    created_at   TEXT NOT NULL
);

-- 列表接口按项目取论文，这个索引让分组查询不必全表扫
CREATE INDEX IF NOT EXISTS idx_documents_workspace ON documents(workspace_id);
"""


def new_id() -> str:
    """生成 12 位十六进制 id。

    用随机 id 而不是自增主键：论文原文件就按 id 命名，随机 id 不会因为
    "两篇都叫 attention.pdf"而互相覆盖。12 位是 48 bit，单机规模下够用。
    """
    return uuid.uuid4().hex[:12]


def now() -> str:
    """当前时间，UTC 的 ISO 字符串，精确到秒。

    存 UTC 的字符串而不是本地时间或时间戳：SQLite 没有原生时间类型，
    字符串能直接比较大小做排序，也不会因为换时区读出来变一天。
    """
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db() -> None:
    """建数据目录、建表。开发期每次启动都跑，幂等。

    两个子目录一起建：data 本身、data/pdfs。放在这里而不是 config.py，
    是因为"目录该存在"这件事和"表该存在"属于同一类准备工作，
    缺了任何一个，服务起来也是坏的。
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """一次请求一个连接，离开 with 块时提交并关闭。

    - row_factory 设成 sqlite3.Row：查询结果可以按列名取值，不必记字段顺序。
    - 外键约束默认是关的，必须每条连接单独打开，否则删项目不会带走论文。
    - 提交放在 yield 之后：正常退出提交，抛异常时上下文管理器会让异常穿过
      这里的 finally，未提交的事务随连接关闭一起回滚。
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
