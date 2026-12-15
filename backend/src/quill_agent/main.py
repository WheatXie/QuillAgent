"""QuillAgent 后端入口：HTTP 接口都在这个文件里。

项目即磁盘目录：data/projects/<project_id>/ 放用户文件，data/derived/<file_id>/ 放解析产物。
"""

import asyncio
import json
import re
import shutil
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import mineru, schemas
from .agent.routes import router as agent_router
from .blocks import BlocksDoc
from .config import DERIVED_DIR, PROJECTS_DIR, TRASH_DIR
from .db.engine import SessionFactory, engine, get_session
from .db.models import Dir, Project, new_id, utcnow
from .db.models import File as FileRow
from .errors import ApiError, ErrorCode
from .merge import fuse
from .model_providers.client import ProviderConfigError, ProviderError, ProviderTimeoutError
from .parse import fast_parse, is_scanned, load_blocks
from .retrieval.hybrid import PgHybridRetriever

# 撤回窗口。前端撤回 toast 到点就消失，这里比它多留两秒，保证按钮点得着时记录还在
PURGE_DELAY_SECONDS = 10

# 上传时每次读多少字节，PDF 动辄几十兆，不能一次读进内存
CHUNK_SIZE = 1024 * 1024

# 后台任务集合。只 create_task 不存引用的话，任务可能在中途被回收
_BACKGROUND: set[asyncio.Task[None]] = set()

# 同时交给 MinerU 的份数。它在一张卡上跑，并发两份不会更快，只会互相抢显存
_MINERU_SLOTS = asyncio.Semaphore(2)

# 单文献建索引串行锁，避免快通道与 MinerU 补结构并发覆盖同一份分块
_INDEX_LOCKS: dict[str, asyncio.Lock] = {}

# 默认跨文献混合检索器实例，供解析后自动建索引与显式重建接口共用
retriever = PgHybridRetriever()

# 文件名里不能出现的字符，统一换成下划线
BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

type SessionDep = Annotated[AsyncSession, Depends(get_session)]


def spawn(work: Coroutine[Any, Any, None]) -> None:
    """把协程丢到后台跑，并一直持有它的引用。"""
    task = asyncio.create_task(work)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


async def purge_file(session: AsyncSession, row: FileRow) -> None:
    """删掉一份文件的记录、回收站残渣和解析产物。"""
    file_id = row.id
    await session.delete(row)
    await session.commit()
    shutil.rmtree(TRASH_DIR / file_id, ignore_errors=True)
    shutil.rmtree(DERIVED_DIR / file_id, ignore_errors=True)


async def sweep_trash() -> None:
    """启动时清掉上次遗留的软删行。

    撤回窗口不跨重启：进程起来时还挂着 deleted_at 的文件，用户早就没 toast 可点了。
    """
    async with SessionFactory() as session:
        rows = await session.scalars(select(FileRow).where(FileRow.deleted_at.is_not(None)))
        for row in rows.all():
            await purge_file(session, row)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """起服务前备好数据目录并清回收站，退出前等后台任务收尾。"""
    for path in (PROJECTS_DIR, DERIVED_DIR, TRASH_DIR):
        path.mkdir(parents=True, exist_ok=True)
    await sweep_trash()
    yield
    if _BACKGROUND:
        await asyncio.gather(*_BACKGROUND, return_exceptions=True)
    await engine.dispose()


app = FastAPI(title="QuillAgent", lifespan=lifespan)

# 前端跑在 5173，后端 8000，需要跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def clean_name(name: str) -> str:
    """清洗文件名，去掉路径分隔符和控制字符。"""
    return BAD_NAME.sub("_", name.strip()).strip(". ") or "未命名"


def project_folder(project: Project) -> Path:
    """项目对应的磁盘目录。"""
    return Path(project.path)


def dir_folder(project: Project, folder: Dir | None) -> Path:
    """项目里某个文件夹的位置，None 就是项目根。"""
    return project_folder(project) if folder is None else project_folder(project) / folder.name


