"""QuillAgent 后端入口：HTTP 接口都在这个文件里。

项目即磁盘目录：data/projects/<project_id>/ 放用户文件，data/derived/<file_id>/ 放解析产物。
"""

import asyncio
import json
import re
import shutil
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any
from weakref import WeakValueDictionary

from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from . import arxiv, mineru, parse_queue, schemas
from .agent.routes import router as agent_router
from .blocks import BlocksDoc
from .config import DERIVED_DIR, PROJECTS_DIR, TRASH_DIR
from .db.engine import SessionFactory, engine, get_session
from .db.models import Dir, Project, new_id, utcnow
from .db.models import File as FileRow
from .errors import ApiError, ErrorCode, ToolCallError
from .experiments import runner as experiment_runner
from .experiments import store as experiment_store
from .experiments.routes import router as experiment_router
from .markdown_source import MAX_BYTES as MARKDOWN_MAX_BYTES
from .markdown_source import MarkdownSummary, is_markdown, markdown_sections, parse_markdown
from .mcp.routes import router as mcp_router
from .merge import fuse
from .model_providers.client import ProviderConfigError, ProviderError, ProviderTimeoutError
from .parse import fast_parse, is_scanned, load_blocks
from .retrieval.bm25 import clear_search_cache
from .retrieval.hybrid import IndexSupersededError, PgHybridRetriever
from .retrieval.protocol import IndexSummary
from .skills import router as skills_router
from .studio.routes import router as studio_router

# 撤回窗口。前端撤回 toast 到点就消失，这里比它多留两秒，保证按钮点得着时记录还在
PURGE_DELAY_SECONDS = 10

# 上传时每次读多少字节，PDF 动辄几十兆，不能一次读进内存
CHUNK_SIZE = 1024 * 1024

# 后台任务集合。只 create_task 不存引用的话，任务可能在中途被回收
_BACKGROUND: set[asyncio.Task[None]] = set()

# 同时交给 MinerU 的份数。它在一张卡上跑，并发两份不会更快，只会互相抢显存
_MINERU_SLOTS = asyncio.Semaphore(2)

# 单文献建索引串行锁，避免快通道与 MinerU 补结构并发覆盖同一份分块
_INDEX_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_WORKER = parse_queue.Worker()
_PARSING = ("pending", "parsing", "enriching")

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
    """只清理仍属于本次删除的记录。撤回或再次删除会使旧计时器失效。"""
    if row.deleted_at is None:
        return
    file_id = await session.scalar(
        delete(FileRow)
        .where(FileRow.id == row.id, FileRow.deleted_at == row.deleted_at)
        .returning(FileRow.id)
    )
    await session.commit()
    if file_id is None:
        return
    clear_search_cache()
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
    await recover_interrupted()
    async with _WORKER.start(process_next):
        yield
    await experiment_runner.stop_all()
    while _BACKGROUND:
        await asyncio.gather(*_BACKGROUND, return_exceptions=True)
    await engine.dispose()


app = FastAPI(title="QuillAgent", lifespan=lifespan)

# 前端跑在 5173，后端 8000，需要跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Run-ID"],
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


def _read_snapshot(file_id: str, revision: int) -> BlocksDoc | None:
    """重启或手动重试时，只有完整且版本未倒退的快照才可复用。"""
    try:
        doc = load_blocks(DERIVED_DIR / file_id)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if doc["file_id"] != file_id or doc["page_count"] < 1 or doc["parse_revision"] < revision:
        return None
    return doc


async def _recover_file(row: FileRow) -> None:
    """本地服务重启后原任务已经不存在。恢复已有阅读产物，昂贵的工作交给用户重试。"""
    if row.status in _PARSING:
        doc = await asyncio.to_thread(_read_snapshot, row.id, row.parse_revision)
        if doc:
            if row.parse_revision != doc["parse_revision"] or row.index_status == "pending":
                row.index_status = "failed"
            row.parse_revision = doc["parse_revision"]
            row.parse_engine = doc["engine"]
            row.status, row.progress = "ready", 100
            count = len(doc["blocks"])
            size = (
                f"{count} 段"
                if doc["engine"] == "markdown"
                else f"{doc['page_count']} 页 {count} 块"
            )
            row.error = f"{size} · 已恢复可读版本"
        else:
            row.status, row.progress = "failed", 0
            row.error = "上次解析中断，请重新解析"
            row.index_status = "failed"
    if row.index_status == "indexing":
        row.index_status = "failed"
    row.updated_at = utcnow()


