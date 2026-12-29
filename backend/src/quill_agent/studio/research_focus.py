"""会话预演的最小可见范围。手动工作台仍沿用其本身的阅读和查找方式。"""

import re
from dataclasses import dataclass
from typing import Any

from quill_agent.errors import ApiError, ErrorCode

from .types import Box, Draft, Paragraph

_MAX_LINES = 4
_MAX_CHARS = 600


@dataclass(frozen=True, slots=True)
class Focus:
    """不可信阅读材料不拼进用户指令。可视区域沿用原页坐标。"""

    action: str
    page: int
    question: str
    quote: str = ""
    box: Box | None = None
    ids: tuple[str, ...] = ()

    def notes(self, data: dict[str, Any]) -> None:
        """位置绘图不送正文。仅按目标句、框或本页少量文字提供批注材料。"""
        lines = data["lines"] if self.action == "annotate" else []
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

    def paragraphs(self, draft: Draft) -> list[tuple[Paragraph, str]]:
        """只投影当前页上用户指定的原句或段落。"""
        rows = [b for b in draft.blocks if b.text and b.origin and b.origin.page == self.page]
        if not rows:
            raise ApiError(ErrorCode.LAYER_INVALID)
        quotes = [self.quote] if self.quote else _originals(self.question)
        if quotes:
            targets = [(_unique([b for b in rows if q in b.text]), q) for q in quotes]
        elif re.search(r"标题\s*[与和、及]\s*摘要", self.question):
            title = _unique([b for b in rows if b.kind == "title"])
            abstract = _unique(
                [b for b in rows if b.text.strip().casefold() in {"abstract", "摘要"}]
            )
            targets = [(title, title.text), (abstract, abstract.text)]
        else:
            terms = re.findall(r"[a-z0-9-]{4,}", self.question.casefold())
            row = max(rows, key=lambda b: sum(t in b.text.casefold() for t in terms))
            return [(row, row.text[:_MAX_CHARS])]
        if len(targets) > _MAX_LINES or sum(len(text) for _, text in targets) > _MAX_CHARS:
            raise ApiError(ErrorCode.LAYER_INVALID)
        return targets


def _unique(matches: list[Paragraph]) -> Paragraph:
    if len(matches) != 1:
        raise ApiError(ErrorCode.LAYER_INVALID)
    return matches[0]


def _originals(question: str) -> list[str]:
    """替换后的新文字不能作为查找原句的依据。"""
    return [
        match[1]
        for match in re.finditer(r'[“"「]([^”"」]+)[”"」]', question)
        if not re.search(r"(?:改|改写|替换|换|润色)[为成]\s*$", question[: match.start()])
    ]
