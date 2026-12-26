"""解析生命周期回归测试：启动恢复、重解析互斥与删除期间产物隔离。"""

import asyncio
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from quill_agent import config as app_config
from quill_agent import main
from quill_agent.blocks import ParseSummary
from quill_agent.db.engine import build_engine
from quill_agent.db.models import ChunkRow, Project
from quill_agent.db.models import File as FileRow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.retrieval.hybrid import PgHybridRetriever
from quill_agent.retrieval.protocol import IndexSummary

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
type Factory = async_sessionmaker[AsyncSession]
type Gate = tuple[threading.Event, threading.Event]
type Env = tuple[AsyncEngine, Factory, Path, Path, pytest.MonkeyPatch]


class _SlowCommitSession(AsyncSession):
    async def commit(self) -> None:
        await asyncio.sleep(0.05)
        await super().commit()


async def _noop(_file_id: str) -> None: ...


@pytest.fixture
def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    url = f"sqlite+aiosqlite:///{tmp_path / 'quill.db'}"
    monkeypatch.setattr(app_config, "DATABASE_URL", url)
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")
    projects, derived, trash = (tmp_path / name for name in ("projects", "derived", "trash"))
    for path in (projects, derived, trash):
        path.mkdir(parents=True, exist_ok=True)
    engine = build_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SessionFactory", factory)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "PROJECTS_DIR", projects)
    monkeypatch.setattr(main, "DERIVED_DIR", derived)
    monkeypatch.setattr(main, "TRASH_DIR", trash)
    monkeypatch.setattr(main, "_BACKGROUND", set())
    yield engine, factory, derived, tmp_path, monkeypatch
    asyncio.run(engine.dispose())


async def _seed(factory: Factory, tmp_path: Path, file_id: str, **fields: Any) -> None:
    project_id = f"p_{file_id}"
    folder = tmp_path / "projects" / project_id
    folder.mkdir(parents=True, exist_ok=True)
    async with factory() as session:
        session.add(Project(id=project_id, name=project_id, path=str(folder)))
        session.add(FileRow(id=file_id, project_id=project_id, name="paper.pdf", **fields))
        await session.commit()


def _pdf(path: Path) -> Path:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Lifecycle fixture text long enough for scan probe.")
    doc.save(path)
    doc.close()
    return path


async def _assert_recovered(factory: Factory) -> None:
    async with main.lifespan(main.app), factory() as session:
        r = await session.get(FileRow, "parse")
        assert r is not None and r.status == "failed"
        retried = await main.reparse_file("parse", session)
        assert retried["status"] in {"pending", "parsing"}
        r = await session.get(FileRow, "enrich")
        assert r is not None and (r.status, r.parse_revision) == ("ready", 2)
        r = await session.get(FileRow, "index")
        assert r is not None and (r.status, r.index_status) == ("ready", "failed")
        result = await main.reindex_file("index", session)
        assert (result["index_status"], result["parse_revision"]) == ("ready", 2)
        r = await session.get(FileRow, "ok")
        assert r is not None and (r.status, r.progress) == ("ready", 0)
        assert (r.parse_revision, r.index_status) == (2, "ready")


def test_lifespan_recovers_stuck_states_and_keeps_ready(_env: Env) -> None:
    """启动恢复 parsing/enriching/indexing 遗留态，并保持正常 ready 文件不变。"""
    _engine, f, d, t, mp = _env
    mp.setattr(main, "run_parse", _noop)
    mp.setattr(main, "run_enrich", _noop)

    async def fake_index(_db: AsyncSession, **kwargs: Any) -> IndexSummary:
        return IndexSummary(str(kwargs["file_id"]), 2, "D", 1, 1, 1, "fake")

    mp.setattr(main.retriever, "index_document", fake_index)

    async def scenario() -> None:
        await _seed(f, t, "parse", status="parsing", progress=10)
        await _seed(f, t, "enrich", status="enriching", progress=100, parse_engine="pymupdf")
        await _seed(f, t, "index", status="ready", index_status="indexing", parse_revision=2)
        await _seed(f, t, "ok", status="ready", parse_revision=2, index_status="ready")
        pdf = _pdf(t / "fixture.pdf")
        for name in ("enrich", "index", "ok"):
            main.fast_parse(pdf, d / name, file_id=name, parse_revision=2)
        ready = (d / "ok" / "blocks.json").read_bytes()
        await _assert_recovered(f)
        assert (d / "ok" / "blocks.json").read_bytes() == ready

    asyncio.run(scenario())


def test_concurrent_reparse_commits_only_one(_env: Env) -> None:
    """同篇并发 reparse 只提交一个，另一个 PARSE_BUSY。"""
    engine, f, _d, t, mp = _env
    mp.setattr(main, "run_parse", _noop)
    mp.setattr(main, "run_enrich", _noop)
    slow = async_sessionmaker(engine, class_=_SlowCommitSession, expire_on_commit=False)
    mp.setattr(main, "SessionFactory", slow)

    async def scenario() -> None:
        await _seed(f, t, "race", status="ready", parse_revision=1)
        async with slow() as first, slow() as second:
            results = await asyncio.gather(
                main.reparse_file("race", first),
                main.reparse_file("race", second),
                return_exceptions=True,
            )
        await asyncio.gather(*list(main._BACKGROUND), return_exceptions=True)
        assert sum(not isinstance(item, BaseException) for item in results) == 1
        assert any(isinstance(x, ApiError) and x.code is ErrorCode.PARSE_BUSY for x in results)

    asyncio.run(scenario())


