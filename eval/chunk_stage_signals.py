"""切块 QA 的内存信号。块号只在策略内有效，题次只取台账键的摘要。"""

from __future__ import annotations

import json
from hashlib import sha256
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from chunking_eval import (
        ChunksArtifact,
        RetrievedArtifact,
        ScoredArtifact,
        TruncatedArtifact,
    )


def _task(variant: str, question_id: str) -> str:
    return sha256(json.dumps([variant, question_id[:3]]).encode()).hexdigest()


def stage_signals(
    chunks: ChunksArtifact,
    retrieved: RetrievedArtifact,
    truncated: TruncatedArtifact,
    scored: ScoredArtifact,
    estimate: Callable[[str], int],
) -> dict[str, Any]:
    """从四份实际阶段结果分别提取信号，保留父块合并前后的原榜位置。"""
    slots = {(c.document_id, c.chunk_id): i for i, c in enumerate(chunks.chunks, 1)}
    parents = [(doc, pid) for doc, values in chunks.parents_by_doc.items() for pid in values]
    parent_slots = {key: i for i, key in enumerate(parents, 1)}
    if len(slots) != len(chunks.chunks):
        raise ValueError("duplicate_chunk")
    candidates = []
    for q in retrieved.questions:
        hits = []
        for hit in q.hits:
            parent = chunks.parents_by_doc[hit.document_id].get(hit.parent_id or "")
            hits.append(
                {
                    "slot": slots[hit.document_id, hit.chunk_id],
                    "rank": hit.rank,
                    "tokens": estimate(parent.content if parent else hit.content),
                }
            )
        candidates.append({"task": _task(retrieved.strategy, q.question_id), "hits": hits})
    return {
        "chunks": {
            "variant": chunks.strategy,
            "chunk_count": len(chunks.chunks),
            "parent_count": len(parents),
            "parent_slots": [
                parent_slots.get((c.document_id, c.parent_id or ""), 0) for c in chunks.chunks
            ],
        },
        "retrieved": candidates,
        "truncated": [
            {
                "task": _task(truncated.strategy, row.question_id),
                "budget": row.context.token_budget,
                "used": row.context.used_tokens,
                "overflow_first": row.context.overflow_first,
                "items": [
                    {
                        "rank": item.original_rank,
                        "tokens": item.tokens,
                        "slots": [
                            slots[item.document_id, child] for child in item.matched_child_ids
                        ],
                    }
                    for item in row.context.items
                ],
            }
            for row in truncated.questions
        ],
        "scored": [
            {
                "task": _task(scored.strategy, a.question_id),
                "status": "passed" if a.satisfied else "failed",
                "hit_ranks": list(a.hit_ranks),
                "ideal_count": a.ideal_count,
            }
            for a in scored.answer_questions
        ]
        + [
            {"task": _task(scored.strategy, n.question_id), "status": "skipped"}
            for n in scored.abstain_questions
        ],
    }
