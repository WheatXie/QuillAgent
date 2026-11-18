"""folio 后端入口：HTTP 接口都在这个文件里。

项目即磁盘目录：data/projects/<project_id>/ 放用户文件，data/derived/<file_id>/ 放解析产物。
"""

import asyncio
import json
import re
import shutil
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, AsyncGenerator

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .config import DERIVED_DIR, PROJECTS_DIR, TRASH_DIR
from .db.engine import engine, get_session
from .db.models import Dir, File as FileRow, Project, new_id, utcnow
from .parse import fast_parse

# 上传分块大小，1MB
CHUNK_SIZE = 1024 * 1024
# 文件名里不能出现的字符，统一换成下划线
BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    """启动时建好数据目录，并把上次没扫完的删除任务收尾。"""
    for path in (PROJECTS_DIR, DERIVED_DIR, TRASH_DIR):
        path.mkdir(parents=True, exist_ok=True)
    await sweep_trash()
    yield
    await engine.dispose()


app = FastAPI(title="folio", lifespan=lifespan)

# 前端跑在 5173，后端 8000，需要跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def clean_name(name: str) -> str:
    """清洗文件名，去掉路径分隔符和控制字符。"""
    return BAD_NAME.sub("_", (name or "").strip()).strip(". ") or "未命名"


def project_dir(project: Project) -> Path:
    """项目对应的磁盘目录。"""
    return Path(project.path)


async def unique_name(session: AsyncSession, project_id: str, dir_id: str | None, name: str) -> str:
    """同一层级内重名时加序号，像系统那样。"""
    taken = (
        await session.execute(
            select(FileRow.name).where(
                FileRow.project_id == project_id,
                FileRow.dir_id == dir_id,
                FileRow.deleted_at.is_(None),
            )
        )
    ).scalars().all()
    if name not in taken:
        return name
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    index = 2
    while True:
        candidate = f"{stem} ({index}){'' if not suffix else '.' + suffix}"
        if candidate not in taken:
            return candidate
        index += 1


def file_json(row: FileRow) -> dict[str, Any]:
    """文件的对外字段。磁盘路径不出网。"""
    return {
        "id": row.id,
        "name": row.name,
        "dir_id": row.dir_id,
        "size_bytes": row.size_bytes,
        "status": row.status,
        "progress": row.progress,
        "error": row.error,
        "engine": row.parse_engine,
        "created_at": row.created_at.replace(tzinfo=UTC).isoformat(timespec="seconds"),
    }


def dir_json(row: Dir) -> dict[str, Any]:
    """文件夹的对外字段。"""
    return {"id": row.id, "name": row.name, "parent_id": row.parent_id}


def project_json(row: Project, file_count: int = 0) -> dict[str, Any]:
    """项目的对外字段。"""
    return {
        "id": row.id,
        "name": row.name,
        "path": row.path,
        "file_count": file_count,
        "created_at": row.created_at.replace(tzinfo=UTC).isoformat(timespec="seconds"),
    }


async def get_project(session: AsyncSession, project_id: str) -> Project:
    """取项目，不存在就 404。"""
    project = await session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


async def run_parse(file_id: str) -> None:
    """后台解析一个文件：PyMuPDF 快速抽块，产物写 data/derived/<id>/。

    注意：这是快速通道，公式与表格的精细结构化留给 MinerU 二次补。
    """
    from .db.engine import SessionFactory

    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None:
            return
        project = await session.get(Project, row.project_id)
        if project is None:
            return
        row.status = "parsing"
        row.progress = 10
        await session.commit()
        source = await folder_of(session, project, row.dir_id) / row.name
        out_dir = DERIVED_DIR / row.id

    try:
        result = await asyncio.to_thread(fast_parse, source, out_dir)
    except Exception as exc:  # 解析失败要落状态，不能让任务静默消失
        async with SessionFactory() as session:
            row = await session.get(FileRow, file_id)
            if row is not None:
                row.status = "failed"
                row.progress = 0
                row.error = str(exc)[:500]
                await session.commit()
        return

    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is not None:
            row.status = "ready"
            row.progress = 100
            row.parse_engine = "pymupdf"
            row.error = f"{result['page_count']} 页 {result['block_count']} 块 {result['elapsed_ms']}ms"
            await session.commit()


