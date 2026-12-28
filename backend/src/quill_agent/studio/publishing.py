"""把同一份结构稿排成可移植的 HTML、Markdown 和独立 PDF。"""

import base64
import io
import re
from html import escape
from typing import Literal

import pymupdf

from quill_agent.errors import ApiError, ErrorCode
from quill_agent.pdf_io import serial_pdf

from .paper import Crop, Original, crop_pdf, opened
from .types import Draft, Layout, Paragraph, Snapshot

type Format = Literal["md", "html", "pdf"]

_MM = 72 / 25.4
_PAGES = {"A4": (210, 297), "Letter": (215.9, 279.4)}
_FONTS = {
    "serif": '"Times New Roman","Songti SC","Noto Serif CJK SC",serif',
    "kai": '"Kaiti SC","KaiTi","STKaiti",serif',
    "sans": 'Arial,"PingFang SC","Noto Sans CJK SC",sans-serif',
}
_LIMIT = 96 * 1024 * 1024
_MAX_PAGES = 2000
_MAX_LEVEL = 6
_ORDERS = [0] * _MAX_LEVEL
_ROW = re.compile(r"(?<!\\)\|")
_RULE = re.compile(r"^:?-+:?$")


def _numbers(draft: Draft) -> dict[str, str]:
    counts = _ORDERS.copy()
    headings: dict[str, str] = {}
    for block in draft.blocks:
        if block.kind != "heading" or not draft.layout.heading_numbers:
            continue
        depth = block.level
        for n in range(depth - 1):
            counts[n] = max(counts[n], 1)
        counts[depth - 1] += 1
        counts[depth:] = [0] * (_MAX_LEVEL - depth)
        headings[block.id] = ".".join(map(str, counts[:depth])) + " "
    return headings


def _table(text: str) -> str:
    """只读 Markdown 表格。保留其他写法为纯文字，不执行 HTML。"""
    rows: list[str] = []
    if "|" not in text:
        return "<p>" + escape(text).replace("\n", "<br>") + "</p>"
    for line in text.splitlines():
        cells = [c.strip().replace(r"\|", "|") for c in _ROW.split(line.strip().strip("|"))]
        if all(_RULE.fullmatch(c) for c in cells):
            continue
        tag = "td" if rows else "th"
        rows.append("<tr>" + "".join(f"<{tag}>{escape(cell)}</{tag}>" for cell in cells) + "</tr>")
    return "<table>" + "".join(rows) + "</table>"


def _figure(pdf: pymupdf.Document, block: Paragraph) -> str:
    if block.kind != "figure" or not block.origin:
        return ""
    x, y, r, b = block.origin.box or (0.0, 0.0, 1.0, 1.0)
    image = crop_pdf(pdf, Crop(x=x, y=y, r=r, b=b, page=block.origin.page, width=1350))
    return "data:image/png;base64," + base64.b64encode(image).decode()


def _markdown(block: Paragraph, text: str, image: str) -> str:
    if block.kind == "figure" and image:
        return f"![图]({image})\n\n{text}"
    level = ("#" * min(_MAX_LEVEL, block.level + 1)) + " "
    prefix = {
        "title": "# ",
        "heading": level,
        "quote": "> ",
        "list": "- ",
        "break": '<div style="break-before: page"></div>',
    }
    if block.kind == "formula":
        return "$$\n" + text + "\n$$"
    if block.kind == "quote":
        text = text.replace("\n", "\n> ")
    if block.kind == "table" and "|" in text:
        return text.replace("<", "&lt;")
    return prefix.get(block.kind, "") + text.replace("<", "&lt;")


