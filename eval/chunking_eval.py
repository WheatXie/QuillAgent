"""阶段 1 分阶段切块对照评测管线、Badcase 自动归因器与汇总报告生成器。

在固定总上下文 Token 预算（默认 1500 tokens）和统一纯标准库中英双语 Okapi BM25 排序器下，
对四套递进切块策略（A/B/C/D）执行分阶段离线对照评测：

    chunks.json -> retrieved.json -> truncated_context.json -> scored.json

支持通过 ``--from-stage`` 从任意阶段秒级重放，无需重跑前序切块或检索；同时对所有未完整
找齐证据的答复题按「解析缺失 -> 切块割裂 -> 召回漏检 -> 排序挤出预算」因果顺序做确定性
归因，并输出 ``summary.json`` 与 ``SUMMARY.md``。

跑法示例：
    uv run --project backend python eval/chunking_eval.py
    uv run --project backend python eval/chunking_eval.py --from-stage truncated --token-budget 1500
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
_BACKEND_SRC = REPO_ROOT / "backend" / "src"
for _path in (EVAL_DIR, _BACKEND_SRC):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from chunk_stage_signals import stage_signals  # noqa: E402
from papers import PAPERS  # noqa: E402 引导 eval 目录路径后导入
from quill_agent.blocks import BlocksDoc, upgrade_doc  # noqa: E402 引导仓库源码路径后导入
from quill_agent.chunking import (  # noqa: E402 引导仓库源码路径后导入
    PARENT_TARGET_CHARS,
    VALID_STRATEGIES,
    Chunk,
    ParentChunk,
    Strategy,
    chunk_reading_doc,
)
from quill_agent.reading_doc import (  # noqa: E402 引导仓库源码路径后导入
    ReadingDoc,
    SourceLocator,
    build_reading_doc,
)

DEFAULT_DATASET = EVAL_DIR / "datasets" / "chunking-pilot.v1.json"
DEFAULT_RUNS_DIR = EVAL_DIR / "runs" / "hybrid"
DEFAULT_OUT_DIR = EVAL_DIR / "report" / "chunking"
DEFAULT_TOKEN_BUDGET = 1500
DEFAULT_TOP_N = 50

StageName = Literal["chunks", "retrieved", "truncated", "scored"]
STAGE_ORDER: tuple[StageName, ...] = ("chunks", "retrieved", "truncated", "scored")

BADCASE_PARSE_MISSING = "解析缺失"
BADCASE_CHUNK_SPLIT = "切块割裂"
BADCASE_RETRIEVAL_MISS = "召回漏检"
BADCASE_BUDGET_SQUEEZED = "排序挤出预算"
BADCASE_BUCKETS: tuple[str, ...] = (
    BADCASE_PARSE_MISSING,
    BADCASE_CHUNK_SPLIT,
    BADCASE_RETRIEVAL_MISS,
    BADCASE_BUDGET_SQUEEZED,
)

# 双语分词与 token 估算正则
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_BILINGUAL_RUN_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[\u4e00-\u9fff]+")
_SUBWORD_SPLIT_RE = re.compile(r"[._-]+")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_ESTIMATE_UNIT_RE = re.compile(
    r"(?P<cjk>[\u4e00-\u9fff])"
    r"|(?P<word>[A-Za-z0-9]+(?:[._'-][A-Za-z0-9]+)*)"
    r"|(?P<punct>[^\s])"
)

# 证据规范化与公式/表格容错匹配正则
_DASH_RE = re.compile(r"[\u2010-\u2015\u2212]")
_SINGLE_QUOTE_RE = re.compile(r"[\u2018\u2019`]")
_DOUBLE_QUOTE_RE = re.compile(r"[\u201c\u201d]")
_LATEX_TAG_RE = re.compile(r"\\tag\s*\{[^{}]*\}")
_LATEX_ENV_RE = re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}")
_LATEX_STYLE_CMD_RE = re.compile(
    r"\\(?:mathbf|pmb|mathrm|text|textrm|textbf|textit|operatorname|mathcal|mathbb|"
    r"mathsf|mathtt|mathit|boldsymbol|bm|left|right|displaystyle|textstyle|"
    r"scriptstyle|scriptscriptstyle|limits|nolimits|bigg?|Bigg?|quad|qquad)\b"
)
_LATEX_SPACE_CMD_RE = re.compile(r"\\[,;:! ]")
_LATEX_OP_RE = re.compile(
    r"\\(log|ln|exp|sin|cos|tan|cot|sec|csc|max|min|argmax|argmin|lim|det|Pr|sup|inf)\b"
)
_LATEX_LEQ_RE = re.compile(r"\\leq?\b")
_LATEX_GEQ_RE = re.compile(r"\\geq?\b")
_LATEX_NEQ_RE = re.compile(r"\\neq?\b")
_MD_TABLE_SEP_LINE_RE = re.compile(
    r"^[ \t]*\|?(?:[ \t]*:?-{2,}:?[ \t]*\|)+[ \t]*:?-{2,}:?[ \t]*\|?[ \t]*$",
    re.MULTILINE,
)
_CORE_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*|[\u4e00-\u9fff]+")
_NUMERIC_TOKEN_RE = re.compile(r"^-?\d+(?:[.,]\d+)?%?$")
_TABLE_SECTION_RE = re.compile(r"^(?:table|表)\s*\d*", re.IGNORECASE)
_FORMULA_SECTION_RE = re.compile(r"^(?:eq\.?|equation|formula|公式)\s*\(?\d*", re.IGNORECASE)
_FORMULA_HINT_RE = re.compile(
    r"\$\$|\\(?:begin|frac|sum|prod|int|mathcal|mathbf|operatorname|leq|geq|cdot|theta|phi|alpha|beta|sigma|lambda|nabla)"
)
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class CorpusDoc:
    """评测语料中的单篇论文元信息。"""

    id: str
    alias: str
    filename: str
    sha256: str
    page_count: int
    title: str = ""


@dataclass(frozen=True, slots=True)
class ProjectSpec:
    """评测项目及其可见文档白名单。"""

    id: str
    name: str
    document_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """单条标注证据（含文档、页码、引用文本与可选结构定位）。"""

    id: str
    document_id: str
    pdf_page: int
    section: str
    quote: str
    locator: dict[str, object]


@dataclass(frozen=True, slots=True)
class CheckedRange:
    """拒答题的人工复核页码范围。"""

    document_id: str
    first_pdf_page: int
    last_pdf_page: int


@dataclass(frozen=True, slots=True)
class ExpectedSpec:
    """单题预期结果：可答题含 evidence_sets，拒答题含 near_miss 线索。"""

    outcome: Literal["answer", "abstain"]
    answer: str = ""
    required_claims: tuple[str, ...] = ()
    evidence_sets: tuple[tuple[str, ...], ...] = ()
    reason: str = ""
    checked_ranges: tuple[CheckedRange, ...] = ()
    near_miss_evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class QuestionItem:
    """单道评测题。"""

    id: str
    project_id: str
    question: str
    tags: tuple[str, ...]
    expected: ExpectedSpec


@dataclass(frozen=True, slots=True)
class EvalDataset:
    """完整评测集。"""

    schema_version: int
    corpus: tuple[CorpusDoc, ...]
    projects: dict[str, ProjectSpec]
    evidence: dict[str, EvidenceItem]
    questions: tuple[QuestionItem, ...]


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    """落盘在 chunks.json 中的单篇阅读流快照。"""

    document_id: str
    file_id: str
    alias: str
    doc_title: str
    markdown: str


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    """可序列化的切块记录，兼容方案 A/B/C/D。"""

    chunk_id: str
    strategy: Strategy
    document_id: str
    file_id: str
    start: int
    end: int
    content: str
    search_text: str
    section_path: tuple[str, ...]
    parent_id: str | None
    source_locators: list[SourceLocator]


@dataclass(frozen=True, slots=True)
class ParentRecord:
    """方案 D 的可序列化父块记录。"""

    parent_id: str
    document_id: str
    file_id: str
    start: int
    end: int
    content: str
    section_path: tuple[str, ...]
    source_locators: list[SourceLocator]


@dataclass(frozen=True, slots=True)
class ChunksArtifact:
    """阶段 1（chunks）产物。"""

    strategy: Strategy
    documents: dict[str, DocumentRecord]
    chunks: list[ChunkRecord]
    parents_by_doc: dict[str, dict[str, ParentRecord]]
    stats: dict[str, float | int]


@dataclass(frozen=True, slots=True)
class RetrievedHit:
    """BM25 候选榜中的单条命中记录，rank 为 1-based 原榜位次。"""

    rank: int
    chunk_id: str
    document_id: str
    file_id: str
    score: float
    parent_id: str | None
    content: str
    source_locators: list[SourceLocator]


@dataclass(frozen=True, slots=True)
class QuestionRetrieval:
    """单题检索结果与真实检索耗时。"""

    question_id: str
    project_id: str
    outcome: Literal["answer", "abstain"]
    latency_ms: float
    hits: list[RetrievedHit]


@dataclass(frozen=True, slots=True)
class RetrievedArtifact:
    """阶段 2（retrieved）产物。"""

    strategy: Strategy
    top_n: int
    questions: list[QuestionRetrieval]


@dataclass(frozen=True, slots=True)
class TruncatedItem:
    """纳入固定 Token 预算上下文的单条内容，保留原榜 1-based 位次。"""

    original_rank: int
    chunk_id: str
    matched_child_ids: tuple[str, ...]
    document_id: str
    file_id: str
    parent_id: str | None
    score: float
    tokens: int
    content: str
    child_contents: tuple[str, ...]
    source_locators: list[SourceLocator]
    child_source_locators: list[SourceLocator]


@dataclass(frozen=True, slots=True)
class TruncatedContext:
    """单题经过固定 Token 预算截断后的上下文结果。"""

    items: list[TruncatedItem]
    used_tokens: int
    token_budget: int
    overflow_first: bool


@dataclass(frozen=True, slots=True)
class QuestionTruncated:
    """单题截断产物。"""

    question_id: str
    project_id: str
    outcome: Literal["answer", "abstain"]
    context: TruncatedContext


@dataclass(frozen=True, slots=True)
class TruncatedArtifact:
    """阶段 3（truncated）产物。"""

    strategy: Strategy
    token_budget: int
    questions: list[QuestionTruncated]


@dataclass(frozen=True, slots=True)
class AnswerQuestionScore:
    """单道可答题的打分与归因明细。"""

    question_id: str
    project_id: str
    tags: tuple[str, ...]
    satisfied: bool
    evidence_recall: float
    mrr: float
    ndcg: float
    evidence_density: float
    first_hit_rank: int | None
    hit_evidence_ids: tuple[str, ...]
    matched_set_index: int | None
    badcase_bucket: str | None
    badcase_detail: dict[str, object]
    used_tokens: int
    overflow_first: bool
    truncated_count: int
    retrieved_count: int
    latency_ms: float
    locator_page_hits: int
    locator_page_total: int
    locator_line_hits: int
    locator_line_total: int
    hit_ranks: tuple[int, ...]
    ideal_count: int


@dataclass(frozen=True, slots=True)
class AbstainQuestionObservation:
    """单道拒答题的检索观测记录（不混入 answer 召回分母）。"""

    question_id: str
    project_id: str
    tags: tuple[str, ...]
    top_score: float
    near_miss_evidence_ids: tuple[str, ...]
    near_miss_hit_ids: tuple[str, ...]
    near_miss_hit: bool
    used_tokens: int
    retrieved_count: int
    truncated_count: int
    latency_ms: float


@dataclass(frozen=True, slots=True)
class ScoredArtifact:
    """阶段 4（scored）产物：聚合指标、归因分布与逐题明细。"""

    strategy: Strategy
    token_budget: int
    top_n: int
    metrics: dict[str, float | int]
    badcase_breakdown: dict[str, dict[str, float | int]]
    answer_questions: list[AnswerQuestionScore]
    abstain_questions: list[AbstainQuestionObservation]


def percentile(values: Sequence[float], pct: float) -> float:
    """按线性插值计算确定性分位数（0..100），空序列返回 0.0。"""
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    clamped = min(100.0, max(0.0, pct))
    pos = (len(ordered) - 1) * (clamped / 100.0)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    weight = pos - lo
    return ordered[lo] * (1.0 - weight) + ordered[hi] * weight


def tokenize_bilingual(text: str) -> list[str]:
    """纯标准库中英双语分词。

    - 去除零宽空格 ``\\u200b`` 后小写化；
    - 英文与数字提取 ``[a-z0-9]+(?:[._-][a-z0-9]+)*``，含分隔符时额外追加子词；
    - 中文（CJK ``\\u4e00-\\u9fff``）提取单字与相邻双字 bigram。
    """
    cleaned = _ZERO_WIDTH_RE.sub("", text).lower()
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


class BM25Index:
    """基于纯标准库实现的统一 Okapi BM25 排序器（默认 k1=1.5, b=0.75）。"""

    def __init__(
        self,
        chunks: Sequence[ChunkRecord],
        *,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        """只从 ``chunk.search_text`` 建倒排索引，保留表头与章节前缀。"""
        self.k1 = k1
        self.b = b
        self._chunks: tuple[ChunkRecord, ...] = tuple(chunks)
        self._doc_lengths: list[int] = []
        self._postings: dict[str, list[tuple[int, int]]] = {}

        total_len = 0
        for doc_idx, chunk in enumerate(self._chunks):
            tokens = tokenize_bilingual(chunk.search_text)
            doc_len = len(tokens)
            self._doc_lengths.append(doc_len)
            total_len += doc_len
            for term, tf in Counter(tokens).items():
                self._postings.setdefault(term, []).append((doc_idx, tf))

        doc_count = len(self._chunks)
        self._avgdl = (total_len / doc_count) if doc_count > 0 else 0.0
        self._idf: dict[str, float] = {
            term: math.log(1.0 + (doc_count - len(postings) + 0.5) / (len(postings) + 0.5))
            for term, postings in self._postings.items()
        }

    def search(
        self,
        query: str,
        *,
        allowed_document_ids: AbstractSet[str] | None = None,
        top_n: int = DEFAULT_TOP_N,
    ) -> tuple[list[RetrievedHit], float]:
        """按项目白名单过滤并执行 BM25 检索，返回 ``(候选榜, 耗时 ms)``。"""
        t0 = time.perf_counter()
        if not self._chunks or top_n <= 0 or self._avgdl <= 0.0:
            return [], (time.perf_counter() - t0) * 1000.0

        query_terms = Counter(tokenize_bilingual(query))
        if not query_terms:
            return [], (time.perf_counter() - t0) * 1000.0

        scores: dict[int, float] = {}
        k1 = self.k1
        b = self.b
        avgdl = self._avgdl

        for term, qtf in query_terms.items():
            postings = self._postings.get(term)
            if not postings:
                continue
            idf = self._idf[term]
            for doc_idx, tf in postings:
                chunk = self._chunks[doc_idx]
                if (
                    allowed_document_ids is not None
                    and chunk.document_id not in allowed_document_ids
                ):
                    continue
                doc_len = self._doc_lengths[doc_idx]
                denom = tf + k1 * (1.0 - b + b * (doc_len / avgdl))
                scores[doc_idx] = scores.get(doc_idx, 0.0) + qtf * idf * (tf * (k1 + 1.0)) / denom

        ranked_indices = sorted(
            (doc_idx for doc_idx, score in scores.items() if score > 0.0),
            key=lambda doc_idx: (-scores[doc_idx], self._chunks[doc_idx].chunk_id),
        )[:top_n]

        hits = [
            RetrievedHit(
                rank=rank,
                chunk_id=self._chunks[doc_idx].chunk_id,
                document_id=self._chunks[doc_idx].document_id,
                file_id=self._chunks[doc_idx].file_id,
                score=scores[doc_idx],
                parent_id=self._chunks[doc_idx].parent_id,
                content=self._chunks[doc_idx].content,
                source_locators=list(self._chunks[doc_idx].source_locators),
            )
            for rank, doc_idx in enumerate(ranked_indices, start=1)
        ]
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return hits, elapsed_ms


def estimate_tokens(text: str) -> int:
    """确定性中英双语 Token 估算。

    每个 CJK 字符按 1.0、英文单词/数字按 1.3、其余非空白标点符号按 0.5 累加并向上取整；
    非空串至少为 1，纯空白或空串为 0。
    """
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    if not cleaned.strip():
        return 0
    total = 0.0
    for match in _ESTIMATE_UNIT_RE.finditer(cleaned):
        if match.group("cjk") is not None:
            total += 1.0
        elif match.group("word") is not None:
            total += 1.3
        else:
            total += 0.5
    return max(1, math.ceil(total))


def _merge_parent_child_hit(existing: TruncatedItem, hit: RetrievedHit) -> TruncatedItem:
    """将命中的同父块后续子块定位信息合并到已展开的父块项，不重复占预算。"""
    return TruncatedItem(
        original_rank=existing.original_rank,
        chunk_id=existing.chunk_id,
        matched_child_ids=(*existing.matched_child_ids, hit.chunk_id),
        document_id=existing.document_id,
        file_id=existing.file_id,
        parent_id=existing.parent_id,
        score=existing.score,
        tokens=existing.tokens,
        content=existing.content,
        child_contents=(*existing.child_contents, hit.content),
        source_locators=list(existing.source_locators),
        child_source_locators=[*existing.child_source_locators, *hit.source_locators],
    )


def _resolve_hit_context(
    hit: RetrievedHit,
    parents_by_doc: Mapping[str, Mapping[str, ParentRecord]],
) -> tuple[str, list[SourceLocator], tuple[str, str] | None]:
    """根据策略决定待计费上下文文本与定位集合（方案 D 展开父块）。"""
    if hit.parent_id is not None:
        parent = parents_by_doc.get(hit.document_id, {}).get(hit.parent_id)
        if parent is not None:
            return parent.content, list(parent.source_locators), (hit.document_id, hit.parent_id)
    return hit.content, list(hit.source_locators), None


def truncate_to_budget(
    retrieved_hits: Sequence[RetrievedHit],
    parents_by_doc: Mapping[str, Mapping[str, ParentRecord]],
    token_budget: int = DEFAULT_TOKEN_BUDGET,
) -> TruncatedContext:
    """按检索顺序在固定总 Token 预算内截断上下文，保留原榜 1-based 位次。

    - 方案 D 命中带 ``parent_id`` 的子块时展开父块计费，同题内同 ``parent_id`` 仅计费一次；
    - 若第 1 条本身超过预算，允许保底保留并标记 ``overflow_first=True``；
    - 其余后续项严格按 ``used_tokens + item_tokens <= token_budget`` 截断。
    """
    selected: list[TruncatedItem] = []
    parent_slot: dict[tuple[str, str], int] = {}
    used_tokens = 0
    overflow_first = False

    for hit in retrieved_hits:
        content, locators, parent_key = _resolve_hit_context(hit, parents_by_doc)
        if parent_key is not None and parent_key in parent_slot:
            slot_idx = parent_slot[parent_key]
            selected[slot_idx] = _merge_parent_child_hit(selected[slot_idx], hit)
            continue

        item_tokens = estimate_tokens(content)
        if not selected:
            overflow_first = item_tokens > token_budget
        elif used_tokens + item_tokens > token_budget:
            break

        item = TruncatedItem(
            original_rank=hit.rank,
            chunk_id=hit.chunk_id,
            matched_child_ids=(hit.chunk_id,),
            document_id=hit.document_id,
            file_id=hit.file_id,
            parent_id=hit.parent_id if parent_key is not None else None,
            score=hit.score,
            tokens=item_tokens,
            content=content,
            child_contents=(hit.content,),
            source_locators=locators,
            child_source_locators=list(hit.source_locators),
        )
        if parent_key is not None:
            parent_slot[parent_key] = len(selected)
        selected.append(item)
        used_tokens += item_tokens

    return TruncatedContext(
        items=selected,
        used_tokens=used_tokens,
        token_budget=token_budget,
        overflow_first=overflow_first,
    )


def normalize_for_match(text: str) -> str:
    """对证据引用与分块文本执行容错规范化，屏蔽格式/LaTeX/Markdown 表格噪声。"""
    normalized = unicodedata.normalize("NFKC", text)
    normalized = _ZERO_WIDTH_RE.sub("", normalized)
    normalized = _DASH_RE.sub("-", normalized)
    normalized = _SINGLE_QUOTE_RE.sub("'", normalized)
    normalized = _DOUBLE_QUOTE_RE.sub('"', normalized)
    normalized = _LATEX_TAG_RE.sub(" ", normalized)
    normalized = _LATEX_ENV_RE.sub(" ", normalized)
    normalized = normalized.replace("$$", " ").replace("$", " ")
    normalized = _LATEX_STYLE_CMD_RE.sub(" ", normalized)
    normalized = _LATEX_SPACE_CMD_RE.sub(" ", normalized)
    normalized = _LATEX_LEQ_RE.sub("<=", normalized)
    normalized = _LATEX_GEQ_RE.sub(">=", normalized)
    normalized = _LATEX_NEQ_RE.sub("!=", normalized)
    normalized = normalized.replace("\\_", "_")
    normalized = _LATEX_OP_RE.sub(r"\1", normalized)
    normalized = _MD_TABLE_SEP_LINE_RE.sub(" ", normalized)
    normalized = normalized.replace("\\|", " ").replace("|", " ")
    return _WS_RE.sub(" ", normalized).strip().lower()


def _compact_text(normalized: str, *, strip_braces: bool = False) -> str:
    """压缩规范化串中的所有空白（公式模式下同时剥离花括号与对齐符）。"""
    compact = _WS_RE.sub("", normalized)
    if strip_braces:
        compact = compact.replace("{", "").replace("}", "").replace("&", "")
    return compact


def is_table_evidence(evidence: EvidenceItem) -> bool:
    """判断证据是否属于表格类（显式 locator.table、章节表号或多数值行）。"""
    locator = evidence.locator
    if "table" in locator or locator.get("type") == "table":
        return True
    if _TABLE_SECTION_RE.match(evidence.section.strip()):
        return True
    tokens = _CORE_TOKEN_RE.findall(normalize_for_match(evidence.quote))
    numeric_count = sum(1 for tok in tokens if _NUMERIC_TOKEN_RE.match(tok))
    return numeric_count >= 3


def is_formula_evidence(evidence: EvidenceItem) -> bool:
    """判断证据是否属于公式类。"""
    locator = evidence.locator
    if "formula" in locator or "equation" in locator:
        return True
    if locator.get("type") in {"formula", "equation"}:
        return True
    if _FORMULA_SECTION_RE.match(evidence.section.strip()):
        return True
    return bool(_FORMULA_HINT_RE.search(evidence.quote))


def is_atomic_evidence(evidence: EvidenceItem) -> bool:
    """判断证据是否为公式或表格整块（这类块不强制要求行级 line_start/line_end）。"""
    return is_table_evidence(evidence) or is_formula_evidence(evidence)


def _window_covers_counts(
    all_tokens: Sequence[str],
    needed: Counter[str],
    window_size: int,
) -> bool:
    """检查滑动窗口内是否完整覆盖目标 token 多重集。"""
    if len(all_tokens) <= window_size:
        whole = Counter(all_tokens)
        return all(whole[tok] >= count for tok, count in needed.items())

    window = Counter(all_tokens[:window_size])
    if all(window[tok] >= count for tok, count in needed.items()):
        return True
    for idx in range(window_size, len(all_tokens)):
        window[all_tokens[idx]] += 1
        outgoing = all_tokens[idx - window_size]
        window[outgoing] -= 1
        if window[outgoing] <= 0:
            del window[outgoing]
        if all(window[tok] >= count for tok, count in needed.items()):
            return True
    return False


def _table_tokens_cooccur(core_tokens: Sequence[str], text: str) -> bool:
    """检查表格核心 token 集合是否在单行或紧凑局部窗口内完整共现。"""
    if len(core_tokens) < 2:
        return False
    needed = Counter(core_tokens)
    for raw_line in text.splitlines():
        line_norm = normalize_for_match(raw_line)
        if not line_norm:
            continue
        line_counts = Counter(_CORE_TOKEN_RE.findall(line_norm))
        if all(line_counts[tok] >= count for tok, count in needed.items()):
            return True

    all_tokens = _CORE_TOKEN_RE.findall(normalize_for_match(text))
    window_size = max(len(core_tokens) * 3, 24)
    return _window_covers_counts(all_tokens, needed, window_size)


def _match_compact_or_table(
    evidence: EvidenceItem, norm_quote: str, norm_text: str, raw_text: str
) -> bool:
    """在标准子串未命中时，执行公式紧凑匹配、去空白紧凑匹配与表格行局部共现匹配。"""
    if is_formula_evidence(evidence):
        compact_q = _compact_text(norm_quote, strip_braces=True)
        compact_t = _compact_text(norm_text, strip_braces=True)
        if len(compact_q) >= 2 and compact_q in compact_t:
            return True

    compact_quote = _compact_text(norm_quote, strip_braces=False)
    has_cjk = bool(_CJK_CHAR_RE.search(compact_quote))
    if (has_cjk and len(compact_quote) >= 4) or len(compact_quote) >= 8:
        compact_text = _compact_text(norm_text, strip_braces=False)
        if compact_quote in compact_text:
            return True

    if is_table_evidence(evidence):
        core_tokens = _CORE_TOKEN_RE.findall(norm_quote)
        return _table_tokens_cooccur(core_tokens, raw_text)
    return False


def match_evidence_in_text(evidence: EvidenceItem, text: str) -> bool:
    """判断文本中是否完整包含目标证据（含公式与 Markdown 表格容错）。"""
    if not evidence.quote.strip() or not text.strip():
        return False
    norm_quote = normalize_for_match(evidence.quote)
    norm_text = normalize_for_match(text)
    if not norm_quote or not norm_text:
        return False
    if norm_quote in norm_text:
        return True
    return _match_compact_or_table(evidence, norm_quote, norm_text, text)


def check_locator_fidelity(
    evidence: EvidenceItem,
    item: TruncatedItem,
) -> tuple[bool, bool | None]:
    """核验命中项的定位保真度，返回 ``(页码是否保真, 行定位是否覆盖或 None)``。

    对方案 D：若证据直接落在命中的子块文本内，优先核验子块 ``child_source_locators``，
    否则核验展开后的父块 ``source_locators``。整块公式/表格证据的行定位返回 ``None``。
    """
    locators = item.source_locators
    if item.parent_id is not None and item.child_source_locators:
        in_child = any(
            match_evidence_in_text(evidence, child_text) for child_text in item.child_contents
        )
        if in_child:
            locators = item.child_source_locators

    valid_file_ids = {evidence.document_id, item.file_id}
    page_locators = [
        loc
        for loc in locators
        if loc["file_id"] in valid_file_ids and loc["page"] == evidence.pdf_page
    ]
    page_ok = bool(page_locators)

    if is_atomic_evidence(evidence):
        return page_ok, None

    line_pool = page_locators or locators
    line_ok = any(
        loc["line_start"] is not None and loc["line_end"] is not None for loc in line_pool
    )
    return page_ok, line_ok


def evaluate_evidence_sets(
    evidence_sets: Sequence[Sequence[str]],
    hit_evidence_ids: AbstractSet[str],
) -> tuple[bool, float, int | None]:
    """按内层 AND、外层 OR 判定完整证据找齐与最优证据集合召回率。"""
    if not evidence_sets:
        return False, 0.0, None

    best_recall = 0.0
    matched_idx: int | None = None
    for idx, ev_set in enumerate(evidence_sets):
        if not ev_set:
            continue
        matched = sum(1 for ev_id in ev_set if ev_id in hit_evidence_ids)
        ratio = matched / len(ev_set)
        best_recall = max(best_recall, ratio)
        if matched == len(ev_set) and matched_idx is None:
            matched_idx = idx

    return matched_idx is not None, best_recall, matched_idx


def compute_mrr(ranked_relevance: Sequence[tuple[int, int]]) -> tuple[float, int | None]:
    """基于原榜 1-based 位次计算保留噪声位的 MRR，严禁重排压缩位次。"""
    hit_ranks = [rank for rank, rel in ranked_relevance if rel > 0 and rank >= 1]
    if not hit_ranks:
        return 0.0, None
    first_rank = min(hit_ranks)
    return 1.0 / first_rank, first_rank


def compute_ndcg(
    ranked_relevance: Sequence[tuple[int, int]],
    ideal_relevant_count: int,
) -> float:
    """基于原榜 1-based 位次计算保留噪声位的二元 NDCG。"""
    dcg = sum(1.0 / math.log2(rank + 1) for rank, rel in ranked_relevance if rel > 0 and rank >= 1)
    if dcg <= 0.0:
        return 0.0
    hit_count = sum(1 for rank, rel in ranked_relevance if rel > 0 and rank >= 1)
    ideal_k = max(hit_count, ideal_relevant_count)
    if ideal_k <= 0:
        return 0.0
    idcg = sum(1.0 / math.log2(pos + 1) for pos in range(1, ideal_k + 1))
    return min(1.0, dcg / idcg) if idcg > 0.0 else 0.0


def _chunks_by_doc(chunks: Sequence[ChunkRecord]) -> dict[str, list[ChunkRecord]]:
    """按 document_id 分组切块列表，加速单文档检查与归因。"""
    grouped: dict[str, list[ChunkRecord]] = {}
    for chunk in chunks:
        grouped.setdefault(chunk.document_id, []).append(chunk)
    return grouped


def _evidence_in_single_unit(
    ev: EvidenceItem,
    doc_chunks: Sequence[ChunkRecord],
    doc_parents: Mapping[str, ParentRecord],
) -> bool:
    """判断单条证据是否完整落在某一个 Chunk（方案 D 含展开后的 ParentChunk）内。"""
    if any(match_evidence_in_text(ev, chunk.content) for chunk in doc_chunks):
        return True
    return any(match_evidence_in_text(ev, parent.content) for parent in doc_parents.values())


def _evidence_in_retrieved(
    ev: EvidenceItem,
    retrieved_hits: Sequence[RetrievedHit],
    parents_by_doc: Mapping[str, Mapping[str, ParentRecord]],
) -> bool:
    """判断单条证据是否存在于 BM25 候选榜（方案 D 按展开后父块判定）。"""
    for hit in retrieved_hits:
        if hit.document_id != ev.document_id:
            continue
        text = hit.content
        if hit.parent_id is not None:
            parent = parents_by_doc.get(hit.document_id, {}).get(hit.parent_id)
            if parent is not None:
                text = parent.content
        if match_evidence_in_text(ev, text):
            return True
    return False


def _has_complete_set(
    evidence_sets: Sequence[Sequence[str]],
    satisfied_ids: AbstractSet[str],
) -> bool:
    """是否存在任意一组非空 evidence_set 全部满足。"""
    return any(
        bool(ev_set) and all(ev_id in satisfied_ids for ev_id in ev_set) for ev_set in evidence_sets
    )


def attribute_badcase(
    question: QuestionItem,
    evidence_by_id: Mapping[str, EvidenceItem],
    chunks_artifact: ChunksArtifact,
    retrieved_hits: Sequence[RetrievedHit],
    *,
    doc_chunks_map: Mapping[str, Sequence[ChunkRecord]] | None = None,
) -> tuple[str, dict[str, object]]:
    """对未完整找齐证据的可答题按上游到下游顺序执行确定性 Badcase 归因。"""
    ev_sets = question.expected.evidence_sets
    target_ids = sorted({ev_id for ev_set in ev_sets for ev_id in ev_set})
    chunks_map = (
        doc_chunks_map if doc_chunks_map is not None else _chunks_by_doc(chunks_artifact.chunks)
    )

    in_reading: set[str] = set()
    for ev_id in target_ids:
        ev = evidence_by_id[ev_id]
        doc_rec = chunks_artifact.documents.get(ev.document_id)
        if doc_rec is not None and match_evidence_in_text(ev, doc_rec.markdown):
            in_reading.add(ev_id)

    if not _has_complete_set(ev_sets, in_reading):
        return BADCASE_PARSE_MISSING, {
            "missing_in_reading_doc": [e for e in target_ids if e not in in_reading],
        }

    in_unit: set[str] = set()
    for ev_id in in_reading:
        ev = evidence_by_id[ev_id]
        doc_chunks = chunks_map.get(ev.document_id, ())
        doc_parents = chunks_artifact.parents_by_doc.get(ev.document_id, {})
        if _evidence_in_single_unit(ev, doc_chunks, doc_parents):
            in_unit.add(ev_id)

    if not _has_complete_set(ev_sets, in_unit):
        return BADCASE_CHUNK_SPLIT, {
            "split_across_chunks": [e for e in sorted(in_reading) if e not in in_unit],
        }

    in_retrieved: set[str] = set()
    for ev_id in in_unit:
        ev = evidence_by_id[ev_id]
        if _evidence_in_retrieved(ev, retrieved_hits, chunks_artifact.parents_by_doc):
            in_retrieved.add(ev_id)

    if not _has_complete_set(ev_sets, in_retrieved):
        return BADCASE_RETRIEVAL_MISS, {
            "missed_by_bm25": [e for e in sorted(in_unit) if e not in in_retrieved],
        }

    return BADCASE_BUDGET_SQUEEZED, {
        "retrieved_evidence_ids": sorted(in_retrieved),
    }


def _count_corpus_relevant_units(
    target_ev_ids: AbstractSet[str],
    allowed_doc_ids: AbstractSet[str],
    evidence_by_id: Mapping[str, EvidenceItem],
    chunks_artifact: ChunksArtifact,
    doc_chunks_map: Mapping[str, Sequence[ChunkRecord]],
) -> int:
    """统计项目候选范围内最多可命中的独立证据块数（方案 D 按去重父块计）。"""
    ev_by_doc: dict[str, list[EvidenceItem]] = {}
    for ev_id in target_ev_ids:
        ev = evidence_by_id[ev_id]
        if ev.document_id in allowed_doc_ids:
            ev_by_doc.setdefault(ev.document_id, []).append(ev)

    count = 0
    for doc_id, evs in ev_by_doc.items():
        parents = chunks_artifact.parents_by_doc.get(doc_id, {})
        if parents:
            for parent in parents.values():
                if any(match_evidence_in_text(ev, parent.content) for ev in evs):
                    count += 1
        else:
            for chunk in doc_chunks_map.get(doc_id, ()):
                if any(match_evidence_in_text(ev, chunk.content) for ev in evs):
                    count += 1
    return count


def _score_answer_question(
    question: QuestionItem,
    dataset: EvalDataset,
    chunks_artifact: ChunksArtifact,
    *,
    retrieval: QuestionRetrieval,
    truncated: QuestionTruncated,
    doc_chunks_map: Mapping[str, Sequence[ChunkRecord]],
) -> AnswerQuestionScore:
    """对单道可答题计算全部检索、定位与归因指标。"""
    target_ev_ids = {ev_id for ev_set in question.expected.evidence_sets for ev_id in ev_set}
    all_hit_ev_ids: set[str] = set()
    ranked_relevance: list[tuple[int, int]] = []
    page_hits = 0
    page_total = 0
    line_hits = 0
    line_total = 0

    for item in truncated.context.items:
        item_hits: list[EvidenceItem] = []
        for ev_id in sorted(target_ev_ids):
            ev = dataset.evidence[ev_id]
            if item.document_id == ev.document_id and match_evidence_in_text(ev, item.content):
                item_hits.append(ev)
                all_hit_ev_ids.add(ev_id)
                page_ok, line_ok = check_locator_fidelity(ev, item)
                page_total += 1
                page_hits += int(page_ok)
                if line_ok is not None:
                    line_total += 1
                    line_hits += int(line_ok)
        ranked_relevance.append((item.original_rank, 1 if item_hits else 0))

    satisfied, ev_recall, matched_set_index = evaluate_evidence_sets(
        question.expected.evidence_sets, all_hit_ev_ids
    )
    mrr, first_hit_rank = compute_mrr(ranked_relevance)

    project = dataset.projects[question.project_id]
    corpus_rel_units = _count_corpus_relevant_units(
        target_ev_ids,
        set(project.document_ids),
        dataset.evidence,
        chunks_artifact,
        doc_chunks_map,
    )
    ideal_k = min(len(truncated.context.items), corpus_rel_units)
    ndcg = compute_ndcg(ranked_relevance, ideal_k)

    total_ctx_chars = sum(len(item.content.strip()) for item in truncated.context.items)
    matched_quote_chars = sum(
        len(dataset.evidence[ev_id].quote.strip()) for ev_id in all_hit_ev_ids
    )
    density = min(1.0, matched_quote_chars / total_ctx_chars) if total_ctx_chars > 0 else 0.0

    badcase_bucket: str | None = None
    badcase_detail: dict[str, object] = {}
    if not satisfied:
        badcase_bucket, badcase_detail = attribute_badcase(
            question,
            dataset.evidence,
            chunks_artifact,
            retrieval.hits,
            doc_chunks_map=doc_chunks_map,
        )

    return AnswerQuestionScore(
        question_id=question.id,
        project_id=question.project_id,
        tags=question.tags,
        satisfied=satisfied,
        evidence_recall=ev_recall,
        mrr=mrr,
        ndcg=ndcg,
        evidence_density=density,
        first_hit_rank=first_hit_rank,
        hit_evidence_ids=tuple(sorted(all_hit_ev_ids)),
        matched_set_index=matched_set_index,
        badcase_bucket=badcase_bucket,
        badcase_detail=badcase_detail,
        used_tokens=truncated.context.used_tokens,
        overflow_first=truncated.context.overflow_first,
        truncated_count=len(truncated.context.items),
        retrieved_count=len(retrieval.hits),
        latency_ms=retrieval.latency_ms,
        locator_page_hits=page_hits,
        locator_page_total=page_total,
        locator_line_hits=line_hits,
        locator_line_total=line_total,
        hit_ranks=tuple(rank for rank, rel in ranked_relevance if rel),
        ideal_count=ideal_k,
    )


def _observe_abstain_question(
    question: QuestionItem,
    dataset: EvalDataset,
    retrieval: QuestionRetrieval,
    truncated: QuestionTruncated,
) -> AbstainQuestionObservation:
    """记录单道拒答题的最高分与 near-miss 证据召回观测。"""
    near_miss_ids = question.expected.near_miss_evidence_ids
    hit_ids: set[str] = set()
    for ev_id in near_miss_ids:
        ev = dataset.evidence.get(ev_id)
        if ev is None:
            continue
        for item in truncated.context.items:
            if item.document_id == ev.document_id and match_evidence_in_text(ev, item.content):
                hit_ids.add(ev_id)
                break

    top_score = retrieval.hits[0].score if retrieval.hits else 0.0
    return AbstainQuestionObservation(
        question_id=question.id,
        project_id=question.project_id,
        tags=question.tags,
        top_score=top_score,
        near_miss_evidence_ids=near_miss_ids,
        near_miss_hit_ids=tuple(sorted(hit_ids)),
        near_miss_hit=bool(hit_ids),
        used_tokens=truncated.context.used_tokens,
        retrieved_count=len(retrieval.hits),
        truncated_count=len(truncated.context.items),
        latency_ms=retrieval.latency_ms,
    )


def score_strategy(
    dataset: EvalDataset,
    chunks_artifact: ChunksArtifact,
    retrieved_artifact: RetrievedArtifact,
    truncated_artifact: TruncatedArtifact,
) -> ScoredArtifact:
    """汇总单个切块策略在全部评测题上的核心指标、效率统计与 Badcase 归因分布。"""
    retrieval_by_q = {q.question_id: q for q in retrieved_artifact.questions}
    truncated_by_q = {q.question_id: q for q in truncated_artifact.questions}
    doc_chunks_map = _chunks_by_doc(chunks_artifact.chunks)

    answer_scores: list[AnswerQuestionScore] = []
    abstain_obs: list[AbstainQuestionObservation] = []
    latencies: list[float] = []

    for question in dataset.questions:
        retrieval = retrieval_by_q[question.id]
        truncated = truncated_by_q[question.id]
        latencies.append(retrieval.latency_ms)
        if question.expected.outcome == "answer":
            answer_scores.append(
                _score_answer_question(
                    question,
                    dataset,
                    chunks_artifact,
                    retrieval=retrieval,
                    truncated=truncated,
                    doc_chunks_map=doc_chunks_map,
                )
            )
        else:
            abstain_obs.append(_observe_abstain_question(question, dataset, retrieval, truncated))

    ans_count = len(answer_scores)
    satisfied_count = sum(1 for item in answer_scores if item.satisfied)
    badcase_count = ans_count - satisfied_count
    page_hits = sum(item.locator_page_hits for item in answer_scores)
    page_total = sum(item.locator_page_total for item in answer_scores)
    line_hits = sum(item.locator_line_hits for item in answer_scores)
    line_total = sum(item.locator_line_total for item in answer_scores)

    def _avg(values: Sequence[float]) -> float:
        return (sum(values) / len(values)) if values else 0.0

    metrics: dict[str, float | int] = {
        "evidence_set_recall": satisfied_count / ans_count if ans_count else 0.0,
        "evidence_recall": _avg([item.evidence_recall for item in answer_scores]),
        "mrr": _avg([item.mrr for item in answer_scores]),
        "ndcg": _avg([item.ndcg for item in answer_scores]),
        "evidence_density": _avg([item.evidence_density for item in answer_scores]),
        "locator_page_fidelity": (page_hits / page_total) if page_total else 0.0,
        "locator_line_coverage": (line_hits / line_total) if line_total else 0.0,
        "chunk_count": int(chunks_artifact.stats["chunk_count"]),
        "parent_count": int(chunks_artifact.stats["parent_count"]),
        "avg_chunk_chars": float(chunks_artifact.stats["avg_chunk_chars"]),
        "p95_chunk_chars": float(chunks_artifact.stats["p95_chunk_chars"]),
        "p50_ms": percentile(latencies, 50.0),
        "p95_ms": percentile(latencies, 95.0),
        "answer_question_count": ans_count,
        "abstain_question_count": len(abstain_obs),
        "satisfied_count": satisfied_count,
        "badcase_count": badcase_count,
    }

    bucket_counts = Counter(
        item.badcase_bucket for item in answer_scores if item.badcase_bucket is not None
    )
    badcase_breakdown: dict[str, dict[str, float | int]] = {}
    for bucket in BADCASE_BUCKETS:
        cnt = bucket_counts.get(bucket, 0)
        badcase_breakdown[bucket] = {
            "count": cnt,
            "ratio_of_badcases": (cnt / badcase_count) if badcase_count else 0.0,
            "ratio_of_answers": (cnt / ans_count) if ans_count else 0.0,
        }

    return ScoredArtifact(
        strategy=chunks_artifact.strategy,
        token_budget=truncated_artifact.token_budget,
        top_n=retrieved_artifact.top_n,
        metrics=metrics,
        badcase_breakdown=badcase_breakdown,
        answer_questions=answer_scores,
        abstain_questions=abstain_obs,
    )


def parse_dataset(raw: Mapping[str, object]) -> EvalDataset:
    """将已反序列化的评测集 JSON 字典解析为强类型 ``EvalDataset``。"""
    corpus_rows = cast(list[dict[str, object]], raw.get("corpus") or [])
    corpus = tuple(
        CorpusDoc(
            id=str(row["id"]),
            alias=str(row.get("alias") or ""),
            filename=str(row.get("filename") or ""),
            sha256=str(row.get("sha256") or ""),
            page_count=int(cast(int, row.get("page_count") or 0)),
            title=str(row.get("title") or ""),
        )
        for row in corpus_rows
    )

    project_rows = cast(list[dict[str, object]], raw.get("projects") or [])
    projects = {
        str(row["id"]): ProjectSpec(
            id=str(row["id"]),
            name=str(row.get("name") or row["id"]),
            document_ids=tuple(
                str(doc_id) for doc_id in cast(list[object], row.get("document_ids") or [])
            ),
        )
        for row in project_rows
    }

    evidence_rows = cast(list[dict[str, object]], raw.get("evidence") or [])
    evidence = {
        str(row["id"]): EvidenceItem(
            id=str(row["id"]),
            document_id=str(row["document_id"]),
            pdf_page=int(cast(int, row.get("pdf_page") or 0)),
            section=str(row.get("section") or ""),
            quote=str(row.get("quote") or ""),
            locator=dict(cast(dict[str, object], row.get("locator") or {})),
        )
        for row in evidence_rows
    }

    question_rows = cast(list[dict[str, object]], raw.get("questions") or [])
    questions: list[QuestionItem] = []
    for row in question_rows:
        exp_raw = cast(dict[str, object], row.get("expected") or {})
        outcome_str = str(exp_raw.get("outcome") or "answer")
        outcome: Literal["answer", "abstain"] = "abstain" if outcome_str == "abstain" else "answer"
        raw_sets = cast(list[list[object]], exp_raw.get("evidence_sets") or [])
        raw_ranges = cast(list[dict[str, object]], exp_raw.get("checked_ranges") or [])
        expected = ExpectedSpec(
            outcome=outcome,
            answer=str(exp_raw.get("answer") or ""),
            required_claims=tuple(
                str(c) for c in cast(list[object], exp_raw.get("required_claims") or [])
            ),
            evidence_sets=tuple(tuple(str(ev_id) for ev_id in ev_set) for ev_set in raw_sets),
            reason=str(exp_raw.get("reason") or ""),
            checked_ranges=tuple(
                CheckedRange(
                    document_id=str(rng["document_id"]),
                    first_pdf_page=int(cast(int, rng.get("first_pdf_page") or 1)),
                    last_pdf_page=int(cast(int, rng.get("last_pdf_page") or 1)),
                )
                for rng in raw_ranges
            ),
            near_miss_evidence_ids=tuple(
                str(ev_id)
                for ev_id in cast(list[object], exp_raw.get("near_miss_evidence_ids") or [])
            ),
        )
        questions.append(
            QuestionItem(
                id=str(row["id"]),
                project_id=str(row["project_id"]),
                question=str(row["question"]),
                tags=tuple(str(tag) for tag in cast(list[object], row.get("tags") or [])),
                expected=expected,
            )
        )

    return EvalDataset(
        schema_version=int(cast(int, raw.get("schema_version") or 1)),
        corpus=corpus,
        projects=projects,
        evidence=evidence,
        questions=tuple(questions),
    )


def load_dataset(path: Path) -> EvalDataset:
    """从磁盘加载评测集 JSON 文件。"""
    raw = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
    return parse_dataset(raw)


def resolve_snapshot_path(corpus_doc: CorpusDoc, runs_dir: Path) -> Path:
    """按 alias、eval/papers.py 文件名映射或 doc_id 前缀定位融合快照 JSON 路径。"""
    candidates: list[Path] = []
    if corpus_doc.alias:
        candidates.append(runs_dir / f"{corpus_doc.alias}.json")

    if corpus_doc.filename:
        for paper in PAPERS:
            if paper.filename == corpus_doc.filename:
                candidates.append(runs_dir / f"{paper.alias}.json")
        candidates.append(runs_dir / f"{Path(corpus_doc.filename).stem}.json")

    candidates.append(runs_dir / f"{corpus_doc.id}.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    prefixed = sorted(runs_dir.glob(f"{corpus_doc.id}-*.json"))
    if prefixed:
        return prefixed[0]

    raise FileNotFoundError(
        f"找不到论文 {corpus_doc.id!r} (alias={corpus_doc.alias!r}) 的融合快照，目录：{runs_dir}"
    )


def input_fingerprints(dataset_path: Path, runs_dir: Path) -> dict[str, str]:
    """绑定实际输入的题集和有序快照文件，摘要不含文件名与文献内容。"""
    raw = dataset_path.read_bytes()
    documents = parse_dataset(json.loads(raw)).corpus
    hashes = [
        hashlib.sha256(resolve_snapshot_path(doc, runs_dir).read_bytes()).hexdigest()
        for doc in documents
    ]
    return {
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
        "snapshots_sha256": hashlib.sha256(json.dumps(hashes).encode()).hexdigest(),
    }


def _extract_doc_title(blocks_doc: BlocksDoc, corpus_doc: CorpusDoc) -> str:
    """优先取 corpus 标题，否则提取首页首个标题块文本，最后退回 alias/id。"""
    if corpus_doc.title.strip():
        return corpus_doc.title.strip()
    for block in blocks_doc["blocks"]:
        if block["type"] == "title" and block["text"].strip():
            return " ".join(block["text"].split())
    return corpus_doc.alias or corpus_doc.id


def load_reading_doc_from_snapshot(
    corpus_doc: CorpusDoc,
    runs_dir: Path,
) -> tuple[ReadingDoc, str]:
    """加载融合快照并补齐缺失的 file_id/parse_revision/file_hash，构建 ReadingDoc。"""
    snapshot_path = resolve_snapshot_path(corpus_doc, runs_dir)
    raw = cast(dict[str, object], json.loads(snapshot_path.read_text(encoding="utf-8")))
    if not raw.get("file_id"):
        raw["file_id"] = corpus_doc.id
    if not raw.get("parse_revision"):
        raw["parse_revision"] = 1
    file_hash = str(raw.get("file_hash") or corpus_doc.sha256 or "")
    blocks_doc = upgrade_doc(raw)
    reading_doc = build_reading_doc(blocks_doc, file_hash=file_hash)
    doc_title = _extract_doc_title(blocks_doc, corpus_doc)
    return reading_doc, doc_title


def _to_chunk_record(chunk: Chunk, document_id: str) -> ChunkRecord:
    """将 quill_agent.chunking.Chunk 转为评测可序列化 ChunkRecord。"""
    return ChunkRecord(
        chunk_id=chunk.chunk_id,
        strategy=chunk.strategy,
        document_id=document_id,
        file_id=chunk.file_id,
        start=chunk.start,
        end=chunk.end,
        content=chunk.content,
        search_text=chunk.search_text,
        section_path=chunk.section_path,
        parent_id=chunk.parent_id,
        source_locators=list(chunk.source_locators),
    )


def _to_parent_record(parent: ParentChunk, document_id: str) -> ParentRecord:
    """将 quill_agent.chunking.ParentChunk 转为评测可序列化 ParentRecord。"""
    return ParentRecord(
        parent_id=parent.parent_id,
        document_id=document_id,
        file_id=parent.file_id,
        start=parent.start,
        end=parent.end,
        content=parent.content,
        section_path=parent.section_path,
        source_locators=list(parent.source_locators),
    )


def run_stage_chunks(
    dataset: EvalDataset,
    runs_dir: Path,
    strategy: Strategy,
    *,
    parent_target_chars: int | None = None,
) -> ChunksArtifact:
    """执行阶段 1；仅策略 D 可选覆盖父块字符目标，默认行为保持不变。"""
    documents: dict[str, DocumentRecord] = {}
    all_chunks: list[ChunkRecord] = []
    parents_by_doc: dict[str, dict[str, ParentRecord]] = {}

    for corpus_doc in dataset.corpus:
        reading_doc, doc_title = load_reading_doc_from_snapshot(corpus_doc, runs_dir)
        documents[corpus_doc.id] = DocumentRecord(
            document_id=corpus_doc.id,
            file_id=reading_doc.file_id,
            alias=corpus_doc.alias,
            doc_title=doc_title,
            markdown=reading_doc.markdown,
        )
        if strategy == "D" and parent_target_chars is not None:
            chunk_set = chunk_reading_doc(
                reading_doc,
                strategy=strategy,
                doc_title=doc_title,
                parent_target_chars=parent_target_chars,
            )
        else:
            chunk_set = chunk_reading_doc(reading_doc, strategy=strategy, doc_title=doc_title)
        all_chunks.extend(_to_chunk_record(c, corpus_doc.id) for c in chunk_set.chunks)
        parents_by_doc[corpus_doc.id] = {
            pid: _to_parent_record(parent, corpus_doc.id)
            for pid, parent in chunk_set.parents.items()
        }

    lengths = [float(len(chunk.content)) for chunk in all_chunks]
    parent_count = sum(len(doc_parents) for doc_parents in parents_by_doc.values())
    stats: dict[str, float | int] = {
        "chunk_count": len(all_chunks),
        "parent_count": parent_count,
        "avg_chunk_chars": (sum(lengths) / len(lengths)) if lengths else 0.0,
        "p95_chunk_chars": percentile(lengths, 95.0),
    }
    return ChunksArtifact(
        strategy=strategy,
        documents=documents,
        chunks=all_chunks,
        parents_by_doc=parents_by_doc,
        stats=stats,
    )


def run_stage_retrieved(
    dataset: EvalDataset,
    chunks_artifact: ChunksArtifact,
    *,
    top_n: int = DEFAULT_TOP_N,
) -> RetrievedArtifact:
    """执行阶段 2：构建 BM25 索引并按项目白名单检索所有评测题。"""
    index = BM25Index(chunks_artifact.chunks)
    question_results: list[QuestionRetrieval] = []
    for question in dataset.questions:
        project = dataset.projects[question.project_id]
        hits, latency_ms = index.search(
            question.question,
            allowed_document_ids=set(project.document_ids),
            top_n=top_n,
        )
        question_results.append(
            QuestionRetrieval(
                question_id=question.id,
                project_id=question.project_id,
                outcome=question.expected.outcome,
                latency_ms=latency_ms,
                hits=hits,
            )
        )
    return RetrievedArtifact(
        strategy=chunks_artifact.strategy,
        top_n=top_n,
        questions=question_results,
    )


def run_stage_truncated(
    chunks_artifact: ChunksArtifact,
    retrieved_artifact: RetrievedArtifact,
    *,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
) -> TruncatedArtifact:
    """执行阶段 3：对所有题目的检索候选榜按固定总 Token 预算截断。"""
    question_truncated = [
        QuestionTruncated(
            question_id=q_ret.question_id,
            project_id=q_ret.project_id,
            outcome=q_ret.outcome,
            context=truncate_to_budget(
                q_ret.hits,
                chunks_artifact.parents_by_doc,
                token_budget=token_budget,
            ),
        )
        for q_ret in retrieved_artifact.questions
    ]
    return TruncatedArtifact(
        strategy=chunks_artifact.strategy,
        token_budget=token_budget,
        questions=question_truncated,
    )


def _artifact_bytes(payload: object) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _write_json(path: Path, payload: object) -> None:
    """以 UTF-8 格式化写入 JSON 产物。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_artifact_bytes(payload))


