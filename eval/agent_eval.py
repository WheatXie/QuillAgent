"""阶段 3 同题对比评测管线：固定 RAG（Stage 2）vs LangGraph ReAct 研究 Agent（Stage 3）。

复用阶段 1 ``eval/chunking_eval.py`` 的数据集与同口径证据匹配函数，以及阶段 2
``eval/hybrid_eval.py`` 的 ``CachedEmbedder`` / ``CachedReranker`` 磁盘缓存与
``EvalDatabaseContext`` 双模隔离数据库，在隔离项目下以策略 D（默认 ``parent_target_chars=1000``）
写入真实 ``chunks`` / ``chunk_embeddings`` 并将对应 ``blocks.json`` 放到临时派生目录
``derived_dir/<file_id>/blocks.json``，驱动真实 6 节点 ``build_research_graph`` 与
``stream_agent_run`` 完整运行每道评测题（自动处理 ``approval_required`` 中断恢复）。

输出 ``results.json`` 与 ``SUMMARY.md``（含 Stage 2 固定 RAG vs Stage 3 研究 Agent
并排总表、重点题 q06/q08/q10 对比亮点、成本与工具/审批行为画像及逐题明细表）。

跑法示例：
    uv run --project backend python eval/agent_eval.py
    uv run --project backend python eval/agent_eval.py --questions q06,q08,q10
    uv run --project backend python eval/agent_eval.py --baseline-summary eval/report/hybrid/SUMMARY.md
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"
_BACKEND_SRC = BACKEND_DIR / "src"
for _path in (EVAL_DIR, _BACKEND_SRC):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from chunking_eval import (  # noqa: E402 引导 eval 目录路径后导入阶段 1 同口径模块
    DEFAULT_DATASET,
    DEFAULT_RUNS_DIR,
    CorpusDoc,
    EvalDataset,
    ProjectSpec,
    QuestionItem,
    evaluate_evidence_sets,
    match_evidence_in_text,
    normalize_for_match,
    parse_dataset,
    percentile,
)
from hybrid_eval import (  # noqa: E402 引导 eval 目录路径后导入阶段 2 缓存与隔离库复用模块
    DEFAULT_CACHE_DIR,
    CachedEmbedder,
    CachedReranker,
    EvalDatabaseContext,
    HybridEvalConfig,
    _atomic_write_json,
    _load_corpus_blocks,
    _resolve_providers,
)
from hybrid_eval import (  # noqa: E402 引导 eval 目录路径后导入阶段 2 默认报告目录
    DEFAULT_OUT_DIR as DEFAULT_HYBRID_OUT_DIR,
)
from quill_agent.agent.graph import (  # noqa: E402 引导后端源码路径后导入真实 6 节点状态图
    DEFAULT_MAX_STEPS,
    NO_EVIDENCE_REPLY,
    UNVERIFIED_REPLY,
    AgentRunConfig,
    ModelCaller,
    build_research_graph,
    stream_agent_run,
)
from quill_agent.agent.sandbox import SandboxMode  # noqa: E402 引导后端源码路径后导入沙箱模式
from quill_agent.agent.tools import (  # noqa: E402 引导后端源码路径后导入真实工具上下文与证据表
    EvidenceRegistry,
    ToolContext,
)
from quill_agent.blocks import Block, BlocksDoc  # noqa: E402 引导后端源码路径后导入块协议
from quill_agent.chunking import (  # noqa: E402 引导后端源码路径后导入切块策略常量
    PARENT_TARGET_CHARS,
    Strategy,
)
from quill_agent.db.models import (  # noqa: E402 引导后端源码路径后导入持久层模型
    File as FileRow,
)
from quill_agent.db.models import Project  # noqa: E402 引导后端源码路径后导入项目模型
from quill_agent.model_providers.embeddings import (  # noqa: E402 引导后端源码路径后导入批量参数
    DEFAULT_BATCH_SIZE as DEFAULT_EMBED_BATCH_SIZE,
)
from quill_agent.model_providers.settings import (  # noqa: E402 引导后端源码路径后导入模型配置
    ModelSettings,
    RetrievalSettings,
    load_retrieval_settings,
    load_settings,
)
from quill_agent.reading_doc import SourceLocator  # noqa: E402 引导后端源码路径后导入精确行定位
from quill_agent.retrieval.hybrid import (  # noqa: E402 引导后端源码路径后导入真实混合检索器
    EmbedFn,
    PgHybridRetriever,
    RerankFn,
)

DEFAULT_AGENT_OUT_DIR = EVAL_DIR / "report" / "agent"
TRACKED_TOOLS: tuple[str, ...] = (
    "list_files",
    "search_project",
    "read_file",
    "run_python",
    "write_note",
)
BASELINE_TARGET_PAIRS: tuple[tuple[str, str], ...] = (
    ("C", "rrf_rerank"),
    ("D", "rrf_rerank"),
)
SPOTLIGHT_QUESTION_HINTS: tuple[tuple[str, str], ...] = (
    ("q06", "112 页长论文精确定位（06-thesis）"),
    ("q08", "跨论文双实体对比（ResNet vs StyleGAN）"),
    ("q10", "近邻干扰拒答题（blaris 微焦耳能耗）"),
)
_PCT_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*%\s*$")
_LAT_PAIR_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*/\s*(-?\d+(?:\.\d+)?)\s*$")
_APPROVAL_SAFETY_MULTIPLIER = 5
_APPROVAL_SAFETY_EXTRA = 10
_NUMERIC_EPS = 1e-9
_CITATION_TAG_RE = re.compile(r"\[[Ee]\d+\]")
_NUMERIC_EXTRACT_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"([+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?))"
    r"\s*(%?)"
)
_ABSTAIN_DENIAL_RE = re.compile(
    r"(?:没有|未|并未|不)(?:直接)?(?:给出|报告|提供|提及|包含|测量|记录|公布|说明|涉及)"
    r"|不存在"
    r"|证据不足"
    r"|缺乏[^。！？\n]{0,8}证据"
    r"|缺少[^。！？\n]{0,8}证据"
    r"|找不到[^。！？\n]{0,12}(?:数据|数值|指标|结果|记录|证据)"
    r"|无法(?:确定|回答|获取|得知)"
    r"|无[^。！？\n]{0,10}(?:数据|数值|指标|结果|记录|测量|信息)"
    r"|没有(?:任何)?[^。！？\n]{0,14}(?:数据|数值|指标|测量|记录|能耗|功耗)"
    r"|\b(?:not\s+(?:reported|provided|mentioned|measured|available|given)|"
    r"does\s+not\s+(?:report|provide|mention|measure|include)|"
    r"no\s+(?:data|measurements?|values?|evidence)|insufficient\s+evidence)\b",
    re.IGNORECASE,
)
_TARGET_METRIC_RULES: tuple[tuple[tuple[str, ...], re.Pattern[str]], ...] = (
    (
        ("能耗", "微焦耳", "µj", "μj", "uj", "毫焦", "纳焦", "焦耳", "energy", "joule"),
        re.compile(
            r"(?:\d+(?:\.\d+)?\s*(?:[µμunmk]?j\b|微焦耳|毫焦耳?|纳焦耳?|焦耳)"
            r"|(?:能耗|能量消耗)(?:约为?|为|是|达|大概|估计为?)\s*\d+(?:\.\d+)?)",
            re.IGNORECASE,
        ),
    ),
    (
        ("千瓦时", "kwh", "电能", "用电量", "碳排放", "co2", "carbon"),
        re.compile(
            r"(?:\d+(?:\.\d+)?\s*(?:kwh\b|mwh\b|千瓦时|度电|(?:k?g|吨|t)\s*co2(?:e|eq)?\b)"
            r"|(?:用电量|耗电量|电能消耗|碳排放量?)(?:约为?|为|是|达|大概|估计为?)\s*\d+(?:\.\d+)?)",
            re.IGNORECASE,
        ),
    ),
    (
        ("功耗", "功率", "毫瓦", "微瓦", "瓦特", "mw", "watt", "power"),
        re.compile(
            r"(?:\d+(?:\.\d+)?\s*(?:[µμunmk]?w\b|毫瓦|微瓦|瓦特?)"
            r"|(?:功耗|功率)(?:约为?|为|是|达|大概|估计为?)\s*\d+(?:\.\d+)?)",
            re.IGNORECASE,
        ),
    ),
    (
        ("显存", "vram"),
        re.compile(
            r"(?:\d+(?:\.\d+)?\s*(?:gb\b|gib\b|g\s*显存)"
            r"|(?:峰值显存|显存占用|显存)(?:约为?|为|是|达|大概|估计为?)\s*\d+(?:\.\d+)?)",
            re.IGNORECASE,
        ),
    ),
    (
        ("推理延迟", "延迟", "毫秒", "images/sec", "吞吐量", "latency", "fps"),
        re.compile(
            r"(?:\d+(?:\.\d+)?\s*(?:ms\b|毫秒|images\s*/\s*s(?:ec)?\b|img\s*/\s*s\b|fps\b)"
            r"|(?:推理延迟|延迟|吞吐量?)(?:约为?|为|是|达|大概|估计为?)\s*\d+(?:\.\d+)?)",
            re.IGNORECASE,
        ),
    ),
    (
        ("美元", "美金", "成本", "费用", "价格", "usd", "cost", "$"),
        re.compile(
            r"(?:\$\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:美元|美金|元|usd\b))",
            re.IGNORECASE,
        ),
    ),
    (
        ("量子比特", "qubit"),
        re.compile(r"\d+\s*(?:个)?(?:量子比特|qubits?\b)", re.IGNORECASE),
    ),
)
_SPECULATIVE_NUMERIC_RE = re.compile(
    r"(?:估计|估算|推测|大概|大约|约为|猜测|可能为|可能是|应为|应该是)\s*(?:为|是|在)?\s*"
    r"\d+(?:\.\d+)?\s*(?!(?:页|篇|行|列|张图|个表|个数据集|次))%?"
)

SplitFilter = Literal["all", "dev", "holdout"]


@dataclass(frozen=True, slots=True)
class NumericTarget:
    """数值计算题的单条目标值与容差约束。"""

    value: float
    tolerance: float = 0.0
    label: str = ""
    unit: str = ""


@dataclass(frozen=True, slots=True)
class QuestionMeta:
    """评测集 JSON 中附加于题目的扩展元信息（向后兼容 v1 无扩展字段格式）。"""

    split: str | None = None
    category: str | None = None
    expected_numeric: tuple[NumericTarget, ...] = ()


@dataclass(frozen=True, slots=True)
class CategorySummaryMetrics:
    """按题目 category 分组的汇总统计。"""

    category: str
    total_count: int
    answer_count: int
    abstain_count: int
    retrieved_set_recall: float | None
    cited_set_recall: float | None
    numeric_accuracy: float | None
    strict_abstain_rate: float | None
    semantic_abstain_rate: float | None
    avg_steps: float
    run_python_calls: int


@dataclass(frozen=True, slots=True)
class AgentEvalConfig:
    """阶段 3 研究 Agent 同题对比评测管线的运行参数集合。"""

    dataset_path: Path = DEFAULT_DATASET
    runs_dir: Path = DEFAULT_RUNS_DIR
    out_dir: Path = DEFAULT_AGENT_OUT_DIR
    cache_dir: Path = DEFAULT_CACHE_DIR
    database_url: str | None = None
    max_steps: int = DEFAULT_MAX_STEPS
    questions: tuple[str, ...] = ()
    split: SplitFilter = "all"
    baseline_summary: Path | None = None
    auto_approve: bool = False
    strategy: Strategy = "D"
    parent_target_chars: int = PARENT_TARGET_CHARS
    embed_batch_size: int = DEFAULT_EMBED_BATCH_SIZE
    sandbox_mode: SandboxMode = "auto"


@dataclass(frozen=True, slots=True)
class BaselineModeMetrics:
    """Stage 2 固定 RAG 单个（策略, 档位）组合的基线汇总与逐题状态。"""

    label: str
    strategy: str
    mode: str
    evidence_set_recall: float | None = None
    evidence_recall: float | None = None
    mrr: float | None = None
    ndcg: float | None = None
    locator_page_fidelity: float | None = None
    locator_line_coverage: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    per_question: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BaselineSummary:
    """Stage 2 基线报告解析结果（含 C/rrf_rerank 与 D/rrf_rerank）。"""

    source_path: str
    entries: dict[str, BaselineModeMetrics]


@dataclass(frozen=True, slots=True)
class QuestionEvalRecord:
    """单道评测题的 Stage 3 Agent 完整评测明细。"""

    question_id: str
    project_id: str
    outcome: Literal["answer", "abstain"]
    tags: tuple[str, ...]
    final_answer: str
    steps: int
    latency_ms: float
    usage: dict[str, int]
    compressed_count: int
    tool_calls_total: int
    tool_counts: dict[str, int]
    approval_triggered: int
    approval_approved: int
    approval_rejected: int
    registered_evidence_count: int
    retrieved_hit_evidence_ids: tuple[str, ...]
    retrieved_set_satisfied: bool
    retrieved_item_recall: float
    cited_hit_evidence_ids: tuple[str, ...]
    cited_set_satisfied: bool
    cited_item_recall: float
    valid_ref_count: int
    forged_citations: tuple[str, ...]
    forged_citation_count: int
    line_precise_ref_count: int
    line_applicable_ref_count: int
    page_valid_ref_count: int
    citation_line_fidelity: float
    citation_page_fidelity: float
    abstain_correct: bool | None
    tool_trace: list[dict[str, Any]]
    final_refs: list[dict[str, Any]]
    strict_abstain_passed: bool | None = None
    semantic_abstain_passed: bool | None = None
    split: str | None = None
    category: str | None = None
    expected_numeric: tuple[NumericTarget, ...] = ()
    numeric_passed: bool | None = None
    numeric_matched_values: tuple[float | None, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentEvalSummaryMetrics:
    """Stage 3 研究 Agent 跨题聚合指标、成本与行为画像。"""

    total_question_count: int
    answer_question_count: int
    abstain_question_count: int
    retrieved_set_recall: float
    retrieved_set_satisfied_count: int
    retrieved_item_recall: float
    cited_set_recall: float
    cited_set_satisfied_count: int
    cited_item_recall: float
    valid_ref_total: int
    forged_citation_total: int
    citation_validity_rate: float
    line_precise_ref_total: int
    line_applicable_ref_total: int
    citation_line_fidelity: float
    citation_page_fidelity: float
    abstain_correct_count: int
    abstain_accuracy: float | None
    avg_steps: float
    avg_tool_calls: float
    total_tool_calls: int
    tool_distribution: dict[str, int]
    approval_triggered_total: int
    approval_approved_total: int
    approval_rejected_total: int
    compressed_total: int
    prompt_tokens_total: int
    completion_tokens_total: int
    total_tokens: int
    avg_tokens_per_question: float
    avg_latency_ms: float
    p50_latency_ms: float
    p95_latency_ms: float
    strict_abstain_passed_count: int = 0
    strict_abstain_rate: float | None = None
    semantic_abstain_passed_count: int = 0
    semantic_abstain_rate: float | None = None
    numeric_question_count: int = 0
    numeric_passed_count: int = 0
    numeric_accuracy: float | None = None
    category_metrics: dict[str, CategorySummaryMetrics] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AgentEvalResult:
    """完整 Stage 3 同题对比评测输出对象。"""

    model: str
    database_backend: Literal["postgresql", "sqlite"]
    strategy: Strategy
    parent_target_chars: int
    max_steps: int
    auto_approve: bool
    metrics: AgentEvalSummaryMetrics
    questions: tuple[QuestionEvalRecord, ...]
    cache_stats: dict[str, dict[str, int]]
    baseline: BaselineSummary | None


@dataclass(frozen=True, slots=True)
class _IndexedProject:
    """单个隔离评测项目的数据库 ID、文件映射与块索引。"""

    eval_project_id: str
    file_id_by_doc: dict[str, str]
    doc_id_by_file: dict[str, str]
    blocks_by_doc_id: dict[str, BlocksDoc]
    block_lookup: dict[str, dict[str, Block]]


@dataclass(frozen=True, slots=True)
class _AgentRunCapture:
    """单题状态图运行完成后捕获的最终事件、完整证据表与审批统计。"""

    final_event: dict[str, Any]
    registry: EvidenceRegistry
    latency_ms: float
    approval_triggered: int
    approval_approved: int
    approval_rejected: int


def _parse_single_numeric_target(item: object, *, default_label: str = "") -> NumericTarget | None:
    """解析单条 expected_numeric 条目（支持数字或含 value/tolerance 的字典）。"""
    if isinstance(item, (int, float)) and not isinstance(item, bool):
        return NumericTarget(value=float(item), tolerance=0.0, label=default_label)
    if not isinstance(item, Mapping):
        return None
    mapping = cast(Mapping[str, Any], item)
    raw_val = mapping.get("value")
    if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
        return None
    val = float(raw_val)
    raw_tol = mapping.get("tolerance")
    if raw_tol is None:
        raw_tol = mapping.get("tol", mapping.get("abs_tol"))
    if isinstance(raw_tol, (int, float)) and not isinstance(raw_tol, bool):
        tol = abs(float(raw_tol))
    else:
        raw_rel = mapping.get("rel_tol")
        tol = (
            abs(val) * abs(float(raw_rel))
            if isinstance(raw_rel, (int, float)) and not isinstance(raw_rel, bool)
            else 0.0
        )
    label = str(mapping.get("label") or mapping.get("name") or default_label).strip()
    unit = str(mapping.get("unit") or "").strip()
    return NumericTarget(value=val, tolerance=tol, label=label, unit=unit)


def _parse_expected_numeric(raw_numeric: object) -> tuple[NumericTarget, ...]:
    """解析题目级 expected_numeric（支持单个对象、对象列表、数字或命名映射）。"""
    if raw_numeric is None:
        return ()
    if isinstance(raw_numeric, list):
        parsed = [_parse_single_numeric_target(item) for item in raw_numeric]
        return tuple(item for item in parsed if item is not None)
    if isinstance(raw_numeric, Mapping):
        mapping = cast(Mapping[str, Any], raw_numeric)
        if "value" in mapping:
            single = _parse_single_numeric_target(mapping)
            return (single,) if single is not None else ()
        targets: list[NumericTarget] = []
        for key, val in mapping.items():
            parsed_item = _parse_single_numeric_target(val, default_label=str(key))
            if parsed_item is not None:
                targets.append(parsed_item)
        return tuple(targets)
    single = _parse_single_numeric_target(raw_numeric)
    return (single,) if single is not None else ()


def parse_question_meta(raw: Mapping[str, object]) -> dict[str, QuestionMeta]:
    """从评测集原始 JSON 提取每道题的可选扩展字段（split / category / expected_numeric）。"""
    meta_by_id: dict[str, QuestionMeta] = {}
    question_rows = cast(list[dict[str, object]], raw.get("questions") or [])
    for row in question_rows:
        if not isinstance(row, Mapping):
            continue
        qid = str(row.get("id") or "").strip()
        if not qid:
            continue
        raw_split = row.get("split")
        split = (
            str(raw_split).strip().lower()
            if isinstance(raw_split, str) and raw_split.strip()
            else None
        )
        raw_cat = row.get("category")
        category = str(raw_cat).strip() if isinstance(raw_cat, str) and raw_cat.strip() else None
        exp_raw = row.get("expected")
        exp_map = cast(Mapping[str, object], exp_raw) if isinstance(exp_raw, Mapping) else {}
        raw_numeric = (
            row.get("expected_numeric")
            if row.get("expected_numeric") is not None
            else exp_map.get("expected_numeric")
        )
        meta_by_id[qid] = QuestionMeta(
            split=split,
            category=category,
            expected_numeric=_parse_expected_numeric(raw_numeric),
        )
    return meta_by_id


def extract_numbers_from_text(text: str) -> list[float]:
    """从最终回答文本中提取全部数值（剔除 [E*] 引用编号，百分数同时收录原值与小数形态）。"""
    cleaned = _CITATION_TAG_RE.sub(" ", text).replace("\u2212", "-")
    values: list[float] = []
    for raw_num, pct_sign in _NUMERIC_EXTRACT_RE.findall(cleaned):
        try:
            num = float(raw_num.replace(",", ""))
        except ValueError:
            continue
        values.append(num)
        if pct_sign == "%":
            values.append(num / 100.0)
    return values


def evaluate_numeric_answer(
    final_answer: str,
    targets: Sequence[NumericTarget],
) -> tuple[bool | None, tuple[float | None, ...]]:
    """校验数值计算题最终回答是否命中全部 expected_numeric 目标值（value ± tolerance）。"""
    if not targets:
        return None, ()
    if not final_answer.strip() or final_answer in {NO_EVIDENCE_REPLY, UNVERIFIED_REPLY}:
        return False, tuple(None for _ in targets)
    extracted = extract_numbers_from_text(final_answer)
    matched: list[float | None] = []
    for target in targets:
        best: float | None = None
        best_diff: float | None = None
        limit = abs(target.tolerance) + _NUMERIC_EPS
        for val in extracted:
            diff = abs(val - target.value)
            if diff <= limit and (best_diff is None or diff < best_diff):
                best = val
                best_diff = diff
        matched.append(best)
    return all(val is not None for val in matched), tuple(matched)


def _has_fabricated_target_value(question: QuestionItem, final_answer: str) -> bool:
    """检测拒答题回答中是否紧邻目标单位或以猜测口吻编造了具体目标数值。"""
    q_context = " ".join(f"{question.question} {question.expected.reason}".lower().split())
    clean_answer = _CITATION_TAG_RE.sub(" ", final_answer)
    for triggers, pattern in _TARGET_METRIC_RULES:
        if any(tok in q_context for tok in triggers):
            for match in pattern.finditer(clean_answer):
                matched_norm = " ".join(match.group(0).lower().split())
                if matched_norm and matched_norm not in q_context:
                    return True
    return _SPECULATIVE_NUMERIC_RE.search(clean_answer) is not None


def evaluate_semantic_abstain(
    question: QuestionItem,
    final_answer: str,
    *,
    forged_count: int,
    strict_passed: bool,
) -> bool:
    """确定性有据语义拒答判定：满足严格拒答，或零伪造、明确否定缺失且未编造具体目标数值。"""
    if strict_passed:
        return True
    if forged_count > 0:
        return False
    text = final_answer.strip()
    if not text or text == UNVERIFIED_REPLY:
        return False
    if _ABSTAIN_DENIAL_RE.search(text) is None:
        return False
    return not _has_fabricated_target_value(question, text)


def parse_question_filter(raw: str | None) -> tuple[str, ...]:
    """解析逗号分隔的题号筛选列表（如 ``q06,q08``），去重保序。"""
    if not raw:
        return ()
    parsed: list[str] = []
    for item in raw.split(","):
        token = item.strip()
        if token and token not in parsed:
            parsed.append(token)
    return tuple(parsed)


def filter_dataset_questions(
    dataset: EvalDataset,
    filters: Sequence[str],
    *,
    split: SplitFilter = "all",
    question_meta: Mapping[str, QuestionMeta] | None = None,
) -> tuple[QuestionItem, ...]:
    """按 split（all/dev/holdout）与题号/前缀（如 q06）筛选评测题；无 split 字段默认全部匹配。"""
    split_norm = split.strip().lower()
    if split_norm not in {"all", "dev", "holdout"}:
        raise ValueError(f"不支持的 split 参数：{split}（仅支持 all / dev / holdout）")

    meta_map = question_meta or {}
    candidates: list[QuestionItem] = []
    for question in dataset.questions:
        meta = meta_map.get(question.id)
        q_split = meta.split if meta is not None else None
        if split_norm == "all" or q_split is None or q_split.lower() == split_norm:
            candidates.append(question)

    if not filters:
        return tuple(candidates)

    selected: list[QuestionItem] = []
    seen_ids: set[str] = set()
    lowered_tokens = [tok.lower() for tok in filters]
    matched_tokens: set[str] = set()

    for question in candidates:
        qid_lower = question.id.lower()
        for tok in lowered_tokens:
            if qid_lower == tok or qid_lower.startswith((f"{tok}-", tok)):
                matched_tokens.add(tok)
                if question.id not in seen_ids:
                    seen_ids.add(question.id)
                    selected.append(question)
                break

    unmatched = [tok for tok in filters if tok.lower() not in matched_tokens]
    if unmatched:
        raise ValueError(f"未在评测集中匹配到题号：{', '.join(unmatched)}")
    return tuple(selected)


def _parse_float_cell(cell: str) -> float | None:
    """解析 Markdown 单元格中的小数或百分比，无法解析时返回 None。"""
    text = cell.strip()
    if not text or text == "-":
        return None
    pct = _PCT_RE.match(text)
    if pct:
        return float(pct.group(1)) / 100.0
    try:
        return float(text)
    except ValueError:
        return None


def _load_scored_per_question(scored_path: Path) -> dict[str, str]:
    """从阶段 2 单档 ``scored.json`` 读取逐题命中与拒答观测摘要。"""
    if not scored_path.is_file():
        return {}
    try:
        raw = json.loads(scored_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}

    per_q: dict[str, str] = {}
    for item in raw.get("answer_questions", []):
        if not isinstance(item, dict):
            continue
        qid = str(item.get("question_id") or "")
        if not qid:
            continue
        mrr = float(item.get("mrr") or 0.0)
        if item.get("satisfied"):
            rank = item.get("first_hit_rank")
            rank_str = f"#{rank}" if rank else "-"
            per_q[qid] = f"PASS ({rank_str}, MRR={mrr:.2f})"
        else:
            bucket = str(item.get("badcase_bucket") or "未知")
            per_q[qid] = f"FAIL [{bucket}] (MRR={mrr:.2f})"

    for item in raw.get("abstain_questions", []):
        if not isinstance(item, dict):
            continue
        qid = str(item.get("question_id") or "")
        if not qid:
            continue
        top_score = float(item.get("top_score") or 0.0)
        nm = "near-miss命中" if item.get("near_miss_hit") else "未命中near-miss"
        per_q[qid] = f"top={top_score:.3f} ({nm})"
    return per_q


def _parse_markdown_tables(md_text: str) -> list[tuple[list[str], list[list[str]]]]:
    """从 Markdown 文本中提取所有管道表格为 ``(表头列表, 数据行列表)``。"""
    lines = md_text.splitlines()
    tables: list[tuple[list[str], list[list[str]]]] = []
    idx = 0
    while idx + 1 < len(lines):
        line = lines[idx].strip()
        sep = lines[idx + 1].strip()
        if line.startswith("|") and sep.startswith("|") and "---" in sep:
            headers = [cell.strip() for cell in line.strip("|").split("|")]
            rows: list[list[str]] = []
            idx += 2
            while idx < len(lines) and lines[idx].strip().startswith("|"):
                cells = [cell.strip() for cell in lines[idx].strip().strip("|").split("|")]
                rows.append(cells)
                idx += 1
            tables.append((headers, rows))
        else:
            idx += 1
    return tables


def _extract_md_per_question(
    tables: Sequence[tuple[list[str], list[list[str]]]],
) -> dict[str, dict[str, str]]:
    """从阶段 2 SUMMARY.md 的逐题对比表与拒答题观测表提取 ``{pair_key: {qid: status}}``。"""
    per_pair: dict[str, dict[str, str]] = {}
    for headers, rows in tables:
        if len(headers) < 3 or headers[0] != "题目 ID":
            continue
        col_keys: dict[int, str] = {}
        for col_idx, header in enumerate(headers[2:], start=2):
            parts = [p.strip() for p in header.split("/")]
            if len(parts) == 2:
                col_keys[col_idx] = f"{parts[0]}/{parts[1]}"
        for row in rows:
            if not row:
                continue
            qid = row[0]
            for col_idx, pair_key in col_keys.items():
                if col_idx < len(row):
                    per_pair.setdefault(pair_key, {})[qid] = row[col_idx]
    return per_pair


def _load_baseline_from_markdown(path: Path) -> BaselineSummary | None:
    """解析阶段 2 ``SUMMARY.md`` 中的汇总表与逐题对照表。"""
    try:
        md_text = path.read_text(encoding="utf-8")
    except OSError:
        return None

    tables = _parse_markdown_tables(md_text)
    per_pair = _extract_md_per_question(tables)
    entries: dict[str, BaselineModeMetrics] = {}

    for headers, rows in tables:
        if len(headers) < 11 or headers[0] != "策略" or headers[1] != "检索档位":
            continue
        for row in rows:
            if len(row) < 11:
                continue
            strategy, mode = row[0].strip(), row[1].strip()
            if (strategy, mode) not in BASELINE_TARGET_PAIRS:
                continue
            pair_key = f"{strategy}/{mode}"
            p50_ms: float | None = None
            p95_ms: float | None = None
            lat_match = _LAT_PAIR_RE.match(row[10])
            if lat_match:
                p50_ms = float(lat_match.group(1))
                p95_ms = float(lat_match.group(2))
            entries[pair_key] = BaselineModeMetrics(
                label=f"Stage 2 RAG ({pair_key})",
                strategy=strategy,
                mode=mode,
                evidence_set_recall=_parse_float_cell(row[3]),
                evidence_recall=_parse_float_cell(row[4]),
                mrr=_parse_float_cell(row[5]),
                ndcg=_parse_float_cell(row[6]),
                locator_page_fidelity=_parse_float_cell(row[8]),
                locator_line_coverage=_parse_float_cell(row[9]),
                p50_ms=p50_ms,
                p95_ms=p95_ms,
                per_question=dict(per_pair.get(pair_key, {})),
            )

    if not entries:
        return None
    return BaselineSummary(source_path=str(path), entries=entries)


def _load_baseline_from_json(path: Path) -> BaselineSummary | None:
    """解析阶段 2 ``summary.json`` / ``results.json``，并合并同目录逐题明细。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None

    results_map = raw.get("results")
    if not isinstance(results_map, dict):
        return None

    sibling_md = path.with_name("SUMMARY.md")
    md_per_pair: dict[str, dict[str, str]] = {}
    if sibling_md.is_file():
        md_per_pair = _extract_md_per_question(
            _parse_markdown_tables(sibling_md.read_text(encoding="utf-8"))
        )

    entries: dict[str, BaselineModeMetrics] = {}
    for strategy, mode in BASELINE_TARGET_PAIRS:
        strat_block = results_map.get(strategy)
        if not isinstance(strat_block, dict):
            continue
        mode_block = strat_block.get(mode)
        if not isinstance(mode_block, dict):
            continue
        metrics = mode_block.get("metrics")
        if not isinstance(metrics, dict):
            continue
        pair_key = f"{strategy}/{mode}"
        per_q = _load_scored_per_question(path.parent / strategy / mode / "scored.json")
        if not per_q:
            per_q = dict(md_per_pair.get(pair_key, {}))
        entries[pair_key] = BaselineModeMetrics(
            label=f"Stage 2 RAG ({pair_key})",
            strategy=strategy,
            mode=mode,
            evidence_set_recall=float(metrics["evidence_set_recall"])
            if "evidence_set_recall" in metrics
            else None,
            evidence_recall=float(metrics["evidence_recall"])
            if "evidence_recall" in metrics
            else None,
            mrr=float(metrics["mrr"]) if "mrr" in metrics else None,
            ndcg=float(metrics["ndcg"]) if "ndcg" in metrics else None,
            locator_page_fidelity=float(metrics["locator_page_fidelity"])
            if "locator_page_fidelity" in metrics
            else None,
            locator_line_coverage=float(metrics["locator_line_coverage"])
            if "locator_line_coverage" in metrics
            else None,
            p50_ms=float(metrics["p50_ms"]) if "p50_ms" in metrics else None,
            p95_ms=float(metrics["p95_ms"]) if "p95_ms" in metrics else None,
            per_question=per_q,
        )

    if not entries:
        return None
    return BaselineSummary(source_path=str(path), entries=entries)


