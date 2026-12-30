"""阶段 1 切块对照评测管线、打分器与 Badcase 归因器的单元测试。"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path
from types import ModuleType

import pytest
from helpers import block, line

from quill_agent.reading_doc import SourceLocator

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_SCRIPT = REPO_ROOT / "eval" / "chunking_eval.py"


def _load_eval_module() -> ModuleType:
    """按路径加载 eval/chunking_eval.py，避免依赖 eval 是否在 sys.path 上。"""
    module_name = "quill_chunking_eval_under_test"
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(module_name, EVAL_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _loc(
    doc_id: str,
    page: int,
    *,
    block_id: str = "b1",
    line_start: int | None = 0,
    line_end: int | None = 0,
) -> SourceLocator:
    """构造最小 SourceLocator 供单测复用。"""
    return {
        "file_id": doc_id,
        "parse_revision": 1,
        "file_hash": "hash",
        "page": page,
        "block_id": block_id,
        "line_start": line_start,
        "line_end": line_end,
        "quote": "",
    }


def _make_chunk(
    mod: ModuleType,
    chunk_id: str,
    content: str,
    *,
    page: int = 1,
    search_text: str | None = None,
) -> object:
    """构造测试用 ChunkRecord（默认归属 doc1）。"""
    return mod.ChunkRecord(
        chunk_id=chunk_id,
        strategy="B",
        document_id="doc1",
        file_id="doc1",
        start=0,
        end=len(content),
        content=content,
        search_text=content if search_text is None else search_text,
        section_path=("Method",),
        parent_id=None,
        source_locators=[_loc("doc1", page, block_id=chunk_id)],
    )


def _make_hit(
    mod: ModuleType,
    rank: int,
    chunk_id: str,
    content: str,
    *,
    parent_id: str | None = None,
) -> object:
    """构造测试用 RetrievedHit（默认归属 doc1）。"""
    return mod.RetrievedHit(
        rank=rank,
        chunk_id=chunk_id,
        document_id="doc1",
        file_id="doc1",
        score=10.0 - rank,
        parent_id=parent_id,
        content=content,
        source_locators=[_loc("doc1", 2 if "12.5 ms" in content else 1, block_id=chunk_id)],
    )


def _make_single_q_dataset(
    mod: ModuleType,
    evidences: list[object],
    ev_sets: tuple[tuple[str, ...], ...],
    *,
    question_text: str = "test question",
) -> object:
    """构造仅含单题、单项目的微型 EvalDataset。"""
    ev_map = {ev.id: ev for ev in evidences}
    doc_ids = tuple(sorted({ev.document_id for ev in evidences}))
    corpus = tuple(
        mod.CorpusDoc(id=doc_id, alias=doc_id, filename=f"{doc_id}.pdf", sha256="abc", page_count=2)
        for doc_id in doc_ids
    )
    project = mod.ProjectSpec(id="proj", name="Test", document_ids=doc_ids)
    question = mod.QuestionItem(
        id="q1",
        project_id="proj",
        question=question_text,
        tags=("test",),
        expected=mod.ExpectedSpec(outcome="answer", evidence_sets=ev_sets),
    )
    return mod.EvalDataset(
        schema_version=1,
        corpus=corpus,
        projects={"proj": project},
        evidence=ev_map,
        questions=(question,),
    )


def test_evidence_sets_inner_and_outer_or() -> None:
    """evidence_sets 必须严格执行内层 AND、外层 OR 判定。"""
    mod = _load_eval_module()
    sets = (("e1", "e2"), ("e3",))

    # 第一组缺 e2 且第二组未命中 -> 不通过，最优单条召回 0.5
    sat_partial, recall_partial, idx_partial = mod.evaluate_evidence_sets(sets, {"e1"})
    assert sat_partial is False
    assert recall_partial == pytest.approx(0.5)
    assert idx_partial is None

    # 仅命中第二组 e3 -> 外层 OR 通过
    sat_or, recall_or, idx_or = mod.evaluate_evidence_sets(sets, {"e3"})
    assert sat_or is True
    assert recall_or == pytest.approx(1.0)
    assert idx_or == 1

    # 第一组全部命中 -> 内层 AND 通过
    sat_and, recall_and, idx_and = mod.evaluate_evidence_sets(sets, {"e1", "e2"})
    assert sat_and is True
    assert recall_and == pytest.approx(1.0)
    assert idx_and == 0


def test_noise_preserving_mrr_and_ndcg_regression() -> None:
    """排序 [noise, noise, hit] 的 MRR 必须严格等于 1/3，NDCG 严格按第 3 位折损。"""
    mod = _load_eval_module()

    # 1. 底层打分函数直测
    ranked = [(1, 0), (2, 0), (3, 1)]
    mrr, first_rank = mod.compute_mrr(ranked)
    assert first_rank == 3
    assert mrr == pytest.approx(1.0 / 3.0)

    expected_ndcg = (1.0 / math.log2(3 + 1)) / (1.0 / math.log2(1 + 1))
    assert mod.compute_ndcg(ranked, ideal_relevant_count=1) == pytest.approx(expected_ndcg)
    assert expected_ndcg == pytest.approx(0.5)

    # 2. 经由 score_strategy 端到端防回归：绝不能先剔除无关块再把 rank 压缩成 1
    ev = mod.EvidenceItem(
        id="e_hit",
        document_id="doc1",
        pdf_page=2,
        section="Results",
        quote="target latency is 12.5 ms on rv32imc",
        locator={},
    )
    dataset = _make_single_q_dataset(mod, [ev], (("e_hit",),))
    chunks = [
        _make_chunk(mod, "c1", "unrelated background sentence alpha", page=1),
        _make_chunk(mod, "c2", "unrelated background sentence beta", page=1),
        _make_chunk(mod, "c3", "Measured target latency is 12.5 ms on rv32imc.", page=2),
    ]
    full_md = "\n\n".join(c.content for c in chunks)
    chunks_art = mod.ChunksArtifact(
        strategy="B",
        documents={"doc1": mod.DocumentRecord("doc1", "doc1", "doc1", "Demo", full_md)},
        chunks=chunks,
        parents_by_doc={"doc1": {}},
        stats={
            "chunk_count": 3,
            "parent_count": 0,
            "avg_chunk_chars": 40.0,
            "p95_chunk_chars": 50.0,
        },
    )
    hits = [
        _make_hit(mod, 1, "c1", chunks[0].content),
        _make_hit(mod, 2, "c2", chunks[1].content),
        _make_hit(mod, 3, "c3", chunks[2].content),
    ]
    retrieved_art = mod.RetrievedArtifact(
        strategy="B",
        top_n=10,
        questions=[mod.QuestionRetrieval("q1", "proj", "answer", 1.2, hits)],
    )
    truncated_art = mod.run_stage_truncated(chunks_art, retrieved_art, token_budget=1500)
    scored = mod.score_strategy(dataset, chunks_art, retrieved_art, truncated_art)

    q_score = scored.answer_questions[0]
    assert q_score.satisfied is True
    assert q_score.first_hit_rank == 3
    assert q_score.mrr == pytest.approx(1.0 / 3.0)
    assert q_score.ndcg == pytest.approx(0.5)
    assert scored.metrics["mrr"] == pytest.approx(1.0 / 3.0)
    assert scored.metrics["ndcg"] == pytest.approx(0.5)
    assert scored.metrics["locator_page_fidelity"] == pytest.approx(1.0)
    assert scored.metrics["locator_line_coverage"] == pytest.approx(1.0)


def test_truncate_to_budget_parent_dedup_and_overflow_first() -> None:
    """验证固定预算截断：策略 D 同 parent_id 仅计费一次并合并子定位，首条超预算保底。"""
    mod = _load_eval_module()
    p1_text = " ".join(f"alpha{i}" for i in range(40))
    p2_text = " ".join(f"beta{i}" for i in range(40))
    p3_text = " ".join(f"gamma{i}" for i in range(40))
    p1_tokens = mod.estimate_tokens(p1_text)
    p2_tokens = mod.estimate_tokens(p2_text)

    parents_by_doc = {
        "doc1": {
            "p1": mod.ParentRecord(
                "p1", "doc1", "doc1", 0, len(p1_text), p1_text, (), [_loc("doc1", 1)]
            ),
            "p2": mod.ParentRecord(
                "p2", "doc1", "doc1", 0, len(p2_text), p2_text, (), [_loc("doc1", 2)]
            ),
            "p3": mod.ParentRecord(
                "p3", "doc1", "doc1", 0, len(p3_text), p3_text, (), [_loc("doc1", 3)]
            ),
        }
    }
    hits = [
        _make_hit(mod, 1, "c1", "child one", parent_id="p1"),
        _make_hit(mod, 2, "c2", "child two same parent", parent_id="p1"),
        _make_hit(mod, 3, "c3", "child three", parent_id="p2"),
        _make_hit(mod, 4, "c4", "child four squeezed", parent_id="p3"),
    ]

    # 预算刚好够 p1 + p2，若 c2 重复计费则 p2 会被挤掉
    ctx = mod.truncate_to_budget(hits, parents_by_doc, token_budget=p1_tokens + p2_tokens)
    assert ctx.overflow_first is False
    assert ctx.used_tokens == p1_tokens + p2_tokens
    assert [item.parent_id for item in ctx.items] == ["p1", "p2"]
    assert [item.original_rank for item in ctx.items] == [1, 3]
    assert ctx.items[0].matched_child_ids == ("c1", "c2")
    assert len(ctx.items[0].child_source_locators) == 2

    # 边界保护：首条本身超过预算时仍保留第 1 条并标记 overflow_first=True
    tight = mod.truncate_to_budget(hits, parents_by_doc, token_budget=10)
    assert tight.overflow_first is True
    assert len(tight.items) == 1
    assert tight.items[0].parent_id == "p1"
    assert tight.items[0].original_rank == 1


def test_formula_and_markdown_table_tolerant_matching() -> None:
    """验证 Markdown 表格（含 | 与 ---）、列子集与 LaTeX 变体的容错匹配，且截断行不误报。"""
    mod = _load_eval_module()

    table_md = (
        "| Variable | Mean | STD | Min | 25% | Median | 75% | Max |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| Number of Rows | 18576 | 39874 | 43 | 673.75 | 4720 | 14057.5 | 245057 |\n"
    )
    ev_full_row = mod.EvidenceItem(
        id="tab-full",
        document_id="03",
        pdf_page=4,
        section="Table 2",
        quote="Number of Rows 18576 39874 43 673.75 4720 14057.5 245057",
        locator={"table": "Table 2", "row": "Number of Rows", "columns": ["Min", "Median", "Max"]},
    )
    ev_subset_row = mod.EvidenceItem(
        id="tab-sub",
        document_id="03",
        pdf_page=4,
        section="Table 2",
        quote="Number of Rows 43 4720 245057",
        locator={"table": "Table 2", "row": "Number of Rows", "columns": ["Min", "Median", "Max"]},
    )
    assert mod.match_evidence_in_text(ev_full_row, table_md) is True
    assert mod.match_evidence_in_text(ev_subset_row, table_md) is True
    # 拦腰截断的半行不能误判为命中
    half_row = "| Number of Rows | 18576 | 39874 | 43 |"
    assert mod.match_evidence_in_text(ev_full_row, half_row) is False
    assert mod.match_evidence_in_text(ev_subset_row, half_row) is False

    # LaTeX \mathbf / \left / \right / \operatorname / \tag 与插空格变体
    formula_md = (
        "$$\n\\begin{aligned} \\operatorname { l o g } p _ { \\mathbf { \\theta } } "
        "\\left( \\mathbf { x } ^ { ( i ) } \\right) = "
        "\\mathcal { L } ( \\pmb { \\theta } , \\phi ) \\tag{1}\n\\end{aligned}\n$$"
    )
    ev_formula = mod.EvidenceItem(
        id="eq-1",
        document_id="02",
        pdf_page=3,
        section="Eq. 1",
        quote=r"\log p_\theta(x^{(i)}) = \mathcal{L}(\theta, \phi)",
        locator={"formula": "Eq. 1"},
    )
    assert mod.match_evidence_in_text(ev_formula, formula_md) is True

    # 中文 PDF 断行容错
    ev_zh = mod.EvidenceItem(
        id="zh-1",
        document_id="05",
        pdf_page=1,
        section="摘要",
        quote="类别增量学习抵抗灾难性遗忘",
        locator={},
    )
    assert mod.match_evidence_in_text(ev_zh, "类别增量学习\n抵抗灾难性遗忘的方法") is True


def _run_badcase_scenario(
    mod: ModuleType,
    *,
    markdown: str,
    chunk_texts: list[str],
    retrieved_indices: list[int],
    token_budget: int,
) -> str | None:
    """构造单题单证据的合成 Badcase 场景并返回归因桶名。"""
    ev = mod.EvidenceItem(
        id="ev1",
        document_id="doc1",
        pdf_page=1,
        section="Method",
        quote="alpha beta gamma delta epsilon",
        locator={},
    )
    dataset = _make_single_q_dataset(mod, [ev], (("ev1",),))
    chunks = [_make_chunk(mod, f"c{idx}", text) for idx, text in enumerate(chunk_texts)]
    chunks_art = mod.ChunksArtifact(
        strategy="B",
        documents={"doc1": mod.DocumentRecord("doc1", "doc1", "doc1", "Title", markdown)},
        chunks=chunks,
        parents_by_doc={"doc1": {}},
        stats={
            "chunk_count": len(chunks),
            "parent_count": 0,
            "avg_chunk_chars": 20.0,
            "p95_chunk_chars": 20.0,
        },
    )
    hits = [
        _make_hit(mod, rank, chunks[idx].chunk_id, chunks[idx].content)
        for rank, idx in enumerate(retrieved_indices, start=1)
    ]
    retrieved_art = mod.RetrievedArtifact(
        strategy="B",
        top_n=50,
        questions=[mod.QuestionRetrieval("q1", "proj", "answer", 0.5, hits)],
    )
    truncated_art = mod.run_stage_truncated(chunks_art, retrieved_art, token_budget=token_budget)
    scored = mod.score_strategy(dataset, chunks_art, retrieved_art, truncated_art)
    return scored.answer_questions[0].badcase_bucket


def test_all_four_badcase_attribution_buckets() -> None:
    """构造 4 种合成场景，精准命中解析缺失、切块割裂、召回漏检、排序挤出预算。"""
    mod = _load_eval_module()
    quote = "alpha beta gamma delta epsilon"

    # 1. 解析缺失：ReadingDoc.markdown 根本不包含该证据
    b1 = _run_badcase_scenario(
        mod,
        markdown="completely unrelated document content",
        chunk_texts=["completely unrelated document content"],
        retrieved_indices=[0],
        token_budget=1500,
    )
    assert b1 == mod.BADCASE_PARSE_MISSING

    # 2. 切块割裂：全文有，但被拦腰切进两个块，无任何单块完整包含
    b2 = _run_badcase_scenario(
        mod,
        markdown=f"intro {quote} outro",
        chunk_texts=["intro alpha beta gamma", "delta epsilon outro"],
        retrieved_indices=[0, 1],
        token_budget=1500,
    )
    assert b2 == mod.BADCASE_CHUNK_SPLIT

    # 3. 召回漏检：单块完整包含，但 BM25 候选池未召回该块
    b3 = _run_badcase_scenario(
        mod,
        markdown=f"noise text\n\n{quote}",
        chunk_texts=["noise text", quote],
        retrieved_indices=[0],
        token_budget=1500,
    )
    assert b3 == mod.BADCASE_RETRIEVAL_MISS

    # 4. 排序挤出预算：已召回进候选池，但排在预算截断线之外
    big_noise = " ".join(f"filler{i}" for i in range(60))
    b4 = _run_badcase_scenario(
        mod,
        markdown=f"{big_noise}\n\n{quote}",
        chunk_texts=[big_noise, quote],
        retrieved_indices=[0, 1],
        token_budget=30,
    )
    assert b4 == mod.BADCASE_BUDGET_SQUEEZED


def _build_mini_snapshot_and_dataset(tmp_path: Path) -> tuple[Path, Path]:
    """在临时目录写入合成融合快照（故意省略 file_id/parse_revision）与微型评测集。"""
    runs_dir = tmp_path / "hybrid"
    runs_dir.mkdir(parents=True)

    snapshot_d1 = {
        "doc": "09-short",
        "engine": "hybrid",
        "page_count": 2,
        "elapsed_ms": 12,
        "blocks": [
            block(
                id="b_title",
                page=1,
                type="title",
                level=1,
                text="Blaris Windowless LZSS",
                lines=[line(10, 24, "Blaris Windowless LZSS")],
                section_path=["Blaris"],
            ),
            block(
                id="b_mem",
                page=1,
                type="text",
                text="Blaris fits within 1024 bytes of RAM on rv32imc.",
                lines=[line(40, 56, "Blaris fits within 1024 bytes of RAM on rv32imc.")],
                section_path=["Abstract"],
            ),
            block(
                id="b_cyc",
                page=2,
                type="text",
                text="Measured rdcycle64 throughput is 548-784 cycles per block.",
                lines=[line(40, 56, "Measured rdcycle64 throughput is 548-784 cycles per block.")],
                section_path=["Evaluation"],
            ),
        ],
    }
    (runs_dir / "09-short.json").write_text(json.dumps(snapshot_d1), encoding="utf-8")

    # 第二篇不在项目白名单内，用于验证 project.document_ids 过滤隔离
    snapshot_other = {
        "doc": "99-other",
        "engine": "hybrid",
        "page_count": 1,
        "elapsed_ms": 5,
        "blocks": [
            block(
                id="b_other",
                page=1,
                type="text",
                text="Blaris fits within 1024 bytes of RAM on rv32imc in another project.",
                lines=[
                    line(
                        40,
                        56,
                        "Blaris fits within 1024 bytes of RAM on rv32imc in another project.",
                    )
                ],
                section_path=["Other"],
            ),
        ],
    }
    (runs_dir / "99-other.json").write_text(json.dumps(snapshot_other), encoding="utf-8")

    dataset_payload = {
        "schema_version": 1,
        "corpus": [
            {
                "id": "09",
                "alias": "09-short",
                "filename": "09.pdf",
                "sha256": "deadbeef",
                "page_count": 2,
            },
            {
                "id": "99",
                "alias": "99-other",
                "filename": "99.pdf",
                "sha256": "cafebabe",
                "page_count": 1,
            },
        ],
        "projects": [
            {"id": "embedded", "name": "Embedded", "document_ids": ["09"]},
        ],
        "evidence": [
            {
                "id": "blaris-ram",
                "document_id": "09",
                "pdf_page": 1,
                "section": "Abstract",
                "quote": "1024 bytes of RAM on rv32imc",
                "locator": {},
            },
            {
                "id": "blaris-cycles",
                "document_id": "09",
                "pdf_page": 2,
                "section": "Evaluation",
                "quote": "rdcycle64 throughput is 548-784 cycles",
                "locator": {},
            },
        ],
        "questions": [
            {
                "id": "q-ram",
                "project_id": "embedded",
                "question": "What RAM budget does Blaris use on rv32imc?",
                "tags": ["memory"],
                "expected": {
                    "outcome": "answer",
                    "answer": "1024 bytes",
                    "required_claims": ["1024 bytes"],
                    "evidence_sets": [["blaris-ram"]],
                },
            },
            {
                "id": "q-energy",
                "project_id": "embedded",
                "question": "What is the energy consumption in millijoules for rdcycle64?",
                "tags": ["unanswerable"],
                "expected": {
                    "outcome": "abstain",
                    "reason": "Paper only reports cycles, not energy.",
                    "checked_ranges": [
                        {"document_id": "09", "first_pdf_page": 1, "last_pdf_page": 2}
                    ],
                    "near_miss_evidence_ids": ["blaris-cycles"],
                },
            },
        ],
    }
    dataset_path = tmp_path / "pilot.json"
    dataset_path.write_text(json.dumps(dataset_payload, ensure_ascii=False), encoding="utf-8")
    return runs_dir, dataset_path


def test_staged_persistence_and_replay_consistency(tmp_path: Path) -> None:
    """全量落盘后，--from-stage truncated 与 scored 重放产出的 scored.json 必须完全一致。"""
    mod = _load_eval_module()
    runs_dir, dataset_path = _build_mini_snapshot_and_dataset(tmp_path)
    out_dir = tmp_path / "report"

    # 1. 全量跑 A 与 D
    rc_full = mod.main(
        [
            "--dataset",
            str(dataset_path),
            "--runs-dir",
            str(runs_dir),
            "--out-dir",
            str(out_dir),
            "--strategies",
            "A,D",
            "--token-budget",
            "1500",
            "--top-n",
            "20",
            "--from-stage",
            "chunks",
        ]
    )
    assert rc_full == 0
    assert (out_dir / "SUMMARY.md").is_file()
    assert (out_dir / "summary.json").is_file()

    baseline_scored: dict[str, dict[str, object]] = {}
    for strategy in ("A", "D"):
        strat_dir = out_dir / strategy
        for filename in ("chunks.json", "retrieved.json", "truncated_context.json", "scored.json"):
            assert (strat_dir / filename).is_file()
        retrieved = json.loads((strat_dir / "retrieved.json").read_text(encoding="utf-8"))
        # 项目白名单过滤生效：绝不能召回不在 embedded 项目的 doc 99
        for q_row in retrieved["questions"]:
            assert all(hit["document_id"] == "09" for hit in q_row["hits"])
        scored = json.loads((strat_dir / "scored.json").read_text(encoding="utf-8"))
        assert scored["metrics"]["answer_question_count"] == 1
        assert scored["metrics"]["abstain_question_count"] == 1
        assert scored["metrics"]["evidence_set_recall"] == pytest.approx(1.0)
        assert scored["abstain_questions"][0]["near_miss_hit"] is True
        baseline_scored[strategy] = scored

    # 2. --from-stage truncated 重放（删除快照以证明未重读原快照）
    for snap in runs_dir.glob("*.json"):
        snap.unlink()
    rc_trunc = mod.main(
        [
            "--dataset",
            str(dataset_path),
            "--runs-dir",
            str(runs_dir),
            "--out-dir",
            str(out_dir),
            "--strategies",
            "A,D",
            "--token-budget",
            "1500",
            "--from-stage",
            "truncated",
        ]
    )
    assert rc_trunc == 0
    for strategy in ("A", "D"):
        replayed = json.loads((out_dir / strategy / "scored.json").read_text(encoding="utf-8"))
        assert replayed == baseline_scored[strategy]

    # 3. --from-stage scored 重放
    rc_scored = mod.main(
        [
            "--dataset",
            str(dataset_path),
            "--runs-dir",
            str(runs_dir),
            "--out-dir",
            str(out_dir),
            "--strategies",
            "A,D",
            "--from-stage",
            "scored",
        ]
    )
    assert rc_scored == 0
    for strategy in ("A", "D"):
        replayed = json.loads((out_dir / strategy / "scored.json").read_text(encoding="utf-8"))
        assert replayed == baseline_scored[strategy]


def test_bilingual_tokenizer_handles_academic_and_cjk_terms() -> None:
    """验证中英双语分词：复合学术词保留整体与子词、去除零宽空格、中文产出单字与双字。"""
    mod = _load_eval_module()
    tokens = mod.tokenize_bilingual("\u200bResNet-50 在 548-784 周期上运行 rdcycle64 与类别增量")
    for expected in (
        "resnet-50",
        "resnet",
        "50",
        "548-784",
        "548",
        "784",
        "rdcycle64",
        "类",
        "别",
        "类别",
        "增量",
    ):
        assert expected in tokens
    assert all("\u200b" not in tok for tok in tokens)


def test_bm25_indexes_search_text_prefixes_and_breaks_ties_deterministically() -> None:
    """BM25 应读取 search_text 中的零宽表头与章节前缀，并在同分时按 chunk_id 破平。"""
    mod = _load_eval_module()
    c_header = _make_chunk(
        mod,
        "doc1:C:c0001",
        "| LightGBM | 3 | 4.1 |",
        search_text="[Tabular Benchmark > Table 5]\n\u200b| Model | Best | Average Rank |\n| LightGBM | 3 | 4.1 |",
    )
    c_tie_b = _make_chunk(mod, "doc1:C:c0003", "identical tie text alpha")
    c_tie_a = _make_chunk(mod, "doc1:C:c0002", "identical tie text alpha")
    index = mod.BM25Index([c_header, c_tie_b, c_tie_a])

    hits_header, latency = index.search(
        "Tabular Benchmark Average Rank", allowed_document_ids={"doc1"}
    )
    assert latency >= 0.0
    assert hits_header and hits_header[0].chunk_id == "doc1:C:c0001"

    hits_tie, _ = index.search("identical tie text", allowed_document_ids={"doc1"})
    assert [hit.chunk_id for hit in hits_tie] == ["doc1:C:c0002", "doc1:C:c0003"]


def test_staged_json_keeps_legacy_bytes(tmp_path: Path) -> None:
    """普通阶段重放的 JSON 编码保留非 ASCII、两空格缩进和唯一末尾换行。"""
    mod = _load_eval_module()
    runs, dataset = _build_mini_snapshot_and_dataset(tmp_path)
    out = tmp_path / "report"
    mod.run_pipeline(mod.load_dataset(dataset), runs_dir=runs, out_dir=out, strategies=["D"])
    for name in ("chunks", "retrieved", "truncated_context", "scored"):
        raw = (out / "D" / f"{name}.json").read_bytes()
        assert raw == (json.dumps(json.loads(raw), ensure_ascii=False, indent=2) + "\n").encode()
