"""folio 后端入口：HTTP 接口都在这个文件里。

S1 链路：新建项目 → 上传 PDF → 列出来 → 前端渲染。
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, AsyncIterator

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .config import DATA_DIR, PDF_DIR
from .db.engine import engine, get_session
from .db.models import Document, Workspace

# 上传分块大小，1MB
CHUNK_SIZE = 1024 * 1024

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """启动时建好数据目录，关闭时释放连接池。表由 alembic 迁移创建。"""
    PDF_DIR.mkdir(parents=True, exist_ok=True)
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


def _document_json(doc: Document) -> dict[str, Any]:
    """裁出前端要的字段。stored_path 是服务器路径，不出网。"""
    return {
        "id": doc.id,
        "filename": doc.filename,
        "size_bytes": doc.size_bytes,
        # 库里存的是不带时区的 UTC，出网时补上时区标记
        "created_at": doc.created_at.replace(tzinfo=UTC).isoformat(timespec="seconds"),
    }


@app.get("/api/health")
def health() -> dict[str, Any]:
    """探活，顺带返回值数据目录。"""
    return {"ok": True, "data_dir": str(DATA_DIR)}


@app.get("/api/workspaces")
async def list_workspaces(session: SessionDep) -> list[dict[str, Any]]:
    """左栏树的数据源：项目带上名下的论文。

    selectinload 一次把文献全部捞回来，避免逐项目查询。
    """
    result = await session.execute(
        select(Workspace).options(selectinload(Workspace.documents)).order_by(Workspace.created_at)
    )
    return [
        {
            "id": ws.id,
            "name": ws.name,
            "documents": [_document_json(doc) for doc in ws.documents],
        }
        for ws in result.scalars()
    ]


@app.post("/api/workspaces")
async def create_workspace(payload: dict[str, Any], session: SessionDep) -> dict[str, Any]:
    """新建项目。名字留空时用日期占位名。"""
    name = str(payload.get("name") or "").strip()
    if not name:
        name = f"未命名项目 {datetime.now(UTC).date().isoformat()}"
    workspace = Workspace(name=name)
    session.add(workspace)
    await session.commit()
    return {"id": workspace.id, "name": workspace.name, "documents": []}


@app.post("/api/documents")
async def upload_document(
    session: SessionDep,
    workspace_id: str = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """接收一篇 PDF：原文件存 data/pdfs，元数据进库。

    注意：写入中途失败会在 data/pdfs 留下半个文件，目前不清理。
    """
    # PDF 后缀校验
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="只接收 PDF 文件")

    # 项目存在性校验，把外键错误换成 404
    if await session.get(Workspace, workspace_id) is None:
        raise HTTPException(status_code=404, detail="项目和论文对不上，先建项目")

    # 分块落盘，每块 1MB，整份 PDF 不进内存
    document = Document(
        workspace_id=workspace_id,
        filename=file.filename or "未命名.pdf",
        stored_path="",
        size_bytes=0,
    )
    session.add(document)
    await session.flush()  # 先拿到 id，落盘文件名要用

    target = PDF_DIR / f"{document.id}.pdf"
    size = 0
    with target.open("wb") as out:
        # 读到空字节串即文件结束
        while chunk := await file.read(CHUNK_SIZE):
            # 按实际写入字节计数，不取 Content-Length
            size += len(chunk)
            out.write(chunk)

    document.stored_path = str(target)
    document.size_bytes = size
    await session.commit()

    return _document_json(document)


@app.get("/api/documents/{doc_id}/file")
async def get_document_file(doc_id: str, session: SessionDep) -> FileResponse:
    """把原 PDF 回给浏览器，pdf.js 从这个地址加载。"""
    document = await session.get(Document, doc_id)
    if document is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return FileResponse(
        document.stored_path,
        media_type="application/pdf",
        filename=document.filename,
    )