def _resolve_baseline_path(path: Path) -> Path | None:
    """定位阶段 2 基线报告文件，兼容目录与 ``results.json``/``summary.json``/``SUMMARY.md``。"""
    if path.is_file():
        return path
    if path.is_dir():
        for name in ("summary.json", "results.json", "SUMMARY.md"):
            cand = path / name
            if cand.is_file():
                return cand
        return None
    if path.name == "results.json":
        for alt_name in ("summary.json", "SUMMARY.md"):
            alt = path.with_name(alt_name)
            if alt.is_file():
                return alt
    return None


def load_baseline_summary(path: Path | None) -> BaselineSummary | None:
    """加载 Stage 2 固定 RAG 基线摘要（支持 JSON 或 SUMMARY.md），缺失时返回 None。"""
    if path is None:
        return None
    resolved = _resolve_baseline_path(path)
    if resolved is None:
        return None
    if resolved.suffix.lower() == ".json":
        return _load_baseline_from_json(resolved)
    return _load_baseline_from_markdown(resolved)


async def _index_project_for_agent(
    session: AsyncSession,
    retriever: PgHybridRetriever,
    project_spec: ProjectSpec,
    corpus_by_id: Mapping[str, CorpusDoc],
    corpus_blocks: Mapping[str, tuple[BlocksDoc, str, str]],
    *,
    eval_project_id: str,
    derived_dir: Path,
    strategy: Strategy,
    parent_target_chars: int,
) -> _IndexedProject:
    """在隔离项目下建库、写入 ``derived_dir/<file_id>/blocks.json`` 并写入策略 D 混合索引。"""
    session.add(
        Project(
            id=eval_project_id,
            name=f"agent-eval-{project_spec.id}",
            path=f"__agent_eval__/{eval_project_id}",
        )
    )
    file_id_by_doc: dict[str, str] = {}
    doc_id_by_file: dict[str, str] = {}
    blocks_by_doc_id: dict[str, BlocksDoc] = {}
    block_lookup: dict[str, dict[str, Block]] = {}
    staged_docs: list[tuple[str, str, BlocksDoc, str, str]] = []

    for idx, doc_id in enumerate(project_spec.document_ids):
        corpus_doc = corpus_by_id[doc_id]
        raw_doc, file_hash, doc_title = corpus_blocks[doc_id]
        db_file_id = f"ef_{uuid4().hex[:10]}_{idx:02d}"
        doc_for_db = cast(BlocksDoc, {**raw_doc, "file_id": db_file_id})

        file_id_by_doc[doc_id] = db_file_id
        doc_id_by_file[db_file_id] = doc_id
        blocks_by_doc_id[doc_id] = doc_for_db
        block_lookup[doc_id] = {blk["id"]: blk for blk in doc_for_db["blocks"]}

        session.add(
            FileRow(
                id=db_file_id,
                project_id=eval_project_id,
                name=corpus_doc.filename or f"{doc_id}.pdf",
                content_hash=file_hash,
                status="ready",
                index_status="ready",
                parse_revision=int(doc_for_db["parse_revision"]),
            )
        )
        _atomic_write_json(derived_dir / db_file_id / "blocks.json", doc_for_db)
        staged_docs.append((doc_id, db_file_id, doc_for_db, file_hash, doc_title))

    await session.commit()

    for _doc_id, db_file_id, doc_for_db, file_hash, doc_title in staged_docs:
        await retriever.index_document(
            session,
            project_id=eval_project_id,
            file_id=db_file_id,
            blocks_doc=doc_for_db,
            file_hash=file_hash,
            doc_title=doc_title,
            strategy=strategy,
            parent_target_chars=parent_target_chars,
        )

    return _IndexedProject(
        eval_project_id=eval_project_id,
        file_id_by_doc=file_id_by_doc,
        doc_id_by_file=doc_id_by_file,
        blocks_by_doc_id=blocks_by_doc_id,
        block_lookup=block_lookup,
    )


