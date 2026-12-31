"""One isolated replay of a registered legacy question through agent_eval."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextlib import redirect_stdout
from os import devnull
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from eval.agent_eval import AgentEvalConfig, run_agent_eval
from eval.rag_encode import Encoder

from quill_agent.agent.graph import ModelCaller
from quill_agent.model_providers.settings import (
    EmbeddingSettings,
    RerankerSettings,
    RetrievalSettings,
)

EVAL_DIR = Path(__file__).resolve().parent
_DATASETS = {
    "legacy-dev": EVAL_DIR / "datasets" / "chunking-pilot.v1.json",
    "legacy-held": EVAL_DIR / "datasets" / "research-benchmark.v2.json",
}
RUN_IDS = {
    **{f"legacy-dev-q{i:02d}": ("legacy-dev", f"q{i:02d}") for i in range(1, 11)},
    **{f"legacy-held-q{i:02d}": ("legacy-held", f"q{i:02d}") for i in range(11, 25)},
}


def _local_embedder(model_dir: Path):
    encoder = Encoder(model_dir)

    def encode(texts: Sequence[str]) -> list[list[float]]:
        with Path(devnull).open("w", encoding="utf-8") as sink, redirect_stdout(sink):
            return encoder.encode(list(texts), "passage: ").tolist()

    async def embed(texts: Sequence[str]) -> list[list[float]]:
        return await asyncio.to_thread(encode, texts)

    return embed


async def run_cell(
    run_id: str,
    model: ModelCaller,
    model_dir: Path,
    snapshots: Path,
    work_dir: Path,
) -> dict[str, Any]:
    """Run one registered question using injected model and local E5, without reranking."""
    if run_id not in RUN_IDS:
        raise ValueError("unknown run_id")
    if not all(
        await asyncio.gather(
            *(asyncio.to_thread(p.is_dir) for p in (model_dir, snapshots, work_dir))
        )
    ):
        raise ValueError("required local directories are unavailable")
    dataset_key, question_id = RUN_IDS[run_id]
    retrieval = RetrievalSettings(
        EmbeddingSettings("", "", "", dimensions=384),
        RerankerSettings("", "", "", enabled=False),
    )
    try:
        with TemporaryDirectory(prefix="luna-legacy-", dir=work_dir) as temp:
            root = Path(temp)
            config = AgentEvalConfig(
                dataset_path=_DATASETS[dataset_key],
                runs_dir=snapshots,
                out_dir=root / "out",
                cache_dir=root / "cache",
                max_steps=6,
                questions=(question_id,),
                split="dev" if dataset_key == "legacy-dev" else "holdout",
                auto_approve=False,
            )
            result = await run_agent_eval(
                config=config,
                model_caller=model,
                embed_fn=await asyncio.to_thread(_local_embedder, model_dir),
                rerank_fn=None,
                embedding_model_id="intfloat/multilingual-e5-large-instruct-local",
                embedding_dimensions=384,
                retrieval_settings_loader=lambda: retrieval,
            )
        if len(result.questions) != 1:
            return {"status": "failed", "reason": "single_question_contract_violation"}
        row = result.questions[0]
        tool_failure = any(bool(item.get("error")) for item in row.tool_trace)
        return {
            "status": "partial" if tool_failure else "complete",
            "reason": "tool_failure_recovered" if tool_failure else None,
            "summary": {
                "question_id": row.question_id,
                "outcome": row.outcome,
                "steps": row.steps,
                "retrieval_set_satisfied": row.retrieved_set_satisfied,
                "cited_set_satisfied": row.cited_set_satisfied,
                "valid_refs": row.valid_ref_count,
                "forged_citations": row.forged_citation_count,
                "answer_chars": len(row.final_answer),
                "tool_calls": row.tool_calls_total,
                "failed_tools": sum(bool(item.get("error")) for item in row.tool_trace),
            },
            "approved": row.approval_approved,
            "numeric": {
                "passed": row.numeric_passed,
                "matched": list(row.numeric_matched_values),
            },
        }
    except Exception as exc:  # noqa: BLE001 - return a sanitized cell failure status
        return {"status": "failed", "reason": type(exc).__name__}
