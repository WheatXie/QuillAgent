"""运行期护栏测试：单点清理与撤回窗口行为（R12）、非空目录 409 与迁移降级冒烟（R13）。"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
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