async def unique_name(session: AsyncSession, project_id: str, dir_id: str | None, name: str) -> str:
    """同一层里重名时加序号，像系统桌面那样从 (2) 开始。"""
    taken = (
        await session.scalars(
            select(FileRow.name).where(
                FileRow.project_id == project_id,
                FileRow.dir_id == dir_id,
                FileRow.deleted_at.is_(None),
            )
        )
    ).all()
    if name not in taken:
        return name
    suffix = Path(name).suffix
    stem = name[: -len(suffix)] if suffix else name
    for index in range(2, 1000):
        candidate = f"{stem} ({index}){suffix}"
        if candidate not in taken:
            return candidate
    raise ApiError(ErrorCode.FILE_NAME_TAKEN, f"「{name}」已被占用")


async def get_project(session: AsyncSession, project_id: str) -> Project:
    """取项目，不存在就 404。"""
    row = await session.get(Project, project_id)
    if row is None:
        raise ApiError(ErrorCode.PROJECT_MISSING)
    return row


async def get_dir(session: AsyncSession, dir_id: str) -> Dir:
    """取文件夹，不存在就 404。"""
    row = await session.get(Dir, dir_id)
    if row is None:
        raise ApiError(ErrorCode.DIR_MISSING)
    return row


async def get_file(session: AsyncSession, file_id: str) -> FileRow:
    """取文件，软删中的也算不存在。"""
    row = await session.get(FileRow, file_id)
    if row is None or row.deleted_at is not None:
        raise ApiError(ErrorCode.FILE_MISSING)
    return row


async def dir_of(session: AsyncSession, dir_id: str | None) -> Dir | None:
    """取文件所在的文件夹。根目录下的文件没有文件夹行，返回 None。"""
    return None if dir_id is None else await session.get(Dir, dir_id)


async def save_progress(
    file_id: str,
    *,
    status: str,
    progress: int,
    error: str | None,
    engine_name: str,
) -> None:
    """改解析状态相关的四列。行被删掉就跳过。

    error 传 None 表示这一列不动：二次解析开始时不能把「多少页多少块」这句
    已经写好的结果擦掉，那是用户此刻唯一能看到的进展。
    """
    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None:
            return
        row.status = status
        row.progress = progress
        if error is not None:
            row.error = error
        row.parse_engine = engine_name
        row.updated_at = utcnow()
        await session.commit()


async def save_index_status(
    file_id: str,
    *,
    index_status: str,
    parse_revision: int | None = None,
) -> None:
    """更新文献的检索索引状态与可选解析版本号，绝不改动阅读 status。"""
    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None:
            return
        row.index_status = index_status
        if parse_revision is not None:
            row.parse_revision = parse_revision
        row.updated_at = utcnow()
        await session.commit()


def _index_lock(file_id: str) -> asyncio.Lock:
    """按文献 ID 取串行锁，防止同一份文献并发建索引互相踩踏。"""
    return _INDEX_LOCKS.setdefault(file_id, asyncio.Lock())


async def run_index(file_id: str) -> None:
    """解析就绪后的后台建索引钩子；失败仅标记 index_status=failed，不影响文献可读。"""
    async with _index_lock(file_id):
        out_dir = DERIVED_DIR / file_id
        if not (out_dir / "blocks.json").is_file():
            await save_index_status(file_id, index_status="failed")
            return
        try:
            blocks_doc = await asyncio.to_thread(load_blocks, out_dir)
            async with SessionFactory() as session:
                row = await session.get(FileRow, file_id)
                if row is None or row.deleted_at is not None:
                    return
                summary = await retriever.index_document(
                    session,
                    project_id=row.project_id,
                    file_id=row.id,
                    blocks_doc=blocks_doc,
                    file_hash=row.content_hash,
                    doc_title=Path(row.name).stem,
                )
        except Exception:  # noqa: BLE001 兜住建索引异常，仅标记索引失败不影响文献可读
            await save_index_status(file_id, index_status="failed")
            return
        await save_index_status(
            file_id,
            index_status="ready",
            parse_revision=summary.parse_revision,
        )