def chunks_artifact_to_dict(artifact: ChunksArtifact) -> dict[str, object]:
    """将阶段 1 产物序列化为 JSON 兼容结构，不写磁盘。"""
    return {
        "schema_version": 1,
        "strategy": artifact.strategy,
        "stats": artifact.stats,
        "documents": {
            doc_id: {
                "document_id": doc.document_id,
                "file_id": doc.file_id,
                "alias": doc.alias,
                "doc_title": doc.doc_title,
                "markdown": doc.markdown,
            }
            for doc_id, doc in artifact.documents.items()
        },
        "chunks": [
            {
                "chunk_id": chunk.chunk_id,
                "strategy": chunk.strategy,
                "document_id": chunk.document_id,
                "file_id": chunk.file_id,
                "start": chunk.start,
                "end": chunk.end,
                "content": chunk.content,
                "search_text": chunk.search_text,
                "section_path": list(chunk.section_path),
                "parent_id": chunk.parent_id,
                "source_locators": chunk.source_locators,
            }
            for chunk in artifact.chunks
        ],
        "parents_by_doc": {
            doc_id: {
                pid: {
                    "parent_id": parent.parent_id,
                    "document_id": parent.document_id,
                    "file_id": parent.file_id,
                    "start": parent.start,
                    "end": parent.end,
                    "content": parent.content,
                    "section_path": list(parent.section_path),
                    "source_locators": parent.source_locators,
                }
                for pid, parent in doc_parents.items()
            }
            for doc_id, doc_parents in artifact.parents_by_doc.items()
        },
    }


