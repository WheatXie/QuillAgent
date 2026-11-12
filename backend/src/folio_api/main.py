"""folio 后端入口：所有 HTTP 接口都在这个文件里。

S1 只打通一条最短链路：新建项目 → 上传 PDF → 列出来 → 前端渲染。
解析、检索、会话、批注都还没进来。

职责切分：本文件只处理请求参数、读写数据库、拼装 JSON 返回；
表结构和连接管理在 db.py，落盘路径在 config.py。
"""

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import db
from .config import DATA_DIR, PDF_DIR

# 上传时每次从请求体读 1MB。选这个大小是因为它既能摊平内存占用，
# 又不至于让写盘次数多到影响吞吐；论文 PDF 通常几 MB 到几十 MB。
CHUNK_SIZE = 1024 * 1024


@asynccontextmanager
async def lifespan(_: FastAPI):
    """应用启动时把数据目录和表准备好，退出时不做收尾。

    放在 lifespan 里而不是模块顶层，是为了让"用 TestClient 建一个 app 实例"
    这种用法也能拿到建好的表，不必在每个测试里手动调 init_db()。
    """
    db.init_db()
    yield


app = FastAPI(title="folio", lifespan=lifespan)

# 开发期前端跑在 5173，后端 8000，属于跨域，所以要显式放行。
# 生产形态是同源部署（前端产物由后端一起发），到那一步这段可以删。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _document_json(row: Any) -> dict[str, Any]:
    """把 documents 表的一行裁成前端要的形状。

    逐字段挑出来写，而不是 dict(row) 直接透传：stored_path 是服务器磁盘路径，
    泄露出去既没用又能让人推断目录结构。
    """
    return {
        "id": row["id"],
        "filename": row["filename"],
        "size_bytes": row["size_bytes"],
        "created_at": row["created_at"],
    }


@app.get("/api/health")
def health() -> dict[str, Any]:
    """探活，顺带回报数据目录。

    排查"文件传到哪去了"这类问题时，看到路径就知道该去哪个目录找，
    不用再登机器翻配置。
    """
    return {"ok": True, "data_dir": str(DATA_DIR)}


@app.get("/api/workspaces")
def list_workspaces() -> list[dict[str, Any]]:
    """左侧目录树的数据源：每个项目带上它名下的论文。

    两条全量查询后在内存里按 workspace_id 分组，而不是遍历项目逐个查论文。
    项目数量是个位数、论文最多上百篇，一次取完再拼比 N+1 次查询省事得多。
    """
    with db.connect() as conn:
        workspaces = conn.execute("SELECT * FROM workspaces ORDER BY created_at").fetchall()
        documents = conn.execute("SELECT * FROM documents ORDER BY created_at").fetchall()

    # 按项目 id 归类。setdefault 顺便省掉"先判断 key 在不在"的分支
    grouped: dict[str, list[dict[str, Any]]] = {}
    for doc in documents:
        grouped.setdefault(doc["workspace_id"], []).append(_document_json(doc))

    # 没有论文的项目也要出现在树里，所以以 workspaces 为主遍历，documents 只做补充
    return [
        {"id": ws["id"], "name": ws["name"], "documents": grouped.get(ws["id"], [])}
        for ws in workspaces
    ]


@app.post("/api/workspaces")
def create_workspace(payload: dict[str, Any]) -> dict[str, Any]:
    """新建研究项目。

    名字留空时自动生成"未命名项目 + 日期"，前端就不必先弹一个表单收集名字，
    点一下按钮就能开始用。名字两侧空白一并去掉，避免出现只由空格组成的名字。
    """
    name = str(payload.get("name") or "").strip() or f"未命名项目 {db.now()[:10]}"
    ws_id = db.new_id()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, created_at) VALUES (?, ?, ?)",
            (ws_id, name, db.now()),
        )
    # 新项目必然没有论文，直接返回空数组，前端拿到就能塞进树里，省一次刷新
    return {"id": ws_id, "name": name, "documents": []}


@app.post("/api/documents")
async def upload_document(
    workspace_id: str = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """收一个 PDF 存到 data/pdfs，库里只留元数据。

    四步，顺序不能换：先验文件类型 → 再验项目存在 → 然后落盘 → 最后写库。
    校验都放在落盘之前，是为了不产生"文件已经写了但这条记录不合法"的垃圾。
    """
    # 1. 只认 .pdf 后缀。这里不做 MIME 与文件头校验，那属于解析阶段的事
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="只接收 PDF 文件")

    # 2. 投稿的项目必须存在。SQLite 打开了外键，但外键报错是 500 级别的异常，
    #    这里先查一次换成 404，前端能给出"先建项目"这种可读提示
    with db.connect() as conn:
        exists = conn.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    if exists is None:
        raise HTTPException(status_code=404, detail="项目和论文对不上，先建项目")

    # 3. 流式落盘。按块读写而不是 await file.read() 一次读完：
    #    后者会把整个 PDF 塞进内存，同一时刻传几篇几十兆的综述就会把进程撑爆。
    #    循环条件 walrus 的写法是"读到空字节串就停"，EOF 时 read 返回 b""
    doc_id = db.new_id()
    stored_at = PDF_DIR / f"{doc_id}.pdf"
    size = 0
    with stored_at.open("wb") as out:
        while chunk := await file.read(CHUNK_SIZE):
            size += len(chunk)  # 落盘字节数自己数，不相信客户端声明的 Content-Length
            out.write(chunk)

    # 4. 元数据写库。stored_path 存绝对路径，读文件时省去重新拼路径的步骤；
    #    代价是数据目录整体搬迁后旧记录会失效，换机器靠 scripts/fetch-corpus.py 重建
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
    """把原 PDF 原样回给浏览器，pdf.js 直接从这个地址加载。

    FileResponse 会带上 content-length 并按需分块发送，前端 pdf.js 靠它做
    分段加载和进度显示，所以这里不做任何转码或压缩。
    """
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return FileResponse(row["stored_path"], media_type="application/pdf", filename=row["filename"])