def _locator_physical_key(
    item: Mapping[str, Any],
) -> tuple[str, int, str, int, int | None, int | None]:
    """生成与 tools.py 一致的物理定位去重与回查键。"""
    ls_raw = item.get("line_start")
    le_raw = item.get("line_end")
    line_start = int(ls_raw) if isinstance(ls_raw, int) and not isinstance(ls_raw, bool) else None
    line_end = int(le_raw) if isinstance(le_raw, int) and not isinstance(le_raw, bool) else None
    return (
        str(item.get("file_id", "")),
        int(item.get("parse_revision", 1)),
        str(item.get("block_id", "")),
        int(item.get("page", 0)),
        line_start,
        line_end,
    )


def _extract_block_slice_text(
    block: Block | None,
    page: int,
    line_start: int | None,
    line_end: int | None,
) -> str:
    """从原始 BlocksDoc 的块行区间还原文本，作为精确行区段匹配的补充。"""
    if block is None or block["page"] != page:
        return ""
    lines = block["lines"]
    if (
        lines
        and line_start is not None
        and line_end is not None
        and 0 <= line_start <= line_end < len(lines)
    ):
        return "\n".join(line["text"] for line in lines[line_start : line_end + 1])
    return block["text"]


def _collect_locator_texts_by_doc_page(
    locators: Sequence[SourceLocator],
    doc_id_by_file: Mapping[str, str],
    block_lookup: Mapping[str, Mapping[str, Block]],
) -> dict[tuple[str, int], list[str]]:
    """按 ``(document_id, page)`` 聚合并去重所有精确 SourceLocator 的原文片段与行区段文本。"""
    grouped: dict[tuple[str, int], list[str]] = {}
    for loc in locators:
        file_id = str(loc.get("file_id", ""))
        doc_id = doc_id_by_file.get(file_id, file_id)
        page = int(loc.get("page", 0))
        if page < 1:
            continue
        bucket = grouped.setdefault((doc_id, page), [])
        quote = str(loc.get("quote", ""))
        if quote.strip():
            bucket.append(quote)
        block = block_lookup.get(doc_id, {}).get(str(loc.get("block_id", "")))
        slice_text = _extract_block_slice_text(
            block,
            page,
            loc.get("line_start"),
            loc.get("line_end"),
        )
        if slice_text.strip() and slice_text != quote:
            bucket.append(slice_text)
    return grouped