def chunks_artifact_to_bytes(artifact: ChunksArtifact) -> bytes:
    """返回与旧 chunks.json 相同的 UTF-8 格式化字节（含末尾换行）。"""
    return _artifact_bytes(chunks_artifact_to_dict(artifact))


def save_chunks_artifact(path: Path, artifact: ChunksArtifact) -> None:
    """将阶段 1 产物落盘为 chunks.json。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(chunks_artifact_to_bytes(artifact))


def load_chunks_artifact(path: Path) -> ChunksArtifact:
    """从 chunks.json 加载阶段 1 产物。"""
    raw = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
    strategy = cast(Strategy, str(raw["strategy"]))
    raw_docs = cast(dict[str, dict[str, object]], raw.get("documents") or {})
    documents = {
        doc_id: DocumentRecord(
            document_id=str(item["document_id"]),
            file_id=str(item["file_id"]),
            alias=str(item.get("alias") or ""),
            doc_title=str(item.get("doc_title") or ""),
            markdown=str(item.get("markdown") or ""),
        )
        for doc_id, item in raw_docs.items()
    }
    raw_chunks = cast(list[dict[str, object]], raw.get("chunks") or [])
    chunks = [
        ChunkRecord(
            chunk_id=str(item["chunk_id"]),
            strategy=cast(Strategy, str(item["strategy"])),
            document_id=str(item["document_id"]),
            file_id=str(item["file_id"]),
            start=int(cast(int, item["start"])),
            end=int(cast(int, item["end"])),
            content=str(item["content"]),
            search_text=str(item["search_text"]),
            section_path=tuple(str(s) for s in cast(list[object], item.get("section_path") or [])),
            parent_id=str(item["parent_id"]) if item.get("parent_id") is not None else None,
            source_locators=cast(list[SourceLocator], item.get("source_locators") or []),
        )
        for item in raw_chunks
    ]
    raw_parents = cast(dict[str, dict[str, dict[str, object]]], raw.get("parents_by_doc") or {})
    parents_by_doc = {
        doc_id: {
            pid: ParentRecord(
                parent_id=str(p["parent_id"]),
                document_id=str(p["document_id"]),
                file_id=str(p["file_id"]),
                start=int(cast(int, p["start"])),
                end=int(cast(int, p["end"])),
                content=str(p["content"]),
                section_path=tuple(str(s) for s in cast(list[object], p.get("section_path") or [])),
                source_locators=cast(list[SourceLocator], p.get("source_locators") or []),
            )
            for pid, p in doc_parents.items()
        }
        for doc_id, doc_parents in raw_parents.items()
    }
    stats = cast(dict[str, float | int], raw.get("stats") or {})
    return ChunksArtifact(
        strategy=strategy,
        documents=documents,
        chunks=chunks,
        parents_by_doc=parents_by_doc,
        stats=stats,
    )


def save_retrieved_artifact(path: Path, artifact: RetrievedArtifact) -> None:
    """将阶段 2 产物落盘为 retrieved.json。"""
    payload = {
        "schema_version": 1,
        "strategy": artifact.strategy,
        "top_n": artifact.top_n,
        "questions": [
            {
                "question_id": q.question_id,
                "project_id": q.project_id,
                "outcome": q.outcome,
                "latency_ms": q.latency_ms,
                "hits": [
                    {
                        "rank": hit.rank,
                        "chunk_id": hit.chunk_id,
                        "document_id": hit.document_id,
                        "file_id": hit.file_id,
                        "score": hit.score,
                        "parent_id": hit.parent_id,
                    }
                    for hit in q.hits
                ],
            }
            for q in artifact.questions
        ],
    }
    _write_json(path, payload)


def load_retrieved_artifact(path: Path, chunks_artifact: ChunksArtifact) -> RetrievedArtifact:
    """从 retrieved.json 加载阶段 2 产物，并由 chunks_artifact 还原正文与定位。"""
    raw = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
    chunk_by_id = {chunk.chunk_id: chunk for chunk in chunks_artifact.chunks}
    raw_questions = cast(list[dict[str, object]], raw.get("questions") or [])
    questions: list[QuestionRetrieval] = []

    for q_row in raw_questions:
        hits: list[RetrievedHit] = []
        for h_row in cast(list[dict[str, object]], q_row.get("hits") or []):
            chunk = chunk_by_id[str(h_row["chunk_id"])]
            hits.append(
                RetrievedHit(
                    rank=int(cast(int, h_row["rank"])),
                    chunk_id=chunk.chunk_id,
                    document_id=str(h_row["document_id"]),
                    file_id=str(h_row.get("file_id") or chunk.file_id),
                    score=float(cast(float, h_row["score"])),
                    parent_id=str(h_row["parent_id"])
                    if h_row.get("parent_id") is not None
                    else None,
                    content=chunk.content,
                    source_locators=list(chunk.source_locators),
                )
            )
        outcome_str = str(q_row.get("outcome") or "answer")
        outcome: Literal["answer", "abstain"] = "abstain" if outcome_str == "abstain" else "answer"
        questions.append(
            QuestionRetrieval(
                question_id=str(q_row["question_id"]),
                project_id=str(q_row["project_id"]),
                outcome=outcome,
                latency_ms=float(cast(float, q_row.get("latency_ms") or 0.0)),
                hits=hits,
            )
        )

    return RetrievedArtifact(
        strategy=cast(Strategy, str(raw["strategy"])),
        top_n=int(cast(int, raw.get("top_n") or DEFAULT_TOP_N)),
        questions=questions,
    )


def truncated_artifact_to_dict(artifact: TruncatedArtifact) -> dict[str, object]:
    """将阶段 3 产物序列化为 JSON 兼容结构，不写磁盘。"""
    return {
        "schema_version": 1,
        "strategy": artifact.strategy,
        "token_budget": artifact.token_budget,
        "questions": [
            {
                "question_id": q.question_id,
                "project_id": q.project_id,
                "outcome": q.outcome,
                "used_tokens": q.context.used_tokens,
                "overflow_first": q.context.overflow_first,
                "items": [
                    {
                        "original_rank": item.original_rank,
                        "chunk_id": item.chunk_id,
                        "matched_child_ids": list(item.matched_child_ids),
                        "document_id": item.document_id,
                        "file_id": item.file_id,
                        "parent_id": item.parent_id,
                        "score": item.score,
                        "tokens": item.tokens,
                        "content": item.content,
                        "child_contents": list(item.child_contents),
                        "source_locators": item.source_locators,
                        "child_source_locators": item.child_source_locators,
                    }
                    for item in q.context.items
                ],
            }
            for q in artifact.questions
        ],
    }


def truncated_artifact_to_bytes(artifact: TruncatedArtifact) -> bytes:
    """返回与旧 truncated_context.json 相同的 UTF-8 格式化字节（含末尾换行）。"""
    return _artifact_bytes(truncated_artifact_to_dict(artifact))


def save_truncated_artifact(path: Path, artifact: TruncatedArtifact) -> None:
    """将阶段 3 产物落盘为 truncated_context.json。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(truncated_artifact_to_bytes(artifact))


