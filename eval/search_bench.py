"""同一组真实论文，隔离测量 BM25 路径（读库、分词、排序、父块与定位），不访问模型。

运行 backend/.venv/bin/python eval/search_bench.py --label after。结果可与改动前代码运行同一脚本比较。
每个查询开独立会话，结果摘要包含全部候选的排序、分数与原文定位，耗时只计检索。
"""

import argparse
import asyncio
import gc
import hashlib
import json
import math
import statistics
import time
import tracemalloc
from dataclasses import asdict
from typing import Any

from sqlalchemy import func, select

from agent_eval import DEFAULT_RUNS_DIR, EvalDatabaseContext, _load_corpus_blocks, parse_dataset
from chunking_eval import input_fingerprints
from quill_agent.db.models import ChunkRow, File, Project
from quill_agent.model_providers.settings import (
    EmbeddingSettings,
    RerankerSettings,
    RetrievalSettings,
)
from quill_agent.retrieval import bm25
from quill_agent.retrieval.hybrid import PgHybridRetriever
from quill_agent.retrieval.protocol import SearchRequest, SearchResult
from replay_tools import DATASET, OUTPUT

PROJECT = "search-bench"


def _fingerprint(result: SearchResult) -> str:
    fields = asdict(result)
    fields.pop("latency_ms")
    payload = json.dumps(fields, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def _profile_cache(documents: list[tuple[str, str]]) -> dict[str, int]:
    """单独测缓存保留的 Python 分配。复制一份文本模拟首次从数据库取数，计时段不开跟踪。"""
    reset = getattr(bm25, "clear_search_cache", None)
    if reset is None:
        return {}
    reset()
    gc.collect()
    tracemalloc.start()
    try:
        bm25.bm25_rank(
            [(cid.encode().decode(), text.encode().decode()) for cid, text in documents],
            "attention",
            top_k=10,
        )
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
        reset()
        gc.collect()
        residual, _ = tracemalloc.get_traced_memory()
        return {
            "input_chars": sum(len(t) for _, t in documents),
            "retained_bytes": retained - residual,
            "peak_bytes": peak,
        }
    finally:
        tracemalloc.stop()


async def benchmark(rounds: int, pairs: int = 0) -> dict[str, Any]:
    """固定文件编号，避免跨运行时同分排序受到随机 ID 的干扰。"""
    dataset = parse_dataset(json.loads(DATASET.read_text(encoding="utf-8")))
    corpus = _load_corpus_blocks(dataset, runs_dir=DEFAULT_RUNS_DIR, blocks_by_doc=None)
    project = max(dataset.projects.values(), key=lambda p: len(p.document_ids))
    questions = [q for q in dataset.questions if q.project_id == project.id]
    retriever = PgHybridRetriever(
        settings_loader=lambda: RetrievalSettings(
            embedding=EmbeddingSettings("", "", ""), reranker=RerankerSettings("", "", "")
        )
    )
    async with EvalDatabaseContext() as db:
        assert db.session_factory is not None
        async with db.session_factory() as session:
            session.add(Project(id=PROJECT, name=PROJECT, path=PROJECT))
            for doc_id in project.document_ids:
                doc, file_hash, title = corpus[doc_id]
                doc = doc.copy()
                doc["file_id"] = f"bench-{doc_id}"
                session.add(
                    File(
                        id=doc["file_id"],
                        project_id=PROJECT,
                        name=f"{doc_id}.pdf",
                        status="ready",
                        parse_revision=doc["parse_revision"],
                    )
                )
                await session.commit()
                await retriever.index_document(
                    session,
                    project_id=PROJECT,
                    file_id=doc["file_id"],
                    blocks_doc=doc,
                    file_hash=file_hash,
                    doc_title=title,
                )
            count = await session.scalar(
                select(func.count()).select_from(ChunkRow).where(ChunkRow.is_parent.is_(False))
            )
        series = []
        trials = []
        fingerprints: dict[str, str] = {}
        for _ in range(rounds):
            for question in questions:
                req = SearchRequest(project_id=PROJECT, query=question.question, mode="bm25")
                async with db.session_factory() as session:
                    start = time.perf_counter()
                    result = await retriever.search(session, req)
                    elapsed = round((time.perf_counter() - start) * 1000, 3)
                fingerprint = _fingerprint(result)
                if fingerprints.setdefault(question.id, fingerprint) != fingerprint:
                    raise ValueError(f"重复查询发生排序或定位漂移 {question.id}")
                series.append(elapsed)
                trials.append([question.id, fingerprint])
        extra: dict[str, Any] = {}
        if pairs:
            cold, repeat = [], []
            clear = getattr(bm25, "clear_search_cache", None)
            for i in range(pairs):
                if clear:
                    clear()
                question = questions[i % len(questions)]
                req = SearchRequest(project_id=PROJECT, query=question.question, mode="bm25")
                for sample in (cold, repeat):
                    async with db.session_factory() as session:
                        start = time.perf_counter()
                        result = await retriever.search(session, req)
                        sample.append(round((time.perf_counter() - start) * 1000, 3))
                    if _fingerprint(result) != fingerprints[question.id]:
                        raise ValueError(f"冷/热查询不一致 {question.id}")
            async with db.session_factory() as session:
                rows = await session.execute(
                    select(ChunkRow.id, ChunkRow.search_text).where(ChunkRow.is_parent.is_(False))
                )
                extra = {
                    "first_ms": cold,
                    "repeat_ms": repeat,
                    "first_median_ms": statistics.median(cold),
                    "repeat_median_ms": statistics.median(repeat),
                    "cache": _profile_cache([(cid, text) for cid, text in rows]),
                }
        warm = series[1:]
        return {
            **extra,
            "trials": trials,
            "docs": len(project.document_ids),
            "children": count,
            "questions": len(questions),
            "rounds": rounds,
            "cold_ms": series[0],
            "warm_count": len(warm),
            "p50_ms": statistics.median(warm),
            "p95_ms": sorted(warm)[math.ceil(len(warm) * 0.95) - 1],
            "times_ms": series,
            "fingerprints": fingerprints,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--pairs", type=int, default=0, help="另测 N 组清空倒排表后的首查与复查")
    parser.add_argument(
        "--label",
        choices=("before", "narrow", "after", "cache-only", "paired", "base-paired"),
        default="after",
    )
    parser.add_argument("--qa-stdout", action="store_true")
    args = parser.parse_args()
    if args.rounds < 1 or args.pairs < 0:
        parser.error("轮次需为正数，配对次数不能为负")
    report = asyncio.run(benchmark(args.rounds, args.pairs))
    if args.qa_stdout:
        report.update(input_fingerprints(DATASET, DEFAULT_RUNS_DIR))
        print(json.dumps(report))
        raise SystemExit(0)
    OUTPUT.mkdir(exist_ok=True, parents=True)
    (OUTPUT / f"search-{args.label}.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print({k: v for k, v in report.items() if k not in ("times_ms", "fingerprints")})