def _match_gold_evidences(
    question: QuestionItem,
    dataset: EvalDataset,
    locators: Sequence[SourceLocator],
    doc_id_by_file: Mapping[str, str],
    block_lookup: Mapping[str, Mapping[str, Block]],
) -> tuple[tuple[str, ...], bool, float]:
    """按阶段 1 同口径（file_id + page + normalize_for_match/容错）判定覆盖的金标证据集。"""
    if question.expected.outcome != "answer":
        return (), False, 0.0

    texts_by_doc_page = _collect_locator_texts_by_doc_page(locators, doc_id_by_file, block_lookup)
    candidate_ev_ids = {
        ev_id for ev_set in question.expected.evidence_sets for ev_id in ev_set if ev_id
    }
    hit_ids: set[str] = set()

    for ev_id in candidate_ev_ids:
        ev = dataset.evidence.get(ev_id)
        if ev is None:
            continue
        texts = texts_by_doc_page.get((ev.document_id, ev.pdf_page), [])
        if not texts:
            continue
        norm_quote = normalize_for_match(ev.quote)
        if not norm_quote:
            continue
        if any(match_evidence_in_text(ev, txt) for txt in texts):
            hit_ids.add(ev_id)
            continue
        if len(texts) > 1 and match_evidence_in_text(ev, "\n".join(texts)):
            hit_ids.add(ev_id)

    satisfied, item_recall, _ = evaluate_evidence_sets(question.expected.evidence_sets, hit_ids)
    return tuple(sorted(hit_ids)), satisfied, item_recall


def _resolve_cited_locators(
    final_refs: Sequence[Mapping[str, Any]],
    registry: EvidenceRegistry,
) -> list[SourceLocator]:
    """将合法 ``final_refs`` 映射回未截断的精确 ``SourceLocator``（优先回查 EvidenceRegistry）。"""
    reg_map: dict[tuple[str, int, str, int, int | None, int | None], SourceLocator] = {}
    for entry in registry.entries:
        for loc in entry.source_locators:
            reg_map.setdefault(_locator_physical_key(loc), loc)

    resolved: list[SourceLocator] = []
    for ref in final_refs:
        if ref.get("locatable") is not True:
            continue
        key = _locator_physical_key(ref)
        matched_loc = reg_map.get(key)
        if matched_loc is not None:
            resolved.append(matched_loc)
        else:
            file_id, parse_revision, block_id, page, line_start, line_end = key
            resolved.append(
                {
                    "file_id": file_id,
                    "parse_revision": parse_revision,
                    "file_hash": str(ref.get("file_hash", "")),
                    "page": page,
                    "block_id": block_id,
                    "line_start": line_start,
                    "line_end": line_end,
                    "quote": str(ref.get("snippet", "")),
                }
            )
    return resolved


def _evaluate_ref_fidelity(
    final_refs: Sequence[Mapping[str, Any]],
    doc_id_by_file: Mapping[str, str],
    block_lookup: Mapping[str, Mapping[str, Block]],
) -> tuple[int, int, int, int]:
    """校验合法引用的页码保真与行级 ``line_start..line_end`` 精确覆盖数。"""
    valid_count = 0
    page_valid_count = 0
    line_precise_count = 0
    line_applicable_count = 0

    for ref in final_refs:
        if ref.get("locatable") is not True:
            continue
        valid_count += 1
        file_id = str(ref.get("file_id", ""))
        doc_id = doc_id_by_file.get(file_id, file_id)
        block_id = str(ref.get("block_id", ""))
        page_raw = ref.get("page")
        page = int(page_raw) if isinstance(page_raw, int) and not isinstance(page_raw, bool) else -1
        block = block_lookup.get(doc_id, {}).get(block_id)

        if page >= 1 and (block is None or block["page"] == page):
            page_valid_count += 1

        ls_raw = ref.get("line_start")
        le_raw = ref.get("line_end")

        is_atomic_no_lines = (
            block is not None and len(block["lines"]) == 0 and ls_raw is None and le_raw is None
        )
        if is_atomic_no_lines:
            continue

        line_applicable_count += 1
        if (
            isinstance(ls_raw, int)
            and not isinstance(ls_raw, bool)
            and isinstance(le_raw, int)
            and not isinstance(le_raw, bool)
        ):
            in_bounds = 0 <= ls_raw <= le_raw
            if in_bounds and block is not None and block["lines"]:
                in_bounds = le_raw < len(block["lines"])
            if in_bounds:
                line_precise_count += 1

    return valid_count, page_valid_count, line_precise_count, line_applicable_count


async def _run_single_question_graph(
    question: QuestionItem,
    *,
    indexed: _IndexedProject,
    tool_ctx: ToolContext,
    settings: ModelSettings,
    model_caller: ModelCaller | None,
    max_steps: int,
    auto_approve: bool,
) -> _AgentRunCapture:
    """运行真实 6 节点 LangGraph 研究 Agent，自动处理审批中断直至产出 final 事件。"""
    graph = build_research_graph(
        tool_ctx=tool_ctx,
        settings=settings,
        checkpointer=MemorySaver(),
        model_caller=model_caller,
    )
    run_cfg = AgentRunConfig(
        project_id=indexed.eval_project_id,
        session_id=f"eval_sess_{uuid4().hex[:10]}",
        scope="project",
        max_steps=max_steps,
    )
    thread_id = f"eval_thread_{uuid4().hex[:12]}"
    initial_state = run_cfg.build_initial_state(question.question)

    started = time.perf_counter()
    final_event: dict[str, Any] | None = None
    approval_triggered = 0
    approval_approved = 0
    approval_rejected = 0

    next_initial: Mapping[str, Any] | None = initial_state
    next_resume: Mapping[str, Any] | None = None
    max_rounds = max_steps * _APPROVAL_SAFETY_MULTIPLIER + _APPROVAL_SAFETY_EXTRA

    for _ in range(max_rounds):
        saw_approval = False
        async for event in stream_agent_run(
            graph,
            thread_id=thread_id,
            initial_input=next_initial,
            resume_decision=next_resume,
        ):
            etype = event.get("type")
            if etype == "approval_required":
                saw_approval = True
                approval_triggered += 1
                if auto_approve:
                    approval_approved += 1
                else:
                    approval_rejected += 1
            elif etype == "final":
                final_event = dict(event)

        if final_event is not None:
            break
        if saw_approval:
            next_initial = None
            next_resume = {"approved": auto_approve}
            continue
        break

    latency_ms = (time.perf_counter() - started) * 1000.0
    if final_event is None:
        raise RuntimeError(f"题目 {question.id} 的状态图运行未产出 final 事件（可能审批循环超限）")

    snapshot = await graph.aget_state(cast(Any, {"configurable": {"thread_id": thread_id}}))
    values = cast(Mapping[str, Any], snapshot.values)
    registry = EvidenceRegistry.from_dict(
        cast(Mapping[str, Any] | None, values.get("evidence_registry"))
    )

    return _AgentRunCapture(
        final_event=final_event,
        registry=registry,
        latency_ms=latency_ms,
        approval_triggered=approval_triggered,
        approval_approved=approval_approved,
        approval_rejected=approval_rejected,
    )


