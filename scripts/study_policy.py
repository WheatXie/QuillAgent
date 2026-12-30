"""旧手册静态投影的内容和标记白名单，不提供发布许可。"""

import re
import unicodedata
from collections.abc import Callable
from html import escape
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.study_archive import Node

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
    r"前端实现|前端组件|前端\s*\d+\s*项|界面布局|页面布局|视觉设计|界面设计|点击按钮|点击右上|"
    r"\b(?:frontend|css|jsx|tsx|react|vue|tailwind|dom|webkit|canvas|openui)\b",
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
    r"前端|界面|按钮|布局|鼠标|点击|拖动|拖拽|快捷键|右上角|面板|侧栏|手绘|排版|样式|工具栏|双击|"
    r"首屏|气泡|动画|渲染|亮色|字号|工作台|动效|画布|图标|标签页|视觉提示|悬停|接管状态|滚动|"
    r"网页遮罩|阅读区边界|按需加载|亮暗模式|选择区|外观|缩略图|配色|切换主题|"
    r"打开页面|点开|OpenUI|\b(?:ui|javascript|html)\b",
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

ACTION = re.compile(r"点击|双击|拖动|拖拽|快捷键|右上角|鼠标|按钮|面板|侧栏|工具栏|手绘|选「[^」]{1,24}」[,，]或者输入下面这句|打开「设置\s*→|勾选生效场景|离开前请先保存")
EVIDENCE = re.compile(
    r"证据|接口|协议|数据库|契约|存储|检索|服务|后台|后端|事务|解析|锚点|请求|写入|索引|引用|持久化|"
    r"坐标|原文|定位|选区|来源|边界|记录|数据|校验|核验|验证|失败|版本|日志|评测|路径|映射|返回|"
    r"标识|模型|缓存|上下文|分块|切块|召回|并发|增量|同步|回放|任务|[0-9]|[A-Za-z]+_[A-Za-z]+"
)


def split_teaching(node: "Node", exclude: Callable[[int], None]) -> None:
    """按源码字符区间删除独立教学句，内联格式、链接及其邻接事实留在原位。"""
    if node.tag not in {"li", "p", "dd", "td", "blockquote", "pre"}:
        return
    leaves = [c for c in node.walk() if not c.tag]
    raw = "".join(c.text for c in leaves)
    if (
        PRIVATE.search(unicodedata.normalize("NFKC", raw))
        or any(c.tag in {"svg", "table", "ul", "ol", "p"} for c in node.walk() if c is not node)
        or _filter_codes(node, exclude)
    ):
        return
    removed = []
    for ordinal, part in enumerate(re.finditer(r"[^。！？；\n]+[。！？；\n]?", raw), 1):
        value = unicodedata.normalize("NFKC", part[0])
        if FRONTEND.search(value) or (ACTION.search(value) and not EVIDENCE.search(value)):
            removed.append(part.span())
            exclude(ordinal)
    if removed:
        offset = 0
        for leaf in leaves:
            end = offset + len(leaf.text)
            for left, right in reversed(removed):
                if offset < right and left < end:
                    leaf.text = leaf.text[: max(0, left - offset)] + leaf.text[right - offset :]
            offset = end


def _filter_codes(node: "Node", exclude: Callable[[int], None]) -> bool:
    codes = [c for c in node.children if c.tag == "code"]
    if len(codes) > 1 and node.tag == "td":
        for ordinal, code in enumerate(codes, 1):
            if reason(code.plain()) == "frontend" and "id" not in code.attrs:
                exclude(ordinal)
                node.children.remove(code)
        return True
    return False
