"""单篇文献的关键词检索：规范化、去噪、打分、取前几个候选块。

不做向量，也不引分词库。英文按词、中文按二元字串切开，用同一篇文献的块频率
算 IDF，再按 BM25 的饱和项打分。同分按页码、阅读顺序、块 id 排，保证同一份
快照与同一个问题每次得到同一批候选。
"""

import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from importlib import resources
from typing import Any, cast

from folio_api.blocks import Block
from folio_api.model_providers.client import ChatMessage, Completion, TokenUsage, complete
from folio_api.model_providers.settings import ModelSettings

# 一条问题最多带几个块给模型。三块够回答细节，也压得住上下文长度
TOP_K = 3

# 低于两个字符的英文词与纯数字不进索引，页码和表号会把排名搅乱
MIN_WORD_LENGTH = 2

# 一次改写最多收几个词，防止模型把一句话拆成一串噪声
REWRITE_TERM_LIMIT = 8

# 这些块不是正文，检索时整体不看
NOISE_TYPES = frozenset({"header", "page_number", "footnote", "reference"})

# BM25 的两个经验参数。块已经是一段而非整篇，b 取小值，免得短标题靠长度归一化
# 压过正文里的答案段
BM25_K1 = 1.2
BM25_B = 0.2

# 英文功能词，问题里出现也不代表语义
STOPWORDS = frozenset(
    {
        "about",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "before",
        "being",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "done",
        "each",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "here",
        "his",
        "how",
        "in",
        "into",
        "is",
        "it",
        "its",
        "may",
        "might",
        "more",
        "most",
        "no",
        "not",
        "of",
        "on",
        "one",
        "or",
        "other",
        "our",
        "over",
        "shall",
        "she",
        "should",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "two",
        "under",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

# 中文单字功能词。二元字串只要两个字都在这里就丢掉
CJK_STOP_CHARS = frozenset(
    "的了是在和与有吗呢把被对为中上下了里会能要用从到这那我你他它们个多少何如什么哪些"
)

# 中文提问里常见但不指向内容的二元字串
CJK_STOP_TERMS = frozenset(
    {
        "一个",
        "一次",
        "同时",
        "以及",
        "他们",
        "我们",
        "其中",
        "可以",
        "哪些",
        "多少",
        "如何",
        "怎么",
        "如果",
        "对于",
        "关于",
        "已经",
        "并且",
        "给出",
        "提到",
        "文章",
        "文献",
        "论文",
        "说明",
        "这个",
        "那个",
        "这些",
        "那些",
        "里面",
        "通过",
        "需要",
        "进行",
        "用于",
        "请问",
        "是否",
    }
)

_CJK_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))

# 字母或数字的连续段，下划线不算词
_WORD = re.compile(r"[^\W_]+")


def _prompt(name: str) -> str:
    """读同包 prompts 下的静态提示词。文件末尾留一个换行，读入时去掉。"""
    return (
        resources.files("folio_api.agent")
        .joinpath("prompts", name)
        .read_text(encoding="utf-8")
        .removesuffix("\n")
    )


# 改写提示只让模型给词，不给句子。文案在同包的 prompts/rewrite.txt，改它不用动代码
REWRITE_SYSTEM = _prompt("rewrite.txt")


@dataclass(frozen=True, slots=True)
class Candidate:
    """一个候选块、它的分数和命中的查询词。分数只用于排序与解释。"""

    block: Block
    score: float
    matched: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """一次检索的结果。valid_terms 为空表示这问法在这篇里没有可命中的词。"""

    terms: tuple[str, ...]
    valid_terms: tuple[str, ...]
    candidates: tuple[Candidate, ...]


@dataclass(frozen=True, slots=True)
class Rewrite:
    """一次关键词改写的结果，usage 供调用方记账。"""

    terms: tuple[str, ...]
    usage: TokenUsage | None


def _is_cjk(char: str) -> bool:
    """是不是汉字区里的字符。"""
    point = ord(char)
    return any(low <= point <= high for low, high in _CJK_RANGES)


def _fold(text: str) -> str:
    """全半角归一、去掉组合符号、统一小写。"""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return stripped.casefold()


def _cjk_terms(chunk: str) -> list[str]:
    """中文取相邻两字。不引分词库，二元字串在短问题上召回够用。"""
    if len(chunk) == 1:
        return [] if chunk in CJK_STOP_CHARS else [chunk]
    terms: list[str] = []
    for index in range(len(chunk) - 1):
        bigram = chunk[index : index + 2]
        if bigram in CJK_STOP_TERMS:
            continue
        if bigram[0] in CJK_STOP_CHARS and bigram[1] in CJK_STOP_CHARS:
            continue
        terms.append(bigram)
    return terms


def _tokens(text: str) -> list[str]:
    """把一段文字切成检索词：英文取整词，中文取相邻两字。"""
    terms: list[str] = []
    for chunk in _WORD.findall(_fold(text)):
        if chunk.isascii():
            if len(chunk) >= MIN_WORD_LENGTH and chunk not in STOPWORDS and not chunk.isdigit():
                terms.append(chunk)
        elif all(_is_cjk(char) for char in chunk):
            terms.extend(_cjk_terms(chunk))
    return terms