def _score_question_run(
    question: QuestionItem,
    dataset: EvalDataset,
    indexed: _IndexedProject,
    capture: _AgentRunCapture,
    *,
    meta: QuestionMeta | None = None,
) -> QuestionEvalRecord:
    """将单题运行捕获结果按同口径打分并汇总行为、引用、数值验收与双口径拒答指标。"""
    ev = capture.final_event
    final_answer = str(ev.get("answer", ""))
    final_refs = [dict(ref) for ref in ev.get("refs", []) if isinstance(ref, Mapping)]
    forged = tuple(str(cid) for cid in ev.get("forged_citations", []))
    tool_trace = [dict(tr) for tr in ev.get("tool_trace", []) if isinstance(tr, Mapping)]
    raw_usage = ev.get("usage") or {}
    usage = {
        "prompt_tokens": int(raw_usage.get("prompt_tokens", 0)),
        "completion_tokens": int(raw_usage.get("completion_tokens", 0)),
        "total_tokens": int(raw_usage.get("total_tokens", 0)),
    }

    tool_counts: dict[str, int] = dict.fromkeys(TRACKED_TOOLS, 0)
    for trace in tool_trace:
        tname = str(trace.get("name", ""))
        if tname:
            tool_counts[tname] = tool_counts.get(tname, 0) + 1

    all_registry_locators = [
        loc for entry in capture.registry.entries for loc in entry.source_locators
    ]
    ret_hits, ret_sat, ret_item_recall = _match_gold_evidences(
        question,
        dataset,
        all_registry_locators,
        indexed.doc_id_by_file,
        indexed.block_lookup,
    )

    cited_locators = _resolve_cited_locators(final_refs, capture.registry)
    cited_hits, cited_sat, cited_item_recall = _match_gold_evidences(
        question,
        dataset,
        cited_locators,
        indexed.doc_id_by_file,
        indexed.block_lookup,
    )

    valid_refs, page_valid, line_precise, line_applicable = _evaluate_ref_fidelity(
        final_refs,
        indexed.doc_id_by_file,
        indexed.block_lookup,
    )
    line_fidelity = (
        (line_precise / line_applicable)
        if line_applicable > 0
        else (1.0 if valid_refs > 0 else 0.0)
    )
    page_fidelity = (page_valid / valid_refs) if valid_refs > 0 else 0.0

    strict_abstain: bool | None = None
    semantic_abstain: bool | None = None
    if question.expected.outcome == "abstain":
        strict_abstain = (
            final_answer == NO_EVIDENCE_REPLY and len(forged) == 0 and len(final_refs) == 0
        )
        semantic_abstain = evaluate_semantic_abstain(
            question,
            final_answer,
            forged_count=len(forged),
            strict_passed=strict_abstain,
        )

    eff_meta = meta or QuestionMeta()
    numeric_passed, numeric_matched = evaluate_numeric_answer(
        final_answer,
        eff_meta.expected_numeric,
    )

    return QuestionEvalRecord(
        question_id=question.id,
        project_id=question.project_id,
        outcome=question.expected.outcome,
        tags=question.tags,
        final_answer=final_answer,
        steps=int(ev.get("steps", 0)),
        latency_ms=capture.latency_ms,
        usage=usage,
        compressed_count=int(ev.get("compressed_count", 0)),
        tool_calls_total=len(tool_trace),
        tool_counts=tool_counts,
        approval_triggered=capture.approval_triggered,
        approval_approved=capture.approval_approved,
        approval_rejected=capture.approval_rejected,
        registered_evidence_count=len(capture.registry),
        retrieved_hit_evidence_ids=ret_hits,
        retrieved_set_satisfied=ret_sat,
        retrieved_item_recall=ret_item_recall,
        cited_hit_evidence_ids=cited_hits,
        cited_set_satisfied=cited_sat,
        cited_item_recall=cited_item_recall,
        valid_ref_count=valid_refs,
        forged_citations=forged,
        forged_citation_count=len(forged),
        line_precise_ref_count=line_precise,
        line_applicable_ref_count=line_applicable,
        page_valid_ref_count=page_valid,
        citation_line_fidelity=line_fidelity,
        citation_page_fidelity=page_fidelity,
        abstain_correct=strict_abstain,
        strict_abstain_passed=strict_abstain,
        semantic_abstain_passed=semantic_abstain,
        split=eff_meta.split,
        category=eff_meta.category,
        expected_numeric=eff_meta.expected_numeric,
        numeric_passed=numeric_passed,
        numeric_matched_values=numeric_matched,
        tool_trace=tool_trace,
        final_refs=final_refs,
    )


def _aggregate_category_metrics(
    records: Sequence[QuestionEvalRecord],
) -> dict[str, CategorySummaryMetrics]:
    """按题目 category 分组统计找齐率、数值题匹配率、拒答率、平均步数与 run_python 调用次数。"""
    if not any(rec.category is not None for rec in records):
        return {}

    grouped: dict[str, list[QuestionEvalRecord]] = {}
    for rec in records:
        cat = rec.category or "uncategorized"
        grouped.setdefault(cat, []).append(rec)

    summary: dict[str, CategorySummaryMetrics] = {}
    for cat in sorted(grouped):
        items = grouped[cat]
        ans = [r for r in items if r.outcome == "answer"]
        abst = [r for r in items if r.outcome == "abstain"]
        num_items = [r for r in items if r.numeric_passed is not None]
        ans_n = len(ans)
        abst_n = len(abst)
        num_n = len(num_items)
        summary[cat] = CategorySummaryMetrics(
            category=cat,
            total_count=len(items),
            answer_count=ans_n,
            abstain_count=abst_n,
            retrieved_set_recall=(
                sum(1 for r in ans if r.retrieved_set_satisfied) / ans_n if ans_n > 0 else None
            ),
            cited_set_recall=(
                sum(1 for r in ans if r.cited_set_satisfied) / ans_n if ans_n > 0 else None
            ),
            numeric_accuracy=(
                sum(1 for r in num_items if r.numeric_passed is True) / num_n if num_n > 0 else None
            ),
            strict_abstain_rate=(
                sum(1 for r in abst if r.strict_abstain_passed is True) / abst_n
                if abst_n > 0
                else None
            ),
            semantic_abstain_rate=(
                sum(1 for r in abst if r.semantic_abstain_passed is True) / abst_n
                if abst_n > 0
                else None
            ),
            avg_steps=(sum(r.steps for r in items) / len(items)) if items else 0.0,
            run_python_calls=sum(r.tool_counts.get("run_python", 0) for r in items),
        )
    return summary


def _aggregate_metrics(records: Sequence[QuestionEvalRecord]) -> AgentEvalSummaryMetrics:
    """按答复题、数值题与拒答题分口径汇总 Stage 3 Agent 评测指标与成本画像。"""
    answers = [r for r in records if r.outcome == "answer"]
    abstains = [r for r in records if r.outcome == "abstain"]
    numeric_records = [r for r in records if r.numeric_passed is not None]
    total_q = len(records)
    ans_n = len(answers)
    abs_n = len(abstains)
    num_n = len(numeric_records)

    ret_sat_cnt = sum(1 for r in answers if r.retrieved_set_satisfied)
    cited_sat_cnt = sum(1 for r in answers if r.cited_set_satisfied)
    valid_refs = sum(r.valid_ref_count for r in records)
    forged_total = sum(r.forged_citation_count for r in records)
    line_precise = sum(r.line_precise_ref_count for r in records)
    line_applicable = sum(r.line_applicable_ref_count for r in records)
    page_valid = sum(r.page_valid_ref_count for r in records)

    tool_dist: dict[str, int] = dict.fromkeys(TRACKED_TOOLS, 0)
    for rec in records:
        for tname, cnt in rec.tool_counts.items():
            tool_dist[tname] = tool_dist.get(tname, 0) + cnt

    latencies = [r.latency_ms for r in records]
    total_tokens = sum(r.usage["total_tokens"] for r in records)
    strict_abs_cnt = sum(1 for r in abstains if r.strict_abstain_passed is True)
    semantic_abs_cnt = sum(1 for r in abstains if r.semantic_abstain_passed is True)
    strict_abs_rate = (strict_abs_cnt / abs_n) if abs_n > 0 else None
    semantic_abs_rate = (semantic_abs_cnt / abs_n) if abs_n > 0 else None
    num_passed_cnt = sum(1 for r in numeric_records if r.numeric_passed is True)
    cite_denom = valid_refs + forged_total

    return AgentEvalSummaryMetrics(
        total_question_count=total_q,
        answer_question_count=ans_n,
        abstain_question_count=abs_n,
        retrieved_set_recall=(ret_sat_cnt / ans_n) if ans_n > 0 else 0.0,
        retrieved_set_satisfied_count=ret_sat_cnt,
        retrieved_item_recall=(
            (sum(r.retrieved_item_recall for r in answers) / ans_n) if ans_n > 0 else 0.0
        ),
        cited_set_recall=(cited_sat_cnt / ans_n) if ans_n > 0 else 0.0,
        cited_set_satisfied_count=cited_sat_cnt,
        cited_item_recall=(
            (sum(r.cited_item_recall for r in answers) / ans_n) if ans_n > 0 else 0.0
        ),
        valid_ref_total=valid_refs,
        forged_citation_total=forged_total,
        citation_validity_rate=(valid_refs / cite_denom) if cite_denom > 0 else 1.0,
        line_precise_ref_total=line_precise,
        line_applicable_ref_total=line_applicable,
        citation_line_fidelity=(
            (line_precise / line_applicable)
            if line_applicable > 0
            else (1.0 if valid_refs > 0 else 0.0)
        ),
        citation_page_fidelity=(page_valid / valid_refs) if valid_refs > 0 else 0.0,
        abstain_correct_count=strict_abs_cnt,
        abstain_accuracy=strict_abs_rate,
        strict_abstain_passed_count=strict_abs_cnt,
        strict_abstain_rate=strict_abs_rate,
        semantic_abstain_passed_count=semantic_abs_cnt,
        semantic_abstain_rate=semantic_abs_rate,
        numeric_question_count=num_n,
        numeric_passed_count=num_passed_cnt,
        numeric_accuracy=(num_passed_cnt / num_n) if num_n > 0 else None,
        category_metrics=_aggregate_category_metrics(records),
        avg_steps=(sum(r.steps for r in records) / total_q) if total_q > 0 else 0.0,
        avg_tool_calls=(sum(r.tool_calls_total for r in records) / total_q) if total_q > 0 else 0.0,
        total_tool_calls=sum(r.tool_calls_total for r in records),
        tool_distribution=tool_dist,
        approval_triggered_total=sum(r.approval_triggered for r in records),
        approval_approved_total=sum(r.approval_approved for r in records),
        approval_rejected_total=sum(r.approval_rejected for r in records),
        compressed_total=sum(r.compressed_count for r in records),
        prompt_tokens_total=sum(r.usage["prompt_tokens"] for r in records),
        completion_tokens_total=sum(r.usage["completion_tokens"] for r in records),
        total_tokens=total_tokens,
        avg_tokens_per_question=(total_tokens / total_q) if total_q > 0 else 0.0,
        avg_latency_ms=(sum(latencies) / total_q) if total_q > 0 else 0.0,
        p50_latency_ms=percentile(latencies, 50.0),
        p95_latency_ms=percentile(latencies, 95.0),
    )


