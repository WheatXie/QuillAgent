"""用临时 SQLite、合成原件和离线索引验证持久队列。"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from test_guardrails import _setup_isolated_sqlite

from quill_agent import main
from quill_agent.db.engine import get_session
from quill_agent.db.models import Project

BASE = "/api/projects/one"
JOBS = f"{BASE}/parse-jobs"


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[httpx.AsyncClient]:
    """只接入临时目录，默认暂停派发，测试按需单步运行。"""
    engine, factory, projects, _, _ = _setup_isolated_sqlite(tmp_path, monkeypatch)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "spawn", lambda work: work.close())
    monkeypatch.setattr(main, "_BACKGROUND", set())

    async def sessions() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def seed() -> None:
        async with factory() as session:
            for key in ("one", "two"):
                session.add(Project(id=key, name=key, path=str(projects / key)))
            await session.commit()

    asyncio.run(seed())
    monkeypatch.setitem(main.app.dependency_overrides, get_session, sessions)
    yield httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
    asyncio.run(engine.dispose())


def test_batch_is_idempotent_and_scoped(api: httpx.AsyncClient) -> None:
    """批量逐个接收，同项目重复原件只登记一次，失败项不拦截后续文件。"""

    async def scenario() -> None:
        async with api:
            files = [
                ("files", ("a.md", b"# Alpha")),
                ("files", ("bad.txt", b"!")),
                ("files", ("b.pdf", b"broken")),
            ]
            for _ in range(2):
                response = await api.post(f"{BASE}/files/batch", files=files)
                assert response.status_code == 200
                assert response.json()[1]["code"] == 40003
            jobs = (await api.get(JOBS)).json()
            assert len(jobs) == 2
            assert all(j["status"] == "queued" and j["attempts"] == 0 for j in jobs)
            assert (await api.get("/api/projects/two/parse-jobs")).json() == []
            assert (
                await api.post(f"/api/projects/two/parse-jobs/{jobs[0]['id']}/cancel")
            ).status_code == 404

    asyncio.run(scenario())
