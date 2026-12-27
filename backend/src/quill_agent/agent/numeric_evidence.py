"""离线逐句核对明示量值是否见于所引摘录。不判断事实、因果或指标归属。"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

type Verdict = Literal["skip", "match", "review"]
type _Key = tuple[str, Fraction]

# 每个量纲各用一个整数基准。百分比与百分点分开，容量按 bit，时间按 ns。
_SCALES = {
    "percent": {1: "%|percent|per cent"},
    "points": {1: "个百分点|百分点|percentage point|percentage points|pp|PP"},
    "time": {
        1: "ns|纳秒|nanosecond|nanoseconds",
        1_000: "μs|us|微秒|microsecond|microseconds",
        10**6: "ms|毫秒|millisecond|milliseconds",
        10**9: "s|sec|secs|second|seconds|秒",
        60 * 10**9: "min|mins|minute|minutes|分钟",
        3600 * 10**9: "h|hr|hrs|hour|hours|小时",
        86400 * 10**9: "day|days|天",
    },
    "storage": {
        1: "bit|bits|比特",
        8: "byte|bytes|字节",
        8_000: "KB|kB|千字节|kilobyte|kilobytes",
        8 * 10**6: "MB|兆字节|megabyte|megabytes",
        8 * 10**9: "GB|吉字节|gigabyte|gigabytes",
        8 * 10**12: "TB",
        8192: "KiB",
        8 * 1024**2: "MiB",
        8 * 1024**3: "GiB",
        8 * 1024**4: "TiB",
        1_000: "kb|Kb",
        10**6: "Mb",
        10**9: "Gb",
    },
    "frequency": {1: "Hz|赫兹", 1000: "kHz|KHz|千赫兹", 10**6: "MHz", 10**9: "GHz"},
    "frames": {1: "fps|FPS|frames/s|帧/秒"},
    "tokens": {1: "token/s|tokens/s|tokens per second"},
    "length": {1: "nm|纳米", 1000: "μm|微米", 10**6: "mm|毫米", 10**7: "cm|厘米", 10**9: "m|米"},
    "power": {1: "mW|毫瓦", 1000: "W|瓦|瓦特", 10**6: "kW|千瓦"},
    "mass": {1: "mg|毫克", 1000: "g|克", 10**6: "kg|千克|公斤"},
    "sound": {1: "dB|分贝"},
}
_UNITS = {
    alias: (kind, factor)
    for kind, scales in _SCALES.items()
    for factor, names in scales.items()
    for alias in names.split("|")
}
_NAMES = "|".join(map(re.escape, sorted(_UNITS, key=len, reverse=True)))
_NUMBER = (
    r"[+-]?(?:(?:\d{1,3}(?:,\d{3}){1,6}|\d{1,24})(?:\.\d{1,24})?|\.\d{1,24})"
    r"(?:[Ee][+-]?\d{1,3})?"
)
_QUANTITY = re.compile(
    rf"(?<![A-Za-z0-9_.])(?<![A-Za-z]-)(?:(?P<first>{_NUMBER})\s*(?:[-–—~至到±]|to)\s*)?"
    rf"(?P<last>{_NUMBER})\s*(?P<unit>{_NAMES})(?P<rate>/s|/token|/query)?(?![A-Za-z0-9_/])"
)
_MARK = r"\[\s*[Ee]\d+(?:\s*[,、]\s*[Ee]\d+)*\s*\]"
_REFERENCES = re.compile(rf"{_MARK}(?:[\s,、]*{_MARK})*")


@dataclass(frozen=True, slots=True)
class Finding:
    """一个量值的检索命中、引用范围和交集。句序从 1 开始，摘录不随结果返回。"""

    sentence: int
    value: str
    dimension: str
    cited: tuple[str, ...]
    retrieved: tuple[str, ...]
    matched: tuple[str, ...]


def _normalize(text: str) -> str:
    # 全角逗号是分句标点。先保留此区别，再折叠全角数字与微符号。
    text = re.sub(r"(?<=\d)[\u2009\u202f\u00a0](?=\d{3}(?!\d))", ",", text)
    text = unicodedata.normalize("NFKC", text.replace("，", "、"))
    text = re.sub(r"−[ \t]*", "-", text)
    text = text.replace("**", "").replace(r"\%", "%").replace(r"\,", " ")
    text = re.sub(r"\\(?:mathrm|text)\{\s*([a-zA-Zμ%]+)\s*\}", r"\1", text)
    text = re.sub(r"\bvs\.", "vs", text.replace("p.p.", "pp"), flags=re.IGNORECASE)
    text = re.sub(rf"百分之\s*({_NUMBER})", r"\1%", text)
    # 只在明确并列时共享末尾的单位。避免将“图 3 和 100 ms”读成两个时间。
    text = re.sub(
        rf"((?:分别[为是]?|between)\s*{_NUMBER})\s*(?:和|及|与|and)\s*(?=\d)",
        r"\1~",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(rf"(\d\s*(?:{_NAMES}))\s*-\s*(?=\d)", r"\1–", text)
    text = re.sub(r"(?<=\w)[ \t]*/[ \t]*(?=[A-Za-z秒])", "/", text)
    # 分开的 B 可作字节，紧接数字的 7B 也可能是模型名。
    text = re.sub(r"(?<=\d)[ \t]+B(?![A-Za-z0-9])", " bytes", text)
    return re.sub(r"([kKMGT][bB])ps(?![A-Za-z0-9])", r"\1/s", text)


def _values(text: str) -> Iterator[tuple[str, _Key]]:
    for m in _QUANTITY.finditer(text):
        kind, factor = _UNITS[m["unit"]]
        rate = m["rate"] or ""
        for raw in (m["first"], m["last"]):
            if raw:
                scaled = Fraction(raw.replace(",", "")) * factor
                yield raw + m["unit"] + rate, (kind + rate, scaled)


def _scopes(sentence: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    """并排编号共同支持一段。多组前置或后置引文分别限定所属分句。"""
    refs = list(_REFERENCES.finditer(sentence))
    if not refs:
        return
    prefix = not _QUANTITY.search(sentence[: refs[0].start()])
    cuts = [m.start() for m in refs[1:]] if prefix else [m.end() for m in refs[:-1]]
    for start, stop, ref in zip([0, *cuts], [*cuts, len(sentence)], refs, strict=True):
        ids = tuple(dict.fromkeys(re.findall(r"E\d+", ref[0].upper())))
        yield sentence[start:stop], ids


def _sentences(text: str) -> Iterator[str]:
    rows = [s.strip() for s in re.split(r"[。!?\n]+|\.(?!\d)", text) if s.strip()]
    # 逆序处理连续句尾引文 “A。[E1] B。[E2]”。下句只有一个前置编号时不借用。
    for i in range(len(rows) - 1, 0, -1):
        ref = _REFERENCES.match(rows[i])
        if not ref or not _QUANTITY.search(rows[i - 1]):
            continue
        rest = rows[i][ref.end() :].strip()
        if not rest or _REFERENCES.search(rest):
            rows[i - 1] += ref[0]
            rows[i] = rest
    yield from filter(None, rows)


def audit(answer: str, evidence: Mapping[str, str]) -> tuple[Finding, ...]:
    """按摘录逐条索引，不拼接不同来源的数字与单位，也不跨句借用编号。"""
    hits: dict[_Key, list[str]] = defaultdict(list)
    for source, excerpt in evidence.items():
        for key in {key for _, key in _values(_normalize(excerpt))}:
            hits[key].append(source)
    checks = []
    for number, row in enumerate(_sentences(_normalize(answer)), 1):
        for part, cited in _scopes(row):
            for value, key in _values(part):
                retrieved = tuple(hits.get(key, ()))
                matched = tuple(eid for eid in cited if eid in retrieved)
                checks.append(Finding(number, value, key[0], cited, retrieved, matched))
    return tuple(checks)


def check(answer: str, evidence: Mapping[str, str]) -> Verdict:
    """无明确带引文量值则跳过。任一量值未在对应摘录出现，提示复核。"""
    rows = audit(answer, evidence)
    if not rows:
        return "skip"
    return "match" if all(row.matched for row in rows) else "review"
