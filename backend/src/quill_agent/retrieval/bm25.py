"""纯标准库中英双语分词、Okapi BM25 排序、Token 估算与学术查询意图识别。

零第三方分词依赖：英文与数字提取整词及连接符子词，CJK 提取单字与相邻双字 bigram，
剥离零宽合成前缀但保留表头与章节词；同分严格按 chunk_id 升序确定性破平。
"""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from functools import lru_cache

DEFAULT_BM25_K1 = 1.5
DEFAULT_BM25_B = 0.75

# 桌面常在“当前论文 / 整个项目”两种范围间切换。大语料仍能检索，只是不常驻。
MAX_CACHED_CHARS = 2_000_000

CJK_TOKEN_WEIGHT = 1.0
WORD_TOKEN_WEIGHT = 1.3
PUNCT_TOKEN_WEIGHT = 0.5

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_BILINGUAL_RUN_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[\u4e00-\u9fff]+")
_SUBWORD_SPLIT_RE = re.compile(r"[._-]+")
_ESTIMATE_UNIT_RE = re.compile(
    r"(?P<cjk>[\u4e00-\u9fff])"
    r"|(?P<word>[A-Za-z0-9]+(?:[._'-][A-Za-z0-9]+)*)"
    r"|(?P<punct>[^\s])"
)

# 学术查询显式意图模式：仅用于轻微软加权，绝不作为硬过滤条件
_FORMULA_INTENT_RE = re.compile(
    r"(?:"
    r"公式|方程|推导|表达式|目标函数|损失函数|定理|证明|算式|不等式"
    r"|\b(?:formula|formulas|equation|equations|eq\.?|theorem|derivation|objective\s+function|loss\s+function|latex)\b"
    r"|\$\$"
    r"|\\(?:frac|sum|prod|int|nabla|arg|mathcal|mathbf)"
    r")",
    re.IGNORECASE,
)
_TABLE_INTENT_RE = re.compile(
    r"(?:"
    r"表格|数据表|对照表|对比表|汇总表|消融表|附表|哪张表|哪个表|表中|表里|表内"
    r"|(?:实验|结果)表(?!明|示|达|现|面)"
    r"|表\s*\d+"
    r"|第\s*[一二三四五六七八九十\d]+\s*表"
    r"|\b(?:table|tables|tab\.|tabular)\b"
    r")",
    re.IGNORECASE,
)


def tokenize_bilingual(text: str) -> list[str]:
    """中英双语分词：去零宽前缀并归一化小写，英文保留整词与子词，中文取单字与 bigram。"""
    normalized = unicodedata.normalize("NFKC", text)
    cleaned = _ZERO_WIDTH_RE.sub("", normalized).lower()
    tokens: list[str] = []
    for match in _BILINGUAL_RUN_RE.finditer(cleaned):
        run = match.group(0)
        if "\u4e00" <= run[0] <= "\u9fff":
            tokens.extend(run)
            if len(run) > 1:
                tokens.extend(run[idx : idx + 2] for idx in range(len(run) - 1))
        else:
            tokens.append(run)
            subwords = [part for part in _SUBWORD_SPLIT_RE.split(run) if part]
            if len(subwords) > 1:
                tokens.extend(subwords)
    return tokens


def bm25_rank(
    documents: Sequence[tuple[str, str]],
    query: str,
    *,
    top_k: int,
    k1: float = DEFAULT_BM25_K1,
    b: float = DEFAULT_BM25_B,
) -> list[tuple[str, float]]:
    """对 (chunk_id, search_text) 序列执行标准 Okapi BM25 排序并确定性破平。"""
    if not documents or top_k <= 0:
        return []
    query_terms = Counter(tokenize_bilingual(query))
    if not query_terms:
        return []

    table = (
        _cached_postings(tuple(documents))
        if sum(len(text) for _, text in documents) <= MAX_CACHED_CHARS
        else _build_postings(documents)
    )
    return _rank(documents, query_terms, table, top_k, (k1, b))


