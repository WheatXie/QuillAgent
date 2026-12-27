"""跨文献混合检索单元测试：双语 BM25、SQLite 双模、PG SQL 生成、RRF/Rerank、软加权、预算父子去重、索引钩子与真实 PG17 集成。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Never

import pytest
from alembic import command
from alembic.config import Config
from helpers import block, line
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from quill_agent import config as app_config
from quill_agent import main, schemas
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.engine import build_engine
from quill_agent.db.models import ChunkEmbeddingRow, ChunkRow, Project, new_id, utcnow
from quill_agent.db.models import File as FileRow
from quill_agent.model_providers.client import ProviderError
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.model_providers.settings import (
    EmbeddingSettings,
    RerankerSettings,
    RetrievalSettings,
)
from quill_agent.retrieval import (
    PgHybridRetriever,
    Retriever,
    SearchRequest,
    bm25_rank,
    build_pg_vector_search_sql,
    detect_academic_intent,
    estimate_tokens,
    format_pg_vector,
    tokenize_bilingual,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
PG_DIM = 1024


def _make_doc(file_id: str, blocks: list[Block], *, parse_revision: int = 1) -> BlocksDoc:
    """组装最小合法 BlocksDoc，供入库建索引测试复用。"""
    return {
        "file_id": file_id,
        "parse_revision": parse_revision,
        "engine": "hybrid",
        "page_count": 1,
        "pages": [
            {
                "page": 1,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            }
        ],
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 5,
    }


def _text_doc(file_id: str, text: str, *, section: str = "1. Intro", rev: int = 1) -> BlocksDoc:
    """快速构造单正文块 BlocksDoc。"""
    return _make_doc(
        file_id,
        [
            block(
                id=f"b_{file_id}",
                type="text",
                text=text,
                lines=[line(10, 22, text)],
                section_path=[section],
            )
        ],
        parse_revision=rev,
    )


def _unconfigured_settings() -> RetrievalSettings:
    """构造未配置 Embedding 与 Reranker 的检索设置，用于验证纯 BM25 降级。"""
    return RetrievalSettings(
        embedding=EmbeddingSettings(base_url="", model="", api_key="", dimensions=1024),
        reranker=RerankerSettings(base_url="", model="", api_key="", enabled=False),
    )


def _setup_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """在临时目录通过 Alembic 迁移初始化干净 SQLite 数据库。"""
    db_file = tmp_path / "hybrid.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setattr(app_config, "DATABASE_URL", db_url)
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")
    test_engine = build_engine(db_url)
    factory = async_sessionmaker(test_engine, expire_on_commit=False)
    return test_engine, factory


async def _seed_project(
    session: AsyncSession,
    tmp_path: Path,
    name: str,
    file_specs: Sequence[tuple[str, bool]],
) -> tuple[str, list[str]]:
    """写入 1 个项目及多份文件（文件名, 是否软删），返回 (project_id, file_ids)。"""
    pid = new_id()
    session.add(Project(id=pid, name=name, path=str(tmp_path / pid)))
    fids: list[str] = []
    for file_name, is_deleted in file_specs:
        fid = new_id()
        fids.append(fid)
        session.add(
            FileRow(
                id=fid,
                project_id=pid,
                name=file_name,
                status="ready",
                deleted_at=utcnow() if is_deleted else None,
            )
        )
    await session.commit()
    return pid, fids


def test_bilingual_bm25_tokens_and_academic_intent() -> None:
    """验证双语分词、BM25 确定性破平、Token 估算与学术意图识别。"""
    tokens = tokenize_bilingual("\u200b[1. Method] Self-Attention 多头注意力")
    assert {"self-attention", "self", "attention", "多头", "注意", "多"} <= set(tokens)

    tied = bm25_rank([("c_b", "transformer model"), ("c_a", "transformer model")], "model", top_k=2)
    assert [cid for cid, _ in tied] == ["c_a", "c_b"]

    assert estimate_tokens("") == 0
    assert estimate_tokens("   \u200b ") == 0
    assert estimate_tokens("测试") == 2
    assert estimate_tokens("attention") == 2

    assert detect_academic_intent("请解释 Eq. (3) 的损失函数公式") == {"formula"}
    assert detect_academic_intent("Table 1 消融实验表格对比了什么") == {"table"}
    assert detect_academic_intent("表 2 中的公式推导过程") == {"formula", "table"}
    assert detect_academic_intent("这段结果表明模型表现良好") == set()


def test_pg_vector_sql_generation_and_protocol_conformance() -> None:
    """离线验证 PG 原生向量 SQL 模板、向量格式化与 Retriever 协议兼容。"""
    retriever = PgHybridRetriever(settings_loader=_unconfigured_settings)
    assert isinstance(retriever, Retriever)

    sql_all = build_pg_vector_search_sql(filter_file_ids=False)
    assert "1 - (ce.embedding <=> CAST(:qvec AS vector)) AS score" in sql_all
    assert "ce.project_id = :pid" in sql_all
    assert "ce.model_id = :model" in sql_all and "ce.dimensions = :dims" in sql_all
    assert "c.is_parent = FALSE" in sql_all
    assert "f.deleted_at IS NULL" in sql_all
    assert "ce.embedding IS NOT NULL" in sql_all
    assert "ANY(:fids)" not in sql_all

    sql_filtered = build_pg_vector_search_sql(filter_file_ids=True)
    assert "AND c.file_id = ANY(:fids)" in sql_filtered

    assert format_pg_vector([1, 0.25, -0.5]) == "[1.0,0.25,-0.5]"
    with pytest.raises(ValueError, match="非有限"):
        format_pg_vector([float("nan")])


async def _run_lifecycle_scenario(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    """执行入库、未配置降级、向量重建与级联删除断言。"""

    async def mock_embed(texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, float(idx), 0.0] for idx, _ in enumerate(texts)]

    async with factory() as session:
        pid, (fid1, fid2) = await _seed_project(
            session, tmp_path, "p1", [("paper1.pdf", False), ("paper2.pdf", False)]
        )
        doc1 = _text_doc(fid1, "Multi-head attention projects queries and keys.")
        doc2 = _text_doc(fid2, "Feed-forward network applies ReLU activation.", section="2. FFN")

        bm25_only = PgHybridRetriever(settings_loader=_unconfigured_settings)
        summary_no_vec = await bm25_only.index_document(
            session, project_id=pid, file_id=fid1, blocks_doc=doc1, file_hash="h1"
        )
        assert summary_no_vec.chunk_count >= 1
        assert summary_no_vec.parent_count >= 1
        assert summary_no_vec.embedded_count == 0
        res_bm25 = await bm25_only.search(
            session, SearchRequest(pid, "attention queries", mode="rrf_rerank")
        )
        assert res_bm25.mode_used == "bm25"
        assert len(res_bm25.hits) == 1

        retriever = PgHybridRetriever(embed_fn=mock_embed, embedding_model_id="mock-emb")
        s1 = await retriever.index_document(
            session, project_id=pid, file_id=fid1, blocks_doc=doc1, file_hash="h1"
        )
        await retriever.index_document(
            session, project_id=pid, file_id=fid2, blocks_doc=doc2, file_hash="h2"
        )
        assert s1.embedded_count == s1.chunk_count
        assert s1.model_id == "mock-emb"

        parent_ids = set(
            (await session.scalars(select(ChunkRow.id).where(ChunkRow.is_parent.is_(True)))).all()
        )
        emb_ids = set((await session.scalars(select(ChunkEmbeddingRow.chunk_id))).all())
        assert parent_ids
        assert emb_ids
        assert parent_ids.isdisjoint(emb_ids)

        deleted = await retriever.delete_document(session, file_id=fid1)
        assert deleted == s1.chunk_count + s1.parent_count
        assert set((await session.scalars(select(ChunkRow.file_id))).all()) == {fid2}
        assert set((await session.scalars(select(ChunkEmbeddingRow.file_id))).all()) == {fid2}


def test_index_and_delete_lifecycle_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证入库父子分块、不给父块写向量、未配置向量降级与级联删除闭环。"""
    test_engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def runner() -> None:
        try:
            await _run_lifecycle_scenario(factory, tmp_path)
        finally:
            await test_engine.dispose()

    asyncio.run(runner())