async def run_parse(file_id: str) -> None:
    """后台解析一个文件：PyMuPDF 抽块，产物写 data/derived/<id>/blocks.json。

    注意：这是快速通道，公式与表格的精细结构化留给 MinerU 二次补。
    """
    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None:
            return
        project = await session.get(Project, row.project_id)
        if project is None:
            return
        revision = max(1, int(row.parse_revision or 1))
        source = dir_folder(project, await dir_of(session, row.dir_id)) / row.name
    await save_progress(file_id, status="parsing", progress=10, error="", engine_name="")

    # 扫描件没有文字层，抽出来一堆空块只会让人以为程序坏了，直接说清楚
    if await asyncio.to_thread(is_scanned, source):
        await save_progress(
            file_id,
            status="failed",
            progress=0,
            error="无文字层",
            engine_name="",
        )
        return

    try:
        summary = await asyncio.to_thread(
            fast_parse, source, DERIVED_DIR / file_id, file_id=file_id, parse_revision=revision
        )
    except Exception as exc:  # noqa: BLE001  兜住解析异常并落库失败状态
        await save_progress(
            file_id,
            status="failed",
            progress=0,
            error=str(exc)[:400],
            engine_name="pymupdf",
        )
        return

    detail = f"{summary['page_count']} 页 {summary['block_count']} 块 {summary['elapsed_ms']}ms"
    await save_progress(
        file_id,
        status="ready",
        progress=100,
        error=detail,
        engine_name="pymupdf",
    )
    await save_index_status(file_id, index_status="indexing", parse_revision=revision)
    spawn(run_index(file_id))
    # 快通道已经能读了，接着去补公式与表格的结构，用户在读的时候它自己在跑
    spawn(run_enrich(file_id))


def enrich_once(source: Path, out: Path, primary: BlocksDoc, revision: int) -> BlocksDoc:
    """跑一次 MinerU，把公式与表格融进主产物，成功才落盘。

    先写临时文件再替换，中途失败不会留下半个 blocks.json。失败直接往外抛，
    由调用方决定怎么记状态。
    """
    blob, elapsed = mineru.parse_pdf(source)
    files = mineru.unpack(blob, out / "mineru")
    middle = json.loads(files["middle_json.json"].read_text(encoding="utf-8"))
    meta, blocks = mineru.blocks_from_middle(middle, revision=revision)
    secondary: BlocksDoc = {
        "file_id": primary["file_id"],
        "parse_revision": revision,
        "engine": "mineru",
        "page_count": len(meta),
        "pages": meta,
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": elapsed,
    }
    fused = fuse(primary, secondary)
    fused["parse_revision"] = revision
    staged = out / "blocks.json.tmp"
    staged.write_text(json.dumps(fused, ensure_ascii=False), encoding="utf-8")
    staged.replace(out / "blocks.json")
    return fused


async def run_enrich(file_id: str) -> None:
    """MinerU 二次解析：把公式与表格补进已有产物。

    这条路是加料不是重来：慢通道上任何一步不通都只放弃补结构，PyMuPDF 那一版
    继续可用。产物换成功之后才算解析完成，块数会变，页数不会。
    """
    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None:
            return
        project = await session.get(Project, row.project_id)
        if project is None:
            return
        source = dir_folder(project, await dir_of(session, row.dir_id)) / row.name

    out = DERIVED_DIR / file_id
    try:
        primary = await asyncio.to_thread(load_blocks, out)
    except (OSError, ValueError):
        return
    pages = int(primary["page_count"])
    revision = int(primary["parse_revision"]) + 1

    try:
        await asyncio.to_thread(mineru.health, 2.0)
    except (OSError, mineru.MinerUError):
        await save_progress(
            file_id,
            status="ready",
            progress=100,
            error=f"{pages} 页 {len(primary['blocks'])} 块",
            engine_name="pymupdf",
        )
        return

    await save_progress(
        file_id,
        status="enriching",
        progress=100,
        error=None,
        engine_name="pymupdf",
    )

    try:
        async with _MINERU_SLOTS:
            fused = await asyncio.to_thread(enrich_once, source, out, primary, revision)
    except Exception as exc:  # noqa: BLE001  兜住补结构异常，保留已有产物
        await save_progress(
            file_id,
            status="ready",
            progress=100,
            error=f"结构补充失败：{str(exc)[:160]}",
            engine_name="pymupdf",
        )
        return

    await save_progress(
        file_id,
        status="ready",
        progress=100,
        error=f"{pages} 页 {len(fused['blocks'])} 块",
        engine_name="hybrid",
    )
    await save_index_status(
        file_id,
        index_status="indexing",
        parse_revision=int(fused["parse_revision"]),
    )
    spawn(run_index(file_id))


