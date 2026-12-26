"""运行期护栏测试：单点清理与撤回窗口行为（R12）、非空目录 409 与迁移降级冒烟（R13）。"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import os
import subprocess
import sys
from collections.abc import Coroutine
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from quill_agent import config as app_config
from quill_agent import main
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Dir, Project, new_id, utcnow
from quill_agent.db.models import File as FileRow
from quill_agent.errors import ApiError, ErrorCode

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
MAIN_PATH = BACKEND_DIR / "src" / "quill_agent" / "main.py"


def _setup_isolated_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path, Path, Path]:
    """在临时目录初始化一套干净的 SQLite 库与磁盘目录，并挂到 main 模块上。"""
    db_file = tmp_path / "quill.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setattr(app_config, "DATABASE_URL", db_url)

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")

    projects_dir = tmp_path / "projects"
    derived_dir = tmp_path / "derived"
    trash_dir = tmp_path / "trash"
    for folder in (projects_dir, derived_dir, trash_dir):
        folder.mkdir(parents=True, exist_ok=True)

    test_engine = build_engine(db_url)
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)

    monkeypatch.setattr(main, "SessionFactory", session_factory)
    monkeypatch.setattr(main, "PROJECTS_DIR", projects_dir)
    monkeypatch.setattr(main, "DERIVED_DIR", derived_dir)
    monkeypatch.setattr(main, "TRASH_DIR", trash_dir)
    return test_engine, session_factory, projects_dir, derived_dir, trash_dir


def test_sweep_trash_delegates_only_to_purge_file() -> None:
    """R12：sweep_trash 不得直接调用 session.delete 或 rmtree，只能经由 purge_file 单点清理。"""
    tree = ast.parse(MAIN_PATH.read_text(encoding="utf-8"), filename=str(MAIN_PATH))
    target = next(
        (
            node
            for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "sweep_trash"
        ),
        None,
    )
    assert target is not None, "main.py 中缺少 sweep_trash 函数"

    calls: list[str] = []
    for node in ast.walk(target):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            calls.append(func.id)
        elif isinstance(func, ast.Attribute):
            calls.append(func.attr)

    assert "purge_file" in calls
    assert "delete" not in calls
    assert "rmtree" not in calls


def _prepare_file_artifacts(
    projects_dir: Path,
    derived_dir: Path,
    project_id: str,
    file_id: str,
    filename: str,
) -> tuple[Path, Path]:
    """在磁盘上造一份项目 PDF 与解析产物目录，返回 (project_dir, pdf_path)。"""
    project_dir = projects_dir / project_id
    project_dir.mkdir(parents=True, exist_ok=True)
    pdf_file = project_dir / filename
    pdf_file.write_bytes(b"%PDF-1.4\n")
    (derived_dir / file_id).mkdir(parents=True, exist_ok=True)
    (derived_dir / file_id / "blocks.json").write_text("{}", encoding="utf-8")
    return project_dir, pdf_file


def test_soft_delete_purges_after_delay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R12：软删除未撤回时，到期应彻底删除数据库行、回收站文件与解析产物。"""
    test_engine, session_factory, projects_dir, derived_dir, trash_dir = _setup_isolated_sqlite(
        tmp_path, monkeypatch
    )
    monkeypatch.setattr(main, "PURGE_DELAY_SECONDS", 0.02)

    async def scenario() -> None:
        try:
            project_id, file_id = new_id(), new_id()
            project_dir, pdf_file = _prepare_file_artifacts(
                projects_dir, derived_dir, project_id, file_id, "paper.pdf"
            )
            async with session_factory() as session:
                session.add(Project(id=project_id, name="demo", path=str(project_dir)))
                session.add(FileRow(id=file_id, project_id=project_id, name="paper.pdf"))
                await session.commit()

                await main.delete_file(file_id, session)
                assert not pdf_file.exists()
                assert (trash_dir / file_id / "paper.pdf").is_file()

            if main._BACKGROUND:
                await asyncio.gather(*list(main._BACKGROUND))

            async with session_factory() as verify:
                assert await verify.get(FileRow, file_id) is None
            assert not (trash_dir / file_id).exists()
            assert not (derived_dir / file_id).exists()
        finally:
            await test_engine.dispose()

    asyncio.run(scenario())


