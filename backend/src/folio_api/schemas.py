"""接口契约：请求体模型与响应结构。

前端 `frontend/src/api.ts` 与这里一一对应，改字段必须两边同时改。
响应用 TypedDict 描述，FastAPI 按它做运行期校验，字段漏了会当场报错。
"""

from datetime import UTC, datetime
from typing import TypedDict

from pydantic import BaseModel

from .db.models import Dir, File, Project


class CreateProject(BaseModel):
    """新建项目的请求体。名字清洗后为空时记为「未命名」。"""

    name: str = ""


class RenameProject(BaseModel):
    """改项目名的请求体。"""

    name: str = ""


class CreateDir(BaseModel):
    """新建文件夹的请求体。文件夹只有一层，不收层级字段。"""

    name: str = ""


class RenameDir(BaseModel):
    """改文件夹名的请求体。"""

    name: str = ""


class PatchFile(BaseModel):
    """改名或换文件夹的请求体，两个字段都可选。

    注意：判断字段有没有出现过要看 `model_fields_set`，不能看值是否为 None。
    `dir_id: null` 表示挪到项目根，字段缺席表示不动。
    """

    name: str | None = None
    dir_id: str | None = None


class ProjectOut(TypedDict):
    """项目的对外字段。"""

    id: str
    name: str
    path: str
    file_count: int
    created_at: str


class DirOut(TypedDict):
    """文件夹的对外字段。"""

    id: str
    name: str


class FileOut(TypedDict):
    """文件的对外字段。磁盘路径不出网。"""

    id: str
    name: str
    dir_id: str | None
    size_bytes: int
    status: str
    progress: int
    error: str
    engine: str
    created_at: str


class TreeOut(TypedDict):
    """整棵树平铺，前端自己拼层级。"""

    dirs: list[DirOut]
    files: list[FileOut]


class OkOut(TypedDict):
    """只需要一个成功标记的响应。"""

    ok: bool


class HealthOut(TypedDict):
    """探活响应，带上数据目录便于排查配错的环境变量。"""

    ok: bool
    projects_dir: str


class LineOut(TypedDict):
    """文字块里的一行，行框是画高亮的依据。"""

    bbox: list[float]
    text: str


class BlockOut(TypedDict):
    """一个文字块：页码、类型、块框、行、所属章节。"""

    id: str
    page: int
    type: str
    bbox: list[float]
    text: str
    lines: list[LineOut]
    section: str


class OutlineItemOut(TypedDict):
    """PDF 自带大纲的一条，page 从 1 开始。"""

    level: int
    title: str
    page: int


class BlocksOut(TypedDict):
    """一次解析的完整产物，落盘后原样返回给前端。"""

    engine: str
    page_count: int
    page_size: list[float]
    outline: list[OutlineItemOut]
    blocks: list[BlockOut]
    elapsed_ms: int


class ParseSummary(TypedDict):
    """解析完成后写进文件行的摘要。"""

    page_count: int
    block_count: int
    elapsed_ms: int


def iso(moment: datetime) -> str:
    """库里的时间是不带时区的 UTC，出网前补上时区并截到秒。"""
    return moment.replace(tzinfo=UTC).isoformat(timespec="seconds")


def project_out(row: Project, file_count: int = 0) -> ProjectOut:
    """拼项目的对外字段。"""
    return {
        "id": row.id,
        "name": row.name,
        "path": row.path,
        "file_count": file_count,
        "created_at": iso(row.created_at),
    }


def dir_out(row: Dir) -> DirOut:
    """拼文件夹的对外字段。"""
    return {"id": row.id, "name": row.name}


def file_out(row: File) -> FileOut:
    """拼文件的对外字段。"""
    return {
        "id": row.id,
        "name": row.name,
        "dir_id": row.dir_id,
        "size_bytes": row.size_bytes,
        "status": row.status,
        "progress": row.progress,
        "error": row.error,
        "engine": row.parse_engine,
        "created_at": iso(row.created_at),
    }