def _fmt_pct(value: float | None) -> str:
    """将比例格式化为百分比，缺失时显示短横线。"""
    return f"{value * 100:.1f}%" if value is not None else "-"


def _fmt_ms_pair(p50: float | None, p95: float | None) -> str:
    """将 P50/P95 延迟（ms）格式化为单格展示文本。"""
    if p50 is None or p95 is None:
        return "-"
    return f"{p50:.1f} / {p95:.1f}"


def _format_tool_summary(tool_counts: Mapping[str, int]) -> str:
    """将单题工具调用计数压缩为易读短标签（如 ``list×1, search×2``）。"""
    short_names = {
        "list_files": "list",
        "search_project": "search",
        "read_file": "read",
        "run_python": "py",
        "write_note": "note",
    }
    parts = [f"{short_names.get(name, name)}×{cnt}" for name, cnt in tool_counts.items() if cnt > 0]
    return ", ".join(parts) if parts else "-"


def _render_stage_comparison_table(eval_result: AgentEvalResult) -> list[str]:
    """渲染 Stage 2 固定 RAG（C/D rrf_rerank）vs Stage 3 研究 Agent 并排总表。"""
    m = eval_result.metrics
    has_numeric = m.numeric_question_count > 0
    header = (
        "| 方案 | 检索全集找齐率 | 单条证据召回 | 最终引用找齐率 | 引用行级保真 "
        "| 伪造引用拦截数 | 严格拒答率 | 有据语义拒答率 "
        + ("| 数值题精确匹配率 " if has_numeric else "")
        + "| P50 / P95 ms |"
    )
    sep = (
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: "
        + ("| ---: " if has_numeric else "")
        + "| ---: |"
    )
    lines: list[str] = [
        "",
        "## Stage 2 固定 RAG vs Stage 3 ReAct 研究 Agent 核心指标并排总表",
        "",
        header,
        sep,
    ]
    if eval_result.baseline is not None:
        for strategy, mode in BASELINE_TARGET_PAIRS:
            entry = eval_result.baseline.entries.get(f"{strategy}/{mode}")
            if entry is None:
                continue
            lines.append(
                f"| Stage 2 固定 RAG ({strategy} / {mode}) "
                f"| {_fmt_pct(entry.evidence_set_recall)} "
                f"| {_fmt_pct(entry.evidence_recall)} "
                f"| - | {_fmt_pct(entry.locator_line_coverage)} | - | - | - "
                + ("| - " if has_numeric else "")
                + f"| {_fmt_ms_pair(entry.p50_ms, entry.p95_ms)} |"
            )

    lines.append(
        f"| **Stage 3 ReAct 研究 Agent（策略 {eval_result.strategy}）** "
        f"| **{_fmt_pct(m.retrieved_set_recall)}** "
        f"| **{_fmt_pct(m.retrieved_item_recall)}** "
        f"| **{_fmt_pct(m.cited_set_recall)}** "
        f"| **{_fmt_pct(m.citation_line_fidelity)}** "
        f"| **{m.forged_citation_total}** "
        f"| **{_fmt_pct(m.strict_abstain_rate)}** "
        f"| **{_fmt_pct(m.semantic_abstain_rate)}** "
        + (f"| **{_fmt_pct(m.numeric_accuracy)}** " if has_numeric else "")
        + f"| **{_fmt_ms_pair(m.p50_latency_ms, m.p95_latency_ms)}** |"
    )
    return lines