async def folder_of(session: AsyncSession, project: Project, dir_id: str | None) -> Path:
    """文件夹在磁盘上的位置，dir_id 为空就是项目根。"""
    folder = project_dir(project)
    if not dir_id:
        return folder
    node = await session.get(Dir, dir_id)
    if node is None:
        return folder
    for part in await dir_parts(session, node):
        folder = folder / part
    return folder


async def sweep_trash() -> None:
    """启动时清掉过期的软删记录，避免撤回窗口里重启留下垃圾。"""
    from .db.engine import SessionFactory

    async with SessionFactory() as session:
        rows = (
            await session.execute(select(FileRow).where(FileRow.deleted_at.is_not(None)))
        ).scalars().all()
        for row in rows:
            trash = TRASH_DIR / row.id
            if trash.exists():
                shutil.rmtree(trash, ignore_errors=True)
            derived = DERIVED_DIR / row.id
            if derived.exists():
                shutil.rmtree(derived, ignore_errors=True)
            await session.delete(row)
        await session.commit()


@app.get("/api/health")
def health() -> dict[str, Any]:
    """探活，顺带返回项目目录。"""
    return {"ok": True, "projects_dir": str(PROJECTS_DIR)}


@app.get("/api/projects")
async def list_projects(session: SessionDep) -> list[dict[str, Any]]:
    """项目列表，带上文件数。"""
    projects = (await session.execute(select(Project).order_by(Project.created_at))).scalars().all()
    rows = (
        await session.execute(
            select(FileRow.project_id).where(FileRow.deleted_at.is_(None))
        )
    ).scalars().all()
    counts: dict[str, int] = {}
    for project_id in rows:
        counts[project_id] = counts.get(project_id, 0) + 1
    return [project_json(item, counts.get(item.id, 0)) for item in projects]


@app.post("/api/projects")
async def create_project(payload: dict[str, Any], session: SessionDep) -> dict[str, Any]:
    """新建项目，同时在磁盘上建目录。"""
    name = str(payload.get("name") or "").strip() or f"未命名项目 {datetime.now(UTC).date()}"
    project = Project(id=new_id(), name=name, path="")
    project.path = str(PROJECTS_DIR / project.id)
    project_dir(project).mkdir(parents=True, exist_ok=True)
    session.add(project)
    await session.commit()
    return project_json(project)


@app.patch("/api/projects/{project_id}")
async def rename_project(
    project_id: str, payload: dict[str, Any], session: SessionDep
) -> dict[str, Any]:
    """改项目名。磁盘目录名是 id，不跟着变。"""
    project = await get_project(session, project_id)
    name = str(payload.get("name") or "").strip()
    if name:
        project.name = name
        project.updated_at = utcnow()
        await session.commit()
    return project_json(project)


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str, session: SessionDep) -> dict[str, Any]:
    """删项目，磁盘目录与解析产物一起删。"""
    project = await get_project(session, project_id)
    rows = (
        await session.execute(select(FileRow.id).where(FileRow.project_id == project_id))
    ).scalars().all()
    await session.delete(project)
    await session.commit()
    # 数据库删干净后再动磁盘，顺序反了会留下无主目录
    shutil.rmtree(project_dir(project), ignore_errors=True)
    for file_id in rows:
        shutil.rmtree(DERIVED_DIR / file_id, ignore_errors=True)
    return {"ok": True}


@app.get("/api/projects/{project_id}/tree")
async def project_tree(project_id: str, session: SessionDep) -> dict[str, Any]:
    """整棵树一次给全：文件夹与文件平铺，前端自己拼层级。"""
    await get_project(session, project_id)
    dirs = (
        await session.execute(
            select(Dir).where(Dir.project_id == project_id, Dir.deleted_at.is_(None))
        )
    ).scalars().all()
    files = (
        await session.execute(
            select(FileRow).where(
                FileRow.project_id == project_id,
                FileRow.deleted_at.is_(None),
            )
        )
    ).scalars().all()
    return {
        "dirs": [dir_json(item) for item in dirs],
        "files": [file_json(item) for item in files],
    }


