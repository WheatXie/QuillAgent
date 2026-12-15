"""Stage 4 评测集 research-benchmark.v2.json 的确定性真实语料校验测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

from quill_agent.reading_doc import ReadingDoc

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_SCRIPT = REPO_ROOT / "eval" / "chunking_eval.py"
V1_DATASET_PATH = REPO_ROOT / "eval" / "datasets" / "chunking-pilot.v1.json"
V2_DATASET_PATH = REPO_ROOT / "eval" / "datasets" / "research-benchmark.v2.json"
HYBRID_RUNS_DIR = REPO_ROOT / "eval" / "runs" / "hybrid"

VALID_SPLITS = frozenset({"dev", "holdout"})
VALID_CATEGORIES = frozenset(
    {"cross_paper", "numeric_calc", "long_doc", "formula_detail", "abstain"}
)

EXPECTED_TOTAL_QUESTIONS = 24
EXPECTED_DEV_COUNT = 10
EXPECTED_HOLDOUT_COUNT = 14
EXPECTED_HOLDOUT_ANSWER_COUNT = 11
EXPECTED_HOLDOUT_ABSTAIN_COUNT = 3
EXPECTED_HOLDOUT_CROSS_PAPER_COUNT = 4
EXPECTED_HOLDOUT_NUMERIC_COUNT = 4
EXPECTED_HOLDOUT_DEEP_READ_COUNT = 3
EXPECTED_CORPUS_COUNT = 9
MIN_CROSS_PAPER_DOCS = 2


def _load_chunking_eval() -> ModuleType:
    """按路径加载 eval/chunking_eval.py，复用权威 load_dataset 与匹配口径。"""
    module_name = "quill_chunking_eval_for_benchmark_test"
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(module_name, EVAL_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _outcome_of(raw_question: dict[str, object]) -> str:
    """读取原始题目字典中的 expected.outcome 字段。"""
    expected = cast(dict[str, object], raw_question["expected"])
    return str(expected["outcome"])


def _assert_numeric_spec(raw_question: dict[str, object]) -> None:
    """校验数值计算题的 expected_numeric 含合法数值与正误差容限。"""
    expected_num = cast(dict[str, object] | None, raw_question.get("expected_numeric"))
    assert isinstance(expected_num, dict), f"{raw_question['id']}: 缺少 expected_numeric"
    val = expected_num.get("value")
    tol = expected_num.get("tolerance")
    assert isinstance(val, (int, float)), f"{raw_question['id']}: expected_numeric.value 非数值"
    assert isinstance(tol, (int, float)) and tol > 0, (
        f"{raw_question['id']}: expected_numeric.tolerance 必须为正数"
    )


def _check_answer_question_refs(
    question: object,
    dataset: object,
    allowed_docs: set[str],
    category: str,
) -> None:
    """校验单道可答题的 evidence_sets 存在性、项目白名单及跨论文多文档要求。"""
    assert question.expected.evidence_sets, f"可答题 {question.id} 缺少 evidence_sets"  # type: ignore[attr-defined]
    referenced_docs: set[str] = set()
    for ev_set in question.expected.evidence_sets:  # type: ignore[attr-defined]
        assert ev_set, f"可答题 {question.id} 含空 evidence_set"  # type: ignore[attr-defined]
        for ev_id in ev_set:
            assert ev_id in dataset.evidence, (  # type: ignore[attr-defined]
                f"题目 {question.id} 引用不存在的 evidence_id={ev_id!r}"  # type: ignore[attr-defined]
            )
            ev = dataset.evidence[ev_id]  # type: ignore[attr-defined]
            assert ev.document_id in allowed_docs, (
                f"题目 {question.id} 证据 {ev_id} 的文档 {ev.document_id} 不在项目白名单内"  # type: ignore[attr-defined]
            )
            referenced_docs.add(ev.document_id)
    if category == "cross_paper":
        assert len(referenced_docs) >= MIN_CROSS_PAPER_DOCS, (
            f"跨论文题 {question.id} 仅涉及文档 {referenced_docs}"  # type: ignore[attr-defined]
        )


def _check_abstain_question_refs(
    question: object,
    dataset: object,
    allowed_docs: set[str],
) -> None:
    """校验单道拒答题的拒答理由、核查范围与 near_miss 证据引用合法性。"""
    assert question.expected.reason.strip(), f"拒答题 {question.id} 缺少 reason"  # type: ignore[attr-defined]
    assert question.expected.near_miss_evidence_ids, (  # type: ignore[attr-defined]
        f"拒答题 {question.id} 缺少 near_miss_evidence_ids"  # type: ignore[attr-defined]
    )
    for rng in question.expected.checked_ranges:  # type: ignore[attr-defined]
        assert rng.document_id in allowed_docs
    for ev_id in question.expected.near_miss_evidence_ids:  # type: ignore[attr-defined]
        assert ev_id in dataset.evidence, (  # type: ignore[attr-defined]
            f"拒答题 {question.id} 引用不存在的 near_miss_evidence_id={ev_id!r}"  # type: ignore[attr-defined]
        )
        assert dataset.evidence[ev_id].document_id in allowed_docs  # type: ignore[attr-defined]


@pytest.fixture(scope="module")
def raw_v2() -> dict[str, object]:
    """读取 research-benchmark.v2.json 原始字典，校验元数据字段。"""
    return cast(dict[str, object], json.loads(V2_DATASET_PATH.read_text(encoding="utf-8")))


@pytest.fixture(scope="module")
def reading_docs_by_id() -> dict[str, ReadingDoc]:
    """加载 v2 语料全部 9 篇真实 hybrid 快照并构建 ReadingDoc。"""
    mod = _load_chunking_eval()
    dataset = mod.load_dataset(V2_DATASET_PATH)
    docs: dict[str, ReadingDoc] = {}
    for corpus_doc in dataset.corpus:
        reading_doc, _title = mod.load_reading_doc_from_snapshot(corpus_doc, HYBRID_RUNS_DIR)
        docs[corpus_doc.id] = reading_doc
    return docs


def test_v2_dataset_loads_and_matches_split_quotas(raw_v2: dict[str, object]) -> None:
    """load_dataset 成功解析 v2，且 dev/holdout 与题型配比严格符合 Stage 4 约定。"""
    mod = _load_chunking_eval()
    dataset = mod.load_dataset(V2_DATASET_PATH)
    assert len(dataset.corpus) == EXPECTED_CORPUS_COUNT
    assert len(dataset.questions) == EXPECTED_TOTAL_QUESTIONS

    raw_questions = cast(list[dict[str, object]], raw_v2["questions"])
    assert len(raw_questions) == EXPECTED_TOTAL_QUESTIONS
    for row in raw_questions:
        assert str(row.get("split") or "") in VALID_SPLITS, f"{row['id']}: 非法 split"
        assert str(row.get("category") or "") in VALID_CATEGORIES, f"{row['id']}: 非法 category"

    dev_qs = [q for q in raw_questions if q["split"] == "dev"]
    holdout_qs = [q for q in raw_questions if q["split"] == "holdout"]
    assert len(dev_qs) == EXPECTED_DEV_COUNT
    assert len(holdout_qs) == EXPECTED_HOLDOUT_COUNT
    assert sum(_outcome_of(q) == "answer" for q in holdout_qs) == EXPECTED_HOLDOUT_ANSWER_COUNT
    assert sum(_outcome_of(q) == "abstain" for q in holdout_qs) == EXPECTED_HOLDOUT_ABSTAIN_COUNT

    assert sum(q["category"] == "cross_paper" for q in holdout_qs) == (
        EXPECTED_HOLDOUT_CROSS_PAPER_COUNT
    )
    assert sum(q["category"] in {"long_doc", "formula_detail"} for q in holdout_qs) == (
        EXPECTED_HOLDOUT_DEEP_READ_COUNT
    )
    assert sum(q["category"] == "abstain" for q in holdout_qs) == EXPECTED_HOLDOUT_ABSTAIN_COUNT

    holdout_numeric = [q for q in holdout_qs if q["category"] == "numeric_calc"]
    assert len(holdout_numeric) == EXPECTED_HOLDOUT_NUMERIC_COUNT
    for q in holdout_numeric:
        _assert_numeric_spec(q)


def test_v2_dev_split_preserves_v1_verbatim(raw_v2: dict[str, object]) -> None:
    """dev 10 题与 chunking-pilot.v1.json 保持原题干、标签与预期证据完全一致。"""
    raw_v1 = cast(dict[str, object], json.loads(V1_DATASET_PATH.read_text(encoding="utf-8")))
    v1_questions = cast(list[dict[str, object]], raw_v1["questions"])
    v2_dev = [
        q for q in cast(list[dict[str, object]], raw_v2["questions"]) if q.get("split") == "dev"
    ]
    assert len(v2_dev) == len(v1_questions)

    for q1, q2 in zip(v1_questions, v2_dev, strict=True):
        for field in ("id", "project_id", "question", "tags", "expected"):
            assert q2[field] == q1[field], f"dev 题 {q1['id']} 字段 {field} 偏离 v1"


def test_v2_ids_docs_and_snapshots_integrity(raw_v2: dict[str, object]) -> None:
    """所有 doc_id、question.id、evidence.id 全局唯一且对应 hybrid 快照文件存在。"""
    mod = _load_chunking_eval()
    dataset = mod.load_dataset(V2_DATASET_PATH)

    doc_ids = [doc.id for doc in dataset.corpus]
    assert len(doc_ids) == len(set(doc_ids)), "corpus 中存在重复 document id"
    doc_id_set = set(doc_ids)

    for corpus_doc in dataset.corpus:
        snapshot = mod.resolve_snapshot_path(corpus_doc, HYBRID_RUNS_DIR)
        assert snapshot.is_file(), f"缺少融合快照: {snapshot}"

    question_ids = [q.id for q in dataset.questions]
    assert len(question_ids) == len(set(question_ids)), "questions 中存在重复 question.id"

    raw_evidence = cast(list[dict[str, object]], raw_v2["evidence"])
    ev_ids = [str(row["id"]) for row in raw_evidence]
    assert len(ev_ids) == len(set(ev_ids)), "evidence 中存在重复 evidence.id"

    for proj in dataset.projects.values():
        assert set(proj.document_ids) <= doc_id_set, f"项目 {proj.id} 引用未知 doc_id"
    for ev in dataset.evidence.values():
        assert ev.document_id in doc_id_set, f"证据 {ev.id} 引用未知 doc_id={ev.document_id!r}"


def test_v2_question_evidence_references_valid(raw_v2: dict[str, object]) -> None:
    """每道题的项目归属、证据引用与跨论文多文档约束全部合法。"""
    mod = _load_chunking_eval()
    dataset = mod.load_dataset(V2_DATASET_PATH)
    raw_by_id = {str(row["id"]): row for row in cast(list[dict[str, object]], raw_v2["questions"])}

    for question in dataset.questions:
        assert question.project_id in dataset.projects, (
            f"题目 {question.id} 引用未知 project_id={question.project_id!r}"
        )
        allowed_docs = set(dataset.projects[question.project_id].document_ids)
        category = str(raw_by_id[question.id].get("category") or "")
        if question.expected.outcome == "answer":
            _check_answer_question_refs(question, dataset, allowed_docs, category)
        else:
            _check_abstain_question_refs(question, dataset, allowed_docs)


def test_v2_all_gold_evidences_hit_reading_doc_and_locate(
    reading_docs_by_id: dict[str, ReadingDoc],
) -> None:
    """24 题全部 gold_evidence 在对应真实 ReadingDoc 页内 100% 规范化命中并可精确定位。"""
    mod = _load_chunking_eval()
    dataset = mod.load_dataset(V2_DATASET_PATH)

    referenced_ev_ids: set[str] = set()
    for question in dataset.questions:
        for ev_set in question.expected.evidence_sets:
            referenced_ev_ids.update(ev_set)
        referenced_ev_ids.update(question.expected.near_miss_evidence_ids)
    assert referenced_ev_ids == set(dataset.evidence.keys()), "evidence 池存在未被引用的孤儿证据"

    for ev_id, ev in dataset.evidence.items():
        reading_doc = reading_docs_by_id[ev.document_id]
        page_spans = [span for span in reading_doc.spans if span.page == ev.pdf_page]
        assert page_spans, f"{ev_id}: 文档 {ev.document_id} 不存在第 {ev.pdf_page} 页 ReadingDoc"

        page_text = "\n".join(reading_doc.markdown[span.start : span.end] for span in page_spans)
        norm_quote = mod.normalize_for_match(ev.quote)
        assert norm_quote and norm_quote in mod.normalize_for_match(page_text), (
            f"{ev_id}: normalize_for_match(quote) 未命中 doc={ev.document_id} page={ev.pdf_page}"
        )

        page_start = min(span.start for span in page_spans)
        page_end = max(span.end for span in page_spans)
        match_start = reading_doc.markdown.find(ev.quote, page_start, page_end)
        assert match_start >= 0, (
            f"{ev_id}: 原文 quote 未在 doc={ev.document_id} page={ev.pdf_page} 区间内原样命中"
        )
        locators = reading_doc.index.locate(match_start, match_start + len(ev.quote))
        assert locators, f"{ev_id}: reading_doc.index.locate 返回空定位列表"
        assert ev.pdf_page in {loc["page"] for loc in locators}, f"{ev_id}: locate 页码不匹配"

        declared_block_id = ev.locator.get("block_id")
        if isinstance(declared_block_id, str) and declared_block_id:
            assert declared_block_id in {loc["block_id"] for loc in locators}, (
                f"{ev_id}: locate block_id 不含声明块 {declared_block_id!r}"
            )