def test_project_and_soft_delete_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证严格项目隔离、软删文件排除与 file_ids 白名单过滤。"""
    test_engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def const_embed(texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    async def scenario() -> None:
        try:
            retriever = PgHybridRetriever(embed_fn=const_embed)
            async with factory() as session:
                pid_a, (fid_a1, fid_a_del) = await _seed_project(
                    session, tmp_path, "projA", [("a1.pdf", False), ("a_del.pdf", True)]
                )
                pid_b, (fid_b1,) = await _seed_project(
                    session, tmp_path, "projB", [("b1.pdf", False)]
                )
                for pid, fid, txt in (
                    (pid_a, fid_a1, "Quantum annealing baseline alpha."),
                    (pid_a, fid_a_del, "Quantum annealing deleted secret."),
                    (pid_b, fid_b1, "Quantum annealing project B secret."),
                ):
                    await retriever.index_document(
                        session,
                        project_id=pid,
                        file_id=fid,
                        blocks_doc=_text_doc(fid, txt),
                        file_hash="h",
                    )

                for mode in ("bm25", "vector", "rrf"):
                    res_a = await retriever.search(
                        session, SearchRequest(pid_a, "quantum annealing", mode=mode)
                    )
                    assert [hit.file_id for hit in res_a.hits] == [fid_a1]

                empty = await retriever.search(
                    session, SearchRequest(pid_a, "quantum", file_ids=[], mode="rrf")
                )
                assert empty.hits == []
                assert empty.used_tokens == 0
        finally:
            await test_engine.dispose()

    asyncio.run(scenario())


async def _semantic_embed_modes(texts: Sequence[str]) -> list[list[float]]:
    """确定性跨语种语义桩向量：把中文缩放查询映射到英文 sqrt(d_k) 块。"""
    vectors: list[list[float]] = []
    for item in texts:
        if "sqrt(d_k)" in item or "缩放归一化" in item:
            vectors.append([1.0, 0.0, 0.0])
        elif "residual" in item:
            vectors.append([0.6, 0.8, 0.0])
        else:
            vectors.append([0.0, 1.0, 0.0])
    return vectors


async def _mock_rerank_residual(
    _query: str,
    docs: Sequence[str],
    top_n: int,
) -> list[RerankItem]:
    """确定性重排桩：将包含 residual 的文档置于首位。"""
    scored = [
        RerankItem(index=idx, score=0.95 if "residual" in doc else 0.40 - idx * 0.01)
        for idx, doc in enumerate(docs)
    ]
    scored.sort(key=lambda item: (-item.score, item.index))
    return scored[:top_n]


async def _run_four_modes_scenario(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    """在同一项目三份中英文文献上对照 bm25 / vector / rrf / rrf_rerank 四档表现。"""
    retriever = PgHybridRetriever(
        embed_fn=_semantic_embed_modes,
        rerank_fn=_mock_rerank_residual,
    )
    async with factory() as session:
        pid, (fid_en, fid_cn, fid_res) = await _seed_project(
            session, tmp_path, "modes", [("en.pdf", False), ("cn.pdf", False), ("res.pdf", False)]
        )
        entries = (
            (fid_en, "Scaled dot-product divides logits by sqrt(d_k) before softmax."),
            (fid_cn, "注意力机制在自然语言处理中的背景综述与历史演进。"),
            (fid_res, "注意力结合 residual normalization 防止梯度爆炸。"),
        )
        for fid, body in entries:
            await retriever.index_document(
                session, project_id=pid, file_id=fid, blocks_doc=_text_doc(fid, body), file_hash="h"
            )

        query = "注意力权重如何做缩放归一化"
        bm25_res = await retriever.search(session, SearchRequest(pid, query, mode="bm25"))
        assert bm25_res.mode_used == "bm25"
        assert fid_en not in [h.file_id for h in bm25_res.hits]
        assert fid_cn in [h.file_id for h in bm25_res.hits]

        vec_res = await retriever.search(session, SearchRequest(pid, query, mode="vector"))
        assert vec_res.mode_used == "vector"
        assert vec_res.hits[0].file_id == fid_en

        rrf_res = await retriever.search(session, SearchRequest(pid, query, mode="rrf"))
        assert rrf_res.mode_used == "rrf"
        assert {fid_en, fid_cn, fid_res} <= {h.file_id for h in rrf_res.hits}
        assert any(
            c.bm25_rank is not None and c.vector_rank is not None for c in rrf_res.candidates
        )

        rerank_res = await retriever.search(session, SearchRequest(pid, query, mode="rrf_rerank"))
        assert rerank_res.mode_used == "rrf_rerank"
        assert rerank_res.hits[0].file_id == fid_res
        assert rerank_res.hits[0].rerank_score == pytest.approx(0.95)


def test_four_retrieval_modes_progression(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对照 bm25 / vector / rrf / rrf_rerank 四档：向量找回跨语种、RRF 融合、Rerank 置顶。"""
    test_engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def runner() -> None:
        try:
            await _run_four_modes_scenario(factory, tmp_path)
        finally:
            await test_engine.dispose()

    asyncio.run(runner())