def schedule_purge(file_id: str) -> None:
    """撤回窗口结束后真删。窗口内调 restore 会把 deleted_at 清掉，任务自己退出。"""

    async def worker() -> None:
        await asyncio.sleep(PURGE_DELAY_SECONDS)
        async with SessionFactory() as session:
            row = await session.get(FileRow, file_id)
            if row is None or row.deleted_at is None:
                return
            await purge_file(session, row)

    spawn(worker())


@app.exception_handler(ApiError)
async def on_api_error(_request: Request, exc: ApiError) -> JSONResponse:
    """业务错误统一成 {code, message, detail}：HTTP 状态码只管传输层，码说产品上到底怎么了"""
    body = {"code": int(exc.code), "message": exc.message, "detail": exc.detail}
    return JSONResponse(body, status_code=exc.status)


@app.get("/api/health")
async def health() -> schemas.HealthOut:
    """探活，顺带返回项目目录。"""
    return {"ok": True, "projects_dir": str(PROJECTS_DIR)}


@app.get("/api/projects")
async def list_projects(session: SessionDep) -> list[schemas.ProjectOut]:
    """项目列表，带上文件数。"""
    projects = await session.scalars(select(Project).order_by(Project.created_at))
    counted = await session.execute(
        select(FileRow.project_id, func.count())
        .where(FileRow.deleted_at.is_(None))
        .group_by(FileRow.project_id),
    )
    counts = dict(counted.all())
    return [schemas.project_out(row, counts.get(row.id, 0)) for row in projects.all()]


@app.post("/api/projects")
async def create_project(form: schemas.CreateProject, session: SessionDep) -> schemas.ProjectOut:
    """新建项目，同时在磁盘上建目录。目录名是 id，改项目名不用动文件。"""
    name = clean_name(form.name)
    clash = await session.scalars(select(Project).where(Project.name == name))
    if clash.first() is not None:
        raise ApiError(ErrorCode.PROJECT_EXISTS, f"「{name}」已存在")
    project_id = new_id()
    row = Project(id=project_id, name=name, path=str(PROJECTS_DIR / project_id))
    project_folder(row).mkdir(parents=True, exist_ok=True)
    session.add(row)
    await session.commit()
    return schemas.project_out(row)


@app.patch("/api/projects/{project_id}")
async def rename_project(
    project_id: str,
    form: schemas.RenameProject,
    session: SessionDep,
) -> schemas.ProjectOut:
    """改项目名。磁盘目录名是 id，不跟着变。"""
    row = await get_project(session, project_id)
    name = clean_name(form.name)
    clash = await session.scalars(select(Project).where(Project.name == name))
    other = clash.first()
    if other is not None and other.id != project_id:
        raise ApiError(ErrorCode.PROJECT_EXISTS, f"「{name}」已存在")
    row.name = name
    row.updated_at = utcnow()
    await session.commit()
    return schemas.project_out(row)


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str, session: SessionDep) -> schemas.OkOut:
    """删项目，磁盘目录与解析产物一起删。"""
    row = await get_project(session, project_id)
    file_ids = (
        await session.scalars(select(FileRow.id).where(FileRow.project_id == project_id))
    ).all()
    folder = project_folder(row)
    await session.delete(row)
    await session.commit()
    # 数据库删干净后再动磁盘，顺序反了会留下无主目录
    shutil.rmtree(folder, ignore_errors=True)
    for file_id in file_ids:
        shutil.rmtree(DERIVED_DIR / file_id, ignore_errors=True)
        shutil.rmtree(TRASH_DIR / file_id, ignore_errors=True)
    return {"ok": True}