@app.post("/api/projects/{project_id}/dirs")
async def create_dir(
    project_id: str, payload: dict[str, Any], session: SessionDep
) -> dict[str, Any]:
    """在项目里新建文件夹。"""
    project = await get_project(session, project_id)
    name = clean_name(str(payload.get("name") or ""))
    parent_id = payload.get("parent_id") or None
    # 文件夹只做一层：再往下就没有意义，界面也不再提供入口
    if parent_id is not None:
        raise HTTPException(400, "文件夹只支持一层，不能再套")
    row = Dir(project_id=project_id, parent_id=parent_id, name=name)
    session.add(row)
    await session.flush()
    # 磁盘目录跟着建，嵌套按父目录逐级拼
    target = project_dir(project)
    for part in await dir_parts(session, row):
        target = target / part
    target.mkdir(parents=True, exist_ok=True)
    await session.commit()
    return dir_json(row)


async def dir_parts(session: AsyncSession, row: Dir) -> list[str]:
    """从根到当前文件夹的名字序列，用来拼磁盘路径。"""
    parts = [row.name]
    cursor = row
    while cursor.parent_id:
        parent = await session.get(Dir, cursor.parent_id)
        if parent is None:
            break
        parts.insert(0, parent.name)
        cursor = parent
    return parts


