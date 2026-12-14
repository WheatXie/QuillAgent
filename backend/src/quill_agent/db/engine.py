"""异步引擎与 session 工厂。"""

from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import ConnectionPoolEntry

from quill_agent import config


def _set_sqlite_pragmas(dbapi_connection: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
    """每条新连接都设一遍 pragma，SQLite 的默认值不适合并发读写。"""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")  # 读不挡写，SSE 长连接时必需
    cursor.execute("PRAGMA foreign_keys=ON")  # SQLite 默认关闭外键
    cursor.execute("PRAGMA busy_timeout=5000")  # 写锁冲突时等 5 秒再报错
    cursor.close()


def build_engine(url: str) -> AsyncEngine:
    """按连接串构造异步引擎；SQLite 连接自动挂上 WAL、外键与超时 pragma。"""
    is_sqlite = url.startswith("sqlite")
    created = create_async_engine(
        url,
        # PG 容器重启会断掉池里的连接；先探活再取用，重启后的第一个请求不会打到死连接上
        pool_pre_ping=not is_sqlite,
    )
    if is_sqlite:
        event.listen(created.sync_engine, "connect", _set_sqlite_pragmas)
    return created


engine = build_engine(config.DATABASE_URL)


SessionFactory = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：一次请求一个 session，退出 with 块时关闭。"""
    async with SessionFactory() as session:
        yield session