@app.get("/api/projects/{project_id}/tree")
async def project_tree(project_id: str, session: SessionDep) -> schemas.TreeOut:
    """整棵树一次给全：文件夹与文件平铺，前端自己拼层级。"""
    await get_project(session, project_id)
    dirs = await session.scalars(select(Dir).where(Dir.project_id == project_id))
    files = await session.scalars(
        select(FileRow).where(FileRow.project_id == project_id, FileRow.deleted_at.is_(None)),
    )
    return {
        "dirs": [schemas.dir_out(row) for row in dirs.all()],
        "files": [schemas.file_out(row) for row in files.all()],
    }


@app.post("/api/projects/{project_id}/dirs")
async def create_dir(
    project_id: str,
    form: schemas.CreateDir,
    session: SessionDep,
) -> schemas.DirOut:
    """在项目里新建文件夹。只有一层，磁盘上就是项目目录下的同名子目录。"""
    project = await get_project(session, project_id)
    name = clean_name(form.name)
    clash = await session.scalars(select(Dir).where(Dir.project_id == project_id, Dir.name == name))
    if clash.first() is not None:
        raise ApiError(ErrorCode.DIR_EXISTS, f"「{name}」已存在")
    (project_folder(project) / name).mkdir(parents=True, exist_ok=True)
    row = Dir(id=new_id(), project_id=project_id, name=name)
    session.add(row)
    await session.commit()
    return schemas.dir_out(row)


@app.patch("/api/dirs/{dir_id}")
async def rename_dir(dir_id: str, form: schemas.RenameDir, session: SessionDep) -> schemas.DirOut:
    """改文件夹名，磁盘目录一起改。"""
    row = await get_dir(session, dir_id)
    name = clean_name(form.name)
    if name == row.name:
        return schemas.dir_out(row)
    clash = await session.scalars(
        select(Dir).where(Dir.project_id == row.project_id, Dir.name == name),
    )
    other = clash.first()
    if other is not None and other.id != dir_id:
        raise ApiError(ErrorCode.DIR_EXISTS, f"「{name}」已存在")
    project = await get_project(session, row.project_id)
    old_folder = dir_folder(project, row)
    row.name = name
    new_folder = dir_folder(project, row)
    if old_folder.exists():
        old_folder.rename(new_folder)
    await session.commit()
    return schemas.dir_out(row)


@app.delete("/api/dirs/{dir_id}")
async def delete_dir(dir_id: str, session: SessionDep) -> schemas.OkOut:
    """删文件夹。

    注意：文件夹没有撤回窗口，所以里面还有文件（含撤回中的）就一律拒绝，先清空再删。
    """
    row = await get_dir(session, dir_id)
    left = await session.scalars(select(FileRow.id).where(FileRow.dir_id == dir_id))
    if left.first() is not None:
        raise ApiError(ErrorCode.DIR_NOT_EMPTY)
    project = await get_project(session, row.project_id)
    folder = dir_folder(project, row)
    await session.delete(row)
    await session.commit()
    shutil.rmtree(folder, ignore_errors=True)
    return {"ok": True}


@app.post("/api/projects/{project_id}/files")
async def upload_file(
    project_id: str,
    session: SessionDep,
    file: Annotated[UploadFile, File()],
    dir_id: Annotated[str, Form()] = "",
) -> schemas.FileOut:
    """上传一份 PDF，落盘后用原名登记，随后自动排队解析。"""
    project = await get_project(session, project_id)
    name = clean_name(file.filename or "未命名.pdf")
    if not name.lower().endswith(".pdf"):
        raise ApiError(ErrorCode.FILE_NOT_PDF)
    folder_row = await dir_of(session, dir_id or None)
    if folder_row is not None and folder_row.project_id != project_id:
        raise ApiError(ErrorCode.DIR_MISSING)
    folder = dir_folder(project, folder_row)
    folder.mkdir(parents=True, exist_ok=True)
    name = await unique_name(session, project_id, folder_row.id if folder_row else None, name)
    target = folder / name
    size = 0
    with target.open("wb") as out:
        while chunk := await file.read(CHUNK_SIZE):
            size += len(chunk)
            out.write(chunk)

    row = FileRow(
        id=new_id(),
        project_id=project_id,
        dir_id=folder_row.id if folder_row else None,
        name=name,
        size_bytes=size,
        status="pending",
    )
    session.add(row)
    await session.commit()
    # 上传即入库即排队，用户不需要再点一次解析
    spawn(run_parse(row.id))
    return schemas.file_out(row)


