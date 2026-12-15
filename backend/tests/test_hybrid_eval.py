"""阶段 2 四档消融评测管线、磁盘缓存、确定性引用校验与问答质检单元测试（全离线）。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest
from helpers import block, line

from quill_agent.blocks import BlocksDoc
from quill_agent.model_providers.client import ChatMessage
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.model_providers.settings import (
    EmbeddingSettings,
    RerankerSettings,
    RetrievalSettings,
)
from quill_agent.reading_doc import SourceLocator
from quill_agent.retrieval.protocol import RetrievedChunk

REPO_ROOT = Path(__file__).resolve().parents[2]
HYBRID_EVAL_SCRIPT = REPO_ROOT / "eval" / "hybrid_eval.py"
CHUNKING_EVAL_SCRIPT = REPO_ROOT / "eval" / "chunking_eval.py"


def _load_module(module_name: str, script_path: Path) -> ModuleType:
    """按文件路径动态加载 eval 脚本，避免依赖运行目录与 sys.path。"""
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_hybrid_eval() -> ModuleType:
    """加载 eval/hybrid_eval.py 模块。"""
    return _load_module("quill_hybrid_eval_under_test", HYBRID_EVAL_SCRIPT)


def _load_chunking_eval() -> ModuleType:
    """加载 eval/chunking_eval.py 模块。"""
    return _load_module("quill_chunking_eval_for_hybrid_test", CHUNKING_EVAL_SCRIPT)


def _unconfigured_retrieval() -> RetrievalSettings:
    """构造未配置检索模型的设置，避免单测误读宿主机配置。"""
    return RetrievalSettings(
        embedding=EmbeddingSettings(base_url="", model="", api_key="", dimensions=4),
        reranker=RerankerSettings(base_url="", model="", api_key="", enabled=False),
    )


def _loc(
    file_id: str,
    page: int,
    *,
    line_start: int | None = 0,
    line_end: int | None = 2,
    block_id: str = "b1",
) -> SourceLocator:
    """构造最小 SourceLocator 供引用校验与合成检索单测使用。"""
    return {
        "file_id": file_id,
        "parse_revision": 1,
        "file_hash": "hash123",
        "page": page,
        "block_id": block_id,
        "line_start": line_start,
        "line_end": line_end,
        "quote": "",
    }


def _make_retrieved_chunk(
    chunk_id: str,
    *,
    file_id: str = "doc1",
    page: int = 2,
    line_start: int | None = 1,
    line_end: int | None = 4,
) -> RetrievedChunk:
    """构造最小 RetrievedChunk，用于测试确定性引用校验器。"""
    return RetrievedChunk(
        chunk_id=chunk_id,
        file_id=file_id,
        parse_revision=1,
        strategy="D",
        parent_id=f"{file_id}:D:p0000",
        content="ELBO lower bound equation",
        context_text="Full parent context with ELBO lower bound equation.",
        section_path=("2. Method",),
        block_type="prose",
        source_locators=[_loc(file_id, page, line_start=line_start, line_end=line_end)],
        score=0.95,
        bm25_rank=2,
        vector_rank=1,
        rerank_score=0.95,
        original_rank=1,
    )


def _make_cross_lingual_blocks_doc() -> BlocksDoc:
    """构造含 2 条干扰段与 1 条英文目标证据的合成 BlocksDoc（跨章节分块隔离）。"""
    noise1 = "Coastal weather forecast predicts gentle maritime winds and clear morning skies."
    noise2 = "Sourdough bread fermentation depends on starter hydration and oven steam control."
    target = (
        "Variational autoencoders optimize the evidence lower bound with KL divergence "
        "regularization and expected reconstruction error."
    )
    return {
        "file_id": "doc_en",
        "parse_revision": 1,
        "engine": "hybrid",
        "page_count": 2,
        "pages": [
            {
                "page": 1,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            },
            {
                "page": 2,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            },
        ],
        "outline": [],
        "blocks": [
            block(
                id="b_title",
                page=1,
                type="title",
                text="Cross-Lingual Retrieval Benchmark",
                lines=[line(10, 24, "Cross-Lingual Retrieval Benchmark")],
                section_path=[],
            ),
            block(
                id="b_noise1",
                page=1,
                type="text",
                text=noise1,
                lines=[line(40, 56, noise1)],
                section_path=["1. Weather"],
            ),
            block(
                id="b_noise2",
                page=1,
                type="text",
                text=noise2,
                lines=[line(80, 96, noise2)],
                section_path=["2. Cooking"],
            ),
            block(
                id="b_target",
                page=2,
                type="text",
                text=target,
                lines=[line(40, 56, target)],
                section_path=["3. Variational Autoencoders"],
            ),
        ],
        "elapsed_ms": 10,
    }


def _make_cross_lingual_dataset(ce_mod: ModuleType) -> object:
    """构造含 1 道中问英可答题与 1 道拒答题（q10）的微型评测集。"""
    ev = ce_mod.EvidenceItem(
        id="ev_vae",
        document_id="doc_en",
        pdf_page=2,
        section="3. Variational Autoencoders",
        quote=(
            "Variational autoencoders optimize the evidence lower bound with KL divergence "
            "regularization and expected reconstruction error."
        ),
        locator={},
    )
    q_ans = ce_mod.QuestionItem(
        id="q01-cross-lingual",
        project_id="proj-dl",
        question="变分自编码器的优化目标和正则项是什么？",
        tags=("cross_lingual", "vae"),
        expected=ce_mod.ExpectedSpec(
            outcome="answer",
            answer="变分自编码器优化证据下界，包含 KL 散度正则项与期望重建误差。",
            required_claims=("优化证据下界", "KL 散度正则项"),
            evidence_sets=(("ev_vae",),),
        ),
    )
    q_abs = ce_mod.QuestionItem(
        id="q10-abstain",
        project_id="proj-dl",
        question="论文是否报告了每次推理消耗的微焦耳能耗数值？",
        tags=("abstain",),
        expected=ce_mod.ExpectedSpec(
            outcome="abstain",
            reason="文档未报告微焦耳能耗数据。",
            near_miss_evidence_ids=("ev_vae",),
        ),
    )
    corpus_doc = ce_mod.CorpusDoc(
        id="doc_en",
        alias="doc-en",
        filename="doc_en.pdf",
        sha256="deadbeef",
        page_count=2,
        title="Cross-Lingual Retrieval Benchmark",
    )
    project = ce_mod.ProjectSpec(id="proj-dl", name="DL", document_ids=("doc_en",))
    return ce_mod.EvalDataset(
        schema_version=1,
        corpus=(corpus_doc,),
        projects={"proj-dl": project},
        evidence={"ev_vae": ev},
        questions=(q_ans, q_abs),
    )


def _cross_lingual_vector(text: str) -> list[float]:
    """确定性向量映射：使中文查询与 [noise1, noise2, target] 余弦分依次为 0.90 / 0.80 / 0.70。"""
    lowered = text.lower()
    if "变分自编码器" in text or "微焦耳" in text:
        return [1.0, 0.0, 0.0, 0.0]
    if "coastal weather" in lowered:
        return [0.9, math.sqrt(1.0 - 0.81), 0.0, 0.0]
    if "sourdough bread" in lowered:
        return [0.8, 0.0, math.sqrt(1.0 - 0.64), 0.0]
    if "variational autoencoders" in lowered:
        return [0.7, 0.0, 0.0, math.sqrt(1.0 - 0.49)]
    return [0.1, 0.0, 0.0, 0.99]


def _make_stub_providers() -> tuple[dict[str, int], object, object]:
    """构造可计数的确定性 mock embed_fn 与 rerank_fn。"""
    counts = {"embed_calls": 0, "rerank_calls": 0}

    async def mock_embed(texts: Sequence[str]) -> list[list[float]]:
        counts["embed_calls"] += 1
        return [_cross_lingual_vector(text) for text in texts]

    async def mock_rerank(
        query: str,
        docs: Sequence[str],
        top_n: int,
    ) -> list[RerankItem]:
        counts["rerank_calls"] += 1
        scored: list[RerankItem] = []
        for idx, doc in enumerate(docs):
            is_target = "variational autoencoders" in doc.lower() and "变分自编码器" in query
            score = 0.98 if is_target else round(0.20 - idx * 0.01, 4)
            scored.append(RerankItem(index=idx, score=score))
        scored.sort(key=lambda item: (-item.score, item.index))
        return scored[:top_n]

    return counts, mock_embed, mock_rerank


def test_cached_embedder_disk_persistence(tmp_path: Path) -> None:
    """CachedEmbedder 首次按批调用底层桩并写盘，二次调用与部分命中仅补算未命中文本。"""
    mod = _load_hybrid_eval()
    emb_calls: list[list[str]] = []

    async def stub_embed(texts: Sequence[str]) -> list[list[float]]:
        emb_calls.append(list(texts))
        return [[float(len(t)), 0.5, 0.25] for t in texts]

    emb_path = tmp_path / "cache" / "embeddings.json"

    async def runner() -> None:
        embedder1 = mod.CachedEmbedder(
            cache_path=emb_path, model_id="m-emb", dimensions=3, embed_fn=stub_embed, batch_size=2
        )
        first_vecs = await embedder1(["alpha", "beta", "gamma"])
        assert emb_path.is_file()
        assert len(emb_calls) == 2

        emb_calls.clear()
        second_vecs = await embedder1(["alpha", "beta", "gamma"])
        embedder2 = mod.CachedEmbedder(
            cache_path=emb_path, model_id="m-emb", dimensions=3, embed_fn=stub_embed, batch_size=2
        )
        reloaded_vecs = await embedder2(["alpha", "beta", "gamma"])
        assert emb_calls == []
        assert embedder2.api_calls == 0
        assert json.dumps(first_vecs) == json.dumps(second_vecs) == json.dumps(reloaded_vecs)

        # 混合新旧文本仅请求未命中条目
        await embedder2(["alpha", "delta"])
        assert emb_calls == [["delta"]]

    asyncio.run(runner())


def test_cached_reranker_disk_persistence(tmp_path: Path) -> None:
    """CachedReranker 首次调用底层重排桩并写盘，二次调用与重载实例调用计数为 0 且逐字节一致。"""
    mod = _load_hybrid_eval()
    rr_calls: list[tuple[str, list[str]]] = []

    async def stub_rerank(query: str, docs: Sequence[str], top_n: int) -> list[RerankItem]:
        rr_calls.append((query, list(docs)))
        return [
            RerankItem(index=idx, score=1.0 / (idx + 1)) for idx in range(min(top_n, len(docs)))
        ]

    rr_path = tmp_path / "cache" / "reranks.json"

    async def runner() -> None:
        reranker1 = mod.CachedReranker(cache_path=rr_path, model_id="m-rr", rerank_fn=stub_rerank)
        first_rr = await reranker1("q1", ["doc-a", "doc-b"], 2)
        assert rr_path.is_file()
        assert len(rr_calls) == 1

        rr_calls.clear()
        second_rr = await reranker1("q1", ["doc-a", "doc-b"], 2)
        reranker2 = mod.CachedReranker(cache_path=rr_path, model_id="m-rr", rerank_fn=stub_rerank)
        reloaded_rr = await reranker2("q1", ["doc-a", "doc-b"], 2)
        assert rr_calls == []
        assert reranker2.api_calls == 0
        expected = [(i.index, i.score) for i in first_rr]
        assert expected == [(i.index, i.score) for i in second_rr]
        assert expected == [(i.index, i.score) for i in reloaded_rr]

    asyncio.run(runner())


def test_verify_citations_deterministic_rules() -> None:
    """合法引用通过；伪造 ID、越界页码与越界行号被精准标出并正确计算准确率。"""
    mod = _load_hybrid_eval()
    chunks = [_make_retrieved_chunk("c1", page=2, line_start=1, line_end=4)]

    # 1. 全合法引用（同时兼容字符串与结构化字典）
    ok_res = mod.verify_citations(
        [
            "c1",
            {"chunk_id": "c1", "page": 2, "line_start": 1, "line_end": 3},
        ],
        chunks,
    )
    assert ok_res.all_valid is True
    assert ok_res.valid_citations == 2
    assert ok_res.invalid_citations == 0
    assert ok_res.citation_accuracy == pytest.approx(1.0)
    assert ok_res.hallucination_rate == pytest.approx(0.0)
    assert ok_res.hallucination_intercept_rate == pytest.approx(1.0)

    # 2. 混合合法、伪造 ID、越界页码、越界行号
    mixed = mod.verify_citations(
        [
            {"chunk_id": "c1", "page": 2, "line_start": 2, "line_end": 4},
            {"chunk_id": "c_fake", "page": 2, "line_start": 1, "line_end": 2},
            {"chunk_id": "c1", "page": 99, "line_start": 1, "line_end": 2},
            {"chunk_id": "c1", "page": 2, "line_start": 1, "line_end": 10},
        ],
        chunks,
    )
    assert mixed.all_valid is False
    assert mixed.total_citations == 4
    assert mixed.valid_citations == 1
    assert mixed.invalid_citations == 3
    assert mixed.valid_chunk_ids == ("c1",)
    assert [item.reason for item in mixed.invalid_items] == [
        "chunk_not_in_retrieved",
        "page_out_of_range",
        "line_out_of_range",
    ]
    assert mixed.citation_accuracy == pytest.approx(0.25)
    assert mixed.hallucination_rate == pytest.approx(0.75)
    assert mixed.hallucination_intercept_rate == pytest.approx(1.0)


def _assert_ablation_progression(eval_res: object) -> None:
    """断言四档消融指标演进：bm25 漏检，vector/rrf 保留噪声位 MRR=1/3，rrf_rerank 升至 #1。"""
    for strategy in ("C", "D"):
        bm25_q = eval_res.results[(strategy, "bm25")].scored.answer_questions[0]
        assert bm25_q.satisfied is False
        assert bm25_q.badcase_bucket == "召回漏检"
        assert bm25_q.mrr == pytest.approx(0.0)

        for mid_mode in ("vector", "rrf"):
            mid_q = eval_res.results[(strategy, mid_mode)].scored.answer_questions[0]
            assert mid_q.satisfied is True
            assert mid_q.first_hit_rank == 3
            assert mid_q.mrr == pytest.approx(1.0 / 3.0)
            assert mid_q.ndcg == pytest.approx(0.5)

        rr_q = eval_res.results[(strategy, "rrf_rerank")].scored.answer_questions[0]
        assert rr_q.satisfied is True
        assert rr_q.first_hit_rank == 1
        assert rr_q.mrr == pytest.approx(1.0)
        assert rr_q.ndcg == pytest.approx(1.0)
        assert rr_q.locator_page_hits == rr_q.locator_page_total > 0