def load_truncated_artifact(path: Path) -> TruncatedArtifact:
    """从 truncated_context.json 加载阶段 3 产物。"""
    raw = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
    token_budget = int(cast(int, raw.get("token_budget") or DEFAULT_TOKEN_BUDGET))
    questions: list[QuestionTruncated] = []
    for q_row in cast(list[dict[str, object]], raw.get("questions") or []):
        items = [
            TruncatedItem(
                original_rank=int(cast(int, i_row["original_rank"])),
                chunk_id=str(i_row["chunk_id"]),
                matched_child_ids=tuple(
                    str(cid) for cid in cast(list[object], i_row.get("matched_child_ids") or [])
                ),
                document_id=str(i_row["document_id"]),
                file_id=str(i_row["file_id"]),
                parent_id=str(i_row["parent_id"]) if i_row.get("parent_id") is not None else None,
                score=float(cast(float, i_row["score"])),
                tokens=int(cast(int, i_row["tokens"])),
                content=str(i_row["content"]),
                child_contents=tuple(
                    str(text) for text in cast(list[object], i_row.get("child_contents") or [])
                ),
                source_locators=cast(list[SourceLocator], i_row.get("source_locators") or []),
                child_source_locators=cast(
                    list[SourceLocator], i_row.get("child_source_locators") or []
                ),
            )
            for i_row in cast(list[dict[str, object]], q_row.get("items") or [])
        ]
        outcome_str = str(q_row.get("outcome") or "answer")
        outcome: Literal["answer", "abstain"] = "abstain" if outcome_str == "abstain" else "answer"
        questions.append(
            QuestionTruncated(
                question_id=str(q_row["question_id"]),
                project_id=str(q_row["project_id"]),
                outcome=outcome,
                context=TruncatedContext(
                    items=items,
                    used_tokens=int(cast(int, q_row.get("used_tokens") or 0)),
                    token_budget=token_budget,
                    overflow_first=bool(q_row.get("overflow_first")),
                ),
            )
        )
    return TruncatedArtifact(
        strategy=cast(Strategy, str(raw["strategy"])),
        token_budget=token_budget,
        questions=questions,
    )