async def recover_interrupted() -> None:
    """仅在单进程服务启动、接收请求之前运行。"""
    for temp in DERIVED_DIR.glob(".quill-parse-*"):
        shutil.rmtree(temp, ignore_errors=True)
    async with SessionFactory() as session:
        rows = await session.scalars(
            select(FileRow).where(
                FileRow.deleted_at.is_(None),
                FileRow.status.in_(_PARSING) | (FileRow.index_status == "indexing"),
            )
        )
        for row in rows.all():
            if not await parse_queue.resume(session, row):
                await _recover_file(row)
            elif row.index_status == "indexing":
                row.index_status = "failed"
        await experiment_store.recover(session)
        await session.commit()


async def _index_snapshot(
    session: AsyncSession, row: FileRow, doc: BlocksDoc | None
) -> IndexSummary:
    """后台和手动任务共用发布逻辑。失败只影响本版索引，保留已有阅读产物。"""
    file_id, revision = row.id, row.parse_revision
    try:
        if doc is None or doc["parse_revision"] != revision:
            raise ApiError(ErrorCode.PARSE_INCOMPLETE)
        return await retriever.index_document(
            session,
            project_id=row.project_id,
            file_id=file_id,
            blocks_doc=doc,
            file_hash=row.content_hash,
            doc_title=Path(row.name).stem,
            publish_current=True,
        )
    except IndexSupersededError as exc:
        await session.rollback()
        raise ApiError(ErrorCode.INDEX_SUPERSEDED) from exc
    except (Exception, asyncio.CancelledError):
        await session.rollback()
        await session.execute(
            update(FileRow)
            .where(
                FileRow.id == file_id,
                FileRow.parse_revision == revision,
                FileRow.deleted_at.is_(None),
            )
            .values(index_status="failed", updated_at=utcnow())
        )
        await session.commit()
        raise


def _index_lock(file_id: str) -> asyncio.Lock:
    """按文献 ID 取串行锁，防止同一份文献并发建索引互相踩踏。"""
    return _INDEX_LOCKS.setdefault(file_id, asyncio.Lock())


async def run_index(file_id: str, expected_revision: int | None = None) -> None:
    """解析后的后台建索引。失败只影响检索，已发布的页面仍可读。"""
    async with _index_lock(file_id), SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None or row.deleted_at is not None:
            return
        revision = row.parse_revision
        if expected_revision is not None and (
            revision != expected_revision or row.index_status != "indexing"
        ):
            return
        # 抽取所需元数据后结束读事务，避免在等待向量模型时占着连接。
        await session.commit()
        try:
            doc = await asyncio.to_thread(_read_snapshot, file_id, revision)
            await _index_snapshot(session, row, doc)
        except Exception:  # noqa: BLE001  供应商或写入异常不应影响已就绪的阅读版本
            return


def _dispatch(file_id: str, *, enrich: bool = False) -> None:
    """服务内唤醒单消费者，离线脚本仍可直接启动一次解析。"""
    if _WORKER.wake is not None:
        _WORKER.wake.set()
    else:
        spawn(run_enrich(file_id) if enrich else run_parse(file_id))


async def process_next() -> bool:
    """处理一件到期任务，解析时不持有上传锁。"""
    async with _WORKER.upload_lock, SessionFactory() as session:
        job = await parse_queue.next_job(session)
    if job is None:
        return False
    if job.stage == "enrich":
        await run_enrich(job.file_id)
    else:
        await run_parse(job.file_id)
    return True


async def _parse_source(file_id: str, *, enrich: bool) -> tuple[Path, parse_queue.Attempt] | None:
    """只在任务开始时获取源路径。耗时解析期间不持有数据库连接。"""
    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None or row.deleted_at is not None or (enrich and is_markdown(row.name)):
            return None
        project = await session.get(Project, row.project_id)
        if project is None:
            return None
        source = dir_folder(project, await dir_of(session, row.dir_id)) / row.name
        attempt = await parse_queue.claim(session, row, enrich=enrich)
        return (source, attempt) if attempt else None


