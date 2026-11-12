"""folio 后端入口：HTTP 接口都在这个文件里。

S1 链路：新建项目 → 上传 PDF → 列出来 → 前端渲染。
"""

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import db
from .config import DATA_DIR, PDF_DIR

# 上传分块大小，1MB
CHUNK_SIZE = 1024 * 1024


@asynccontextmanager
async def lifespan(_: FastAPI):
    """启动时准备好数据目录和表。"""
    db.init_db()
    yield


app = FastAPI(title="folio", lifespan=lifespan)

# 前端跑在 5173，后端 8000，需要跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _document_json(row: Any) -> dict[str, Any]:
    """裁出前端要的字段。stored_path 是服务器路径，不出网。"""
    return {
        "id": row["id"],
        "filename": row["filename"],
        "size_bytes": row["size_bytes"],
        "created_at": row["created_at"],
    }


@app.get("/api/health")
def health() -> dict[str, Any]:
    """探活，顺带返回值数据目录。"""
    return {"ok": True, "data_dir": str(DATA_DIR)}


@app.get("/api/workspaces")
def list_workspaces() -> list[dict[str, Any]]:
    """左栏树的数据源：项目带上名下的论文。"""
    with db.connect() as conn:
        workspaces = conn.execute("SELECT * FROM workspaces ORDER BY created_at").fetchall()
        documents = conn.execute("SELECT * FROM documents ORDER BY created_at").fetchall()

    # 两次全量查询后在内存分组，省掉逐项目查询
    grouped: dict[str, list[dict[str, Any]]] = {}
    for doc in documents:
        grouped.setdefault(doc["workspace_id"], []).append(_document_json(doc))

    # 以项目为主遍历，空项目也要出现在树里
    return [
        {"id": ws["id"], "name": ws["name"], "documents": grouped.get(ws["id"], [])}
        for ws in workspaces
    ]


@app.post("/api/workspaces")
def create_workspace(payload: dict[str, Any]) -> dict[str, Any]:
    """新建项目。名字留空时用日期占位名。"""
    name = str(payload.get("name") or "").strip() or f"未命名项目 {db.now()[:10]}"
    ws_id = db.new_id()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
            (ws_id, name, db.now()),
        )
    return {"id": ws_id, "name": name, "documents": []}


@app.post("/api/documents")
async def upload_document(
    workspace_id: str = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """接收一篇 PDF：原文件存 data/pdfs，元数据进库。

    注意：写入中途失败会在 data/pdfs 留下半个文件，目前不清理。
    """
    # PDF 后缀校验
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="只接收 PDF 文件")

    # 项目存在性校验。先查一次，把外键错误换成 404
    with db.connect() as conn:
        exists = conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    if exists is None:
        raise HTTPException(status_code=404, detail="项目和论文对不上，先建项目")

    # 分块落盘，每块 1MB，整份 PDF 不进内存
    doc_id = db.new_id()
    stored_at = PDF_DIR / f"{doc_id}.pdf"
    size = 0
    with stored_at.open("wb") as out:
        # 读到空字节串即文件结束
        while chunk := await file.read(CHUNK_SIZE):
            # 按实际写入字节计数，不取 Content-Length
            size += len(chunk)
            out.write(chunk)

    # 元数据入库
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents (id, workspace_id, filename, stored_path, size_bytes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (doc_id, workspace_id, file.filename, str(stored_at), size, db.now()),
        )

    return {
        "id": doc_id,
        "filename": file.filename,
        "size_bytes": size,
        "created_at": db.now(),
    }


@app.get("/api/documents/{doc_id}/file")
def get_document_file(doc_id: str) -> FileResponse:
    """把原 PDF 回给浏览器，pdf.js 从这个地址加载。"""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return FileResponse(row["stored_path"], media_type="application/pdf", filename=row["filename"])