def archive_markdown(saved: Snapshot) -> bytes:
    """文字恢复只依赖已存稿件，不从可能已经替换的 PDF 裁取图像。"""
    draft = saved.content
    if not isinstance(draft, Draft):
        raise ApiError(ErrorCode.LAYER_INVALID)
    parts = [
        "# 文稿文字备份",
        "> 此备份仅包含已保存的文字，未核对当前 PDF。图片保留占位和题注。",
        (
            f"- 文献编号 {saved.file_id}\n- 来源解析版本 {saved.source_revision}\n"
            f"- 原件指纹（SHA-256） {saved.source_hash}\n- 稿件版本 {saved.version}\n"
            f"- 保存时间 {saved.updated_at}"
        ),
        "---",
    ]
    numbers = _numbers(draft)
    for block in draft.blocks:
        value = numbers.get(block.id, "") + block.text
        if block.kind == "figure":
            page = f" · 原文第 {block.origin.page} 页" if block.origin else ""
            parts.append(f"〔图片未包含{page}〕")
        if block.kind == "break":
            parts.append("---")
        elif value:
            # 避免正文中的图片语法使恢复稿加载外部内容，公式内的原始标签也仅作文字。
            text = _markdown(block, value, "").replace("<", "&lt;").replace("![", "&#33;[")
            parts.append(text)
    return ("\n\n".join(parts) + "\n").encode()


def _html(block: Paragraph, body: str, image: str) -> str:
    value = escape(body).replace("\n", "<br>")
    if block.kind == "table":
        return _table(body)
    if block.kind == "figure":
        img = f'<img alt="论文原图" src="{image}">' if image else ""
        return f'<div class="figure">{img}<div class="caption">{value}</div></div>'
    if block.kind == "break":
        return '<div class="pagebreak"></div>'
    if block.kind == "list":
        value = "•　" + value
    tags = {"title": "h1", "heading": "h" + str(min(6, block.level + 1)), "quote": "blockquote"}
    tag = tags.get(block.kind, "p")
    return f'<{tag} class="{block.kind}">{value or "&#160;"}</{tag}>'


def _flow(draft: Draft, original: Original, output: Format) -> str:
    numbers = _numbers(draft)
    parts: list[str] = []
    size = 0
    with opened(original) as pdf:
        for block in draft.blocks:
            value = numbers.get(block.id, "") + block.text
            image = _figure(pdf, block)
            piece = _markdown(block, value, image) if output == "md" else _html(block, value, image)
            size += len(piece.encode())
            if size > _LIMIT:
                raise ApiError(ErrorCode.LAYER_INVALID, "稿件包含的图片较多，请分段导出")
            parts.append(piece)
    return "\n\n".join(parts)


def _styles(layout: Layout, *, native: bool) -> str:
    font = _FONTS[layout.font]
    if native:
        font = "sans-serif" if layout.font == "sans" else "serif"
    w, h = _PAGES[layout.paper]
    max_w = (w - layout.left - layout.right) * _MM
    max_h = (h - layout.top - layout.bottom) * _MM * 0.78
    return f"""
body {{font-family:{font};color:#171c23;margin:0;padding:0;font-size:{layout.size}pt;
line-height:{layout.line_height};letter-spacing:{layout.spacing}em;overflow-wrap:anywhere}}
p {{margin:0 0 {layout.paragraph_gap * _MM:.2f}pt}}
.text {{text-align:justify;text-indent:{layout.indent}em}}
h1,h2,h3,h4,h5,h6 {{font-weight:700;line-height:1.34;margin:1.1em 0 .56em;page-break-after:avoid}}
h1 {{margin:.1em 0 1em;text-align:center;font-size:1.72em}}
h2 {{font-size:1.36em}} h3 {{font-size:1.16em}} h4,h5,h6 {{font-size:1.05em}}
.caption,.reference,.footnote {{font-size:.86em;line-height:1.45}}
.figure,.caption,.formula {{text-align:center;margin:.8em 0;page-break-inside:avoid}}
img {{width:100%;height:auto;max-width:{max_w:.2f}pt;max-height:{max_h:.2f}pt;object-fit:contain}}
blockquote {{margin:1em 1.5em;border-left:1.5pt solid #9099a9;padding-left:1em}}
table {{border-collapse:collapse;border-top:1.2pt solid #263342;border-bottom:1.2pt solid #263342;
width:100%;font-size:.92em;margin:.8em 0}}
td,th {{padding:.35em .5em;text-align:left;vertical-align:top}} th {{border-bottom:.65pt solid #606a79}}
.pagebreak {{break-before:page;page-break-before:always}}
"""