def test_academic_soft_boost_never_hard_filters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证公式/表格查询意图仅轻微软加权对应块，绝不硬过滤其他正文块。"""
    test_engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def tied_embed(texts: Sequence[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]

    async def scenario() -> None:
        try:
            retriever = PgHybridRetriever(embed_fn=tied_embed)
            async with factory() as session:
                pid, (fid,) = await _seed_project(session, tmp_path, "soft", [("paper.pdf", False)])
                doc = _make_doc(
                    fid,
                    [
                        block(
                            id="b_prose",
                            type="text",
                            bbox=[40.0, 10.0, 400.0, 30.0],
                            text="Overview of transformer architecture and training setup.",
                            lines=[
                                line(
                                    10,
                                    22,
                                    "Overview of transformer architecture and training setup.",
                                )
                            ],
                            section_path=["1. Setup"],
                        ),
                        block(
                            id="b_formula",
                            type="formula",
                            bbox=[40.0, 50.0, 400.0, 90.0],
                            text="Attention(Q, K, V) = softmax(QK^T / sqrt(d_k))V",
                            markup=r"\mathrm{Attention}(Q,K,V)=\mathrm{softmax}(QK^T/\sqrt{d_k})V",
                            markup_format="latex",
                            section_path=["2. Equation"],
                        ),
                        block(
                            id="b_table",
                            type="table",
                            bbox=[40.0, 110.0, 400.0, 180.0],
                            cells=[["Model", "BLEU"], ["Base", "27.3"], ["Big", "28.4"]],
                            section_path=["3. Results"],
                        ),
                    ],
                )
                await retriever.index_document(
                    session, project_id=pid, file_id=fid, blocks_doc=doc, file_hash="h"
                )

                formula_res = await retriever.search(
                    session, SearchRequest(pid, "请给出注意力公式推导", mode="vector")
                )
                assert formula_res.hits[0].block_type == "formula"
                assert {h.block_type for h in formula_res.hits} == {"formula", "prose", "table"}

                table_res = await retriever.search(
                    session, SearchRequest(pid, "Table 1 实验结果表格对比", mode="vector")
                )
                assert table_res.hits[0].block_type == "table"
                assert {h.block_type for h in table_res.hits} == {"formula", "prose", "table"}
        finally:
            await test_engine.dispose()

    asyncio.run(scenario())


def _make_two_section_doc(file_id: str) -> BlocksDoc:
    """构造两节文档：第 1 节约 670 字落成 1 父 2 子，第 2 节落成 1 父 1 子。"""
    sec1_lines = [
        line(i * 12.0, (i + 1) * 12.0, f"Section one sentence {i:02d} discusses alpha routing.")
        for i in range(12)
    ]
    sec2_lines = [
        line(i * 12.0, (i + 1) * 12.0, f"Section two sentence {i:02d} discusses beta gating.")
        for i in range(5)
    ]
    return _make_doc(
        file_id,
        [
            block(
                id="b_sec1",
                type="text",
                bbox=[40.0, 10.0, 400.0, 200.0],
                text="\n".join(str(item["text"]) for item in sec1_lines),
                lines=sec1_lines,
                section_path=["1. Alpha"],
            ),
            block(
                id="b_sec2",
                type="text",
                bbox=[40.0, 220.0, 400.0, 320.0],
                text="\n".join(str(item["text"]) for item in sec2_lines),
                lines=sec2_lines,
                section_path=["2. Beta"],
            ),
        ],
    )


async def _targeted_parent_embed(texts: Sequence[str]) -> list[list[float]]:
    """让 Section one 的两个子块排第 1/2（共享父块），Section two 的子块排第 3。"""
    vecs: list[list[float]] = []
    for text_item in texts:
        if "Section one sentence 00" in text_item or text_item == "probe":
            vecs.append([1.0, 0.0, 0.0])
        elif "Section one" in text_item:
            vecs.append([0.95, 0.31, 0.0])
        else:
            vecs.append([0.80, 0.60, 0.0])
    return vecs


async def _run_budget_dedup_scenario(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    """验证方案 D 同父块去重仅计费一次、合并子块定位与首条保底保留。"""
    retriever = PgHybridRetriever(embed_fn=_targeted_parent_embed)
    async with factory() as session:
        pid, (fid,) = await _seed_project(session, tmp_path, "budget", [("long.pdf", False)])
        summary = await retriever.index_document(
            session,
            project_id=pid,
            file_id=fid,
            blocks_doc=_make_two_section_doc(fid),
            file_hash="h_long",
            strategy="D",
            parent_target_chars=1000,
        )
        assert summary.parent_count == 2
        assert summary.chunk_count >= 3

        full_res = await retriever.search(
            session, SearchRequest(pid, "probe", mode="vector", token_budget=5000)
        )
        p0_id = full_res.candidates[0].parent_id
        assert p0_id is not None
        assert full_res.candidates[1].parent_id == p0_id
        second_parent = next(c for c in full_res.candidates if c.parent_id != p0_id)

        p0_tokens = estimate_tokens(full_res.candidates[0].context_text)
        p1_tokens = estimate_tokens(second_parent.context_text)
        tight_res = await retriever.search(
            session, SearchRequest(pid, "probe", mode="vector", token_budget=p0_tokens + p1_tokens)
        )
        assert len(tight_res.hits) == 2
        assert tight_res.used_tokens == p0_tokens + p1_tokens
        assert tight_res.hits[0].parent_id == p0_id
        assert tight_res.hits[0].context_text != tight_res.hits[0].content
        assert tight_res.hits[0].original_rank == 1
        assert tight_res.hits[1].original_rank == second_parent.original_rank

        tiny_res = await retriever.search(
            session, SearchRequest(pid, "probe", mode="vector", token_budget=1)
        )
        assert len(tiny_res.hits) == 1
        assert tiny_res.hits[0].original_rank == 1


def test_budget_truncation_and_strategy_d_parent_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证方案 D 同父块去重不重复计费、合并精确子块定位与首条超预算保底保留。"""
    test_engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def runner() -> None:
        try:
            await _run_budget_dedup_scenario(factory, tmp_path)
        finally:
            await test_engine.dispose()

    asyncio.run(runner())