@app.patch("/api/files/{file_id}")
async def move_or_rename_file(
    file_id: str,
    patch: schemas.PatchFile,
    session: SessionDep,
) -> schemas.FileOut:
    """改文件名或换文件夹。只动磁盘路径，解析产物按 id 不动。"""
    row = await get_file(session, file_id)
    project = await get_project(session, row.project_id)
    # 字段缺席表示不动，显式 null 表示挪回项目根
    target_dir_id = patch.dir_id if "dir_id" in patch.model_fields_set else row.dir_id
    folder_row = await dir_of(session, target_dir_id)
    if target_dir_id is not None and folder_row is None:
        raise ApiError(ErrorCode.DIR_MISSING)
    if folder_row is not None and folder_row.project_id != row.project_id:
        raise ApiError(ErrorCode.DIR_MISSING)
    old_folder = dir_folder(project, await dir_of(session, row.dir_id))
    new_folder = dir_folder(project, folder_row)

    new_name = clean_name(patch.name) if patch.name is not None else row.name
    if new_name != row.name:
        new_name = await unique_name(session, row.project_id, target_dir_id, new_name)
    source = old_folder / row.name
    target = new_folder / new_name
    if source != target:
        new_folder.mkdir(parents=True, exist_ok=True)
        if source.exists():
            source.rename(target)
    row.name = new_name
    row.dir_id = target_dir_id
    row.updated_at = utcnow()
    await session.commit()
    return schemas.file_out(row)


@app.delete("/api/files/{file_id}")
async def delete_file(file_id: str, session: SessionDep) -> schemas.FileOut:
    """删文件：挪到回收目录并落软删，撤回窗口过后才真删。"""
    row = await get_file(session, file_id)
    project = await get_project(session, row.project_id)
    source = dir_folder(project, await dir_of(session, row.dir_id)) / row.name
    stash = TRASH_DIR / row.id
    stash.mkdir(parents=True, exist_ok=True)
    if source.exists():
        source.rename(stash / row.name)
    row.deleted_at = utcnow()
    row.updated_at = utcnow()
    await session.commit()
    schedule_purge(row.id)
    return schemas.file_out(row)


@app.post("/api/files/{file_id}/restore")
async def restore_file(file_id: str, session: SessionDep) -> schemas.FileOut:
    """撤回删除，文件放回原处。超时之后再点会 404。"""
    row = await session.get(FileRow, file_id)
    if row is None or row.deleted_at is None:
        raise ApiError(ErrorCode.NOTHING_TO_RESTORE)
    project = await get_project(session, row.project_id)
    folder = dir_folder(project, await dir_of(session, row.dir_id))
    folder.mkdir(parents=True, exist_ok=True)
    stashed = TRASH_DIR / row.id / row.name
    if stashed.exists():
        stashed.rename(folder / row.name)
    row.deleted_at = None
    row.updated_at = utcnow()
    await session.commit()
    return schemas.file_out(row)


@app.get("/api/files/{file_id}/raw")
async def file_raw(file_id: str, session: SessionDep) -> FileResponse:
    """原文件，阅读器从这里加载。"""
    row = await get_file(session, file_id)
    project = await get_project(session, row.project_id)
    target = dir_folder(project, await dir_of(session, row.dir_id)) / row.name
    if not target.is_file():
        raise ApiError(ErrorCode.FILE_MISSING_ON_DISK)
    return FileResponse(target, media_type="application/pdf", filename=row.name)