def _install_snapshot(staged: Path, target: Path) -> None:
    """同一文件系统内，先准备附件，最后一次 replace 发布完整阅读产物。"""
    target.mkdir(exist_ok=True)
    if (staged / "mineru").is_dir():
        if (target / "mineru").exists():
            (target / "mineru").replace(staged / "previous-mineru")
        (staged / "mineru").replace(target / "mineru")
    (staged / "blocks.json").replace(target / "blocks.json")


def _parse_values(
    revision: int, enrich: bool, detail: str | MarkdownSummary | ApiError, staged: Path | None
) -> dict[str, Any]:
    values: dict[str, Any] = {"error": detail, "updated_at": utcnow()}
    if isinstance(detail, ApiError):
        values.update(error=detail.message, status="failed", progress=0, index_status="failed")
    elif isinstance(detail, MarkdownSummary):
        values.update(
            error=f"{detail.count} 段",
            status="ready",
            parse_engine="markdown",
            size_bytes=detail.size,
            content_hash=detail.digest,
            progress=100,
            index_status="indexing",
        )
    elif staged is not None:
        values.update(
            status="ready" if enrich else "enriching",
            parse_revision=revision + int(enrich),
            parse_engine="hybrid" if enrich else "pymupdf",
            progress=100,
            index_status="indexing",
        )
    elif enrich:
        values["status"] = "ready"
    else:
        values.update(status="failed", progress=0, index_status="failed")
    return values


def _validate_staged(staged: Path, file_id: str, revision: int) -> None:
    """解析器无异常返回仍需验证完整 JSON、所属原件和目标版本。"""
    doc = load_blocks(staged)
    if (
        doc["file_id"] != file_id
        or doc["parse_revision"] != revision
        or doc["page_count"] < 1
        or not doc["blocks"]
    ):
        raise ValueError("解析产物不完整或版本不匹配")


async def _publication_attempt(
    file_id: str, token: int | parse_queue.Attempt, enrich: bool, staged: Path | None
) -> parse_queue.Attempt | None:
    """旧离线调用只可跳过尚未开始的增强，不能直接发布快照。"""
    if isinstance(token, parse_queue.Attempt):
        if token.file_id != file_id or enrich != (token.stage == "enrich"):
            return None
        return token
    if staged is not None or not enrich:
        return None
    async with SessionFactory() as session:
        row = await session.get(FileRow, file_id)
        if row is None or row.parse_revision != token:
            return None
        return await parse_queue.claim(session, row, enrich=True)


async def _finish_parse(
    file_id: str,
    token: int | parse_queue.Attempt,
    *,
    enrich: bool,
    detail: str | MarkdownSummary | ApiError,
    staged: Path | None = None,
) -> None:
    """抢到该版本的发布权后才改磁盘。软删、真删、重试后的旧任务直接丢弃结果。"""
    attempt = await _publication_attempt(file_id, token, enrich, staged)
    if attempt is None:
        return
    revision = attempt.revision
    if staged is not None:
        await asyncio.to_thread(_validate_staged, staged, file_id, revision + int(enrich))
    values = _parse_values(revision, enrich, detail, staged)
    async with SessionFactory() as session:
        if not await parse_queue.settle(
            session, attempt, values, permanent=isinstance(detail, ApiError)
        ):
            return
        accepted = await session.scalar(
            update(FileRow)
            .where(
                FileRow.id == file_id,
                FileRow.deleted_at.is_(None),
                FileRow.parse_revision == revision,
                FileRow.status == ("enriching" if enrich else "parsing"),
            )
            .values(**values)
            .returning(FileRow.id)
        )
        if accepted is None:
            return
        if staged is not None:
            _install_snapshot(staged, DERIVED_DIR / file_id)
        await session.commit()
    if staged is not None:
        spawn(run_index(file_id, revision + int(enrich)))
        if not enrich and not isinstance(detail, MarkdownSummary):
            _dispatch(file_id, enrich=True)