def test_four_tier_ablation_cross_lingual_and_reports(tmp_path: Path) -> None:
    """四档消融闭环：中问英跨语种验证、噪声位 MRR/NDCG 防回归、报告落盘与二次零调用复跑。"""
    mod = _load_hybrid_eval()
    ce_mod = _load_chunking_eval()
    dataset = _make_cross_lingual_dataset(ce_mod)
    blocks_by_doc = {"doc_en": _make_cross_lingual_blocks_doc()}
    counts, mock_embed, mock_rerank = _make_stub_providers()

    out_dir = tmp_path / "report"
    cache_dir = tmp_path / "cache"
    cfg = mod.HybridEvalConfig(
        out_dir=out_dir,
        cache_dir=cache_dir,
        strategies=("C", "D"),
        token_budget=1500,
        parent_target_chars=1000,
        with_qa=False,
    )

    first_res = asyncio.run(
        mod.run_hybrid_eval(
            dataset,
            config=cfg,
            blocks_by_doc=blocks_by_doc,
            embed_fn=mock_embed,
            rerank_fn=mock_rerank,
            embedding_model_id="mock-qwen-emb",
            embedding_dimensions=4,
            reranker_model_id="mock-rerank",
            retrieval_settings_loader=_unconfigured_retrieval,
        )
    )
    _assert_ablation_progression(first_res)
    assert first_res.winning == ("D", "rrf_rerank")
    assert first_res.qa_report is None
    assert counts["embed_calls"] > 0
    assert counts["rerank_calls"] > 0

    # 验证报告产物完整生成
    summary_md = (out_dir / "SUMMARY.md").read_text(encoding="utf-8")
    summary_json = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert "策略 × 四档消融核心指标汇总" in summary_md
    assert "Badcase 确定性归因演变" in summary_md
    assert "策略 C vs 调优策略 D" in summary_md
    assert "拒答题观测" in summary_md
    assert summary_json["token_budget"] == 1500
    assert summary_json["parent_target_chars"] == 1000
    assert summary_json["winning"] == {"strategy": "D", "mode": "rrf_rerank"}
    for strategy in ("C", "D"):
        for mode in ("bm25", "vector", "rrf", "rrf_rerank"):
            assert (out_dir / strategy / mode / "scored.json").is_file()

    # 复跑命中同一缓存目录：底层 embed/rerank 调用计数严格为 0
    counts["embed_calls"] = 0
    counts["rerank_calls"] = 0
    asyncio.run(
        mod.run_hybrid_eval(
            dataset,
            config=cfg,
            blocks_by_doc=blocks_by_doc,
            embed_fn=mock_embed,
            rerank_fn=mock_rerank,
            embedding_model_id="mock-qwen-emb",
            embedding_dimensions=4,
            reranker_model_id="mock-rerank",
            retrieval_settings_loader=_unconfigured_retrieval,
        )
    )
    assert counts["embed_calls"] == 0
    assert counts["rerank_calls"] == 0