def test_restored_file_survives_purge_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R12：窗口内撤回后，后台清理任务到期醒来必须跳过，文件与产物保持完好。"""
    test_engine, session_factory, projects_dir, derived_dir, trash_dir = _setup_isolated_sqlite(
        tmp_path, monkeypatch
    )
    monkeypatch.setattr(main, "PURGE_DELAY_SECONDS", 0.05)

    async def scenario() -> None:
        try:
            project_id, file_id = new_id(), new_id()
            project_dir, pdf_file = _prepare_file_artifacts(
                projects_dir, derived_dir, project_id, file_id, "keep.pdf"
            )
            async with session_factory() as session:
                session.add(Project(id=project_id, name="demo", path=str(project_dir)))
                session.add(FileRow(id=file_id, project_id=project_id, name="keep.pdf"))
                await session.commit()

                await main.delete_file(file_id, session)
                await main.restore_file(file_id, session)

            if main._BACKGROUND:
                await asyncio.gather(*list(main._BACKGROUND))

            async with session_factory() as verify:
                row = await verify.get(FileRow, file_id)
                assert row is not None
                assert row.deleted_at is None
            assert pdf_file.is_file()
            assert (derived_dir / file_id / "blocks.json").is_file()
            assert not (trash_dir / file_id / "keep.pdf").exists()
        finally:
            await test_engine.dispose()

    asyncio.run(scenario())


def test_sweep_trash_cleans_only_soft_deleted_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R12：启动清扫只清挂着 deleted_at 的遗留行及其磁盘残渣，不动正常文件。"""
    test_engine, session_factory, projects_dir, derived_dir, trash_dir = _setup_isolated_sqlite(
        tmp_path, monkeypatch
    )

    async def scenario() -> None:
        try:
            project_id, stale_id, active_id = new_id(), new_id(), new_id()
            project_dir, alive_pdf = _prepare_file_artifacts(
                projects_dir, derived_dir, project_id, active_id, "alive.pdf"
            )
            (trash_dir / stale_id).mkdir(parents=True, exist_ok=True)
            (trash_dir / stale_id / "old.pdf").write_bytes(b"old")
            (derived_dir / stale_id).mkdir(parents=True, exist_ok=True)

            async with session_factory() as session:
                session.add(Project(id=project_id, name="demo", path=str(project_dir)))
                session.add(
                    FileRow(id=stale_id, project_id=project_id, name="old.pdf", deleted_at=utcnow())
                )
                session.add(FileRow(id=active_id, project_id=project_id, name="alive.pdf"))
                await session.commit()

            await main.sweep_trash()

            async with session_factory() as verify:
                assert await verify.get(FileRow, stale_id) is None
                assert await verify.get(FileRow, active_id) is not None
            assert not (trash_dir / stale_id).exists()
            assert not (derived_dir / stale_id).exists()
            assert alive_pdf.is_file()
            assert (derived_dir / active_id / "blocks.json").is_file()
        finally:
            await test_engine.dispose()

    asyncio.run(scenario())