async def run_parse(file_id: str) -> None:
    """先在工作目录抽块，成功才发布。扫描件和破损 PDF 也要能退出“解析中”。"""
    job = await _parse_source(file_id, enrich=False)
    if job is None:
        return
    source, attempt = job
    revision = attempt.revision
    try:
        if is_markdown(source.name):
            with TemporaryDirectory(prefix=".quill-parse-", dir=DERIVED_DIR) as temp:
                md = await asyncio.to_thread(parse_markdown, source, Path(temp), file_id, revision)
                await _finish_parse(file_id, attempt, enrich=False, detail=md, staged=Path(temp))
            return
        if await asyncio.to_thread(is_scanned, source):
            await _finish_parse(file_id, attempt, enrich=False, detail="无文字层")
            return
        with TemporaryDirectory(prefix=".quill-parse-", dir=DERIVED_DIR) as temp:
            summary = await asyncio.to_thread(
                fast_parse, source, Path(temp), file_id=file_id, parse_revision=revision
            )
            detail = (
                f"{summary['page_count']} 页 {summary['block_count']} 块 {summary['elapsed_ms']}ms"
            )
            await _finish_parse(file_id, attempt, enrich=False, detail=detail, staged=Path(temp))
    except ApiError as exc:
        await _finish_parse(file_id, attempt, enrich=False, detail=exc)
    except Exception as exc:  # noqa: BLE001  解析器和文件系统异常都要让用户重新尝试
        await _finish_parse(file_id, attempt, enrich=False, detail=str(exc)[:400])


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
    """MinerU 在独立目录补结构。超时或失败时保留可读版本与已建索引。"""
    job = await _parse_source(file_id, enrich=True)
    if job is None:
        return
    source, attempt = job
    revision = attempt.revision
    primary = await asyncio.to_thread(_read_snapshot, file_id, revision)
    if primary is None:
        await _finish_parse(
            file_id, attempt, enrich=True, detail=ApiError(ErrorCode.PARSE_INCOMPLETE)
        )
        return
    pages = primary["page_count"]
    try:
        await asyncio.to_thread(mineru.health, 2.0)
    except Exception:  # noqa: BLE001  健康检查异常不应使已发布的快版失效
        await _finish_parse(
            file_id, attempt, enrich=True, detail=f"{pages} 页 {len(primary['blocks'])} 块"
        )
        return
    try:
        async with _MINERU_SLOTS:
            with TemporaryDirectory(prefix=".quill-parse-", dir=DERIVED_DIR) as temp:
                fused = await asyncio.to_thread(
                    enrich_once, source, Path(temp), primary, revision + 1
                )
                detail = f"{pages} 页 {len(fused['blocks'])} 块"
                await _finish_parse(file_id, attempt, enrich=True, detail=detail, staged=Path(temp))
    except Exception as exc:  # noqa: BLE001  二次解析失败时仍保留快通道的阅读结果
        await _finish_parse(file_id, attempt, enrich=True, detail=f"结构补充失败：{str(exc)[:160]}")


def schedule_purge(deleted: FileRow) -> None:
    """每次删除独享一个撤回窗口，在排队时就固定本次删除时间。"""
    file_id, deleted_at = deleted.id, deleted.deleted_at

    async def worker() -> None:
        await asyncio.sleep(PURGE_DELAY_SECONDS)
        async with SessionFactory() as session:
            row = await session.get(FileRow, file_id)
            if row is None or row.deleted_at != deleted_at:
                return
            await purge_file(session, row)

    spawn(worker())


@app.exception_handler(RequestValidationError)
async def on_input_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """设置、选文和待审偏好可能包含敏感输入，拒绝时不携带请求值。"""
    if request.url.path in {
        "/api/model-settings",
        "/api/model-settings/models",
        "/api/model-settings/test",
        "/api/retrieval-settings",
        "/api/retrieval-settings/test",
    }:
        detail = "请核对模型配置的字段和格式"
    elif "/mcp/" in request.url.path:
        detail = "请核对工具参数和授权"
    elif request.url.path.endswith(("/arxiv/search", "/arxiv/import")):
        detail = "请只提交公开主题词或有效候选编号，并核对本次授权"
    elif request.url.path.endswith("/memory/items"):
        detail = "请核对项目约定名称、取值和来源，仅支持短术语或单位。"
    elif (
        request.url.path.endswith("/turns/stream")
        and isinstance(exc.body, dict)
        and "reading_context" in exc.body
    ):
        detail = "会话请求参数无效，请核对当前文件、选区和授权"
    else:
        return await request_validation_exception_handler(request, exc)
    return JSONResponse({"detail": detail}, status_code=422)