def test_with_qa_pipeline_offline_rules_and_judge(tmp_path: Path) -> None:
    """验证 --with-qa 离线问答闭环：规则核验、引用校验、结构化裁判与报告问答表渲染。"""
    mod = _load_hybrid_eval()
    ce_mod = _load_chunking_eval()
    dataset = _make_cross_lingual_dataset(ce_mod)
    blocks_by_doc = {"doc_en": _make_cross_lingual_blocks_doc()}
    _, mock_embed, mock_rerank = _make_stub_providers()

    async def mock_chat(messages: list[ChatMessage]) -> str:
        user_msg = messages[-1]["content"]
        if '"expected_outcome"' in user_msg:
            if '"abstain"' in user_msg:
                return json.dumps(
                    {"claims_covered": [], "abstain_correct": True, "reason": "正确拒答未报告能耗"}
                )
            return json.dumps(
                {
                    "claims_covered": [True, True],
                    "abstain_correct": True,
                    "reason": "完整覆盖优化目标与KL正则",
                }
            )
        if "微焦耳" in user_msg:
            return json.dumps(
                {"answer": "文献未报告微焦耳能耗数值，证据不足。", "abstain": True, "citations": []}
            )
        first_chunk_id = user_msg.split("chunk_id=", 1)[1].split(" ", 1)[0]
        return json.dumps(
            {
                "answer": "变分自编码器优化证据下界，并以 KL 散度正则项约束近似后验。",
                "abstain": False,
                "citations": [
                    {"chunk_id": first_chunk_id, "page": 2, "line_start": 0, "line_end": 0}
                ],
            }
        )

    out_dir = tmp_path / "qa_report"
    cfg = mod.HybridEvalConfig(
        out_dir=out_dir,
        cache_dir=tmp_path / "qa_cache",
        strategies=("D",),
        modes=("bm25", "rrf_rerank"),
        token_budget=1500,
        with_qa=True,
    )
    res = asyncio.run(
        mod.run_hybrid_eval(
            dataset,
            config=cfg,
            blocks_by_doc=blocks_by_doc,
            embed_fn=mock_embed,
            rerank_fn=mock_rerank,
            embedding_model_id="mock-emb",
            embedding_dimensions=4,
            reranker_model_id="mock-rr",
            retrieval_settings_loader=_unconfigured_retrieval,
            chat_fn=mock_chat,
        )
    )
    assert res.qa_report is not None
    assert res.qa_report.required_claims_coverage == pytest.approx(1.0)
    assert res.qa_report.rule_claims_coverage == pytest.approx(1.0)
    assert res.qa_report.citation_accuracy == pytest.approx(1.0)
    assert res.qa_report.abstain_accuracy == pytest.approx(1.0)

    md_text = (out_dir / "SUMMARY.md").read_text(encoding="utf-8")
    assert "端到端问答质检" in md_text
    assert "q10-abstain" in md_text
