"""从 PDF 派生物生成结构稿。只读原件，不会把稿件反向写回 blocks.json。"""

import asyncio
import re
from collections import defaultdict
from pathlib import Path

import pymupdf
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import config
from quill_agent.blocks import Block, BlocksDoc, PageMeta
from quill_agent.db.models import Dir, File, Project
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.markdown_source import is_markdown
from quill_agent.parse import body_like_titles, load_blocks, page_meta
from quill_agent.pdf_io import serial_pdf
from quill_agent.reading_doc import build_reading_doc

from .types import MAX_CHARS, Box, Draft, Origin, Paragraph, ParagraphKind, Point

_KIND: dict[str, ParagraphKind] = {
    "text": "text",
    "caption": "caption",
    "aside": "quote",
    "formula": "formula",
    "list": "list",
    "footnote": "footnote",
    "reference": "reference",
    "figure": "figure",
    "table": "table",
}
_TURNS = 4
_BOX_LEN = 4
_CJK = re.compile(r"(?<=[\u3400-\u9fff，。！？：；、）])\n(?=[\u3400-\u9fff（])")


def unrotate(u: float, v: float, rotation: int) -> Point:
    """摆正页坐标还原成 PDF 原页坐标，与前端旋转容器内的点对齐。"""
    return ((u, v), (v, 1 - u), (1 - u, 1 - v), (1 - v, u))[(rotation // 90) % _TURNS]


def raw_box(block: Block, page: PageMeta | None) -> Box | None:
    """框缺失时仍保留页码，禁止伪造一个精确落点。"""
    rect = block["bbox"]
    if not page or len(rect) != _BOX_LEN or min(page["width"], page["height"]) <= 0:
        return None
    x, y, r, b = [
        max(0.0, min(1.0, n / (page["width"] if i % 2 == 0 else page["height"])))
        for i, n in enumerate(rect)
    ]
    if x >= r or y >= b:
        return None
    a = unrotate(x, y, page["rotation"])
    z = unrotate(r, b, page["rotation"])
    return min(a[0], z[0]), min(a[1], z[1]), max(a[0], z[0]), max(a[1], z[1])


@serial_pdf
def page_images(file: File, path: Path) -> BlocksDoc:
    """扫描页也允许写批注。只有页框，没有可检索的文本，更不会伪造识别结果。"""
    try:
        with pymupdf.open(path) as doc:
            pages = [page_meta(doc[i], i + 1) for i in range(doc.page_count)]
    except (ValueError, RuntimeError, OSError) as exc:
        raise ApiError(ErrorCode.PARSE_INCOMPLETE) from exc
    if not pages:
        raise ApiError(ErrorCode.PARSE_INCOMPLETE)
    return {
        "file_id": file.id,
        "parse_revision": file.parse_revision,
        "engine": "pymupdf",
        "page_count": len(pages),
        "pages": pages,
        "blocks": [],
        "outline": [],
        "elapsed_ms": 0,
    }


async def snapshot(file: File) -> BlocksDoc:
    """解析快照的身份与版本共同匹配，重解析时不读取半成品。"""
    try:
        doc = await asyncio.to_thread(load_blocks, config.DERIVED_DIR / file.id)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ApiError(ErrorCode.PARSE_INCOMPLETE) from exc
    if (
        doc["file_id"] != file.id
        or doc["parse_revision"] != file.parse_revision
        or doc["page_count"] < 1
    ):
        raise ApiError(ErrorCode.PARSE_INCOMPLETE)
    return doc


async def pdf_path(db: AsyncSession, file: File) -> Path:
    """从文件行解析当前路径，支持用户移动或重命名。"""
    if is_markdown(file.name):
        raise ApiError(ErrorCode.LAYER_INVALID, "批注和编辑稿仅适用于 PDF")
    project = await db.get(Project, file.project_id)
    folder = await db.get(Dir, file.dir_id) if file.dir_id else None
    if not project or (file.dir_id and (not folder or folder.project_id != project.id)):
        raise ApiError(ErrorCode.FILE_MISSING)
    return await asyncio.to_thread(
        _resolve_pdf, project.path, folder.name if folder else "", file.name
    )


def _resolve_pdf(project_path: str, folder: str, filename: str) -> Path:
    root = Path(project_path).resolve()
    path = (root / folder / filename).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ApiError(ErrorCode.FILE_MISSING_ON_DISK)
    return path


def _paragraph(block: Block, content: str, *, first: bool, body: bool) -> tuple[ParagraphKind, str]:
    kind = block["type"]
    if kind == "title":
        plain = re.sub(r"^#{1,6} ", "", content)
        if body:
            return "text", plain
        return ("title" if first else "heading", plain)
    if kind == "formula":
        content = content.removeprefix("$$\n").removesuffix("\n$$")
    elif kind == "text":
        content = _CJK.sub("", content).replace("\n", " ")
    return _KIND.get(kind, "text"), content


def _running_heads(doc: BlocksDoc) -> set[str]:
    """只移除页侧重复的运行标题，允许右端附页码。题名、译文和文末注释不按位置删除。"""
    edge = 0.08
    guarded: dict[tuple[str, bool], list[Block]] = defaultdict(list)
    heights = {p["page"]: p["height"] for p in doc["pages"] if not p["rotation"]}
    for block in doc["blocks"]:
        height = heights.get(block["page"])
        if not height or block["type"] not in ("title", "text") or len(block["bbox"]) != _BOX_LEN:
            continue
        top = block["bbox"][3] < edge * height
        if not top and block["bbox"][1] < (1 - edge) * height:
            continue
        normalized = " ".join(block["text"].split())
        plain = re.sub(r"\s+\d+$", "", normalized)
        if normalized == str(block["page"]):
            plain = "§"
        if plain:
            guarded[(plain, top)].append(block)
    return {
        block["id"]
        for entries in guarded.values()
        if len({x["page"] for x in entries}) > 1
        for block in entries
    }


def _wrap(previous: Block, line: Block) -> str | None:
    """只连接同栏同字号的软换行，遇到句末、单独编号或跨页时保留独立段。"""
    if previous["page"] != line["page"] or line["source_order"] != previous["source_order"] + 1:
        return None
    for b in (previous, line):
        if (
            b["content_source"] != "pymupdf"
            or b["type_source"] != "inferred"
            or len(b["lines"]) != 1
            or len(b["bbox"]) != _BOX_LEN
        ):
            return None
    x, y, r, bottom = previous["bbox"]
    left, top, _, end = line["bbox"]
    height = bottom - y
    if not (
        height > 0
        and (r - x) >= 17 * height
        and abs(left - x) <= height * 0.22
        and 0.91 * height <= end - top <= height * 1.09
        and -0.18 * height <= top - bottom <= 0.55 * height
    ):
        return None
    old, new = previous["text"].strip(), line["text"].strip()
    # 表格、代码、公式和参考文献序号保留边界。连字符不做主观拆词。
    if (
        re.search(r"[=<>|]|\\[a-z]|\s{3}|\[\d+\]\s", old + " " + new)
        or not re.search(r"[a-zA-Z0-9,，、\u3400-\u9fff]$", old)
        or not re.match(r"[a-z\u3400-\u9fff]", new)
    ):
        return None
    return "" if _CJK.search(old[-1:] + "\n" + new[:1]) else " "


def _reflow(blocks: list[Block], paragraphs: list[Paragraph]) -> list[Paragraph]:
    """仅编辑稿合并印刷换行。保留首块定位和整个包围框，原阅读流的块与引用保持不动。"""
    by_id = {b["id"]: b for b in blocks}
    result: list[Paragraph] = []
    last: Block | None = None
    for part in paragraphs:
        line = by_id.get(part.id) if part.kind == "text" else None
        join = _wrap(last, line) if last and line else None
        last = line
        if join is not None and result and part.origin and part.origin.box:
            before = result[-1]
            if (
                before.origin
                and before.origin.box
                and len(before.text) + len(part.text) < MAX_CHARS
            ):
                x, y, r, b = before.origin.box
                u, v, right, bottom = part.origin.box
                before.origin.box = min(x, u), min(y, v), max(r, right), max(b, bottom)
                before.text += join + part.text
                continue
        result.append(part)
    return result


def from_pdf(doc: BlocksDoc) -> Draft:
    """正文复用阅读流的去噪逻辑。补回论文编辑要用的图、脚注和参考文献。"""
    reading = build_reading_doc(doc)
    pages = {p["page"]: p for p in doc["pages"]}
    texts: dict[str, list[str]] = defaultdict(list)
    for span in reading.spans:
        texts[span.block_id].append(reading.markdown[span.start : span.end])
    result: list[Paragraph] = []
    body_ids = body_like_titles(doc["blocks"])
    skip = _running_heads(doc)
    for b in (block for block in doc["blocks"] if block["id"] not in skip):
        content = "\n".join(texts[b["id"]]).strip()
        if b["type"] in ("footnote", "reference", "figure"):
            content = b["text"].strip() or " ".join(line["text"] for line in b["lines"])
        if not content and b["type"] != "figure":
            continue
        kind, text = _paragraph(b, content, first=not result, body=b["id"] in body_ids)
        origin = Origin(block_id=b["id"], page=b["page"], box=raw_box(b, pages.get(b["page"])))
        for index in range(0, max(1, len(text)), MAX_CHARS):
            key = b["id"] if not index else f"{b['id']}:{index}"
            result.append(
                Paragraph(
                    id=key,
                    kind=kind,
                    text=text[index : index + MAX_CHARS].replace("\x00", ""),
                    level=max(1, min(6, b["level"])),
                    origin=origin,
                )
            )
    result = _reflow(doc["blocks"], result)
    # 扫描页缺少可编辑文字时保留整页图，占位符仍能移动，也能在前后补段落。
    seen = {p.origin.page for p in result if p.origin}
    used = {p.id for p in result}
    for page in range(1, doc["page_count"] + 1):
        if page in seen:
            continue
        key = f"scan.{page}"
        while key in used:
            key += "x"
        result.append(
            Paragraph(
                id=key, kind="figure", origin=Origin(block_id=key, page=page, box=(0, 0, 1, 1))
            )
        )
    result.sort(key=lambda p: p.origin.page if p.origin else 0)
    return Draft(blocks=result)