@app.exception_handler(ApiError)
async def on_api_error(_request: Request, exc: ApiError) -> JSONResponse:
    """业务错误统一成 {code, message, detail}：HTTP 状态码只管传输层，码说产品上到底怎么了"""
    body = {"code": int(exc.code), "message": exc.message, "detail": exc.detail}
    if isinstance(exc, ToolCallError):
        body.update(run_id=exc.run_id, duration_ms=exc.duration_ms, status="failed")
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
    clear_search_cache()
    shutil.rmtree(folder, ignore_errors=True)
    for file_id in file_ids:
        await experiment_runner.stop_all(file_id)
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


async def _store_upload(target: Path, file: UploadFile) -> tuple[int, str]:
    """流式计算指纹。磁盘上已有同名文件时绝不截断它。"""
    if is_markdown(target.name):
        await asyncio.to_thread(markdown_sections, await file.read(MARKDOWN_MAX_BYTES + 1))
        await file.seek(0)
    size = 0
    digest = sha256()
    try:
        out = target.open("xb")
    except FileExistsError as exc:
        raise ApiError(ErrorCode.FILE_NAME_TAKEN) from exc
    try:
        with out:
            while chunk := await file.read(CHUNK_SIZE):
                size += len(chunk)
                digest.update(chunk)
                out.write(chunk)
    except (OSError, ValueError, asyncio.CancelledError):
        await asyncio.to_thread(target.unlink, missing_ok=True)
        raise

    return size, digest.hexdigest()


@app.post("/api/projects/{project_id}/files")
async def upload_file(
    project_id: str,
    session: SessionDep,
    file: Annotated[UploadFile, File()],
    dir_id: Annotated[str, Form()] = "",
) -> schemas.FileOut:
    """上传一份 PDF 或 Markdown，落盘后用原名登记，随后自动排队解析。"""
    async with _WORKER.upload_lock:
        return await register_upload(project_id, session, file, dir_id)


@app.post("/api/projects/{project_id}/files/batch")
async def upload_batch(
    project_id: str,
    session: SessionDep,
    files: Annotated[list[UploadFile], File()],
    dir_id: Annotated[str, Form()] = "",
    priority: Annotated[int, Form(ge=0, le=100)] = 0,
) -> list[schemas.FileOut | dict[str, str | int]]:
    """逐件提交，返回与输入一一对应的文件或拒收原因。"""
    await get_project(session, project_id)
    results: list[schemas.FileOut | dict[str, str | int]] = []
    async with _WORKER.upload_lock:
        for file in files:
            try:
                results.append(await register_upload(project_id, session, file, dir_id, priority))
            except ApiError as exc:
                await session.rollback()
                results.append({"code": int(exc.code), "message": exc.message})
            except OSError:
                await session.rollback()
                results.append({"code": 500, "message": "原件保存失败"})
    return results


async def register_upload(
    project_id: str,
    session: AsyncSession,
    file: UploadFile,
    dir_id: str,
    priority: int = 0,
) -> schemas.FileOut:
    """在上传锁内按项目、目录、格式和内容去重，原件与任务一起登记。"""
    project = await get_project(session, project_id)
    name = clean_name(file.filename or "未命名.pdf")
    if not name.lower().endswith(".pdf") and not is_markdown(name):
        raise ApiError(ErrorCode.FILE_NOT_PDF)
    folder_row = await dir_of(session, dir_id or None)
    if folder_row is not None and folder_row.project_id != project_id:
        raise ApiError(ErrorCode.DIR_MISSING)
    folder = dir_folder(project, folder_row)
    folder.mkdir(parents=True, exist_ok=True)
    name = await unique_name(session, project_id, folder_row.id if folder_row else None, name)
    target = folder / name
    size, digest = await _store_upload(target, file)
    row = FileRow(
        id=new_id(),
        project_id=project_id,
        dir_id=folder_row.id if folder_row else None,
        name=name,
        size_bytes=size,
        content_hash=digest,
        status="pending",
    )
    try:
        existing = await session.scalars(
            select(FileRow).where(
                FileRow.project_id == project_id,
                FileRow.dir_id == row.dir_id,
                FileRow.content_hash == digest,
                FileRow.deleted_at.is_(None),
            )
        )
        for candidate in existing:
            if is_markdown(candidate.name) == is_markdown(name):
                target.unlink()
                return schemas.file_out(candidate)
        session.add(row)
        await parse_queue.enqueue(session, row, priority)
        await session.commit()
    except Exception:
        target.unlink(missing_ok=True)
        raise
    _dispatch(row.id)
    return schemas.file_out(row)