def _portable(draft: Draft, body: str) -> bytes:
    layout = draft.layout
    title = next((p.text[:150] for p in draft.blocks if p.kind == "title"), "论文稿")
    css = _styles(layout, native=False)
    w, _ = _PAGES[layout.paper]
    margins = f"{layout.top}mm {layout.right}mm {layout.bottom}mm {layout.left}mm"
    number = "counter(page)" if layout.numbering else "none"
    css += f"""
@page {{size:{layout.paper};margin:{margins};@bottom-right {{content:{number};font-size:9pt}}}}
header,footer {{font-size:.8em;color:#535c6c;line-height:1.4;white-space:pre-wrap}}
@media screen {{html {{background:#f0f2f5}} body {{max-width:{w}mm;background:white;box-sizing:border-box;
padding:{margins};margin:20px auto}} header {{margin-bottom:2em}} footer {{margin-top:3em}}
.pagebreak {{height:1.8em;border-top:1px dashed #bec5cf}}}}
@media (max-width:700px){{body{{padding:8vw;margin:0}}}}
@media print {{header,footer {{position:fixed;left:0;right:0}}
header {{top:-{layout.top * 0.65}mm}}footer {{bottom:-{layout.bottom * 0.65}mm}}}}
"""
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
<title>{escape(title)}</title><style>{css}</style></head>
<body><header>{escape(layout.header)}</header><main>{body}</main><footer>{escape(layout.footer)}</footer></body></html>""".encode()


def _marginals(doc: pymupdf.Document, layout: Layout) -> None:
    css = "*{font-family:serif;font-size:9pt;color:#424c5d;line-height:1.25;margin:0}"
    for index in range(doc.page_count):
        page = doc[index]
        w, h = page.rect.width, page.rect.height
        left, right = layout.left * _MM, w - layout.right * _MM
        if layout.header:
            y = layout.top * _MM * 0.46
            page.insert_htmlbox(
                (left, y - 6, right, layout.top * _MM - 3), escape(layout.header), css=css
            )
        y = h - layout.bottom * _MM * 0.62
        if layout.footer:
            page.insert_htmlbox((left, y, right - 35, h - 3), escape(layout.footer), css=css)
        if layout.numbering:
            page.insert_text(
                (right - 15, y + 9),
                str(index + 1),
                fontname="tiro",
                fontsize=9,
                color=(0.22, 0.25, 0.31),
            )


def _paginate(draft: Draft, body: str) -> bytes:
    layout = draft.layout
    w, h = _PAGES[layout.paper]
    sheet = pymupdf.Rect(0, 0, w * _MM, h * _MM)
    frame = pymupdf.Rect(
        layout.left * _MM,
        layout.top * _MM,
        sheet.width - layout.right * _MM,
        sheet.height - layout.bottom * _MM,
    )
    story = pymupdf.Story(
        html="<html><body>" + body + "</body></html>",
        user_css=_styles(layout, native=True),
        em=round(layout.size),
    )
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    try:
        for _ in range(_MAX_PAGES):
            more, _filled = story.place(frame)
            target = writer.begin_page(sheet)
            story.draw(target)
            writer.end_page()
            if buffer.tell() > _LIMIT:
                raise ApiError(ErrorCode.LAYER_INVALID, "出版稿过大，请减少插图或改用 Markdown")
            if not more:
                break
        else:
            raise ApiError(ErrorCode.LAYER_INVALID, "段落或图片无法放入所选纸张，请调整尺寸")
    finally:
        writer.close()
    with pymupdf.open(stream=buffer.getvalue(), filetype="pdf") as doc:
        _marginals(doc, layout)
        return doc.tobytes(garbage=4, deflate=True)


@serial_pdf
def publish(draft: Draft, original: Original, output: Format) -> bytes:
    """三种产物共享段落顺序、正文与图形，PDF 直接生成，HTML 不依赖本地服务。"""
    body = _flow(draft, original, output)
    if output == "md":
        return (body + "\n").encode()
    if output == "html":
        return _portable(draft, body)
    try:
        return _paginate(draft, body)
    except (ValueError, RuntimeError) as exc:
        raise ApiError(ErrorCode.LAYER_INVALID, "无法排版这份稿件，请改用 HTML 或调整版式") from exc