async def _run_reindex_hook_scenario(
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    derived_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证后台建索引失败不污染 status='ready'，且显式 reindex 接口可恢复为 ready。"""

    async def failing_embed(_texts: Sequence[str]) -> list[list[float]]:
        raise ProviderError("mock embed failure")

    async with factory() as session:
        _pid, (fid,) = await _seed_project(session, tmp_path, "hook", [("demo.pdf", False)])
        doc = _text_doc(fid, "Reindex verification paragraph.", rev=2)
        out_dir = derived_dir / fid
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "blocks.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        monkeypatch.setattr(main, "retriever", PgHybridRetriever(embed_fn=failing_embed))
        await main.run_index(fid)
        row_after_fail = await session.get(FileRow, fid)
        assert row_after_fail is not None
        await session.refresh(row_after_fail)
        assert row_after_fail.status == "ready"
        assert row_after_fail.index_status == "failed"

        monkeypatch.setattr(
            main, "retriever", PgHybridRetriever(settings_loader=_unconfigured_settings)
        )
        out = await main.reindex_file(fid, session)
        assert out["file_id"] == fid
        assert out["parse_revision"] == 2
        assert out["index_status"] == "ready"
        assert out["chunk_count"] >= 1
        assert out["embedded_count"] == 0

        refreshed = await session.get(FileRow, fid)
        assert refreshed is not None
        file_dto = schemas.file_out(refreshed)
        assert file_dto["parse_revision"] == 2
        assert file_dto["index_status"] == "ready"


def test_reindex_endpoint_and_background_failure_preserves_ready_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证显式 reindex 接口与后台建索引失败不破坏阅读 status='ready'。"""
    test_engine, factory = _setup_sqlite(tmp_path, monkeypatch)
    derived_dir = tmp_path / "derived"
    derived_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "SessionFactory", factory)
    monkeypatch.setattr(main, "DERIVED_DIR", derived_dir)

    async def runner() -> None:
        try:
            await _run_reindex_hook_scenario(factory, tmp_path, derived_dir, monkeypatch)
        finally:
            await test_engine.dispose()

    asyncio.run(runner())


