"""逐句核对明示量值是否见于所引摘录。不判断事实、因果或指标归属。"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal, TypedDict

type Verdict = Literal["skip", "match", "review"]
type _Key = tuple[str, Fraction]
type Measurement = tuple[str, _Key]

# 产品诊断预算。保留完整摘录或整次省略，不用被截短的内容宣称未找到。
MAX_CITED = 16
MAX_CHECKED = 64
MAX_SOURCE_IDS = 4
_ANSWER_LIMIT = 8192
_EXCERPT_LIMIT = 64
_TEXT_LIMIT = 32768

# 每个量纲各用一个整数基准。百分比与百分点分开，容量按 bit，时间按 ns。
_SCALES = {
    "percent": {1: "%|percent|per cent"},
    "points": {1: "个百分点|百分点|percentage point|percentage points|pp|PP"},
    "samples": {1: "sample|samples|example|examples|样本|样例"},
    "people": {1: "participant|participants|subject|subjects|参与者|被试|受试者|志愿者|受访者|人"},
    "images": {1: "image|images|photo|photos|图像|图片|照片"},
    "requests": {1: "request|requests|请求"},
    # 按每小时的请求量换算。请求总量、帧率和查询速率各自独立。
    "request_rate": {
        1: "requests/h|request/h|请求/小时",
        60: "requests/min|request/min|请求/分钟",
        3600: "req/s|requests/s|request/s|RPS|rps|请求/秒",
    },
    "query_rate": {1: "queries/s|query/s|QPS|qps|查询/秒"},
    # 温差和绝对温度的换算不同，仅合并同一温标的写法。
    "celsius": {1: "°C|° C|摄氏度|degree Celsius|degrees Celsius"},
    "fahrenheit": {1: "°F|° F|华氏度|degree Fahrenheit|degrees Fahrenheit"},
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
    "frames": {1: "fps|FPS|frames/s|frame/s|帧/秒"},
    "tokens": {1: "token/s|tokens/s"},
    "length": {
        1: "nm|纳米",
        1000: "μm|微米",
        10**6: "mm|毫米",
        10**7: "cm|厘米",
        10**9: "m|米",
        10**12: "km|千米|公里",
    },
    "power": {1: "mW|毫瓦", 1000: "W|瓦|瓦特", 10**6: "kW|千瓦"},
    "voltage": {1: "mV|毫伏", 1000: "V|volt|volts|伏|伏特", 10**6: "kV|千伏"},
    "force": {1: "mN|毫牛", 1000: "N|newton|newtons|牛顿", 10**6: "kN|千牛"},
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
_OBJECTS = {"samples", "images", "people", "requests"}
_NOUNS = "|".join(
    name for name, (kind, _) in _UNITS.items() if kind in _OBJECTS and not name.isascii()
)
_DIGITS = str.maketrans("零一二两三四五六七八九", "01223456789")
_PLACES = re.compile(r"(?:([1-9])千)?(?:0?([1-9])百)?(?:0?([1-9])十)?(?:0?(\d))?")
_SCALE = {"百": 100, "千": 1000, "万": 10000, "亿": 10**8}
_PERIODS = {"second": "/s", "minute": "/min", "hour": "/h"}
_COUNT = re.compile(
    r"(?<![A-Za-z0-9_.零一二两三四五六七八九十百千])"
    r"(?:每(?P<period>秒|分钟|小时)(?:处理|完成|发送)?\s*)?"
    rf"(?:(?P<arabic>{_NUMBER})|(?P<chinese>[零一二两三四五六七八九十百千]{{1,9}}))"
    r"(?:\s*(?P<scale>[百千万亿]))?\s*"
    rf"(?:[个条张幅名位次](?!百分点)[\u4e00-\u9fff]{{0,5}}?)?(?P<noun>{_NOUNS}|名)"
)
_QUANTITY = re.compile(
    rf"(?<![A-Za-z0-9_.])(?<![A-Za-z]-)(?:(?P<first>{_NUMBER})\s*(?:[-–—~至到±]|to)\s*)?"
    rf"(?P<last>{_NUMBER})\s*(?P<unit>{_NAMES})(?P<rate>/s|/token|/query)?"
    # 不把未知复合单位拆成已知量纲，例如转矩 N·m 拆成力 N。
    r"(?![A-Za-z0-9_/]|[·⋅×*][A-Za-z]|\s+per\b)"
)
_MARK = r"\[\s*[Ee]\d+(?:\s*[,、]\s*[Ee]\d+)*\s*\]"
_REFERENCES = re.compile(rf"{_MARK}(?:[\s,、]*{_MARK})*")
_WRAPPED = re.compile(rf"[（(]\s*({_REFERENCES.pattern})\s*[)）]")
_LINK_OR_FILE = re.compile(
    r"(?<=\]\()[^()\n]*\)|(?:https?://|www\.|file://)[^\s<>\[\]()，。；！？]+"
    r"|(?<![a-z0-9_./%-])[a-z0-9_./%-]+\.[a-z]{2,8}(?![a-z0-9])",
    re.IGNORECASE | re.ASCII,
)
_DERIVED = re.compile(
    r"(?:自行|自己|手动|据此|由此|另行|我(?:们)?)(?:可以|可|粗略)?"
    r"(?:推算|计算|估算|折算|推导|推得|算[得出]|得出)"
    r"|(?:按|据|由)[^，、。；\n]{1,32}(?:可算出|可计算|可推得|可得|推算出)"
    r"|\b(?:(?:we|I)\s+(?:calculated?|computed?|derived?|estimated?)"
    r"|(?:our|my|own)\s+(?:calculation|estimate|derivation))\b",
    re.IGNORECASE,
)
_OPERATION = re.compile(
    r"相[加减乘除]|除以|乘以|求和|取平均|[÷×]"
    r"|\b(?:dividing|multiplying|adding|subtracting|averaging|plus|minus|divided by)\b",
    re.IGNORECASE,
)
_RESULT = re.compile(
    r"得到|得出|可得|算出|等于|=|\b(?:gives?|yields?|results? in)\b", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class Finding:
    """一个量值的检索命中、引用范围和交集。句序从 1 开始，摘录不随结果返回。"""

    sentence: int
    value: str
    dimension: str
    cited: tuple[str, ...]
    retrieved: tuple[str, ...]
    matched: tuple[str, ...]


class QuantityCounts(TypedDict):
    """允许写入核验步骤的量值统计。sources 仅含未命中量值涉及的已知编号。"""

    checked: int
    missing: int
    sources: list[int]


def _cardinal(number: str) -> int | None:
    """只接受位值明确的四位以内中文数词。“一百二”等省略写法不猜所指。"""
    digits = number.translate(_DIGITS)
    if digits.startswith("十"):
        digits = "1" + digits
    match = _PLACES.fullmatch(digits)
    if not match or re.search(r"[千百]\d$|千\d十", digits):
        return None
    return int("".join(match.groups(default="0")))


def _count_text(m: re.Match[str]) -> str:
    """把带有具体计数对象的中文表达转为已有单位。量词本身不代表测量值。"""
    noun = m["noun"]
    if noun == "名":
        context = m.string[max(0, m.start() - 12) : m.start()]
        if not any(alias in context for alias in _SCALES["people"][1].split("|")):
            return m[0]
        noun = "人"
    suffix = "/" + m["period"] if m["period"] else ""
    if m["arabic"] and not m["scale"]:
        return f"{m['arabic']} {noun}{suffix}"
    n = Fraction(m["arabic"].replace(",", "")) if m["arabic"] else _cardinal(m["chinese"])
    if n is None:
        return m[0]
    value = n * _SCALE.get(m["scale"], 1)
    if value.denominator != 1 or abs(value) > 10**16:
        return m[0]
    return f"{value} {noun}{suffix}"


def _normalize(text: str) -> str:
    # 保留 Markdown 的可见文字。先去掉目标和文件名，避免其中的点号打断句子。
    text = _LINK_OR_FILE.sub(" ", text)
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
    text = re.sub(r"(?<=\w) per (second|minute|hour)\b", lambda m: _PERIODS[m[1]], text)
    # 分开的 B 可作字节，紧接数字的 7B 也可能是模型名。
    text = re.sub(r"(?<=\d)[ \t]+B(?![A-Za-z0-9])", " bytes", text)
    if any(noun in text for noun in _NOUNS.split("|")) or "名" in text:
        text = _COUNT.sub(_count_text, text)
    return re.sub(r"([kKMGT][bB])ps(?![A-Za-z0-9])", r"\1/s", text)


def _values(text: str) -> Iterator[tuple[str, _Key]]:
    for m in _QUANTITY.finditer(text):
        kind, factor = _UNITS[m["unit"]]
        # “第 3 名参与者”和“32×32 images”里的数字不能充当人数或图像总数。
        before = text[max(0, m.start() - 16) : m.start()]
        if kind in _OBJECTS and re.search(r"(?:第|\d\s*[×xX*])\s*$", before):
            continue
        rate = m["rate"] or ""
        for raw in (m["first"], m["last"]):
            if raw:
                scaled = Fraction(raw.replace(",", "")) * factor
                yield raw + m["unit"] + rate, (kind + rate, scaled)


def _observations(clause: str) -> str:
    """保留直接观测。只有明确自算或算术操作后引出结果时才跳过派生部分。"""
    if marker := _DERIVED.search(clause):
        before = clause[: marker.start()].rstrip()
        return "" if before.endswith("(") else before
    operation = _OPERATION.search(clause)
    if operation and (result := _RESULT.search(clause, operation.end())):
        return clause[: result.start()]
    return clause


_CONDITIONAL = re.compile(
    r"若|假如|如果|假设|当.{1,64}时|在.{1,64}下|条件下|不能|无法|尚未|"
    r"\b(?:if|unless|when|cannot)\b",
    re.IGNORECASE,
)
_QUALIFIED = re.compile(
    r"未|不|无|非|否|约|至少|至多|可能|预计|估计|超过|低于|高于|小于|大于|[<>≈≤≥]"
    r"|\b(?:no|not|never|approximately|about|over|under)\b",
    re.IGNORECASE,
)
# 无单位数字须有显式赋值关系，避免把年份、图号或版本号当作测量结果。
_ASSIGNMENT = re.compile(r"(?:为|是|等于|[:=]|\bis)$", re.IGNORECASE)
_SCALAR = re.compile(rf"(?<![A-Za-z0-9_.])({_NUMBER})\s*(轮|次|项)?$")


def direct_measurements(text: str) -> Iterator[Measurement]:
    """只比较明示指标紧跟单个实测值的分句，省略推算、范围、否定和条件。"""
    for sentence in re.split(r"[;。!?\n]|\.(?!\d)", _normalize(text)):
        for clause in re.split(r"、|,(?!\d)", _observations(sentence)):
            if _CONDITIONAL.search(clause):
                break
            if not _QUALIFIED.search(clause):
                yield from _direct_clause(clause.strip())


def _direct_clause(clause: str) -> Iterator[Measurement]:
    match = _QUANTITY.search(clause)
    if match and not match["first"] and match.end() == len(clause):
        prefix = clause[: match.start()].strip("-*:# ").rsplit(":", 1)[-1].strip()
        label = re.sub(r"\s+", "", _ASSIGNMENT.sub("", prefix))
        if not prefix or (label and label[-1].isalpha()):
            for _, key in _values(clause):
                yield label, key
    elif not match and (scalar := _SCALAR.search(clause)):
        prefix = clause[: scalar.start()].strip()
        label = _ASSIGNMENT.sub("", prefix).strip()
        if label and (scalar[2] or prefix != label):
            yield label, (scalar[2] or "scalar", Fraction(scalar[1].replace(",", "")))


def _groups(line: str, *, numeric: bool) -> Iterator[tuple[str, tuple[str, ...]]]:
    refs = list(_REFERENCES.finditer(line))
    if not refs:
        return
    before = line[: refs[0].start()]
    prefix = not _QUANTITY.search(before) if numeric else not before.strip(" \t-*#")
    cuts = [m.start() for m in refs[1:]] if prefix else [m.end() for m in refs[:-1]]
    for start, stop, ref in zip([0, *cuts], [*cuts, len(line)], refs, strict=True):
        ids = tuple(dict.fromkeys(re.findall(r"E\d+", ref[0].upper())))
        yield line[start:stop], ids


def citation_groups(line: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    """同一行中，相邻编号共同支持一段，多组前置或后置引文分别限定所属分句。"""
    for part, ids in _groups(_WRAPPED.sub(r"\1", line), numeric=False):
        yield _REFERENCES.sub("", part).strip(" \t,，;；。."), ids


def _scopes(sentence: str) -> Iterator[tuple[str, tuple[str, ...]]]:
    """逐句诊断按量值决定前后置，不依赖笔记的换行。"""
    for part, ids in _groups(sentence, numeric=True):
        for clause in part.split(";"):
            yield _observations(clause), ids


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


def audit(answer: str, evidence: Mapping[str, str | Iterable[str]]) -> tuple[Finding, ...]:
    """按摘录逐条索引，不拼接不同来源的数字与单位，也不跨句借用编号。"""
    hits: dict[_Key, list[str]] = defaultdict(list)
    for source, texts in evidence.items():
        excerpts = (texts,) if isinstance(texts, str) else texts
        for key in {key for text in excerpts for _, key in _values(_normalize(text))}:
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


def _bounded(evidence: Mapping[str, Iterable[str]]) -> dict[str, list[str]]:
    complete: dict[str, list[str]] = {}
    count = size = 0
    for source, excerpts in evidence.items():
        if not re.fullmatch(r"E[1-9][0-9]{0,4}", source):
            return {}
        complete[source] = []
        for text in excerpts:
            count += 1
            size += len(text)
            if count > _EXCERPT_LIMIT or size > _TEXT_LIMIT:
                return {}
            if not text.strip() or text.rstrip().endswith(("…", "...", "[已截断]")):
                return {}
            complete[source].append(text)
        if not complete[source]:
            return {}
    return complete


def summarize(answer: str, evidence: Mapping[str, Iterable[str]]) -> QuantityCounts | None:
    """仅供研究运行详情。没有完整、可归属、预算内的核对结果时不生成计数。"""
    if len(answer) > _ANSWER_LIMIT or not 0 < len(evidence) <= MAX_CITED:
        return None
    quotes = _bounded(evidence)
    if not quotes or answer.rstrip().endswith(("…", "...", "[已截断]")):
        return None
    checks = audit(answer, quotes)
    if not checks or len(checks) > MAX_CHECKED:
        return None
    if any(eid not in quotes for row in checks for eid in row.cited):
        return None
    missing = [row for row in checks if not row.matched]
    sources = sorted({int(eid[1:]) for row in missing for eid in row.cited})
    return {
        "checked": len(checks),
        "missing": len(missing),
        "sources": sources if len(sources) <= MAX_SOURCE_IDS else [],
    }
