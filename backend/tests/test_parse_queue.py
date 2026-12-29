"""用临时 SQLite、合成原件和离线索引验证持久队列。"""

import asyncio
import threading
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pymupdf
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from test_agent_hybrid_qa import _offline_retriever
from test_guardrails import _setup_isolated_sqlite

from quill_agent import main, parse_queue
from quill_agent.db.engine import get_session
from quill_agent.db.models import Project

BASE = "/api/projects/one"
JOBS = f"{BASE}/parse-jobs"


@pytest.fixture
def live_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[httpx.AsyncClient]:
    """使用临时目录和离线检索器。"""
    engine, factory, projects, _, _ = _setup_isolated_sqlite(tmp_path, monkeypatch)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "retriever", _offline_retriever())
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


@pytest.fixture
def api(live_api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    """暂停后台派发，测试按需单步运行。"""
    monkeypatch.setattr(main, "spawn", lambda work: work.close())
    return live_api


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


def test_priority_and_bad_file_retry(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """到期前不抢占好件，延迟翻倍并封顶，超限后保留错误。"""
    now = datetime(2026, 1, 1)
    monkeypatch.setattr(parse_queue, "utcnow", lambda: now)

    async def scenario() -> None:
        nonlocal now
        async with api:
            files = [("files", ("a.md", b"# Healthy")), ("files", ("bad.pdf", b"broken"))]
            await api.post(f"{BASE}/files/batch", files=files)
            good, bad = (await api.get(JOBS)).json()
            response = await api.patch(f"{JOBS}/{bad['id']}", json={"priority": 8})
            assert response.json()["priority"] == 8
            assert await main.process_next()
            failure, untouched = (await api.get(JOBS)).json()
            assert failure["status"] == "retrying" and untouched == good
            assert await main.process_next()
            assert (await api.get(JOBS)).json()[1]["status"] == "succeeded"
            for delay in [2, 4, 8, 8]:
                assert not await main.process_next()
                assert (await api.get(JOBS)).json()[0]["backoff_seconds"] == delay
                now += timedelta(seconds=delay)
                assert await main.process_next()
            isolated = (await api.get(JOBS)).json()[0]
            assert isolated["attempts"] == 5 and isolated["status"] == "isolated"
            assert isolated["reason"] and not await main.process_next()
            assert not (main.DERIVED_DIR / bad["file_id"]).exists()

    asyncio.run(scenario())


def test_lifespan_recovers_running_and_pending(api: httpx.AsyncClient) -> None:
    """崩溃前已认领与未开始的任务均能继续，重启后迟到的旧尝试不能发布。"""

    async def scenario() -> None:
        async with api:
            files = [("files", ("a.md", b"# A")), ("files", ("b.md", b"# B"))]
            await api.post(f"{BASE}/files/batch", files=files)
            first = (await api.get(JOBS)).json()[0]
            async with main.SessionFactory() as session:
                row = await main.get_file(session, first["file_id"])
                attempt = await parse_queue.claim(session, row, enrich=False)
                assert attempt
            async with main.lifespan(main.app), asyncio.timeout(4):
                while True:
                    jobs = (await api.get(JOBS)).json()
                    if all(j["status"] == "succeeded" for j in jobs):
                        break
                    await asyncio.sleep(0.02)
                assert [j["attempts"] for j in jobs] == [2, 1]

    asyncio.run(scenario())


def test_incomplete_output_does_not_publish(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """即使解析器返回成功，只写出半截产物也不能发布或触发建索引。"""
    real = main.parse_markdown

    def truncated(source: Path, out: Path, fid: str, revision: int) -> main.MarkdownSummary:
        summary = real(source, out, fid, revision)
        (out / "blocks.json").write_text("{")
        return summary

    monkeypatch.setattr(main, "parse_markdown", truncated)

    async def scenario() -> None:
        async with api:
            await api.post(f"{BASE}/files", files={"file": ("note.md", b"# Note")})
            assert await main.process_next()
            job = (await api.get(JOBS)).json()[0]
            assert job["status"] == "retrying"
            assert not (main.DERIVED_DIR / job["file_id"] / "blocks.json").exists()

    asyncio.run(scenario())


def test_cancel_during_parse_blocks_late_publish(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消后手动重试，旧线程即使完成也不能写回文件或触发旧版索引。"""
    entered, release = threading.Event(), threading.Event()
    real = main.parse_markdown

    def blocked(source: Path, out: Path, fid: str, revision: int) -> main.MarkdownSummary:
        result = real(source, out, fid, revision)
        entered.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(main, "parse_markdown", blocked)

    async def scenario() -> None:
        async with api:
            await api.post(f"{BASE}/files", files={"file": ("note.md", b"# Note")})
            work = asyncio.create_task(main.process_next())
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                job = (await api.get(JOBS)).json()[0]
                assert (job["status"], job["progress"]) == ("running", 10)
                path = f"{JOBS}/{job['id']}/cancel"
                assert (await api.post(path)).json()["status"] == "cancelled"
                assert (await api.post(f"/api/files/{job['file_id']}/parse")).status_code == 200
                assert (await api.post(path)).status_code == 404
            finally:
                release.set()
                await work
            assert not (main.DERIVED_DIR / job["file_id"]).exists()
            assert await main.process_next()
            latest = (await api.get(JOBS)).json()[0]
            assert (latest["status"], latest["revision"]) == ("succeeded", 2)

    asyncio.run(scenario())


def test_offline_enrichment_retains_fast_pdf(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """增强不可用，已完整发布的 PDF 快版仍可读取。"""

    def offline(_timeout: float) -> None:
        raise RuntimeError("offline")

    monkeypatch.setattr(main.mineru, "health", offline)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text(
            (72, 72), "Document available in this workspace without an external parser."
        )
        data = pdf.tobytes()

    async def scenario() -> None:
        async with api:
            await api.post(f"{BASE}/files", files={"file": ("fast.pdf", data)})
            assert await main.process_next()
            job = (await api.get(JOBS)).json()[0]
            assert job["stage"] == "enrich", job["reason"]
            assert await main.process_next()
            async with main.SessionFactory() as session:
                row = await main.get_file(session, job["file_id"])
                doc = await main.file_blocks(row.id, session)
                assert (row.status, row.parse_revision, doc["engine"]) == ("ready", 1, "pymupdf")

    asyncio.run(scenario())


async def _await_index(api: httpx.AsyncClient, revision: int) -> None:
    async with asyncio.timeout(4):
        while True:
            files = (await api.get(f"{BASE}/tree")).json()["files"]
            if files[0]["index_status"] == "ready" and files[0]["parse_revision"] == revision:
                break
            await asyncio.sleep(0.02)


def test_live_upload_and_retry_use_one_job(live_api: httpx.AsyncClient) -> None:
    """真实生命周期内并发上传去重，重试后只剩新任务并完成离线建索引。"""

    async def upload() -> str:
        result = await live_api.post(
            f"{BASE}/files", files={"file": ("note.md", b"# A study\n\nOriginal note.")}
        )
        return result.json()["id"]

    async def scenario() -> None:
        async with live_api, main.lifespan(main.app):
            first, second = await asyncio.gather(upload(), upload())
            assert first == second
            await _await_index(live_api, 1)
            [before] = (await live_api.get(JOBS)).json()
            assert (await live_api.post(f"/api/files/{first}/parse")).status_code == 200
            await _await_index(live_api, 2)
            [after] = (await live_api.get(JOBS)).json()
            assert before["id"] != after["id"]
            assert (after["status"], after["attempts"]) == ("succeeded", 1)

    asyncio.run(scenario())


def test_project_removal_and_attempt_fence(api: httpx.AsyncClient) -> None:
    """同版本中断任务重新认领后拒绝旧尝试，项目移除后不再派发。"""

    async def scenario() -> None:
        async with api:
            files = [("files", ("a.md", b"# A")), ("files", ("b.md", b"# B"))]
            uploaded = (await api.post(f"{BASE}/files/batch", files=files)).json()
            fid = uploaded[0]["id"]
            async with main.SessionFactory() as session:
                old = await parse_queue.claim(
                    session, await main.get_file(session, fid), enrich=False
                )
                assert old is not None
            await main.recover_interrupted()
            async with main.SessionFactory() as session:
                new = await parse_queue.claim(
                    session, await main.get_file(session, fid), enrich=False
                )
                assert new is not None and new.revision == old.revision
                assert not await parse_queue.settle(
                    session, old, {"status": "ready"}, permanent=False
                )
            assert (await api.delete(BASE)).status_code == 200
            assert not await main.process_next()
            async with main.SessionFactory() as session:
                assert not await parse_queue.settle(
                    session, new, {"status": "ready"}, permanent=False
                )
            assert (await api.get(JOBS)).status_code == 404

    asyncio.run(scenario())


def test_live_batch_skips_bad_file_and_cancelled_retry(live_api: httpx.AsyncClient) -> None:
    """真实调度下坏件进入退避，同批好件完成建索引，取消后不再续跑。"""

    async def scenario() -> None:
        async with live_api:
            async with main.lifespan(main.app):
                data = [("files", ("a.md", b"# Healthy\n\nBatch.")), ("files", ("bad.pdf", b"!"))]
                responses = await asyncio.gather(
                    live_api.post(f"{BASE}/files/batch", files=data),
                    live_api.post(f"{BASE}/files/batch", files=data),
                )
                assert all(r.status_code == 200 for r in responses)
                async with asyncio.timeout(4):
                    while True:
                        good, bad = (await live_api.get(JOBS)).json()
                        if good["status"] == "succeeded" and bad["status"] == "retrying":
                            break
                        await asyncio.sleep(0.02)
                path = f"{JOBS}/{bad['id']}/cancel"
                assert (await live_api.post(path)).json()["status"] == "cancelled"
                assert (await live_api.post(path)).json()["status"] == "cancelled"
            await main.recover_interrupted()
            assert not await main.process_next()
            assert (await live_api.get(JOBS)).json()[1]["status"] == "cancelled"

    asyncio.run(scenario())
