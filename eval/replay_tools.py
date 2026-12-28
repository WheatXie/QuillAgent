"""只读重建论文评测轨迹，供上下文消融共用。临时 SQLite 与本地向量缓存，绝不执行写入或代码工具。

运行 backend/.venv/bin/python eval/replay_tools.py 。复用历史检索参数和 PDF 快照，
原报告缺少模型看到的完整上下文，这里重建的是受控近似。缓存未命中的重排保持融合顺序。
"""

import asyncio
import json
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Never

from agent_eval import (
    DEFAULT_CACHE_DIR,
    DEFAULT_RUNS_DIR,
    EVAL_DIR,
    EvalDatabaseContext,
    _index_project_for_agent,
    _load_corpus_blocks,
    parse_dataset,
)
from hybrid_eval import CachedEmbedder, CachedReranker
from quill_agent.agent.tools import EvidenceRegistry, ToolContext, execute_tool
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.retrieval.hybrid import PgHybridRetriever

DATASET = EVAL_DIR / "datasets" / "research-benchmark.v2.json"
SOURCE = EVAL_DIR / "report" / "holdout_agent" / "results.json"
REPORT_DIR = EVAL_DIR / "report" / "context"
OUTPUT = Path(os.environ.get("QUILL_EVAL_OUT_DIR") or REPORT_DIR)
SNAPSHOT = REPORT_DIR / "tools.json"
EMBED_MODEL = "Qwen/Qwen3-Embedding-8B"
RERANK_MODEL = "Qwen/Qwen3-Reranker-8B"
READ_TOOLS = {"list_files", "search_project", "read_file"}


async def _missing(*_args: object) -> Never:
    raise LookupError("离线缓存未命中")


def _remap(trace: dict[str, Any], files: list[str]) -> dict[str, Any]:
    """只对原先成功的文件引用换临时 ID，原有无效参数仍保留无效。"""
    args = trace["arguments"].copy()
    if trace.get("error"):
        return args

    def resolve(fid: str) -> str:
        match = re.fullmatch(r"ef_[a-f0-9]+_(\d+)", fid)
        if match is None:
            raise ValueError("评测 ID 格式不匹配")
        return files[int(match[1])]

    if args.get("file_id"):
        args["file_id"] = resolve(args["file_id"])
    if args.get("file_ids"):
        args["file_ids"] = [resolve(fid) for fid in args["file_ids"]]
    return args


async def _rebuild(row: dict[str, Any], ctx: ToolContext, file_ids: list[str]) -> dict[str, Any]:
    registry = EvidenceRegistry()
    calls: list[dict[str, Any]] = []
    for trace in row["tool_trace"]:
        name = trace["name"]
        if name not in READ_TOOLS:
            continue
        args = _remap(trace, file_ids)
        result = await execute_tool(name, args, ctx, registry)
        if result.error != trace.get("error"):
            raise RuntimeError(f"{row['question_id']} {name} 返回 {result.error}，与基准不符")
        calls.append(
            {
                "step": trace["step"],
                "name": name,
                "args": args,
                "output": result.content,
                "ids": result.evidence_ids,
            }
        )
    print(row["question_id"], len(registry), "/", row["registered_evidence_count"], flush=True)
    return {"calls": calls, "registry": registry.to_dict(), "steps": row["steps"]}


async def rebuild() -> None:
    """一次性取回 14 题所有只读工具结果，后续比较只需读同一份文件。"""
    dataset = parse_dataset(json.loads(DATASET.read_text(encoding="utf-8")))
    raw = json.loads(SOURCE.read_text(encoding="utf-8"))
    rows = raw["questions"]
    project = dataset.projects[rows[0]["project_id"]]
    if any(row["project_id"] != project.id for row in rows):
        raise ValueError("一次只重放同一个项目的轨迹")
    embed = CachedEmbedder(
        cache_path=DEFAULT_CACHE_DIR / "embeddings.json",
        model_id=EMBED_MODEL,
        dimensions=1024,
        embed_fn=_missing,
    )
    rerank = CachedReranker(
        cache_path=DEFAULT_CACHE_DIR / "reranks.json",
        model_id=RERANK_MODEL,
        rerank_fn=_missing,
    )

    async def cached_order(query: str, docs: Sequence[str], top_n: int) -> Sequence[RerankItem]:
        try:
            return await rerank(query, docs, top_n)
        except LookupError:
            return [RerankItem(index=i, score=1.0 / (i + 1)) for i in range(top_n)]

    retriever = PgHybridRetriever(
        embed_fn=embed,
        rerank_fn=cached_order,
        embedding_model_id=EMBED_MODEL,
    )
    corpus = _load_corpus_blocks(dataset, runs_dir=DEFAULT_RUNS_DIR, blocks_by_doc=None)
    async with EvalDatabaseContext() as db:
        assert db.session_factory is not None
        with tempfile.TemporaryDirectory(prefix="quill-replay-") as root:
            async with db.session_factory() as session:
                indexed = await _index_project_for_agent(
                    session,
                    retriever,
                    project,
                    {doc.id: doc for doc in dataset.corpus},
                    corpus,
                    eval_project_id="read-only-replay",
                    derived_dir=Path(root),
                    strategy="D",
                    parent_target_chars=raw["parent_target_chars"],
                )
            ctx = ToolContext(
                project_id=indexed.eval_project_id,
                session_factory=db.session_factory,
                derived_dir=Path(root),
                retriever_factory=lambda: retriever,
            )
            questions = {
                row["question_id"]: await _rebuild(row, ctx, list(indexed.file_id_by_doc.values()))
                for row in rows
            }
    result = {
        "questions": questions,
        "files": indexed.doc_id_by_file,
        "embedding_hits": embed.hits,
        "rerank_hits": rerank.hits,
        "rerank_missing": rerank.misses,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(SNAPSHOT, "cached reranks", rerank.hits, "missing", rerank.misses)


if __name__ == "__main__":
    asyncio.run(rebuild())
