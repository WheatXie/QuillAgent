"""folio 后端入口：HTTP 接口都在这个文件里。

当前链路：登记工作目录 → 扫描出文件 → 前端按目录树展示 → 打开 PDF。
"""

import hashlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import DATA_DIR
from .db.engine import engine, get_session
from .db.models import File as FileRow
from .db.models import Root

# 上传分块大小，1MB
CHUNK_SIZE = 1024 * 1024

# 扫描时跳过的目录名，这些不是研究材料
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "dist", ".next"}

# 后缀到类型的映射，决定前端用哪个阅读器打开
KIND_BY_SUFFIX = {
    ".pdf": "pdf",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
}

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    """启动时建好数据目录，关闭时释放连接池。表由 alembic 迁移创建。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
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


def _kind_of(path: Path) -> str:
    """按后缀判类型，认不出的归 other。"""
    return KIND_BY_SUFFIX.get(path.suffix.lower(), "other")


def _hash_file(path: Path) -> str:
    """算文件内容的 sha256，用来判重和判断要不要重新解析。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _file_json(row: FileRow) -> dict[str, Any]:
    """对外只给 id、相对路径和大小，不暴露磁盘绝对路径。"""
    return {
        "id": row.id,
        "rel_path": row.rel_path,
        "kind": row.kind,
        "size_bytes": row.size_bytes,
    }


def _root_json(row: Root) -> dict[str, Any]:
    """工作目录的对外字段。"""
    return {
        "id": row.id,
        "name": row.name,
        "path": row.path,
        "last_opened_at": row.last_opened_at.replace(tzinfo=UTC).isoformat(timespec="seconds"),
    }


async def _resolve_root(session: AsyncSession, root_id: str) -> Root:
    """取工作目录，不存在就 404。"""
    root = await session.get(Root, root_id)
    if root is None:
        raise HTTPException(status_code=404, detail="工作目录不存在")
    return root


@app.get("/api/health")
def health() -> dict[str, Any]:
    """探活，顺带返回值数据目录。"""
    return {"ok": True, "data_dir": str(DATA_DIR)}


@app.get("/api/roots")
async def list_roots(session: SessionDep) -> list[dict[str, Any]]:
    """最近打开的工作目录列表，按打开时间倒序。"""
    result = await session.execute(select(Root).order_by(Root.last_opened_at.desc()))
    return [_root_json(row) for row in result.scalars()]


@app.post("/api/roots")
async def open_root(payload: dict[str, Any], session: SessionDep) -> dict[str, Any]:
    """登记一个本地目录作为工作根。已登记过的只刷新打开时间。"""
    raw = str(payload.get("path") or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="需要一个目录路径")

    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise HTTPException(status_code=400, detail="这个路径不是目录")

    # 同一个目录只登记一次，重复打开就更新打开时间
    result = await session.execute(select(Root).where(Root.path == str(path)))
    root = result.scalar_one_or_none()
    if root is None:
        root = Root(path=str(path), name=path.name or str(path))
        session.add(root)
    root.last_opened_at = datetime.now(UTC).replace(tzinfo=None)
    await session.commit()
    return _root_json(root)


@app.get("/api/roots/{root_id}/tree")
async def list_tree(
    root_id: str,
    session: SessionDep,
    path: str = "",
) -> list[dict[str, Any]]:
    """列一层目录，文件夹在前。文件带上入库后的 id，没入库的为空。"""
    root = await _resolve_root(session, root_id)

    # 相对路径收敛到根目录内，挡住 ../ 越界
    base = Path(root.path)
    target = (base / path).resolve()
    if not target.is_relative_to(base):
        raise HTTPException(status_code=400, detail="路径超出工作目录")
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="目录不存在")

    # 这一层已入库的文件，按相对路径建索引
    result = await session.execute(select(FileRow).where(FileRow.root_id == root_id))
    known = {row.rel_path: row for row in result.scalars()}

    entries: list[dict[str, Any]] = []
    for item in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        if item.name in SKIP_DIRS or item.name.startswith("."):
            continue
        rel = item.relative_to(base).as_posix()
        if item.is_dir():
            entries.append({"name": item.name, "rel_path": rel, "type": "dir"})
        elif item.is_file():
            row = known.get(rel)
            entries.append(
                {
                    "name": item.name,
                    "rel_path": rel,
                    "type": "file",
                    "kind": _kind_of(item),
                    "size_bytes": item.stat().st_size,
                    "file_id": row.id if row else None,
                }
            )
    return entries