@app.post("/api/projects/{project_id}/arxiv/search")
async def search_arxiv(
    project_id: str, body: arxiv.Search, session: SessionDep
) -> dict[str, list[arxiv.Candidate]]:
    """仅在本次明确授权后向 arXiv 提交主题词。"""
    if not body.allow_external:
        raise ApiError(ErrorCode.ARXIV_CONSENT)
    await get_project(session, project_id)
    await session.rollback()
    return {"candidates": await arxiv.search(project_id, body.query)}


@app.post("/api/projects/{project_id}/arxiv/import")
async def import_arxiv(
    project_id: str, body: arxiv.Selection, session: SessionDep
) -> schemas.FileOut:
    """只上传已确认的书目，复用正式 Markdown 入库、解析与定位流程。"""
    await get_project(session, project_id)
    item = arxiv.claim(project_id, body)
    name = f"arXiv-{item.arxiv_id.replace('/', '-')}-仅书目.md"
    with BytesIO(arxiv.metadata(item)) as stream:
        return await upload_file(project_id, session, UploadFile(stream, filename=name), "")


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
    if is_markdown(new_name) != is_markdown(row.name):
        raise ApiError(ErrorCode.FILE_EXTENSION_CHANGED)
    if new_name != row.name or target_dir_id != row.dir_id:
        new_name = await unique_name(session, row.project_id, target_dir_id, new_name)
    source = old_folder / row.name
    target = new_folder / new_name
    if source != target:
        if not source.is_file():
            raise ApiError(ErrorCode.FILE_MISSING_ON_DISK)
        new_folder.mkdir(parents=True, exist_ok=True)
        # 磁盘上可能还有未登记的原件。仅改大小写时，两个路径可以指向同一个文件。
        if target.is_symlink() or (target.exists() and not source.samefile(target)):
            raise ApiError(ErrorCode.FILE_NAME_TAKEN)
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
    await parse_queue.abandon(session, file_id)
    row.deleted_at = utcnow()
    row.updated_at = utcnow()
    await experiment_store.cancel_for_file(session, file_id)
    await session.commit()
    await experiment_runner.stop_all(file_id)
    schedule_purge(row)
    return schemas.file_out(row)


