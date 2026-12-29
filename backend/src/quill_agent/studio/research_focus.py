"""会话预演的最小可见范围。手动工作台仍沿用其本身的阅读和查找方式。"""

import re
from dataclasses import dataclass
from typing import Any

from quill_agent.errors import ApiError, ErrorCode

from .types import Box, Draft, Paragraph

_MAX_LINES = 4
_MAX_CHARS = 600
_QUOTED = re.compile(r'[“"「‘]([^”"」’]+)[”"」’]')


@dataclass(frozen=True, slots=True)
class Focus:
    """不可信阅读材料不拼进用户指令。可视区域沿用原页坐标。"""

    action: str
    page: int
    question: str
    quote: str = ""
    box: Box | None = None
    ids: tuple[str, ...] = ()
    intent: str | None = None

    def notes(self, data: dict[str, Any]) -> None:
        """位置绘图不送正文。仅按目标句、框或本页少量文字提供批注材料。"""
        lines = data["lines"] if self.action == "annotate" else []
        if self.intent and len(self.ids) > 1:
            lines = [s for s in lines if any(_overlap(s["box"], m["area"]) for m in data["marks"])]
        if self.box:
            x, y, r, b = self.box
            lines = [
                s
                for s in lines
                if s["box"][0] < r and s["box"][1] < b and s["box"][2] > x and s["box"][3] > y
            ]
        if self.quote and self.action == "annotate":
            lines = [s for s in lines if self.quote in s["text"] or s["text"] in self.quote]
            if not lines:
                raise ApiError(ErrorCode.LAYER_CONFLICT)
        elif terms := re.findall(r"[A-Za-z0-9-]{4,}", self.question.casefold()):
            lines = [s for s in lines if any(t in s["text"].casefold() for t in terms)] or lines
        budget = _MAX_CHARS
        data["lines"] = []
        for row in lines[:_MAX_LINES]:
            if budget <= 0:
                break
            data["lines"].append({**row, "text": row["text"][:budget]})
            budget -= len(row["text"])
        data["selection"] = {"quote": self.quote, "box": self.box}
        data["marks"] = [m for m in data["marks"] if m["id"] in self.ids]
        if selected := data.get("selected"):
            selected["text"] = selected["text"][:240]
            selected["quote"] = selected["quote"][:180]

    @property
    def text_only(self) -> bool:
        """显式选区和引句不授权插入、版式或整段格式操作。"""
        return bool(self.quote or self.box or _originals(self.question))

    @property
    def layout_requested(self) -> bool:
        """即便单段编辑也不接受规划器自行添加版式更改。"""
        return bool(
            re.search(
                r"排版|版式|页眉|页脚|页码|行距|行高|段距|缩进|字号|字体|页边距|纸张|编号",
                self.question,
            )
        )

    def paragraphs(self, draft: Draft) -> list[tuple[Paragraph, str]]:
        """只投影当前页上用户指定的原句或段落。"""
        edit_page(self.question, self.page)
        rows = [b for b in draft.blocks if b.text and b.origin and b.origin.page == self.page]
        if not rows:
            raise ApiError(ErrorCode.LAYER_INVALID)
        if self.box:
            rows = [
                b for b in rows if b.origin and b.origin.box and _overlap(self.box, b.origin.box)
            ]
            if not self.quote:
                rows = [_unique(rows)]
        quotes = [self.quote] if self.quote else _originals(self.question)
        if len(quotes) > _MAX_LINES:
            raise ApiError(ErrorCode.LAYER_INVALID)
        if quotes:
            targets = [(_quoted(rows, q), q) for q in quotes]
        else:
            targets = [(b, b.text) for b in self._named(rows)]
        if len(targets) > _MAX_LINES or sum(len(text) for _, text in targets) > _MAX_CHARS:
            raise ApiError(ErrorCode.LAYER_INVALID)
        return targets

    def _named(self, rows: list[Paragraph]) -> list[Paragraph]:
        if self.box:
            return rows
        named = []
        if re.search(r"(?<!小)标题|题名", self.question):
            named.append(_unique([b for b in rows if b.kind == "title"]))
        if re.search(r"摘要|abstract", self.question, re.I):
            named.append(_abstract(rows, body="摘要正文" in self.question))
        if named:
            return named
        if match := re.search(r"前\s*([一二两三四]|\d{1,4})\s*段", self.question):
            n = match[1].replace("两", "二")
            count = int(n) if n.isdecimal() else "一二三四".index(n) + 1
            if not 1 <= count <= len(rows):
                raise ApiError(ErrorCode.LAYER_INVALID)
            return rows[:count]
        if re.search(r"(?:多|几|[两二三四五六七八九十\d])[处段]", self.question):
            raise ApiError(ErrorCode.LAYER_INVALID)
        if re.search(r"逐段|分段|逐条|每段|各段|所有段落", self.question):
            return rows
        terms = re.findall(r"[a-z0-9-]{4,}", self.question.casefold())
        return [max(rows, key=lambda b: sum(t in b.text.casefold() for t in terms))]


def _abstract(rows: list[Paragraph], *, body: bool) -> Paragraph:
    heading = _unique([b for b in rows if b.text.strip().casefold() in {"abstract", "摘要"}])
    if not body:
        return heading
    candidates = []
    for b in rows[rows.index(heading) + 1 :]:
        if b.kind in ("title", "heading"):
            break
        if b.kind == "text":
            candidates.append(b)
    return _unique(candidates)


def edit_page(question: str, page: int | None, proposed: int | None = None) -> int:
    """只接受单个页码，没有视口时用用户指定页或首页，模型不能自行选页。"""
    question = _QUOTED.sub("", question)
    number = r"[\d一二三四五六七八九十两]+"
    if re.search(
        rf"全文|全篇|整篇|全稿|跨页|所有页|每页|{number}\s*[-、到至和与~]\s*第?{number}页", question
    ):
        raise ApiError(ErrorCode.LAYER_INVALID)
    for value in re.findall(rf"({number})\s*页", question):
        numerals = "一二三四五六七八九十"
        if not value.isdecimal() and (len(value) != 1 or value not in numerals):
            raise ApiError(ErrorCode.LAYER_INVALID)
        requested = int(value) if value.isdecimal() else numerals.index(value) + 1
        if not requested or (page and requested != page):
            raise ApiError(ErrorCode.LAYER_INVALID)
        page = requested
    if proposed and proposed != (page or 1):
        raise ApiError(ErrorCode.LAYER_INVALID)
    return page or 1


def _overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _quoted(rows: list[Paragraph], q: str) -> Paragraph:
    row = _unique([b for b in rows if q in b.text])
    if not q.strip() or row.text.count(q) != 1:
        raise ApiError(ErrorCode.LAYER_INVALID)
    return row


def _unique(matches: list[Paragraph]) -> Paragraph:
    if len(matches) != 1:
        raise ApiError(ErrorCode.LAYER_INVALID)
    return matches[0]


def _originals(question: str) -> list[str]:
    """替换后的新文字不能作为查找原句的依据。"""
    return [
        match[1]
        for match in _QUOTED.finditer(question)
        if not re.search(
            r'(?:改|改写|替换|换|润色|[”"」’]\s*)[为成]\s*$', question[: match.start()]
        )
    ]