async def _delete_case(f: Factory, d: Path, t: Path, gate: Gate) -> None:
    entered, release = gate
    await _seed(f, t, "delete", status="pending")
    _pdf(t / "projects" / "p_delete" / "paper.pdf")
    task = asyncio.create_task(main.run_parse("delete"))
    assert await asyncio.to_thread(entered.wait, 5)
    async with f() as session:
        await main.delete_file("delete", session)
        row = await session.get(FileRow, "delete")
        assert row is not None
        await main.purge_file(session, row)
    release.set()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.gather(*list(main._BACKGROUND), return_exceptions=True)
    assert not (d / "delete" / "blocks.json").exists()
    async with f() as session:
        assert await session.get(FileRow, "delete") is None


def test_delete_during_parse_does_not_recreate_derived(_env: Env) -> None:
    """fast_parse 阻塞期间删除并清理，放行后不再重生 derived/id/blocks.json。"""
    _engine, f, d, t, mp = _env
    real_fast_parse = main.fast_parse
    entered, release = threading.Event(), threading.Event()
    snapshot = t / "snapshot.pdf"

    def gated_fast_parse(pdf_path: Path, out_dir: Path, **kwargs: Any) -> ParseSummary:
        snapshot.write_bytes(pdf_path.read_bytes())
        entered.set()
        release.wait(10)
        return real_fast_parse(snapshot, out_dir, **kwargs)

    mp.setattr(main, "fast_parse", gated_fast_parse)
    mp.setattr(main, "schedule_purge", lambda _file_id: None)
    try:
        asyncio.run(_delete_case(f, d, t, (entered, release)))
    finally:
        release.set()


async def _offline_embed(texts: Sequence[str]) -> list[list[float]]:
    """固定离线向量，避免索引回归路径读取本机模型设置。"""
    return [[1.0, 0.0, 0.0] for _ in texts]


async def _chunk_revisions(factory: Factory, file_id: str) -> list[int]:
    async with factory() as session:
        rows = await session.scalars(
            select(ChunkRow.parse_revision).where(ChunkRow.file_id == file_id)
        )
        return list(rows.all())


async def _seed_ready_pdf(
    factory: Factory, derived: Path, tmp_path: Path, file_id: str, revision: int
) -> None:
    await _seed(
        factory,
        tmp_path,
        file_id,
        status="ready",
        parse_revision=revision,
        index_status="failed",
    )
    pdf = _pdf(tmp_path / f"{file_id}.pdf")
    main.fast_parse(pdf, derived / file_id, file_id=file_id, parse_revision=revision)


async def _file_state(factory: Factory, file_id: str) -> tuple[str, int, str]:
    async with factory() as check:
        row = await check.get(FileRow, file_id)
        assert row is not None
        return row.status, row.parse_revision, row.index_status


async def _stale_disk_reindex_case(
    factory: Factory, derived: Path, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    """库内 ready 为 v3，磁盘 blocks.json 却是 v2，重建索引必须拒绝且不发布旧产物。"""
    await _seed_ready_pdf(factory, derived, tmp_path, "stale_disk", 3)
    main.fast_parse(
        tmp_path / "stale_disk.pdf", derived / "stale_disk", file_id="stale_disk", parse_revision=2
    )
    mp.setattr(
        main,
        "retriever",
        PgHybridRetriever(embed_fn=_offline_embed, embedding_model_id="offline-embed"),
    )
    async with factory() as session:
        with pytest.raises(ApiError) as exc:
            await main.reindex_file("stale_disk", session)
    assert exc.value.code is ErrorCode.PARSE_INCOMPLETE
    assert await _file_state(factory, "stale_disk") == ("ready", 3, "failed")
    assert await _chunk_revisions(factory, "stale_disk") == []


def test_reindex_rejects_old_disk_snapshot(_env: Env) -> None:
    """场景 A：磁盘旧版 blocks.json 不得借手动重建索引回写数据库或旧分块。"""
    _engine, f, d, t, mp = _env
    asyncio.run(_stale_disk_reindex_case(f, d, t, mp))


async def _version_race_reindex_case(
    factory: Factory, derived: Path, tmp_path: Path, mp: pytest.MonkeyPatch
) -> None:
    """v2 重建索引阻塞在向量调用时另一会话换到 v3，旧请求应 409 且不改库不落块。"""
    await _seed_ready_pdf(factory, derived, tmp_path, "version_race", 2)
    entered, release = asyncio.Event(), asyncio.Event()

    async def gated_embed(texts: Sequence[str]) -> list[list[float]]:
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=10)
        return [[1.0, 0.0, 0.0] for _ in texts]

    mp.setattr(
        main,
        "retriever",
        PgHybridRetriever(embed_fn=gated_embed, embedding_model_id="gated-embed"),
    )
    async with factory() as session:
        task = asyncio.create_task(main.reindex_file("version_race", session))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            async with factory() as other:
                row = await other.get(FileRow, "version_race")
                assert row is not None
                row.parse_revision = 3
                row.index_status = "indexing"
                await other.commit()
            release.set()
            with pytest.raises(ApiError) as exc:
                await asyncio.wait_for(task, timeout=10)
            assert exc.value.status == 409
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert await _file_state(factory, "version_race") == ("ready", 3, "indexing")
    assert await _chunk_revisions(factory, "version_race") == []


def test_reindex_race_with_newer_revision_keeps_new_state(_env: Env) -> None:
    """场景 B：旧版手动重建索引晚到不得把 v3 改回 v2、覆盖状态或写入旧分块。"""
    _engine, f, d, t, mp = _env
    asyncio.run(_version_race_reindex_case(f, d, t, mp))