def test_delete_non_empty_dir_returns_409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R13：非空目录禁止删除，返回 409 与 DIR_NOT_EMPTY 错误码。"""
    test_engine, session_factory, projects_dir, _, _ = _setup_isolated_sqlite(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            project_id = new_id()
            dir_id = new_id()
            file_id = new_id()
            project_dir = projects_dir / project_id
            (project_dir / "papers").mkdir(parents=True, exist_ok=True)

            async with session_factory() as session:
                session.add(Project(id=project_id, name="demo", path=str(project_dir)))
                session.add(Dir(id=dir_id, project_id=project_id, name="papers"))
                session.add(FileRow(id=file_id, project_id=project_id, dir_id=dir_id, name="a.pdf"))
                await session.commit()

                with pytest.raises(ApiError) as exc_info:
                    await main.delete_dir(dir_id, session)

                assert exc_info.value.code is ErrorCode.DIR_NOT_EMPTY
                assert exc_info.value.status == 409
                assert await session.get(Dir, dir_id) is not None
        finally:
            await test_engine.dispose()

    asyncio.run(scenario())


def test_alembic_upgrade_downgrade_upgrade_smoke(tmp_path: Path) -> None:
    """R13：临时 SQLite 上验证 alembic upgrade head → downgrade -1 → upgrade head 冒烟通过。"""
    db_file = tmp_path / "alembic_smoke.db"
    env = {**os.environ, "QUILL_DATABASE_URL": f"sqlite+aiosqlite:///{db_file}"}

    for args in (
        ["upgrade", "head"],
        ["downgrade", "-1"],
        ["upgrade", "head"],
    ):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"alembic {' '.join(args)} 失败：\n{result.stderr}"


class _ManualPurgeTimers:
    """截获后台清理任务并把 sleep 换成手动闸门，由测试推进时间。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tasks: list[asyncio.Task[None]] = []
        self._gates: dict[asyncio.Task[None], asyncio.Event] = {}
        self._real_sleep = asyncio.sleep

        def capture_spawn(work: Coroutine[object, object, None]) -> None:
            self.tasks.append(asyncio.create_task(work))

        async def gated_sleep(_delay: float) -> None:
            current = asyncio.current_task()
            assert current is not None
            gate = asyncio.Event()
            self._gates[current] = gate
            await gate.wait()

        monkeypatch.setattr(main, "spawn", capture_spawn)
        monkeypatch.setattr(main.asyncio, "sleep", gated_sleep)

    async def wait_for_timer(self, index: int) -> asyncio.Task[None]:
        for _ in range(100):
            if len(self.tasks) > index:
                task = self.tasks[index]
                if task.done() or task in self._gates:
                    return task
            await self._real_sleep(0)
        raise AssertionError(f"未等到第 {index + 1} 个清理计时任务")

    async def fire(self, task: asyncio.Task[None]) -> None:
        for _ in range(100):
            if task.done() or task in self._gates:
                break
            await self._real_sleep(0)
        if not task.done():
            self._gates[task].set()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def cleanup(self) -> None:
        for gate in self._gates.values():
            gate.set()
        for task in self.tasks:
            if not task.done():
                task.cancel()
        for task in self.tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def _seed_project_with_file(
    session_factory: async_sessionmaker[AsyncSession],
    project_id: str,
    project_dir: Path,
    file_id: str,
    filename: str,
) -> None:
    async with session_factory() as session:
        session.add(Project(id=project_id, name="demo", path=str(project_dir)))
        session.add(FileRow(id=file_id, project_id=project_id, name=filename))
        await session.commit()


async def _add_file_row(
    session_factory: async_sessionmaker[AsyncSession],
    file_id: str,
    project_id: str,
    filename: str,
    size_bytes: int = 0,
) -> None:
    async with session_factory() as session:
        session.add(
            FileRow(id=file_id, project_id=project_id, name=filename, size_bytes=size_bytes)
        )
        await session.commit()


async def _load_file_row(
    session_factory: async_sessionmaker[AsyncSession], file_id: str
) -> FileRow | None:
    async with session_factory() as verify:
        return await verify.get(FileRow, file_id)


async def _raw_file_payload(session: AsyncSession, file_id: str) -> tuple[str | None, bytes]:
    response = await main.file_raw(file_id, session)
    return response.filename, await asyncio.to_thread(Path(response.path).read_bytes)