@app.post("/api/roots/{root_id}/scan")
async def scan_root(root_id: str, session: SessionDep) -> dict[str, Any]:
    """扫一遍目录，把文件索引进库。大小和修改时间都没变的跳过，不重算哈希。"""
    root = await _resolve_root(session, root_id)
    base = Path(root.path)

    result = await session.execute(select(FileRow).where(FileRow.root_id == root_id))
    known = {row.rel_path: row for row in result.scalars()}

    added = updated = 0
    for item in base.rglob("*"):
        if not item.is_file():
            continue
        parts = item.relative_to(base).parts
        if any(part in SKIP_DIRS or part.startswith(".") for part in parts):
            continue

        rel = item.relative_to(base).as_posix()
        stat = item.stat()
        modified = datetime.fromtimestamp(stat.st_mtime, UTC).replace(tzinfo=None)
        row = known.get(rel)

        # 时间与大小都没变，认为内容没变
        if row and row.size_bytes == stat.st_size and row.modified_at == modified:
            continue

        content_hash = _hash_file(item)
        if row:
            row.kind = _kind_of(item)
            row.size_bytes = stat.st_size
            row.content_hash = content_hash
            row.modified_at = modified
            updated += 1
        else:
            session.add(
                FileRow(
                    root_id=root_id,
                    rel_path=rel,
                    kind=_kind_of(item),
                    size_bytes=stat.st_size,
                    content_hash=content_hash,
                    modified_at=modified,
                )
            )
            added += 1

    await session.commit()
    return {"added": added, "updated": updated}


@app.post("/api/roots/{root_id}/upload")
async def upload_file(
    root_id: str,
    session: SessionDep,
    file: UploadFile = File(...),
    dir: str = Form(""),
) -> dict[str, Any]:
    """往工作目录里的某个子目录放一个文件，落盘后立刻入库。

    注意：写入中途失败会在目录里留下半个文件，目前不清理。
    """
    root = await _resolve_root(session, root_id)
    base = Path(root.path)
    target_dir = (base / dir).resolve()
    if not target_dir.is_relative_to(base):
        raise HTTPException(status_code=400, detail="路径超出工作目录")
    target_dir.mkdir(parents=True, exist_ok=True)

    name = Path(file.filename or "未命名").name
    target = target_dir / name
    if target.exists():
        raise HTTPException(status_code=409, detail="同名文件已存在")

    # 分块落盘，整份文件不进内存
    size = 0
    with target.open("wb") as out:
        while chunk := await file.read(CHUNK_SIZE):
            size += len(chunk)
            out.write(chunk)

    stat = target.stat()
    row = FileRow(
        root_id=root_id,
        rel_path=target.relative_to(base).as_posix(),
        kind=_kind_of(target),
        size_bytes=size,
        content_hash=_hash_file(target),
        modified_at=datetime.fromtimestamp(stat.st_mtime, UTC).replace(tzinfo=None),
    )
    session.add(row)
    await session.commit()
    return _file_json(row)


@app.get("/api/files/{file_id}/raw")
async def get_file_raw(file_id: str, session: SessionDep) -> FileResponse:
    """把原文件回给浏览器，阅读器从这个地址加载。"""
    row = await session.get(FileRow, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail="文件不存在")

    root = await session.get(Root, row.root_id)
    if root is None:
        raise HTTPException(status_code=404, detail="工作目录不存在")

    target = Path(root.path) / row.rel_path
    if not target.is_file():
        raise HTTPException(status_code=404, detail="磁盘上找不到这个文件")
    return FileResponse(target, filename=target.name)
