"""冻结检索候选，比较同一预算内的取舍。只用本地快照、临时库和已缓存的向量。

python eval/rank_replay.py --collect 生成离线候选，后续不带 --collect 仅重新计分。
未命中的向量不允许联网补跑，缺少的重排单独列出。评估的对象是实际交给模型的文字。
"""

import argparse
import asyncio
import hashlib
import json
import math
import statistics
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from agent_eval import (
    DEFAULT_CACHE_DIR,
    DEFAULT_RUNS_DIR,
    EvalDatabaseContext,
    _index_project_for_agent,
    _load_corpus_blocks,
    parse_dataset,
)
from chunking_eval import EvalDataset, QuestionItem, evaluate_evidence_sets, match_evidence_in_text
from hybrid_eval import CachedEmbedder, CachedReranker
from quill_agent.agent.tools import DEFAULT_SEARCH_TOP_K, SEARCH_TEXT_LIMIT
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.retrieval.bm25 import estimate_tokens
from quill_agent.retrieval.hybrid import PgHybridRetriever, _truncate_to_budget
from quill_agent.retrieval.protocol import RetrievedChunk, SearchRequest
from replay_tools import DATASET, EMBED_MODEL, OUTPUT, REPORT_DIR, RERANK_MODEL, _missing

FROZEN = REPORT_DIR / "rank-candidates.json"
REPORT = OUTPUT / "rank-replay.json"
MODES = ("bm25", "vector", "rrf", "rrf_rerank")
STRATEGIES = ("prefix", "skip", "child", "mixed", "current")


async def collect(dataset: EvalDataset) -> dict[str, Any]:
    """同题复用相同候选，不因分配方案重新调用服务。"""
    embed = CachedEmbedder(
        cache_path=DEFAULT_CACHE_DIR / "embeddings.json",
        model_id=EMBED_MODEL,
        dimensions=1024,
        embed_fn=_missing,
    )
    rerank = CachedReranker(
        cache_path=DEFAULT_CACHE_DIR / "reranks.json", model_id=RERANK_MODEL, rerank_fn=_missing
    )
    missing: list[str] = []

    async def order(query: str, docs: Sequence[str], n: int) -> Sequence[RerankItem]:
        try:
            return await rerank(query, docs, n)
        except LookupError:
            missing.append(query)
            return [RerankItem(index=i, score=1 / (i + 1)) for i in range(n)]

    retriever = PgHybridRetriever(embed_fn=embed, rerank_fn=order, embedding_model_id=EMBED_MODEL)
    corpus = _load_corpus_blocks(dataset, runs_dir=DEFAULT_RUNS_DIR, blocks_by_doc=None)
    ranks: dict[str, Any] = {}
    chunks: dict[str, Any] = {}
    async with EvalDatabaseContext() as db:
        assert db.session_factory is not None
        with tempfile.TemporaryDirectory(prefix="quill-ranking-") as root:
            async with db.session_factory() as session:
                for project in dataset.projects.values():
                    index = await _index_project_for_agent(
                        session,
                        retriever,
                        project,
                        {d.id: d for d in dataset.corpus},
                        corpus,
                        eval_project_id=f"rank-{project.id}",
                        derived_dir=Path(root),
                        strategy="D",
                        parent_target_chars=1000,
                    )
                    for q in dataset.questions:
                        if q.project_id != project.id:
                            continue
                        ranks[q.id] = {}
                        for mode in MODES:
                            res = await retriever.search(
                                session,
                                SearchRequest(
                                    project_id=index.eval_project_id, query=q.question, mode=mode
                                ),
                            )
                            ranks[q.id][mode] = []
                            for hit in res.candidates:
                                row = asdict(hit)
                                row["file_id"] = index.doc_id_by_file[hit.file_id]
                                ranks[q.id][mode].append(
                                    {
                                        k: row.pop(k)
                                        for k in (
                                            "score",
                                            "original_rank",
                                            "bm25_rank",
                                            "vector_rank",
                                            "rerank_score",
                                        )
                                    }
                                    | {"chunk_id": hit.chunk_id}
                                )
                                chunks[hit.chunk_id] = row
    return {
        "data_sha": hashlib.sha256(DATASET.read_bytes()).hexdigest(),
        "ranks": ranks,
        "chunks": chunks,
        "embedding_hits": embed.hits,
        "missing_rerank": [q.id for q in dataset.questions if q.question in missing],
    }


def pack(
    candidates: list[RetrievedChunk], strategy: str, budget: int
) -> tuple[list[RetrievedChunk], int]:
    """首条保留。基线在首次溢出停止；其余方案对照跳过、只取子块或先整后短。"""
    if strategy == "current":
        return _truncate_to_budget(candidates, budget)
    hits: list[RetrievedChunk] = []
    slots: dict[tuple[str, str], int] = {}
    used = 0
    for item in candidates:
        key = (item.file_id, item.parent_id or item.chunk_id)
        if key in slots:
            i = slots[key]
            hits[i] = replace(
                hits[i], source_locators=hits[i].source_locators + item.source_locators
            )
            continue
        cost = estimate_tokens(item.context_text)
        compact = strategy == "child" or (
            strategy == "mixed" and (used + cost > budget or len(hits) >= 2)
        )
        if compact:
            cost = estimate_tokens(item.content)
        if hits and used + cost > budget:
            if strategy == "prefix":
                break
            continue
        if not compact:
            slots[key] = len(hits)
        hits.append(replace(item, context_text=item.content) if compact else item)
        used += cost
    return hits, used