async def _pg_embed_1024(texts: Sequence[str]) -> list[list[float]]:
    """构造 1024 维单位向量，满足 PG vector(1024) 列维度约束。"""
    vectors: list[list[float]] = []
    for item in texts:
        vec = [0.0] * PG_DIM
        vec[0 if "pgvector" in item else 1] = 1.0
        vectors.append(vec)
    return vectors


async def _run_pgvector_e2e(pg_url: str) -> None:
    """连接真实 PG17 + pgvector，验证建索引、iterative_scan 与 <=> 余弦近邻检索。"""
    pg_engine = build_engine(pg_url)
    factory = async_sessionmaker(pg_engine, expire_on_commit=False)
    pid, fid1, fid2 = f"pgtest_{new_id()}", f"pgfile_{new_id()}", f"pgfile_{new_id()}"
    try:
        async with factory() as session:
            session.add(Project(id=pid, name=pid, path=f"/tmp/{pid}"))
            session.add_all(
                [
                    FileRow(id=fid1, project_id=pid, name="pg1.pdf", status="ready"),
                    FileRow(id=fid2, project_id=pid, name="pg2.pdf", status="ready"),
                ]
            )
            await session.commit()

            retriever = PgHybridRetriever(
                embed_fn=_pg_embed_1024, embedding_model_id="pg-test-1024"
            )
            doc1 = _text_doc(fid1, "HNSW iterative scan in pgvector prevents recall cliff.")
            doc2 = _text_doc(fid2, "Unrelated biology paragraph without vector terms.")
            s1 = await retriever.index_document(
                session, project_id=pid, file_id=fid1, blocks_doc=doc1, file_hash="h1"
            )
            await retriever.index_document(
                session, project_id=pid, file_id=fid2, blocks_doc=doc2, file_hash="h2"
            )
            assert s1.embedded_count == s1.chunk_count

            res = await retriever.search(
                session, SearchRequest(pid, "pgvector recall", mode="vector")
            )
            assert res.mode_used == "vector"
            assert res.hits[0].file_id == fid1
            assert res.hits[0].score == pytest.approx(1.0, abs=1e-4)

            filtered = await retriever.search(
                session, SearchRequest(pid, "pgvector recall", file_ids=[fid2], mode="vector")
            )
            assert [hit.file_id for hit in filtered.hits] == [fid2]
    finally:
        async with factory() as cleanup:
            proj = await cleanup.get(Project, pid)
            if proj is not None:
                await cleanup.delete(proj)
                await cleanup.commit()
        await pg_engine.dispose()