@app.post("/api/files/{file_id}/parse")
async def reparse_file(file_id: str, session: SessionDep) -> schemas.FileOut:
    """重新解析一份文件。

    有产物就只补公式表格那一层，没有就从头跑。MinerU 之前没开着、或者换过模型
    想再试一次的，走这里，不用把文件删了重传。
    """
    row = await get_file(session, file_id)
    if row.status in ("parsing", "enriching"):
        raise ApiError(ErrorCode.PARSE_BUSY)
    ready = (DERIVED_DIR / file_id / "blocks.json").is_file()
    row.status = "enriching" if ready else "pending"
    row.parse_engine = "pymupdf" if ready else ""
    row.error = ""
    row.progress = 100 if ready else 0
    if not ready:
        row.parse_revision = max(1, int(row.parse_revision or 0)) + 1
    await session.commit()
    spawn(run_enrich(file_id) if ready else run_parse(file_id))
    return schemas.file_out(row)


def _reindex_provider_error(exc: ProviderError) -> ApiError:
    """将建索引时的模型供应商异常映射为统一业务错误码。"""
    if isinstance(exc, ProviderConfigError):
        return ApiError(ErrorCode.PROVIDER_BAD_REQUEST, str(exc))
    if isinstance(exc, ProviderTimeoutError):
        return ApiError(ErrorCode.PROVIDER_TIMEOUT, str(exc))
    return ApiError(ErrorCode.PROVIDER_UNREACHABLE, str(exc))


async def _mark_reindex_failed(session: AsyncSession, file_id: str) -> None:
    """回滚失败的建索引事务，仅把 index_status 置为 failed，不改动阅读 status。"""
    await session.rollback()
    row = await session.get(FileRow, file_id)
    if row is not None:
        row.index_status = "failed"
        row.updated_at = utcnow()
        await session.commit()


@app.post("/api/files/{file_id}/reindex")
async def reindex_file(file_id: str, session: SessionDep) -> schemas.IndexFileOut:
    """显式重建单篇文献的切块与向量索引，用于手动触发或切换模型后重建。"""
    row = await get_file(session, file_id)
    if row.status in ("parsing", "enriching"):
        raise ApiError(ErrorCode.PARSE_BUSY)
    out_dir = DERIVED_DIR / file_id
    if not (out_dir / "blocks.json").is_file():
        raise ApiError(ErrorCode.PARSE_INCOMPLETE)

    blocks_doc = await asyncio.to_thread(load_blocks, out_dir)
    revision = int(blocks_doc.get("parse_revision", row.parse_revision or 1))
    async with _index_lock(file_id):
        row.index_status = "indexing"
        row.parse_revision = revision
        row.updated_at = utcnow()
        await session.commit()
        try:
            summary = await retriever.index_document(
                session,
                project_id=row.project_id,
                file_id=row.id,
                blocks_doc=blocks_doc,
                file_hash=row.content_hash,
                doc_title=Path(row.name).stem,
            )
        except ProviderError as exc:
            await _mark_reindex_failed(session, file_id)
            raise _reindex_provider_error(exc) from exc
        except Exception:
            await _mark_reindex_failed(session, file_id)
            raise

        row.index_status = "ready"
        row.parse_revision = summary.parse_revision
        row.updated_at = utcnow()
        await session.commit()
        return schemas.index_file_out(summary, index_status="ready")


@app.get("/api/files/{file_id}/blocks")
async def file_blocks(file_id: str, session: SessionDep) -> BlocksDoc:
    """解析产物：文字块、大纲、页面尺寸。"""
    await get_file(session, file_id)
    if not (DERIVED_DIR / file_id / "blocks.json").is_file():
        raise ApiError(ErrorCode.PARSE_INCOMPLETE)
    return await asyncio.to_thread(load_blocks, DERIVED_DIR / file_id)


# S2.2 的会话、消息、回合与模型设置接口，路由与实现都在 agent/ 下
app.include_router(agent_router)