def volatile_bm25(
    documents: Sequence[tuple[str, str]], query: str, *, top_k: int
) -> list[tuple[str, float]]:
    """只对本次可见快照排序，避免草稿替换阅读语料缓存或留下编辑中的副本。"""
    terms = Counter(tokenize_bilingual(query))
    if not terms or not documents or top_k <= 0:
        return []
    return _rank(
        documents, terms, _build_postings(documents), top_k, (DEFAULT_BM25_K1, DEFAULT_BM25_B)
    )


def _rank(
    documents: Sequence[tuple[str, str]],
    query_terms: Counter[str],
    table: tuple[dict[str, list[tuple[int, int]]], list[int], float],
    top_k: int,
    weights: tuple[float, float],
) -> list[tuple[str, float]]:
    k1, b = weights
    postings, doc_lengths, avgdl = table
    if avgdl <= 0.0:
        return []

    doc_count = len(documents)
    scores: dict[int, float] = {}
    for term, qtf in query_terms.items():
        term_postings = postings.get(term)
        if not term_postings:
            continue
        idf = math.log(1.0 + (doc_count - len(term_postings) + 0.5) / (len(term_postings) + 0.5))
        for doc_idx, tf in term_postings:
            denom = tf + k1 * (1.0 - b + b * (doc_lengths[doc_idx] / avgdl))
            scores[doc_idx] = scores.get(doc_idx, 0.0) + qtf * idf * (tf * (k1 + 1.0)) / denom

    ranked = sorted(
        (doc_idx for doc_idx, score in scores.items() if score > 0.0),
        key=lambda doc_idx: (-scores[doc_idx], documents[doc_idx][0]),
    )[:top_k]
    return [(documents[doc_idx][0], scores[doc_idx]) for doc_idx in ranked]


def estimate_tokens(text: str) -> int:
    """确定性双语 Token 估算：CJK×1.0 + 英文词×1.3 + 标点×0.5，非空至少 1。"""
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    if not cleaned.strip():
        return 0
    total = 0.0
    for match in _ESTIMATE_UNIT_RE.finditer(cleaned):
        if match.group("cjk") is not None:
            total += CJK_TOKEN_WEIGHT
        elif match.group("word") is not None:
            total += WORD_TOKEN_WEIGHT
        else:
            total += PUNCT_TOKEN_WEIGHT
    return max(1, math.ceil(total))


def detect_academic_intent(query: str) -> set[str]:
    """识别查询是否显式指向公式或表格，供检索结果轻微软加权使用。"""
    if not query.strip():
        return set()
    intents: set[str] = set()
    if _FORMULA_INTENT_RE.search(query):
        intents.add("formula")
    if _TABLE_INTENT_RE.search(query):
        intents.add("table")
    return intents


def _build_postings(
    documents: Sequence[tuple[str, str]],
) -> tuple[dict[str, list[tuple[int, int]]], list[int], float]:
    """一次遍历构建词项倒排表、各块长度与平均文档长度。"""
    postings: dict[str, list[tuple[int, int]]] = {}
    doc_lengths: list[int] = []
    total_len = 0
    for doc_idx, (_chunk_id, text) in enumerate(documents):
        tokens = tokenize_bilingual(text)
        doc_len = len(tokens)
        doc_lengths.append(doc_len)
        total_len += doc_len
        for term, tf in Counter(tokens).items():
            postings.setdefault(term, []).append((doc_idx, tf))
    avgdl = total_len / len(documents) if documents else 0.0
    return postings, doc_lengths, avgdl


@lru_cache(maxsize=2)
def _cached_postings(
    documents: tuple[tuple[str, str], ...],
) -> tuple[dict[str, list[tuple[int, int]]], list[int], float]:
    """以本次查询可见的有序 (块 ID, 检索文本) 为键，内容、范围或顺序变化均重新分词。"""
    return _build_postings(documents)


def clear_search_cache() -> None:
    """永久删除文献时释放进程内的文本与倒排表。"""
    _cached_postings.cache_clear()