def test_real_postgresql_pgvector_end_to_end() -> None:
    """当 QUILL_TEST_PG_URL 存在时，实连 PG17 + pgvector 端到端验证建索引与原生向量检索。"""
    pg_url = os.environ.get("QUILL_TEST_PG_URL", "").strip()
    if not pg_url:
        pytest.skip("未设置 QUILL_TEST_PG_URL，跳过真实 PostgreSQL 集成测试")

    env = {**os.environ, "QUILL_DATABASE_URL": pg_url}
    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert up.returncode == 0, up.stderr
    asyncio.run(_run_pgvector_e2e(pg_url))


def test_stale_revision_hidden_and_new_version_searchable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文件升版未重建索引不返回旧块，同文件新版本重建后即可检索。"""
    test_engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            retriever = PgHybridRetriever(
                embed_fn=_semantic_embed_modes, settings_loader=_unconfigured_settings
            )
            async with factory() as session:
                pid, (fid,) = await _seed_project(
                    session, tmp_path, "revision", [("paper.pdf", False)]
                )
                await retriever.index_document(
                    session,
                    project_id=pid,
                    file_id=fid,
                    blocks_doc=_text_doc(fid, "legacytoken alpha", rev=1),
                    file_hash="h1",
                )
                file_row = await session.get(FileRow, fid)
                assert file_row is not None
                file_row.parse_revision = 2
                await session.commit()
                for mode in ("bm25", "vector", "rrf"):
                    stale = await retriever.search(
                        session, SearchRequest(pid, "legacytoken", mode=mode)
                    )
                    assert stale.hits == []

                await retriever.index_document(
                    session,
                    project_id=pid,
                    file_id=fid,
                    blocks_doc=_text_doc(fid, "freshtoken beta", rev=2),
                    file_hash="h2",
                )
                for mode in ("bm25", "vector", "rrf"):
                    fresh = await retriever.search(
                        session, SearchRequest(pid, "freshtoken", mode=mode)
                    )
                    assert [(hit.file_id, hit.parse_revision) for hit in fresh.hits] == [(fid, 2)]
        finally:
            await test_engine.dispose()

    asyncio.run(scenario())


def test_model_change_outage_and_partial_rerank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同维不同模型不可互查，故障可降级，部分重排不能吞掉其余候选。"""
    engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def offline(*_args: object) -> Never:
        raise ProviderError("temporary outage")

    async def partial(_q: str, docs: Sequence[str], _n: int) -> list[RerankItem]:
        return [RerankItem(index=len(docs) - 1, score=1.0)]

    async def scenario() -> None:
        try:
            async with factory() as db:
                pid, files = await _seed_project(
                    db, tmp_path, "models", [("a.pdf", False), ("b.pdf", False)]
                )
                client = PgHybridRetriever(embed_fn=_semantic_embed_modes, rerank_fn=partial)
                for fid in files:
                    await client.index_document(
                        db,
                        project_id=pid,
                        file_id=fid,
                        blocks_doc=_text_doc(fid, "residual research"),
                        file_hash=fid,
                    )
                result = await client.search(db, SearchRequest(pid, "residual"))
                assert len(result.hits) == 2 and result.mode_used == "rrf_rerank"
                other = PgHybridRetriever(
                    embed_fn=_semantic_embed_modes,
                    embedding_model_id="other",
                    settings_loader=_unconfigured_settings,
                )
                assert not (
                    await other.search(db, SearchRequest(pid, "residual", mode="vector"))
                ).hits
                assert (
                    await other.search(db, SearchRequest(pid, "residual", mode="rrf"))
                ).mode_used == "bm25"
                degraded = PgHybridRetriever(embed_fn=offline, rerank_fn=offline)
                result = await degraded.search(db, SearchRequest(pid, "residual"))
                assert len(result.hits) == 2 and result.mode_used == "bm25"
                with pytest.raises(ProviderError):
                    await degraded.search(db, SearchRequest(pid, "residual", mode="vector"))
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_revision_changes_during_reranking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """重排返回前已换版，候选和上下文中都不应残留旧稿。"""
    engine, factory = _setup_sqlite(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            async with factory() as db:
                pid, (fid,) = await _seed_project(db, tmp_path, "rerank", [("delay.pdf", False)])

                async def change_revision(
                    _query: str, _docs: Sequence[str], _n: int
                ) -> list[RerankItem]:
                    async with factory() as writer:
                        row = await writer.get(FileRow, fid)
                        assert row is not None
                        row.parse_revision += 1
                        await writer.commit()
                    return [RerankItem(index=0, score=1)]

                client = PgHybridRetriever(
                    embed_fn=_semantic_embed_modes, rerank_fn=change_revision
                )
                await client.index_document(
                    db,
                    project_id=pid,
                    file_id=fid,
                    blocks_doc=_text_doc(fid, "time delay"),
                    file_hash=fid,
                )
                result = await client.search(db, SearchRequest(pid, "delay"))
                assert not result.hits and not result.candidates
        finally:
            await engine.dispose()

    asyncio.run(scenario())