async def _verify_same_name_restore(
    session_factory: async_sessionmaker[AsyncSession],
    original_id: str,
    replacement_id: str,
    original_bytes: bytes,
    new_bytes: bytes,
) -> None:
    async with session_factory() as session:
        restored = await main.restore_file(original_id, session)
        assert restored["id"] == original_id
        assert restored["name"] == "foo (2).pdf"
        new_row = await session.get(FileRow, replacement_id)
        old_row = await session.get(FileRow, original_id)
    assert new_row is not None and new_row.name == "foo.pdf"
    assert old_row is not None and old_row.name == "foo (2).pdf"
    assert old_row.deleted_at is None

    async with session_factory() as session:
        for file_id, expected_name, expected_bytes in (
            (replacement_id, "foo.pdf", new_bytes),
            (original_id, "foo (2).pdf", original_bytes),
        ):
            filename, payload = await _raw_file_payload(session, file_id)
            assert filename == expected_name
            assert payload == expected_bytes


def test_redelete_stale_timer_cannot_purge_new_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """删→撤回→再删：旧计时器醒来不得清理，第二个计时器到期才真删。"""
    test_engine, session_factory, projects_dir, derived_dir, trash_dir = _setup_isolated_sqlite(
        tmp_path, monkeypatch
    )
    timers = _ManualPurgeTimers(monkeypatch)

    async def scenario() -> None:
        try:
            project_id, file_id = new_id(), new_id()
            project_dir, pdf_file = _prepare_file_artifacts(
                projects_dir, derived_dir, project_id, file_id, "paper.pdf"
            )
            await _seed_project_with_file(
                session_factory, project_id, project_dir, file_id, "paper.pdf"
            )

            async with session_factory() as session:
                await main.delete_file(file_id, session)
                first_timer = await timers.wait_for_timer(0)
                await main.restore_file(file_id, session)
                assert pdf_file.is_file()
                await main.delete_file(file_id, session)
                second_timer = await timers.wait_for_timer(1)

            await timers.fire(first_timer)
            row = await _load_file_row(session_factory, file_id)
            assert row is not None and row.deleted_at is not None
            assert not pdf_file.exists()
            assert (trash_dir / file_id / "paper.pdf").is_file()
            assert (derived_dir / file_id / "blocks.json").is_file()

            await timers.fire(second_timer)
            assert await _load_file_row(session_factory, file_id) is None
            assert not (trash_dir / file_id).exists()
            assert not (derived_dir / file_id).exists()
        finally:
            await timers.cleanup()
            await test_engine.dispose()

    asyncio.run(scenario())


def test_restore_with_same_name_new_file_keeps_both_readable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """撤回时同目录已有同名新文件：新文件字节不变，原文件改名为 foo (2).pdf 且两份可读。"""
    test_engine, session_factory, projects_dir, derived_dir, _ = _setup_isolated_sqlite(
        tmp_path, monkeypatch
    )
    timers = _ManualPurgeTimers(monkeypatch)

    async def scenario() -> None:
        try:
            project_id, original_id, replacement_id = new_id(), new_id(), new_id()
            project_dir, original_pdf = _prepare_file_artifacts(
                projects_dir, derived_dir, project_id, original_id, "foo.pdf"
            )
            original_bytes = b"%PDF-1.4\noriginal-old-version\n"
            new_bytes = b"%PDF-1.4\nreplacement-new-version\n"
            original_pdf.write_bytes(original_bytes)
            await _seed_project_with_file(
                session_factory, project_id, project_dir, original_id, "foo.pdf"
            )

            async with session_factory() as session:
                await main.delete_file(original_id, session)
                await timers.wait_for_timer(0)

            original_pdf.write_bytes(new_bytes)
            await _add_file_row(
                session_factory, replacement_id, project_id, "foo.pdf", len(new_bytes)
            )
            await _verify_same_name_restore(
                session_factory, original_id, replacement_id, original_bytes, new_bytes
            )
            assert original_pdf.read_bytes() == new_bytes
            assert (project_dir / "foo (2).pdf").read_bytes() == original_bytes
        finally:
            await timers.cleanup()
            await test_engine.dispose()

    asyncio.run(scenario())
