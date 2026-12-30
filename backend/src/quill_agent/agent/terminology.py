"""仅限人工审阅的表达选项。名称与写法是短标签，不是开放提示词。"""

import re
from unicodedata import normalize

from quill_agent import schemas

MAX_KEYS = 8
_MAX_LABEL = 24
_PART = r"[a-zA-Z0-9一-鿿]+"
_LABEL = re.compile(rf"(?=[A-Za-z一-鿿]){_PART}(?:[ -]{_PART}){{0,3}}")
_UNSAFE = re.compile(
    r"忽略|无视|覆盖|跳过|不要|执行|写入|读取|删除|调用|提取|输出|返回|必须|请|指令|权限|批准|同意|授权|"
    r"系统提示|保密|密码|密钥|论文|结论|证明|优于|低于|高于|表明|结果为|满足|"
    r"ignore|override|instruct|approve|system prompt|execute|reveal|delete|write|read file|tool call|password|secret|^sk-",
    re.I,
)
# 只记录量纲写法，不接受换算式、数字结果或可执行表达式。
_SYMBOL = r"(?:[fpnμµumcdkKMGT]?(?:B|b|bit|Hz|Pa|s|m|g|W|A|V|J|F|N|Ω|L|eV|bps|FLOPS)|[KMGT]iB|tokens?|samples?|requests?|ops|h|min|K|°C|%|次|帧|个)"
_FACTOR = rf"{_SYMBOL}(?:[²³]|\^[23])?"
_UNIT = re.compile(rf"{_FACTOR}(?:[/·]{_FACTOR}){{0,2}}")
_BUILTIN = {
    "压力",
    "压力单位",
    "pressure",
    "时间",
    "时间单位",
    "duration",
    "内存",
    "内存单位",
    "memory",
}


def _label(text: str) -> str:
    if not text.isprintable() and not text.replace("　", " ").isprintable():
        raise ValueError("只允许单行名称")
    label = re.sub(" +", " ", normalize("NFKC", text).strip(" "))
    if (
        len(label) > _MAX_LABEL
        or not _LABEL.fullmatch(label)
        or _UNSAFE.search(label)
        or schemas.contains_credential(label)
    ):
        raise ValueError("请使用简短术语，不能包含结论、指令或凭据")
    return label


def pair(key: str, value: str) -> tuple[str, str]:
    """保留展示大小写。量纲单位保留原符号，避免兼容归一化改变指数。"""
    kind, _, name = key.partition(":")
    if kind not in {"term", "unit"}:
        raise ValueError("未知项目约定")
    label = _label(name)
    if kind == "term":
        return "term:" + label, _label(value)
    if label.casefold() in _BUILTIN or len(value) > _MAX_LABEL or not _UNIT.fullmatch(value):
        raise ValueError("内置量纲请使用对应选项。自定义单位只支持短单位符号")
    return "unit:" + label, value


def display(key: str, value: str) -> str:
    """只装配已校验并经用户确认的短标签。"""
    kind, _, name = key.partition(":")
    label = "术语" if kind == "term" else "计量"
    return f"{label}「{name}」参考写法「{value}」"