def _hit_mask(ranks: tuple[int, ...]) -> int:
    """QA 仅保留固定原榜各位是否命中，重复块不能重复计分。"""
    mask = 0
    for rank in ranks:
        if not 1 <= rank <= DEFAULT_TOP_N or mask.bit_length() >= rank:
            raise ValueError("invalid_rank")
        mask |= 1 << (rank - 1)
    return mask


def scored_artifact_to_dict(
    artifact: ScoredArtifact, *, include_ranks: bool = False
) -> dict[str, object]:
    """将阶段 4 打分结果转为可序列化字典。"""
    return {
        "schema_version": 1,
        "strategy": artifact.strategy,
        "token_budget": artifact.token_budget,
        "top_n": artifact.top_n,
        "metrics": artifact.metrics,
        "badcase_breakdown": artifact.badcase_breakdown,
        "answer_questions": [
            {
                "question_id": q.question_id,
                "project_id": q.project_id,
                "tags": list(q.tags),
                "satisfied": q.satisfied,
                "evidence_recall": q.evidence_recall,
                "mrr": q.mrr,
                "ndcg": q.ndcg,
                "evidence_density": q.evidence_density,
                "first_hit_rank": q.first_hit_rank,
                **(
                    {"hit_mask": _hit_mask(q.hit_ranks), "ideal_count": q.ideal_count}
                    if include_ranks
                    else {}
                ),
                "hit_evidence_ids": list(q.hit_evidence_ids),
                "matched_set_index": q.matched_set_index,
                "badcase_bucket": q.badcase_bucket,
                "badcase_detail": q.badcase_detail,
                "used_tokens": q.used_tokens,
                "overflow_first": q.overflow_first,
                "truncated_count": q.truncated_count,
                "retrieved_count": q.retrieved_count,
                "latency_ms": q.latency_ms,
                "locator_page_hits": q.locator_page_hits,
                "locator_page_total": q.locator_page_total,
                "locator_line_hits": q.locator_line_hits,
                "locator_line_total": q.locator_line_total,
            }
            for q in artifact.answer_questions
        ],
        "abstain_questions": [
            {
                "question_id": q.question_id,
                "project_id": q.project_id,
                "tags": list(q.tags),
                "top_score": q.top_score,
                "near_miss_evidence_ids": list(q.near_miss_evidence_ids),
                "near_miss_hit_ids": list(q.near_miss_hit_ids),
                "near_miss_hit": q.near_miss_hit,
                "used_tokens": q.used_tokens,
                "retrieved_count": q.retrieved_count,
                "truncated_count": q.truncated_count,
                "latency_ms": q.latency_ms,
            }
            for q in artifact.abstain_questions
        ],
    }