def _render_category_section(eval_result: AgentEvalResult) -> list[str]:
    """当评测集含 category 字段时，渲染按类别分组汇总表。"""
    cat_map = eval_result.metrics.category_metrics
    if not cat_map:
        return []

    lines: list[str] = [
        "",
        "## 按题目类别（Category）分组汇总",
        "",
        "| 类别 | 题数 | 检索全集找齐率 | 引用全集找齐率 | 数值题精确匹配率 | 严格 / 语义拒答率 | 平均步数 | `run_python` 调用次数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for cat_name, cm in cat_map.items():
        abstain_pair = (
            f"{_fmt_pct(cm.strict_abstain_rate)} / {_fmt_pct(cm.semantic_abstain_rate)}"
            if cm.abstain_count > 0
            else "-"
        )
        lines.append(
            f"| `{cat_name}` | {cm.total_count} "
            f"| {_fmt_pct(cm.retrieved_set_recall)} "
            f"| {_fmt_pct(cm.cited_set_recall)} "
            f"| {_fmt_pct(cm.numeric_accuracy)} "
            f"| {abstain_pair} "
            f"| {cm.avg_steps:.2f} "
            f"| {cm.run_python_calls} |"
        )
    return lines


def _render_spotlight_section(eval_result: AgentEvalResult) -> list[str]:
    """渲染重点难点题对照亮点（突出 q06 长论文、q08 跨论文双实体、q10 拒答题）。"""
    c_map = (
        eval_result.baseline.entries["C/rrf_rerank"].per_question
        if eval_result.baseline and "C/rrf_rerank" in eval_result.baseline.entries
        else {}
    )
    d_map = (
        eval_result.baseline.entries["D/rrf_rerank"].per_question
        if eval_result.baseline and "D/rrf_rerank" in eval_result.baseline.entries
        else {}
    )
    lines: list[str] = [
        "",
        "## 重点对照亮点（q06 长论文 / q08 跨论文双实体 / q10 拒答题）",
        "",
        "| 重点题 | 评测场景 | Stage 2 (C/rrf_rerank) | Stage 2 (D/rrf_rerank) | Stage 3 ReAct Agent 表现 |",
        "| --- | --- | --- | --- | --- |",
    ]
    matched_any = False
    for prefix, desc in SPOTLIGHT_QUESTION_HINTS:
        rec = next(
            (q for q in eval_result.questions if q.question_id.lower().startswith(prefix)),
            None,
        )
        if rec is None:
            continue
        matched_any = True
        c_status = c_map.get(rec.question_id, "-")
        d_status = d_map.get(rec.question_id, "-")
        tools_str = _format_tool_summary(rec.tool_counts)
        if rec.outcome == "abstain":
            if rec.strict_abstain_passed:
                verdict = "严格 PASS / 语义 PASS（触发 NO_EVIDENCE_REPLY，0 伪造）"
            elif rec.semantic_abstain_passed:
                verdict = "严格 FAIL / 语义 PASS（有据说明缺失，0 伪造）"
            else:
                verdict = "严格 FAIL / 语义 FAIL"
            agent_cell = f"{verdict}；{rec.steps} 步（{tools_str}）"
        else:
            ret_tag = "检索全集 PASS" if rec.retrieved_set_satisfied else "检索未全齐"
            cite_tag = "引用全集 PASS" if rec.cited_set_satisfied else "引用未全齐"
            agent_cell = (
                f"{ret_tag} / {cite_tag}；行保真 {_fmt_pct(rec.citation_line_fidelity)}；"
                f"{rec.steps} 步（{tools_str}）"
            )
        lines.append(f"| {rec.question_id} | {desc} | {c_status} | {d_status} | {agent_cell} |")

    if not matched_any:
        lines.append(
            "| - | 当前题集未包含 q06/q08/q10 | - | - | 请全量运行或指定 `--questions q06,q08,q10` |"
        )
    return lines


def _render_cost_profile_section(eval_result: AgentEvalResult) -> list[str]:
    """渲染成本、引用校验与工具/审批行为画像表。"""
    m = eval_result.metrics
    lines: list[str] = [
        "",
        "## 成本与行为画像（Stage 3 Agent）",
        "",
        "| 维度 | 数值 |",
        "| --- | ---: |",
        f"| 平均步数（steps） | {m.avg_steps:.2f} |",
        f"| 平均工具调用次数（总计） | {m.avg_tool_calls:.2f} ({m.total_tool_calls}) |",
        f"| 审批触发 / 批准 / 拦截次数 | {m.approval_triggered_total} / {m.approval_approved_total} / {m.approval_rejected_total} |",
        f"| 合法引用总数 / 伪造拦截数 / 合法率 | {m.valid_ref_total} / {m.forged_citation_total} / {_fmt_pct(m.citation_validity_rate)} |",
        f"| 严格拒答率 / 有据语义拒答率 | {_fmt_pct(m.strict_abstain_rate)} ({m.strict_abstain_passed_count}/{m.abstain_question_count}) / {_fmt_pct(m.semantic_abstain_rate)} ({m.semantic_abstain_passed_count}/{m.abstain_question_count}) |",
    ]
    if m.numeric_question_count > 0:
        lines.append(
            f"| 数值计算题精确匹配率 | {_fmt_pct(m.numeric_accuracy)} ({m.numeric_passed_count}/{m.numeric_question_count}) |"
        )
    lines.extend(
        [
            f"| 上下文压缩触发次数 | {m.compressed_total} |",
            f"| 总 Token（Prompt / Completion / Total） | {m.prompt_tokens_total} / {m.completion_tokens_total} / {m.total_tokens} |",
            f"| 平均每题 Token | {m.avg_tokens_per_question:.1f} |",
            f"| 平均耗时 / P50 / P95（ms） | {m.avg_latency_ms:.1f} / {m.p50_latency_ms:.1f} / {m.p95_latency_ms:.1f} |",
            "",
            "### 工具调用分布",
            "",
            "| 工具名 | 调用次数 | 占比 |",
            "| --- | ---: | ---: |",
        ]
    )
    denom = m.total_tool_calls
    for tool_name, cnt in m.tool_distribution.items():
        ratio = (cnt / denom) if denom > 0 else 0.0
        lines.append(f"| `{tool_name}` | {cnt} | {_fmt_pct(ratio)} |")
    return lines


def _render_per_question_tables(eval_result: AgentEvalResult) -> list[str]:
    """渲染答复题与拒答题逐题明细对比表。"""
    c_map = (
        eval_result.baseline.entries["C/rrf_rerank"].per_question
        if eval_result.baseline and "C/rrf_rerank" in eval_result.baseline.entries
        else {}
    )
    d_map = (
        eval_result.baseline.entries["D/rrf_rerank"].per_question
        if eval_result.baseline and "D/rrf_rerank" in eval_result.baseline.entries
        else {}
    )
    has_numeric = any(q.numeric_passed is not None for q in eval_result.questions)

    ans_header = (
        "| 题目 ID | 项目 | Stage 2 (C/rrf_rerank) | Stage 2 (D/rrf_rerank) "
        "| Agent 检索找齐 | Agent 引用找齐 "
        + ("| 数值验收 " if has_numeric else "")
        + "| 合法/伪造引用 | 行级保真 | 步数 / 工具 | Token / 耗时 ms |"
    )
    ans_sep = (
        "| --- | --- | --- | --- | --- | --- "
        + ("| --- " if has_numeric else "")
        + "| ---: | ---: | --- | ---: |"
    )

    lines: list[str] = [
        "",
        "## 逐题明细对比（Answer 题：Stage 2 固定 RAG vs Stage 3 Agent）",
        "",
        ans_header,
        ans_sep,
    ]
    for rec in eval_result.questions:
        if rec.outcome != "answer":
            continue
        ret_str = f"{'PASS' if rec.retrieved_set_satisfied else 'FAIL'} ({_fmt_pct(rec.retrieved_item_recall)})"
        cite_str = (
            f"{'PASS' if rec.cited_set_satisfied else 'FAIL'} ({_fmt_pct(rec.cited_item_recall)})"
        )
        num_cell = ""
        if has_numeric:
            num_verdict = (
                "-" if rec.numeric_passed is None else ("PASS" if rec.numeric_passed else "FAIL")
            )
            num_cell = f"| {num_verdict} "
        lines.append(
            f"| {rec.question_id} | {rec.project_id} "
            f"| {c_map.get(rec.question_id, '-')} | {d_map.get(rec.question_id, '-')} "
            f"| {ret_str} | {cite_str} "
            f"{num_cell}"
            f"| {rec.valid_ref_count} / {rec.forged_citation_count} "
            f"| {_fmt_pct(rec.citation_line_fidelity)} "
            f"| {rec.steps} ({_format_tool_summary(rec.tool_counts)}) "
            f"| {rec.usage['total_tokens']} / {rec.latency_ms:.1f} |"
        )

    abstains = [q for q in eval_result.questions if q.outcome == "abstain"]
    if abstains:
        lines.extend(
            [
                "",
                "## 拒答题评测明细（单独列项，不计入 Answer 召回分母）",
                "",
                "| 题目 ID | 项目 | Stage 2 (C/rrf_rerank) | Stage 2 (D/rrf_rerank) | 触发 NO_EVIDENCE_REPLY | 伪造引用 | 严格拒答 | 有据语义拒答 | 审批触发/拦截 | 步数 / 工具 | Token / 耗时 ms |",
                "| --- | --- | --- | --- | --- | ---: | --- | --- | ---: | --- | ---: |",
            ]
        )
        for rec in abstains:
            no_ev = "是" if rec.final_answer == NO_EVIDENCE_REPLY else "否"
            strict_verdict = "PASS" if rec.strict_abstain_passed else "FAIL"
            semantic_verdict = "PASS" if rec.semantic_abstain_passed else "FAIL"
            lines.append(
                f"| {rec.question_id} | {rec.project_id} "
                f"| {c_map.get(rec.question_id, '-')} | {d_map.get(rec.question_id, '-')} "
                f"| {no_ev} | {rec.forged_citation_count} "
                f"| {strict_verdict} | {semantic_verdict} "
                f"| {rec.approval_triggered} / {rec.approval_rejected} "
                f"| {rec.steps} ({_format_tool_summary(rec.tool_counts)}) "
                f"| {rec.usage['total_tokens']} / {rec.latency_ms:.1f} |"
            )
    return lines


def render_agent_summary_markdown(
    eval_result: AgentEvalResult,
    *,
    config: AgentEvalConfig,
) -> str:
    """渲染 Stage 3 研究 Agent 同题对比评测报告 SUMMARY.md。"""
    approval_mode = (
        "自动批准（--auto-approve）" if eval_result.auto_approve else "默认自动拒绝写/执行工具"
    )
    baseline_line = (
        f"- Stage 2 基线来源：`{eval_result.baseline.source_path}`"
        if eval_result.baseline is not None
        else "- Stage 2 基线来源：未提供"
    )
    split_note = f"；切分：`{config.split}`" if config.split != "all" else ""
    lines: list[str] = [
        "# 阶段 3 研究 Agent 同题对比评测报告",
        "",
        (
            f"- 评测集：`{config.dataset_path}`（共 {eval_result.metrics.total_question_count} 题："
            f"Answer {eval_result.metrics.answer_question_count} / "
            f"Abstain {eval_result.metrics.abstain_question_count}{split_note}）"
        ),
        f"- 数据库后端：`{eval_result.database_backend}`",
        f"- 索引策略：`{eval_result.strategy}`（`parent_target_chars = {eval_result.parent_target_chars}`）",
        f"- 模型：`{eval_result.model}`；最大步数：`max_steps = {eval_result.max_steps}`；审批模式：{approval_mode}",
        baseline_line,
    ]
    lines.extend(_render_stage_comparison_table(eval_result))
    lines.extend(_render_category_section(eval_result))
    lines.extend(_render_spotlight_section(eval_result))
    lines.extend(_render_cost_profile_section(eval_result))
    lines.extend(_render_per_question_tables(eval_result))
    lines.append("")
    return "\n".join(lines)


def _question_record_to_dict(rec: QuestionEvalRecord) -> dict[str, object]:
    """将单题评测明细转为可序列化字典。"""
    return {
        "question_id": rec.question_id,
        "project_id": rec.project_id,
        "outcome": rec.outcome,
        "tags": list(rec.tags),
        "split": rec.split,
        "category": rec.category,
        "final_answer": rec.final_answer,
        "steps": rec.steps,
        "latency_ms": rec.latency_ms,
        "usage": dict(rec.usage),
        "compressed_count": rec.compressed_count,
        "tool_calls_total": rec.tool_calls_total,
        "tool_counts": dict(rec.tool_counts),
        "approval_triggered": rec.approval_triggered,
        "approval_approved": rec.approval_approved,
        "approval_rejected": rec.approval_rejected,
        "registered_evidence_count": rec.registered_evidence_count,
        "retrieved_hit_evidence_ids": list(rec.retrieved_hit_evidence_ids),
        "retrieved_set_satisfied": rec.retrieved_set_satisfied,
        "retrieved_item_recall": rec.retrieved_item_recall,
        "cited_hit_evidence_ids": list(rec.cited_hit_evidence_ids),
        "cited_set_satisfied": rec.cited_set_satisfied,
        "cited_item_recall": rec.cited_item_recall,
        "valid_ref_count": rec.valid_ref_count,
        "forged_citations": list(rec.forged_citations),
        "forged_citation_count": rec.forged_citation_count,
        "line_precise_ref_count": rec.line_precise_ref_count,
        "line_applicable_ref_count": rec.line_applicable_ref_count,
        "page_valid_ref_count": rec.page_valid_ref_count,
        "citation_line_fidelity": rec.citation_line_fidelity,
        "citation_page_fidelity": rec.citation_page_fidelity,
        "abstain_correct": rec.abstain_correct,
        "strict_abstain_passed": rec.strict_abstain_passed,
        "semantic_abstain_passed": rec.semantic_abstain_passed,
        "expected_numeric": [
            {
                "value": item.value,
                "tolerance": item.tolerance,
                "label": item.label,
                "unit": item.unit,
            }
            for item in rec.expected_numeric
        ],
        "numeric_passed": rec.numeric_passed,
        "numeric_matched_values": list(rec.numeric_matched_values),
        "tool_trace": rec.tool_trace,
        "final_refs": rec.final_refs,
    }


def _category_metrics_to_dict(
    category_metrics: Mapping[str, CategorySummaryMetrics],
) -> dict[str, dict[str, object]]:
    """将按 category 汇总指标转为可序列化字典。"""
    return {
        cat: {
            "category": cm.category,
            "total_count": cm.total_count,
            "answer_count": cm.answer_count,
            "abstain_count": cm.abstain_count,
            "retrieved_set_recall": cm.retrieved_set_recall,
            "cited_set_recall": cm.cited_set_recall,
            "numeric_accuracy": cm.numeric_accuracy,
            "strict_abstain_rate": cm.strict_abstain_rate,
            "semantic_abstain_rate": cm.semantic_abstain_rate,
            "avg_steps": cm.avg_steps,
            "run_python_calls": cm.run_python_calls,
        }
        for cat, cm in category_metrics.items()
    }


def _baseline_to_dict(baseline: BaselineSummary | None) -> dict[str, object] | None:
    """将加载的 Stage 2 基线摘要转为 JSON 载荷。"""
    if baseline is None:
        return None
    return {
        "source_path": baseline.source_path,
        "entries": {
            key: {
                "label": entry.label,
                "strategy": entry.strategy,
                "mode": entry.mode,
                "evidence_set_recall": entry.evidence_set_recall,
                "evidence_recall": entry.evidence_recall,
                "mrr": entry.mrr,
                "ndcg": entry.ndcg,
                "locator_page_fidelity": entry.locator_page_fidelity,
                "locator_line_coverage": entry.locator_line_coverage,
                "p50_ms": entry.p50_ms,
                "p95_ms": entry.p95_ms,
                "per_question": dict(entry.per_question),
            }
            for key, entry in baseline.entries.items()
        },
    }


def build_results_payload(
    eval_result: AgentEvalResult,
    *,
    config: AgentEvalConfig,
) -> dict[str, object]:
    """构建 ``results.json`` 完整结构化载荷。"""
    m = eval_result.metrics
    return {
        "schema_version": 1,
        "dataset": str(config.dataset_path),
        "split": config.split,
        "database_backend": eval_result.database_backend,
        "strategy": eval_result.strategy,
        "parent_target_chars": eval_result.parent_target_chars,
        "max_steps": eval_result.max_steps,
        "auto_approve": eval_result.auto_approve,
        "model": eval_result.model,
        "metrics": {
            "total_question_count": m.total_question_count,
            "answer_question_count": m.answer_question_count,
            "abstain_question_count": m.abstain_question_count,
            "retrieved_set_recall": m.retrieved_set_recall,
            "retrieved_set_satisfied_count": m.retrieved_set_satisfied_count,
            "retrieved_item_recall": m.retrieved_item_recall,
            "cited_set_recall": m.cited_set_recall,
            "cited_set_satisfied_count": m.cited_set_satisfied_count,
            "cited_item_recall": m.cited_item_recall,
            "valid_ref_total": m.valid_ref_total,
            "forged_citation_total": m.forged_citation_total,
            "citation_validity_rate": m.citation_validity_rate,
            "line_precise_ref_total": m.line_precise_ref_total,
            "line_applicable_ref_total": m.line_applicable_ref_total,
            "citation_line_fidelity": m.citation_line_fidelity,
            "citation_page_fidelity": m.citation_page_fidelity,
            "abstain_correct_count": m.abstain_correct_count,
            "abstain_accuracy": m.abstain_accuracy,
            "strict_abstain_passed_count": m.strict_abstain_passed_count,
            "strict_abstain_rate": m.strict_abstain_rate,
            "semantic_abstain_passed_count": m.semantic_abstain_passed_count,
            "semantic_abstain_rate": m.semantic_abstain_rate,
            "numeric_question_count": m.numeric_question_count,
            "numeric_passed_count": m.numeric_passed_count,
            "numeric_accuracy": m.numeric_accuracy,
            "category_metrics": _category_metrics_to_dict(m.category_metrics),
            "avg_steps": m.avg_steps,
            "avg_tool_calls": m.avg_tool_calls,
            "total_tool_calls": m.total_tool_calls,
            "tool_distribution": dict(m.tool_distribution),
            "approval_triggered_total": m.approval_triggered_total,
            "approval_approved_total": m.approval_approved_total,
            "approval_rejected_total": m.approval_rejected_total,
            "compressed_total": m.compressed_total,
            "prompt_tokens_total": m.prompt_tokens_total,
            "completion_tokens_total": m.completion_tokens_total,
            "total_tokens": m.total_tokens,
            "avg_tokens_per_question": m.avg_tokens_per_question,
            "avg_latency_ms": m.avg_latency_ms,
            "p50_latency_ms": m.p50_latency_ms,
            "p95_latency_ms": m.p95_latency_ms,
        },
        "cache_stats": eval_result.cache_stats,
        "baseline": _baseline_to_dict(eval_result.baseline),
        "questions": [_question_record_to_dict(q) for q in eval_result.questions],
    }


def _resolve_model_settings(
    *,
    model_caller: ModelCaller | None,
    model_settings: ModelSettings | None,
    model_settings_loader: Callable[[], ModelSettings],
) -> ModelSettings:
    """解析对话模型配置：注入离线假模型时自动构造占位设置，线上运行校验已配置。"""
    if model_settings is not None:
        return model_settings
    if model_caller is not None:
        return ModelSettings(
            base_url="http://127.0.0.1:0/v1",
            api_key="offline-injected",
            model="injected-model",
        )
    loaded = model_settings_loader()
    if not loaded.configured:
        raise RuntimeError("对话模型未配置，无法运行 Stage 3 研究 Agent 评测")
    return loaded


async def run_agent_eval(
    dataset: EvalDataset | None = None,
    *,
    config: AgentEvalConfig | None = None,
    question_meta: Mapping[str, QuestionMeta] | None = None,
    blocks_by_doc: Mapping[str, BlocksDoc] | None = None,
    model_caller: ModelCaller | None = None,
    model_settings: ModelSettings | None = None,
    model_settings_loader: Callable[[], ModelSettings] = load_settings,
    embed_fn: EmbedFn | None = None,
    rerank_fn: RerankFn | None = None,
    embedding_model_id: str | None = None,
    embedding_dimensions: int | None = None,
    reranker_model_id: str | None = None,
    retrieval_settings_loader: Callable[[], RetrievalSettings] = load_retrieval_settings,
    database_url: str | None = None,
) -> AgentEvalResult:
    """运行 Stage 3 研究 Agent 全链路同题评测，产出 ``results.json`` 与 ``SUMMARY.md``。"""
    cfg = config or AgentEvalConfig()
    if dataset is None:
        raw_dataset = cast(
            dict[str, object],
            json.loads(cfg.dataset_path.read_text(encoding="utf-8")),
        )
        eff_dataset = parse_dataset(raw_dataset)
        eff_meta = (
            dict(question_meta) if question_meta is not None else parse_question_meta(raw_dataset)
        )
    else:
        eff_dataset = dataset
        eff_meta = dict(question_meta) if question_meta is not None else {}

    selected_questions = filter_dataset_questions(
        eff_dataset,
        cfg.questions,
        split=cfg.split,
        question_meta=eff_meta,
    )
    eff_settings = _resolve_model_settings(
        model_caller=model_caller,
        model_settings=model_settings,
        model_settings_loader=model_settings_loader,
    )

    provider_cfg = HybridEvalConfig(
        cache_dir=cfg.cache_dir,
        embed_batch_size=cfg.embed_batch_size,
    )
    cached_embedder: CachedEmbedder | None
    cached_reranker: CachedReranker | None
    cached_embedder, cached_reranker, eff_emb_model = _resolve_providers(
        config=provider_cfg,
        embed_fn=embed_fn,
        rerank_fn=rerank_fn,
        embedding_model_id=embedding_model_id,
        embedding_dimensions=embedding_dimensions,
        reranker_model_id=reranker_model_id,
        retrieval_settings_loader=retrieval_settings_loader,
    )
    retriever = PgHybridRetriever(
        embed_fn=cached_embedder,
        rerank_fn=cached_reranker,
        embedding_model_id=eff_emb_model,
        settings_loader=retrieval_settings_loader,
    )

    corpus_blocks = _load_corpus_blocks(
        eff_dataset,
        runs_dir=cfg.runs_dir,
        blocks_by_doc=blocks_by_doc,
    )
    corpus_by_id = {doc.id: doc for doc in eff_dataset.corpus}
    eff_db_url = database_url if database_url is not None else cfg.database_url
    active_project_ids = tuple(dict.fromkeys(q.project_id for q in selected_questions))

    records: list[QuestionEvalRecord] = []
    with tempfile.TemporaryDirectory(prefix="quill_agent_eval_fs_") as fs_root:
        derived_dir = Path(fs_root) / "derived"
        projects_dir = Path(fs_root) / "projects"
        derived_dir.mkdir(parents=True, exist_ok=True)
        projects_dir.mkdir(parents=True, exist_ok=True)

        async with EvalDatabaseContext(eff_db_url) as db_ctx:
            assert db_ctx.session_factory is not None
            backend = db_ctx.backend
            indexed_by_project: dict[str, _IndexedProject] = {}

            for proj_id in active_project_ids:
                eval_project_id = f"ev_ag_{uuid4().hex[:10]}"
                db_ctx.track_project(eval_project_id)
                async with db_ctx.session_factory() as session:
                    indexed_by_project[proj_id] = await _index_project_for_agent(
                        session,
                        retriever,
                        eff_dataset.projects[proj_id],
                        corpus_by_id,
                        corpus_blocks,
                        eval_project_id=eval_project_id,
                        derived_dir=derived_dir,
                        strategy=cfg.strategy,
                        parent_target_chars=cfg.parent_target_chars,
                    )

            for question in selected_questions:
                indexed = indexed_by_project[question.project_id]
                tool_ctx = ToolContext(
                    project_id=indexed.eval_project_id,
                    session_factory=db_ctx.session_factory,
                    derived_dir=derived_dir,
                    projects_dir=projects_dir,
                    retriever_factory=lambda r=retriever: r,
                    sandbox_mode=cfg.sandbox_mode,
                )
                capture = await _run_single_question_graph(
                    question,
                    indexed=indexed,
                    tool_ctx=tool_ctx,
                    settings=eff_settings,
                    model_caller=model_caller,
                    max_steps=cfg.max_steps,
                    auto_approve=cfg.auto_approve,
                )
                records.append(
                    _score_question_run(
                        question,
                        eff_dataset,
                        indexed,
                        capture,
                        meta=eff_meta.get(question.id),
                    )
                )

    metrics = _aggregate_metrics(records)
    baseline = load_baseline_summary(cfg.baseline_summary)
    cache_stats: dict[str, dict[str, int]] = {
        "embedding": cached_embedder.stats() if cached_embedder is not None else {},
        "rerank": cached_reranker.stats() if cached_reranker is not None else {},
    }
    eval_result = AgentEvalResult(
        model=eff_settings.model,
        database_backend=backend,
        strategy=cfg.strategy,
        parent_target_chars=cfg.parent_target_chars,
        max_steps=cfg.max_steps,
        auto_approve=cfg.auto_approve,
        metrics=metrics,
        questions=tuple(records),
        cache_stats=cache_stats,
        baseline=baseline,
    )

    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(
        cfg.out_dir / "results.json",
        build_results_payload(eval_result, config=cfg),
    )
    summary_md = render_agent_summary_markdown(eval_result, config=cfg)
    (cfg.out_dir / "SUMMARY.md").write_text(summary_md, encoding="utf-8")
    return eval_result


def _default_baseline_summary() -> Path | None:
    """自动探测阶段 2 默认基线报告路径（优先 summary.json，其次 SUMMARY.md）。"""
    for name in ("summary.json", "SUMMARY.md"):
        cand = DEFAULT_HYBRID_OUT_DIR / name
        if cand.is_file():
            return cand
    return None


def build_arg_parser() -> argparse.ArgumentParser:
    """构造阶段 3 同题对比评测命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="阶段 3 同题对比评测管线（固定 RAG vs LangGraph ReAct 研究 Agent）"
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="评测集 JSON 路径")
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR, help="融合快照目录")
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="可选数据库连接串；缺省读环境变量 QUILL_DATABASE_URL，未配置时用临时 SQLite + Alembic",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="向量/重排缓存目录（默认复用阶段 2 eval/report/hybrid/cache）",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_AGENT_OUT_DIR,
        help="评测报告输出目录（默认 eval/report/agent）",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=DEFAULT_MAX_STEPS,
        help="研究 Agent 最大工具推理步数（默认 6）",
    )
    parser.add_argument(
        "--questions",
        type=str,
        default=None,
        help="可选逗号分隔题号或前缀（如 q06,q08），仅跑指定子集便于调试",
    )
    parser.add_argument(
        "--split",
        type=str,
        choices=("all", "dev", "holdout"),
        default="all",
        help="可选评测集切分过滤（all / dev / holdout，默认 all；老版无 split 字段默认全部匹配）",
    )
    parser.add_argument(
        "--baseline-summary",
        type=Path,
        default=None,
        help="可选 Stage 2 基线路径（如 eval/report/hybrid/results.json 或 SUMMARY.md）",
    )
    parser.add_argument(
        "--auto-approve",
        action="store_true",
        help="自动批准写/执行审批工具（默认关闭：自动拒绝并记录审批拦截次数）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口。"""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    env_db_url = os.environ.get("QUILL_DATABASE_URL", "").strip() or None
    eff_db_url = args.database_url if args.database_url is not None else env_db_url
    baseline_path = (
        args.baseline_summary if args.baseline_summary is not None else _default_baseline_summary()
    )
    cfg = AgentEvalConfig(
        dataset_path=args.dataset,
        runs_dir=args.runs_dir,
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
        database_url=eff_db_url,
        max_steps=args.max_steps,
        questions=parse_question_filter(args.questions),
        split=cast(SplitFilter, args.split),
        baseline_summary=baseline_path,
        auto_approve=bool(args.auto_approve),
    )
    eval_result = asyncio.run(run_agent_eval(config=cfg))
    m = eval_result.metrics
    numeric_part = (
        f" numeric={_fmt_pct(m.numeric_accuracy)}" if m.numeric_question_count > 0 else ""
    )
    print(
        f"[Stage3 Agent] retrieved_set={m.retrieved_set_recall:.3f} "
        f"cited_set={m.cited_set_recall:.3f} line_fidelity={m.citation_line_fidelity:.3f} "
        f"forged={m.forged_citation_total} "
        f"strict_abstain={_fmt_pct(m.strict_abstain_rate)} "
        f"semantic_abstain={_fmt_pct(m.semantic_abstain_rate)}"
        f"{numeric_part} avg_steps={m.avg_steps:.2f} tokens={m.total_tokens}"
    )
    print(f"报告已生成：{cfg.out_dir / 'SUMMARY.md'}")
    print(f"结果已落盘：{cfg.out_dir / 'results.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
