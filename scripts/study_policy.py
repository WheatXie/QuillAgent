"""旧手册静态投影的内容和标记白名单，不提供发布许可。"""

import re
import unicodedata
from html import escape

SVG = {"svg", "g", "path", "polygon", "rect", "text", "defs", "marker"}
CASES = {key.lower(): key for key in ("viewBox", "markerWidth", "markerHeight", "refX", "refY")}
NUMBER = r"[-+0-9.eE, %]+"
RULES = {
    **dict.fromkeys(
        [
            "width",
            "height",
            "x",
            "y",
            "rx",
            "stroke-width",
            "font-size",
            "font-weight",
            "refx",
            "refy",
            "markerwidth",
            "markerheight",
            "points",
            "viewbox",
        ],
        NUMBER,
    ),
    "d": r"[MmZzLlHhVvCcSsQqTtAa0-9eE., +\-]+",
    "text-anchor": r"middle|start|end",
    "stroke-linecap": r"round|butt|square",
    "stroke-linejoin": r"round|miter|bevel",
    "orient": r"auto|auto-start-reverse",
    "fill": r"#[a-fA-F0-9]{3,8}|none|currentColor|white|black",
    "stroke": r"#[a-fA-F0-9]{3,8}|none|currentColor|white|black",
    "marker-end": r"url\(#[a-zA-Z0-9_-]+\)",
}
PRIVATE = re.compile(
    r"(?i)(?:/(?:Users|home|tmp|private|var|root|opt|etc|Volumes)/|~/|[a-z]:\\|\.env\b|\.pdf\b|"
    r"sk-[a-z0-9_-]{10,}|bearer\s+\S+|(?:api[_ -]?key|password|token|secret)\s*[:=]\s*\S+|"
    r"[\w.+-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)|https?://|\.\./|"
    r"(?:用户原文|原始回答|批注原文|逐题回答|原始日志|原文|题目|回答|answer|question|prompt)\s*:)"
)
FRONTEND = re.compile(
    r"前端实现|前端组件|界面布局|页面布局|视觉设计|界面设计|点击按钮|点击右上|"
    r"\b(?:frontend|css|jsx|tsx|react|vue|tailwind|dom|webkit|canvas)\b",
    re.I,
)


def reason(text: str) -> str:
    """按段隔离，不对整章应用文字规则。"""
    normalized = unicodedata.normalize("NFKC", text)
    if PRIVATE.search(normalized):
        return "private"
    if FRONTEND.search(normalized):
        return "frontend"
    return ""


def attributes(tag: str, attrs: dict[str, str]) -> str:
    """无 CSS、外部引用和事件。保留静态图形坐标和表格结构。"""
    rules = (
        RULES
        if tag in SVG
        else {"colspan": r"[1-9]\d?", "rowspan": r"[1-9]\d?", "scope": "row|col"}
    )
    return "".join(
        f' {CASES.get(k, k)}="{escape(v)}"'
        for k, v in attrs.items()
        if k in rules and re.fullmatch(rules[k], v)
    )


DOMAINS = {
    "energy",
    "architecture",
    "finance",
    "transportation",
    "education",
    "climate",
    "astronomy",
    "retail",
}
KINDS = {"number", "fact", "pair", "abstain"}

ENUMS = {
    "data-split": {"D", "H"},
    "data-mem": {"exact", "matched", "noise"},
    "data-budget": {"1500", "1800", "2400"},
    "data-comp": {"raw", "prefix", "previous", "duplicates", "current"},
    "data-find": {"literal", "idea", "price"},
    "data-speed": {"repeat", "first"},
    "data-go": {"a", "b"},
}


def control(tag: str, attrs: dict[str, str]) -> dict[str, str | None]:
    """按钮文字、任意属性值和脚本不进入映射。"""
    for field, allowed in ENUMS.items():
        if field in attrs:
            value = attrs[field]
            return {"field": field, "value": value if value in allowed else None}
    key = attrs.get("id", "")
    if key in {
        "domain",
        "kind",
        "result",
        "text",
        "clear",
        "menu",
        "print",
        "search",
        "expand",
        "fold",
        "index",
        "ink-play",
        "ink-end",
    }:
        return {"field": key}
    name = attrs.get("class", "")
    return {"field": name if name in {"zoom", "shot", "mark", "terms"} else tag}


REVIEW = re.compile(
    r"前端|界面|按钮|布局|鼠标|点击|拖动|拖拽|快捷键|右上角|面板|侧栏|手绘|排版|样式|工具栏|双击|\bui\b",
    re.I,
)
PERCENT = r"(?:\d{1,2}(?:\.\d+)?|100(?:\.0+)?)"


def meter(style: str) -> str:
    """仅将有限百分数转成原生刻度，不复制样式或请求资源。"""
    match = re.fullmatch(rf"(?:left:({PERCENT})%;)?width:({PERCENT})%", style)
    if not match:
        return ""
    left, width = match.groups()
    offset = f' data-left="{left}"' if left else ""
    return f'<meter min="0" max="100" value="{width}"{offset}>{width}%</meter>'


RESOURCE = re.compile(
    r"(?:[a-zA-Z0-9_.-]+/)+[a-zA-Z0-9_.-]+\.(?:py|jsonl?|md|txt|html|csv|xml|yaml|toml|ipynb|sh)\b",
    re.I,
)