@app.post("/api/files/{file_id}/restore")
async def restore_file(file_id: str, session: SessionDep) -> schemas.FileOut:
    """撤回删除，文件放回原处。超时之后再点会 404。"""
    # 先认领撤回操作再移动原件，只有仍在回收站的行能被认领。
    row = await session.scalar(
        update(FileRow)
        .where(FileRow.id == file_id, FileRow.deleted_at.is_not(None))
        .values(updated_at=utcnow())
        .returning(FileRow)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ApiError(ErrorCode.NOTHING_TO_RESTORE)
    project = await get_project(session, row.project_id)
    folder = dir_folder(project, await dir_of(session, row.dir_id))
    folder.mkdir(parents=True, exist_ok=True)
    stashed = TRASH_DIR / row.id / row.name
    if stashed.exists():
        row.name = await unique_name(session, row.project_id, row.dir_id, row.name)
        if (folder / row.name).exists():
            raise ApiError(ErrorCode.FILE_NAME_TAKEN)
        stashed.rename(folder / row.name)
    if row.status in _PARSING or row.index_status == "indexing":
        await _recover_file(row)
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
    if is_markdown(row.name):
        return FileResponse(
            target,
            media_type="text/markdown",
            filename=row.name,
            headers={"X-Content-Type-Options": "nosniff"},
        )
    return FileResponse(target, media_type="application/pdf", filename=row.name)


@app.post("/api/files/{file_id}/parse")
async def reparse_file(file_id: str, session: SessionDep) -> schemas.FileOut:
    """重新解析一份文件。

    PDF 已有产物时只补公式表格，否则从头跑。Markdown 每次从本地原件解析。
    """
    current = await get_file(session, file_id)
    if current.status in _PARSING:
        raise ApiError(ErrorCode.PARSE_BUSY)
    # Markdown 只有一次解析，重试应重新读取原件、递增版本，不能复用旧版补结构。
    doc = (
        None
        if is_markdown(current.name)
        else await asyncio.to_thread(_read_snapshot, file_id, current.parse_revision)
    )
    # 同时到达的请求即使都读到 ready，只有一个能完成这个条件更新。
    row = await session.scalar(
        update(FileRow)
        .where(
            FileRow.id == file_id,
            FileRow.deleted_at.is_(None),
            FileRow.status.not_in(_PARSING),
            FileRow.parse_revision == current.parse_revision,
        )
        .values(
            status="enriching" if doc else "pending",
            parse_engine=doc["engine"] if doc else "",
            progress=100 if doc else 0,
            error="",
            updated_at=utcnow(),
            parse_revision=doc["parse_revision"] if doc else current.parse_revision + 1,
            index_status=FileRow.index_status if doc else "pending",
        )
        .returning(FileRow)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ApiError(ErrorCode.PARSE_BUSY)
    await parse_queue.enqueue(session, row)
    await session.commit()
    _dispatch(file_id, enrich=bool(doc))
    return schemas.file_out(row)


def _reindex_provider_error(exc: ProviderError) -> ApiError:
    """将建索引时的模型供应商异常映射为统一业务错误码。"""
    if isinstance(exc, ProviderConfigError):
        return ApiError(ErrorCode.PROVIDER_BAD_REQUEST, str(exc))
    if isinstance(exc, ProviderTimeoutError):
        return ApiError(ErrorCode.PROVIDER_TIMEOUT, str(exc))
    return ApiError(ErrorCode.PROVIDER_UNREACHABLE, str(exc))


@app.post("/api/files/{file_id}/reindex")
async def reindex_file(file_id: str, session: SessionDep) -> schemas.IndexFileOut:
    """仅重建检索索引，已发布的阅读产物仍可使用。"""
    lock = _index_lock(file_id)
    if lock.locked():
        raise ApiError(ErrorCode.INDEX_BUSY)
    async with lock:
        current = await get_file(session, file_id)
        if current.status in _PARSING:
            raise ApiError(ErrorCode.PARSE_BUSY)
        if current.index_status == "indexing":
            raise ApiError(ErrorCode.INDEX_BUSY)
        doc = await asyncio.to_thread(_read_snapshot, file_id, current.parse_revision)
        if doc is None:
            raise ApiError(ErrorCode.PARSE_INCOMPLETE)
        row = await session.scalar(
            update(FileRow)
            .where(
                FileRow.id == file_id,
                FileRow.deleted_at.is_(None),
                FileRow.status.not_in(_PARSING),
                FileRow.parse_revision == current.parse_revision,
                FileRow.index_status != "indexing",
            )
            .values(
                index_status="indexing", parse_revision=doc["parse_revision"], updated_at=utcnow()
            )
            .returning(FileRow)
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise ApiError(ErrorCode.INDEX_SUPERSEDED)
        await session.commit()
        try:
            summary = await _index_snapshot(session, row, doc)
        except ProviderError as exc:
            raise _reindex_provider_error(exc) from exc
        return schemas.index_file_out(summary, index_status="ready")


@app.get("/api/files/{file_id}/blocks")
async def file_blocks(file_id: str, session: SessionDep) -> BlocksDoc:
    """解析产物：文字块、大纲、页面尺寸。"""
    row = await get_file(session, file_id)
    if is_markdown(row.name) and row.status != "ready":
        raise ApiError(ErrorCode.PARSE_INCOMPLETE)
    if not (DERIVED_DIR / file_id / "blocks.json").is_file():
        raise ApiError(ErrorCode.PARSE_INCOMPLETE)
    doc = await asyncio.to_thread(load_blocks, DERIVED_DIR / file_id)
    if is_markdown(row.name) and (
        doc["file_id"] != file_id or doc["parse_revision"] != row.parse_revision
    ):
        raise ApiError(ErrorCode.PARSE_INCOMPLETE)
    return doc


# S2.2 的会话、消息、回合与模型设置接口，路由与实现都在 agent/ 下
app.include_router(parse_queue.router)
app.include_router(agent_router)
app.include_router(mcp_router)
app.include_router(studio_router)
app.include_router(skills_router)
app.include_router(experiment_router)