def extract_terms(text: str) -> list[str]:
    """对外暴露的规范化入口，查询与块共用同一套切法。"""
    return _tokens(text)


def _content_blocks(blocks: list[Block]) -> list[Block]:
    """去掉页眉页脚、参考文献等噪声块和空块。"""
    return [block for block in blocks if block["type"] not in NOISE_TYPES and block["text"].strip()]


def _index(documents: list[Block]) -> tuple[list[Counter[str]], Counter[str], list[int]]:
    """一次过算出每块的词频、全篇文档频率与块长度。

    df 是「包含该词的块数」，同一个块里出现多次只记一次；拿总出现次数当 df
    会让重复啰嗦的块把其他块的词权重压低。
    """
    counts: list[Counter[str]] = []
    frequencies: Counter[str] = Counter()
    lengths: list[int] = []
    for block in documents:
        counter = Counter(_tokens(block["text"]))
        counts.append(counter)
        frequencies.update(counter.keys())
        lengths.append(sum(counter.values()))
    return counts, frequencies, lengths


def _bm25_idf(total: int, frequency: int) -> float:
    """常见词权重低、罕见词权重高。"""
    return math.log(1 + (total - frequency + 0.5) / (frequency + 0.5))


def retrieve(
    blocks: list[Block],
    question: str,
    *,
    extra_terms: tuple[str, ...] = (),
    top_k: int = TOP_K,
) -> RetrievalResult:
    """在给定块里检索，返回前 top_k 个候选。

    extra_terms 只在原问题没有有效词时由调用方传入一次改写结果；候选始终锁在
    传入的这一份块里，不会跨文献。
    """
    documents = _content_blocks(blocks)
    counts, frequencies, lengths = _index(documents)
    total = len(documents)
    average = sum(lengths) / total if total else 0.0

    # 查询词保持出现顺序去重，报告里能按原词与改写词分开看
    extra_tokens = [term for phrase in extra_terms for term in _tokens(phrase)]
    query_terms = tuple(dict.fromkeys([*_tokens(question), *extra_tokens]))
    valid = tuple(term for term in query_terms if frequencies.get(term, 0) > 0)
    if total == 0 or average <= 0 or not valid:
        return RetrievalResult(terms=query_terms, valid_terms=valid, candidates=())

    scores: list[Candidate] = []
    for block, term_counts, length in zip(documents, counts, lengths, strict=True):
        matched = tuple(term for term in valid if term_counts.get(term, 0) > 0)
        if not matched:
            continue
        score = 0.0
        for term in matched:
            frequency = term_counts[term]
            saturation = (
                frequency
                * (BM25_K1 + 1)
                / (frequency + BM25_K1 * (1 - BM25_B + BM25_B * length / average))
            )
            score += _bm25_idf(total, frequencies[term]) * saturation
        scores.append(Candidate(block=block, score=score, matched=matched))

    # 同分时按页码、阅读顺序、块 id 排，避免字典顺序或浮点误差让结果漂
    scores.sort(
        key=lambda item: (
            -item.score,
            item.block["page"],
            item.block["reading_order"],
            item.block["id"],
        )
    )
    return RetrievalResult(terms=query_terms, valid_terms=valid, candidates=tuple(scores[:top_k]))


def json_payload(raw: str, opener: str, closer: str) -> object:
    """从回复里截出第一段 JSON。模型常在前后带说明文字或代码块。"""
    start = raw.find(opener)
    end = raw.rfind(closer)
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None


def _keywords_of(raw: str) -> tuple[str, ...]:
    """从模型回复里取关键词，只留英文词，去重后截断。

    模型偶尔不按数组回，这时把整段回复当纯文本扫一遍英文词，仍受同一套规范化
    与停用词约束，不再多调一次模型。
    """
    payload = json_payload(raw, "[", "]")
    if payload is None:
        payload = json_payload(raw, "{", "}")
    if isinstance(payload, dict):
        payload = cast(dict[str, Any], payload).get("keywords")
    items = cast(list[Any], payload) if isinstance(payload, list) else [raw]
    terms: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        for term in _tokens(item):
            if term.isascii() and term not in terms:
                terms.append(term)
            if len(terms) >= REWRITE_TERM_LIMIT:
                return tuple(terms)
    return tuple(terms)


async def rewrite_query(settings: ModelSettings, question: str) -> Rewrite:
    """中文问题在英文论文里没有有效词时，让现有模型改写一次英文关键词。

    只由调用方在 valid_terms 为空时触发，一轮最多一次；回复解析不出词就返回空，
    不重试也不猜。
    """
    messages: list[ChatMessage] = [
        {"role": "system", "content": REWRITE_SYSTEM},
        {"role": "user", "content": question},
    ]
    completion: Completion = await complete(settings, messages)
    return Rewrite(terms=_keywords_of(completion.text), usage=completion.usage)