@app.patch("/api/dirs/{dir_id}")
async def rename_dir(dir_id: str, payload: dict[str, Any], session: SessionDep) -> dict[str, Any]:
    """改文件夹名，磁盘目录一起改。"""
    row = await session.get(Dir, dir_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    project = await get_project(session, row.project_id)
    name = clean_name(str(payload.get("name") or ""))
    if name and name != row.name:
        old = project_dir(project)
        for part in await dir_parts(session, row):
            old = old / part
        row.name = name
        new = project_dir(project)
        for part in await dir_parts(session, row):
            new = new / part
        if old.exists():
            old.rename(new)
        await session.commit()
    return dir_json(row)


@app.delete("/api/dirs/{dir_id}")
async def delete_dir(dir_id: str, session: SessionDep) -> dict[str, Any]:
    """删文件夹。要求里面是空的，避免误删一堆论文。"""
    row = await session.get(Dir, dir_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件夹不存在")
    files = (
        await session.execute(
            select(FileRow.id).where(FileRow.dir_id == dir_id, FileRow.deleted_at.is_(None))
        )
    ).scalars().all()
    subdirs = (
        await session.execute(
            select(Dir.id).where(Dir.parent_id == dir_id, Dir.deleted_at.is_(None))
        )
    ).scalars().all()
    if files or subdirs:
        raise HTTPException(status_code=409, detail="文件夹不是空的，先清空再删")
    project = await get_project(session, row.project_id)
    target = project_dir(project)
    for part in await dir_parts(session, row):
        target = target / part
    row.deleted_at = utcnow()
    await session.commit()
    shutil.rmtree(target, ignore_errors=True)
    return {"ok": True}


@app.post("/api/projects/{project_id}/files")
async def upload_file(
    project_id: str,
    session: SessionDep,
    dir_id: str = Form(""),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """上传一份文件到项目里，落盘后用原名登记，随后自动排队解析。"""
    project = await get_project(session, project_id)
    name = clean_name(file.filename or "未命名.pdf")
    if not name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="只接收 PDF 文件")

    folder = project_dir(project)
    if dir_id:
        row = await session.get(Dir, dir_id)
        if row is None or row.project_id != project_id:
            raise HTTPException(status_code=404, detail="文件夹不存在")
        for part in await dir_parts(session, row):
            folder = folder / part
    folder.mkdir(parents=True, exist_ok=True)

    name = await unique_name(session, project_id, dir_id or None, name)
    target = folder / name
    size = 0
    with target.open("wb") as out:
        while chunk := await file.read(CHUNK_SIZE):
            size += len(chunk)
            out.write(chunk)

    row = FileRow(
        project_id=project_id,
        dir_id=dir_id or None,
        name=name,
        size_bytes=size,
        status="pending",
    )
    session.add(row)
    await session.commit()

    # 上传即入库即排队，用户不需要点解析
    asyncio.create_task(run_parse(row.id))
    return file_json(row)


@app.patch("/api/files/{file_id}")
async def move_or_rename_file(
    file_id: str, payload: dict[str, Any], session: SessionDep
) -> dict[str, Any]:
    """改文件名或换文件夹。只动磁盘路径，解析产物按 id 不动。"""
    row = await session.get(FileRow, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    project = await get_project(session, row.project_id)

    old_dir = row.dir_id
    new_dir = payload.get("dir_id", old_dir) or None
    new_name = clean_name(str(payload.get("name") or row.name))
    if new_name != row.name:
        new_name = await unique_name(session, row.project_id, new_dir, new_name)

    old_folder = await folder_of(session, project, old_dir)
    new_folder = await folder_of(session, project, new_dir)

    source = old_folder / row.name
    target = new_folder / new_name
    if source != target:
        new_folder.mkdir(parents=True, exist_ok=True)
        if source.exists():
            source.rename(target)
    row.name = new_name
    row.dir_id = new_dir
    row.updated_at = utcnow()
    await session.commit()
    return file_json(row)


@app.delete("/api/files/{file_id}")
async def delete_file(file_id: str, session: SessionDep) -> dict[str, Any]:
    """删除文件，先软删并挪到回收目录，五秒内可以撤回。"""
    row = await session.get(FileRow, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    project = await get_project(session, row.project_id)

    folder = await folder_of(session, project, row.dir_id)
    source = folder / row.name
    stash = TRASH_DIR / row.id
    stash.mkdir(parents=True, exist_ok=True)
    if source.exists():
        source.rename(stash / row.name)

    row.deleted_at = utcnow()
    await session.commit()
    schedule_purge(row.id)
    return {"ok": True, "id": row.id}


@app.post("/api/files/{file_id}/restore")
async def restore_file(file_id: str, session: SessionDep) -> dict[str, Any]:
    """撤回删除，文件放回原处。"""
    row = await session.get(FileRow, file_id)
    if row is None or row.deleted_at is None:
        raise HTTPException(status_code=404, detail="没有待撤回的删除")
    project = await get_project(session, row.project_id)

    folder = await folder_of(session, project, row.dir_id)
    folder.mkdir(parents=True, exist_ok=True)
    stash = TRASH_DIR / row.id / row.name
    if stash.exists():
        stash.rename(folder / row.name)
    row.deleted_at = None
    await session.commit()
    return file_json(row)


def schedule_purge(file_id: str) -> None:
    """撤回窗口结束后真删：记录、磁盘残渣、解析产物。"""

    async def worker() -> None:
        from .db.engine import SessionFactory

        await asyncio.sleep(6)
        async with SessionFactory() as session:
            row = await session.get(FileRow, file_id)
            if row is None or row.deleted_at is None:
                return
            await session.delete(row)
            await session.commit()
        shutil.rmtree(TRASH_DIR / file_id, ignore_errors=True)
        shutil.rmtree(DERIVED_DIR / file_id, ignore_errors=True)

    asyncio.create_task(worker())


@app.get("/api/files/{file_id}/raw")
async def file_raw(file_id: str, session: SessionDep) -> FileResponse:
    """原文件，阅读器从这里加载。"""
    row = await session.get(FileRow, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    project = await get_project(session, row.project_id)
    folder = await folder_of(session, project, row.dir_id)
    target = folder / row.name
    if not target.exists():
        raise HTTPException(status_code=404, detail="磁盘上找不到这个文件")
    return FileResponse(target, media_type="application/pdf", filename=row.name)


@app.get("/api/files/{file_id}/blocks")
async def file_blocks(file_id: str, session: SessionDep) -> dict[str, Any]:
    """解析产物：文字块、大纲、页面尺寸。"""
    row = await session.get(FileRow, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    target = DERIVED_DIR / file_id / "blocks.json"
    if not target.exists():
        raise HTTPException(status_code=409, detail=f"这个文件还没解析完（{row.status}）")
    return json.loads(target.read_text(encoding="utf-8"))