def ranking_metrics(matches: Sequence[set[str]], limit: int) -> dict[str, float]:
    """相关性按有无标注二值计，保留不相关位置。理想序列以候选内的相关项数量为准。"""
    ranks = [i for i, matched in enumerate(matches, 1) if matched]
    scores = [1 / math.log2(i + 1) for i in range(1, limit + 1)]
    ideal = sum(scores[: len(ranks)])
    dcg = sum(scores[i - 1] for i in ranks if i <= limit)
    return {f"ndcg@{limit}": dcg / ideal if ideal else 0.0, "mrr": 1 / ranks[0] if ranks else 0.0}


def grade(
    dataset: EvalDataset,
    question: QuestionItem,
    items: list[RetrievedChunk],
    memo: dict[tuple[str, str], bool],
) -> list[set[str]]:
    """严格匹配同一份论文内的金标原句，拒答题单独检查干扰项。"""
    expected = question.expected
    ids = {i for group in expected.evidence_sets for i in group} | set(
        expected.near_miss_evidence_ids
    )
    result = []
    for hit in items:
        matches = set()
        for eid in ids:
            evidence = dataset.evidence[eid]
            if evidence.document_id != hit.file_id:
                continue
            key = (eid, hit.context_text)
            if key not in memo:
                memo[key] = match_evidence_in_text(evidence, hit.context_text)
            if memo[key]:
                matches.add(eid)
        result.append(matches)
    return result


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """只在可答题汇总金标，遇到干扰段落不计为模型误答。"""
    valid = [r for r in rows if r["answerable"]]
    negatives = [r for r in rows if not r["answerable"]]
    return {
        "answers": len(valid),
        "complete": sum(r["complete"] for r in valid),
        "tool_complete": sum(r["tool_complete"] for r in valid),
        "negatives": len(negatives),
        "near_miss": sum(bool(r["visible"]) for r in negatives),
        "overflow": sum(r["overflow"] for r in rows),
        **{
            k: round(statistics.mean(r[k] for r in valid), 4)
            for k in (
                "recall",
                "mrr",
                "ndcg@3",
                "ndcg@10",
                "tokens",
                "unique_parents",
                "duplicate_fraction",
            )
        },
    }


def score(dataset: EvalDataset, frozen: dict[str, Any]) -> dict[str, Any]:
    """同一查询、排名和预算配对比较，保留到题号供复查。"""
    if frozen["data_sha"] != hashlib.sha256(DATASET.read_bytes()).hexdigest():
        raise ValueError("题集变化，请重新生成候选")
    memo: dict[tuple[str, str], bool] = {}
    splits = {row["id"]: row["split"] for row in json.loads(DATASET.read_text())["questions"]}
    results = {}
    for mode in MODES:
        board: dict[str, list[dict[str, Any]]] = {}
        for q in dataset.questions:
            if mode == "rrf_rerank" and q.id in frozen["missing_rerank"]:
                continue
            candidates = [
                RetrievedChunk(**(frozen["chunks"][r["chunk_id"]] | r))
                for r in frozen["ranks"][q.id][mode]
            ]
            matches = grade(dataset, q, candidates, memo)
            ranking = ranking_metrics(matches, 3) | ranking_metrics(matches, 10)
            for budget in (1500, 1800, 2400):
                for strategy in STRATEGIES:
                    hits, used = pack(candidates, strategy, budget)
                    visible = sorted(set().union(*grade(dataset, q, hits, memo)))
                    full, recall, _ = evaluate_evidence_sets(q.expected.evidence_sets, set(visible))
                    presented = [
                        replace(
                            h, context_text=" ".join(h.context_text.split())[:SEARCH_TEXT_LIMIT]
                        )
                        for h in hits[:DEFAULT_SEARCH_TOP_K]
                    ]
                    tool_visible = set().union(*grade(dataset, q, presented, memo))
                    parents = len({(h.file_id, h.parent_id or h.chunk_id) for h in hits})
                    board.setdefault(f"{splits[q.id]}/{budget}/{strategy}", []).append(
                        {
                            "question": q.id,
                            "answerable": q.expected.outcome == "answer",
                            "complete": full,
                            "tool_complete": evaluate_evidence_sets(
                                q.expected.evidence_sets, tool_visible
                            )[0],
                            "tool_visible": sorted(tool_visible),
                            "recall": recall,
                            "visible": visible,
                            "tokens": used,
                            "overflow": used > budget,
                            "unique_parents": parents,
                            "duplicate_fraction": 1 - parents / len(hits) if hits else 0,
                            **ranking,
                        }
                    )
        results[mode] = {
            k: {"summary": summarize(v), "rows": v}
            for k, v in board.items()
            if any(r["answerable"] for r in v)
        }
    return {
        "data_sha": frozen["data_sha"],
        "missing_rerank": frozen["missing_rerank"],
        "results": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collect", action="store_true")
    mode.add_argument("--qa-stdout", action="store_true")
    args = parser.parse_args()
    bench = parse_dataset(json.loads(DATASET.read_text()))
    if not args.qa_stdout:
        OUTPUT.mkdir(parents=True, exist_ok=True)
    if args.collect:
        snapshot = asyncio.run(collect(bench))
        FROZEN.write_text(json.dumps(snapshot, ensure_ascii=False))
    report = score(bench, json.loads(FROZEN.read_text()))
    if args.qa_stdout:
        print(json.dumps(report))
        raise SystemExit(0)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(REPORT, report["missing_rerank"])
    for group, summary in report["results"]["rrf_rerank"].items():
        if "/1800/" in group:
            print(group, summary["summary"])