def save_scored_artifact(path: Path, artifact: ScoredArtifact) -> None:
    """将阶段 4 打分产物落盘为 scored.json。"""
    _write_json(path, scored_artifact_to_dict(artifact))


def _fmt_pct(value: float | int) -> str:
    """格式化百分比指标。"""
    return f"{float(value) * 100:.1f}%"


def _fmt_num(value: float | int, digits: int = 3) -> str:
    """格式化小数指标。"""
    return f"{float(value):.{digits}f}"


def render_summary_markdown(
    results: Mapping[Strategy, ScoredArtifact],
    *,
    dataset_path: Path,
    token_budget: int,
    top_n: int,
) -> str:
    """渲染综合对照报告 SUMMARY.md（指标汇总、Badcase 归因分桶、逐题与拒答明细）。"""
    ordered_strategies: list[Strategy] = [s for s in VALID_STRATEGIES if s in results]
    lines: list[str] = [
        "# 阶段 1 切块对照评测报告（A / B / C / D）",
        "",
        f"- 评测集：`{dataset_path}`",
        f"- 固定上下文 Token 预算：`{token_budget}` tokens",
        f"- BM25 候选池上限：`top_n = {top_n}`",
        f"- 参与策略：{', '.join(ordered_strategies)}",
        "",
        "## 核心指标对比（仅 Answer 题，MRR / NDCG 保留原榜噪声位）",
        "",
        "| 策略 | 完整找齐率 | 单条证据召回 | MRR | NDCG | 证据密度 | 页保真率 | 行定位覆盖 | 分块数 (父块) | 均长 / P95 字 | 检索 P50 / P95 ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for strategy in ordered_strategies:
        m = results[strategy].metrics
        chunk_str = f"{int(m['chunk_count'])} ({int(m['parent_count'])})"
        len_str = f"{float(m['avg_chunk_chars']):.0f} / {float(m['p95_chunk_chars']):.0f}"
        lat_str = f"{float(m['p50_ms']):.2f} / {float(m['p95_ms']):.2f}"
        lines.append(
            f"| {strategy} | {_fmt_pct(m['evidence_set_recall'])} | {_fmt_pct(m['evidence_recall'])} "
            f"| {_fmt_num(m['mrr'])} | {_fmt_num(m['ndcg'])} | {_fmt_pct(m['evidence_density'])} "
            f"| {_fmt_pct(m['locator_page_fidelity'])} | {_fmt_pct(m['locator_line_coverage'])} "
            f"| {chunk_str} | {len_str} | {lat_str} |"
        )

    lines.extend(
        [
            "",
            "## Badcase 确定性归因分桶（占比为占 Badcase 总数比例）",
            "",
            "| 策略 | 失败题数 / 总答复题 | 解析缺失 | 切块割裂 | 召回漏检 | 排序挤出预算 |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for strategy in ordered_strategies:
        scored = results[strategy]
        m = scored.metrics
        bd = scored.badcase_breakdown
        cols = [
            f"{int(bd[b]['count'])} ({_fmt_pct(bd[b]['ratio_of_badcases'])})"
            for b in BADCASE_BUCKETS
        ]
        lines.append(
            f"| {strategy} | {int(m['badcase_count'])} / {int(m['answer_question_count'])} "
            f"| {' | '.join(cols)} |"
        )

    lines.extend(["", "## 逐题命中与归因明细（Answer 题）", ""])
    header_cols = " | ".join(f"策略 {s}" for s in ordered_strategies)
    sep_cols = " | ".join("---" for _ in ordered_strategies)
    lines.append(f"| 题目 ID | 项目 | {header_cols} |")
    lines.append(f"| --- | --- | {sep_cols} |")

    if ordered_strategies:
        first_scored = results[ordered_strategies[0]]
        score_maps = {
            s: {q.question_id: q for q in results[s].answer_questions} for s in ordered_strategies
        }
        for q_ref in first_scored.answer_questions:
            cells: list[str] = []
            for s in ordered_strategies:
                q_res = score_maps[s][q_ref.question_id]
                if q_res.satisfied:
                    rank_str = f"#{q_res.first_hit_rank}" if q_res.first_hit_rank else "-"
                    cells.append(f"PASS ({rank_str}, MRR={q_res.mrr:.2f})")
                else:
                    bucket = q_res.badcase_bucket or "未知"
                    cells.append(f"FAIL [{bucket}] (MRR={q_res.mrr:.2f})")
            lines.append(f"| {q_ref.question_id} | {q_ref.project_id} | {' | '.join(cells)} |")

        if first_scored.abstain_questions:
            lines.extend(["", "## 拒答题观测（单独列项，不计入召回分母）", ""])
            lines.append(f"| 题目 ID | 项目 | {header_cols} |")
            lines.append(f"| --- | --- | {sep_cols} |")
            abstain_maps = {
                s: {q.question_id: q for q in results[s].abstain_questions}
                for s in ordered_strategies
            }
            for q_abs in first_scored.abstain_questions:
                abs_cells: list[str] = []
                for s in ordered_strategies:
                    obs = abstain_maps[s][q_abs.question_id]
                    nm = "near-miss命中" if obs.near_miss_hit else "未命中near-miss"
                    abs_cells.append(f"top={obs.top_score:.2f} ({nm})")
                lines.append(
                    f"| {q_abs.question_id} | {q_abs.project_id} | {' | '.join(abs_cells)} |"
                )

    lines.append("")
    return "\n".join(lines)


def _run_single_strategy(
    dataset: EvalDataset,
    *,
    strategy: Strategy,
    runs_dir: Path,
    strategy_dir: Path,
    token_budget: int,
    top_n: int,
    from_stage: StageName,
    audit: dict[Strategy, object] | None,
) -> ScoredArtifact:
    """按指定起始阶段执行或重放单个策略的四段管线。"""
    persist = audit is None
    start_idx = STAGE_ORDER.index(from_stage)
    chunks_path = strategy_dir / "chunks.json"
    retrieved_path = strategy_dir / "retrieved.json"
    truncated_path = strategy_dir / "truncated_context.json"
    scored_path = strategy_dir / "scored.json"

    if start_idx <= STAGE_ORDER.index("chunks"):
        chunks_art = run_stage_chunks(dataset, runs_dir, strategy)
        if persist:
            save_chunks_artifact(chunks_path, chunks_art)
    else:
        chunks_art = load_chunks_artifact(chunks_path)

    if start_idx <= STAGE_ORDER.index("retrieved"):
        retrieved_art = run_stage_retrieved(dataset, chunks_art, top_n=top_n)
        if persist:
            save_retrieved_artifact(retrieved_path, retrieved_art)
    else:
        retrieved_art = load_retrieved_artifact(retrieved_path, chunks_art)

    if start_idx <= STAGE_ORDER.index("truncated"):
        truncated_art = run_stage_truncated(chunks_art, retrieved_art, token_budget=token_budget)
        if persist:
            save_truncated_artifact(truncated_path, truncated_art)
    else:
        truncated_art = load_truncated_artifact(truncated_path)

    scored_art = score_strategy(dataset, chunks_art, retrieved_art, truncated_art)
    if audit is None:
        save_scored_artifact(scored_path, scored_art)
    else:
        audit[strategy] = stage_signals(
            chunks_art, retrieved_art, truncated_art, scored_art, estimate_tokens
        )
    return scored_art


def run_pipeline(
    dataset: EvalDataset,
    *,
    runs_dir: Path,
    out_dir: Path,
    strategies: Sequence[Strategy],
    token_budget: int = DEFAULT_TOKEN_BUDGET,
    top_n: int = DEFAULT_TOP_N,
    from_stage: StageName = "chunks",
    dataset_path: Path = DEFAULT_DATASET,
    qa_stdout: bool = False,
) -> dict[Strategy, ScoredArtifact]:
    """单跑保留阶段重放文件，QA 模式只向管道输出汇总。"""
    if qa_stdout and from_stage != "chunks":
        raise ValueError("QA 模式须从切块开始，不读取已有阶段文件")
    audit: dict[Strategy, object] = {}
    results: dict[Strategy, ScoredArtifact] = {}
    for strategy in strategies:
        results[strategy] = _run_single_strategy(
            dataset,
            strategy=strategy,
            runs_dir=runs_dir,
            strategy_dir=out_dir / strategy,
            token_budget=token_budget,
            top_n=top_n,
            from_stage=from_stage,
            audit=audit if qa_stdout else None,
        )

    effective_budget = next(iter(results.values())).token_budget if results else token_budget
    effective_top_n = next(iter(results.values())).top_n if results else top_n
    summary_payload = {
        "schema_version": 1,
        "dataset": str(dataset_path),
        "from_stage": from_stage,
        "token_budget": effective_budget,
        "top_n": effective_top_n,
        "strategies": {
            strategy: {
                "metrics": scored.metrics,
                "badcase_breakdown": scored.badcase_breakdown,
            }
            for strategy, scored in results.items()
        },
    }
    if qa_stdout:
        # QA 不传磁盘路径。新增评分依据只在管道中使用，不改变历史文件格式。
        print(
            json.dumps(
                {
                    **summary_payload,
                    "stage_signals": audit,
                    "dataset": dataset_path.name,
                    **input_fingerprints(dataset_path, runs_dir),
                    "parent_target_chars": PARENT_TARGET_CHARS,
                    "strategies": {
                        key: scored_artifact_to_dict(
                            value, include_ranks=key == "D" and value.top_n == DEFAULT_TOP_N
                        )
                        for key, value in results.items()
                    },
                }
            )
        )
        return results
    _write_json(out_dir / "summary.json", summary_payload)
    md = render_summary_markdown(
        results,
        dataset_path=dataset_path,
        token_budget=effective_budget,
        top_n=effective_top_n,
    )
    (out_dir / "SUMMARY.md").write_text(md, encoding="utf-8")
    return results


def _parse_strategies(raw: str) -> list[Strategy]:
    """解析逗号分隔的策略参数并校验合法性。"""
    parsed: list[Strategy] = []
    for item in raw.split(","):
        token = item.strip().upper()
        if not token:
            continue
        if token not in VALID_STRATEGIES:
            raise argparse.ArgumentTypeError(
                f"不支持的切块策略 {token!r}，可选：{', '.join(VALID_STRATEGIES)}"
            )
        strategy = cast(Strategy, token)
        if strategy not in parsed:
            parsed.append(strategy)
    if not parsed:
        raise argparse.ArgumentTypeError("至少需要指定一个策略（如 A,B,C,D）")
    return parsed


def build_arg_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(description="阶段 1 分阶段切块对照评测管线")
    parser.add_argument("--qa-stdout", action="store_true")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="评测集 JSON 路径")
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR, help="融合快照目录")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="评测报告输出目录")
    parser.add_argument(
        "--strategies",
        type=str,
        default="A,B,C,D",
        help="逗号分隔的策略列表，默认 A,B,C,D",
    )
    parser.add_argument(
        "--token-budget",
        type=int,
        default=DEFAULT_TOKEN_BUDGET,
        help="固定总上下文 Token 预算，默认 1500",
    )
    parser.add_argument("--top-n", type=int, default=DEFAULT_TOP_N, help="BM25 候选榜上限，默认 50")
    parser.add_argument(
        "--from-stage",
        choices=STAGE_ORDER,
        default="chunks",
        help="从指定阶段开始执行或重放（chunks/retrieved/truncated/scored）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口。"""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    strategies = _parse_strategies(args.strategies)
    dataset = load_dataset(args.dataset)
    results = run_pipeline(
        dataset,
        runs_dir=args.runs_dir,
        out_dir=args.out_dir,
        strategies=strategies,
        token_budget=args.token_budget,
        top_n=args.top_n,
        from_stage=cast(StageName, args.from_stage),
        dataset_path=args.dataset,
        qa_stdout=args.qa_stdout,
    )
    if args.qa_stdout:
        return 0
    for strategy in strategies:
        m = results[strategy].metrics
        print(
            f"[{strategy}] set_recall={float(m['evidence_set_recall']):.3f} "
            f"mrr={float(m['mrr']):.3f} ndcg={float(m['ndcg']):.3f} "
            f"density={float(m['evidence_density']):.3f} chunks={int(m['chunk_count'])}"
        )
    print(f"报告已生成：{args.out_dir / 'SUMMARY.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
