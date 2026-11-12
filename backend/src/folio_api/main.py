"""folio 后端入口。

S1 只打通一条最短链路：新建项目 → 上传 PDF → 列出来 → 前端渲染。
解析、检索、会话、批注都还没进来，节奏见 docs/stages.md。
"""

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import db
from .config import DATA_DIR, PDF_DIR


@asynccontextmanager
async def lifespan(_: FastAPI):
    """启动时把目录和表准备好，省得每次手动初始化。"""
    db.init_db()
    yield


app = FastAPI(title="folio", lifespan=lifespan)

# 开发期前端跑在 5173，直连后端 8000
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _document_json(row: Any) -> dict[str, Any]:
    """把 documents 行裁成前端需要的形状，不把存储路径漏给客户端。"""
    return {
        "id": row["id"],
        "filename": row["filename"],
        "size_bytes": row["size_bytes"],
        "created_at": row["created_at"],
    }


@app.get("/api/health")
def health() -> dict[str, Any]:
    """探活。顺带回报数据目录，排查"文件传到哪去了"这类问题时省一趟 SSH。"""
    return {"ok": True, "data_dir": str(DATA_DIR)}


@app.get("/api/workspaces")
def list_workspaces() -> list[dict[str, Any]]:
    """左侧目录树的数据源：每个项目带上它名下的论文。"""
    with db.connect() as conn:
        workspaces = conn.execute("SELECT * FROM workspaces ORDER BY created_at").fetchall()
        documents = conn.execute("SELECT * FROM documents ORDER BY created_at").fetchall()

    grouped: dict[str, list[dict[str, Any]]] = {}
    for doc in documents:
        grouped.setdefault(doc["workspace_id"], []).append(_document_json(doc))

    return [
        {"id": ws["id"], "name": ws["name"], "documents": grouped.get(ws["id"], [])}
        for ws in workspaces
    ]


@app.post("/api/workspaces")
def create_workspace(payload: dict[str, Any]) -> dict[str, Any]:
    """新建研究项目。名字留空给个带日期的占位名，前端不用先弹表单。"""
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
    """收一个 PDF：原文件按 id 存到 data/pdfs，库里只留元数据。

    分块写入而不是一次读进内存，几十兆的综述论文也不会把进程撑爆。
    """
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="只接收 PDF 文件")

    with db.connect() as conn:
        exists = conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    if exists is None:
        raise HTTPException(status_code=404, detail="项目和论文对不上，先建项目")

    doc_id = db.new_id()
    stored_at = PDF_DIR / f"{doc_id}.pdf"
    size = 0
    with stored_at.open("wb") as out:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            out.write(chunk)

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
    """把原 PDF 回给浏览器，pdf.js 直接从这个地址加载。"""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return FileResponse(row["stored_path"], media_type="application/pdf", filename=row["filename"])
