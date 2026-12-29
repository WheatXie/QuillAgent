"""复算方案 D 历史父块参数与当前默认值的逐题差分，不写原文或阶段文件。

默认读取本机公开的 D 阶段归档和 hybrid 快照，分别从原始快照重建当前默认父块
目标与 1800 字历史对照。stdout 只输出输入指纹、阶段摘要和逐题投影，不输出论文文本。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
for _path in (EVAL_DIR, REPO_ROOT / "backend" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import chunking_eval as ce  # noqa: E402
from quill_agent import chunking as chunking_module  # noqa: E402

HISTORICAL_PARENT_TARGET_CHARS = 1800
HISTORICAL_PARAMETER_CHANGE_COMMIT = "d12da9b"
HISTORICAL_DATASET_SHA256 = "d0b121a2c4f4acd8734c4e329252c98bd11569eb09ea3316345921a77bdf6cb7"
TRACE_QUESTION_ID = "q07-resnet-table2-top1"
ANSWER_METRICS = (
    "evidence_set_recall",
    "evidence_recall",
    "mrr",
    "ndcg",
    "evidence_density",
    "locator_page_fidelity",
    "locator_line_coverage",
    "answer_question_count",
    "abstain_question_count",
    "satisfied_count",
    "badcase_count",
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file_fingerprint(path: Path, label: str) -> dict[str, object]:
    raw = path.read_bytes()
    return _bytes_fingerprint(raw, label)


def _bytes_fingerprint(raw: bytes, label: str) -> dict[str, object]:
    return {"label": label, "bytes": len(raw), "sha256": _sha256(raw)}


def _decode_json_object(raw: bytes) -> dict[str, object] | None:
    """Decode only object-root JSON; malformed bytes and other roots are rejected quietly."""
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return cast(dict[str, object], value) if isinstance(value, dict) else None


def _dataset_shape_is_valid(raw: Mapping[str, object]) -> bool:
    fields = ("corpus", "projects", "evidence", "questions")
    return all(
        isinstance(raw.get(field), list)
        and all(isinstance(row, dict) for row in cast(list[object], raw[field]))
        for field in fields
    )


def _has_ordered_rows(
    raw: Mapping[str, object], field: str, id_field: str, expected_ids: Sequence[str]
) -> bool:
    rows = raw.get(field)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return False
    return [cast(dict[str, object], row).get(id_field) for row in rows] == list(expected_ids)


def _snapshot_root_is_valid(raw: Mapping[str, object]) -> bool:
    blocks = raw.get("blocks")
    return isinstance(blocks, list) and all(isinstance(block, dict) for block in blocks)


def _archive_shapes_are_valid(
    roots: Mapping[str, Mapping[str, object]], dataset: ce.EvalDataset
) -> bool:
    document_ids = [doc.id for doc in dataset.corpus]
    question_ids = [question.id for question in dataset.questions]
    answer_ids = [q.id for q in dataset.questions if q.expected.outcome == "answer"]
    abstain_ids = [q.id for q in dataset.questions if q.expected.outcome == "abstain"]
    chunks = roots["chunks"]
    documents = chunks.get("documents")
    parents = chunks.get("parents_by_doc")
    chunk_rows = chunks.get("chunks")
    if (
        chunks.get("strategy") != "D"
        or not isinstance(documents, dict)
        or set(documents) != set(document_ids)
        or any(not isinstance(row, dict) for row in documents.values())
        or not isinstance(parents, dict)
        or set(parents) != set(document_ids)
        or any(not isinstance(row, dict) for row in parents.values())
        or not isinstance(chunk_rows, list)
        or any(not isinstance(row, dict) for row in chunk_rows)
    ):
        return False
    stats = chunks.get("stats")
    if (
        not isinstance(stats, dict)
        or stats.get("chunk_count") != len(chunk_rows)
        or stats.get("parent_count") != sum(len(value) for value in parents.values())
    ):
        return False
    if not all(roots[name].get("strategy") == "D" for name in ("retrieved", "truncated", "scored")):
        return False
    return (
        _has_ordered_rows(roots["retrieved"], "questions", "question_id", question_ids)
        and _has_ordered_rows(roots["truncated"], "questions", "question_id", question_ids)
        and _has_ordered_rows(roots["scored"], "answer_questions", "question_id", answer_ids)
        and _has_ordered_rows(roots["scored"], "abstain_questions", "question_id", abstain_ids)
        and isinstance(roots["summary"].get("strategies"), dict)
    )


def _value_fingerprint(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return _sha256(raw)


def _retrieved_projection(artifact: object) -> dict[str, object]:
    retrieved = cast(ce.RetrievedArtifact, artifact)
    return {
        "strategy": retrieved.strategy,
        "top_n": retrieved.top_n,
        "questions": [
            {
                "question_id": question.question_id,
                "project_id": question.project_id,
                "outcome": question.outcome,
                "hits": [
                    {
                        "rank": hit.rank,
                        "chunk_id": hit.chunk_id,
                        "document_id": hit.document_id,
                        "file_id": hit.file_id,
                        "score": hit.score,
                        "parent_id": hit.parent_id,
                    }
                    for hit in question.hits
                ],
            }
            for question in retrieved.questions
        ],
    }


def _score_projection(artifact: object) -> dict[str, object]:
    scored = ce.scored_artifact_to_dict(cast(ce.ScoredArtifact, artifact))
    metrics = cast(dict[str, object], scored["metrics"])
    return {
        "metrics": {
            key: value for key, value in metrics.items() if key not in {"p50_ms", "p95_ms"}
        },
        "answer_questions": [
            {key: value for key, value in row.items() if key != "latency_ms"}
            for row in cast(list[dict[str, object]], scored["answer_questions"])
        ],
        "abstain_questions": [
            {key: value for key, value in row.items() if key != "latency_ms"}
            for row in cast(list[dict[str, object]], scored["abstain_questions"])
        ],
    }


def _retrieved_case_evidence_ids(
    question: ce.QuestionItem,
    dataset: ce.EvalDataset,
    chunks: ce.ChunksArtifact,
    retrieval: ce.QuestionRetrieval,
) -> set[str]:
    return {
        evidence_id
        for evidence_set in question.expected.evidence_sets
        for evidence_id in evidence_set
        if ce._evidence_in_retrieved(
            dataset.evidence[evidence_id], retrieval.hits, chunks.parents_by_doc
        )
    }


def _retrieved_evidence_ranks(
    question: ce.QuestionItem,
    dataset: ce.EvalDataset,
    chunks: ce.ChunksArtifact,
    retrieval: ce.QuestionRetrieval,
) -> dict[str, int]:
    ranks: dict[str, int] = {}
    for evidence_set in question.expected.evidence_sets:
        for evidence_id in evidence_set:
            evidence = dataset.evidence[evidence_id]
            for hit in retrieval.hits:
                if hit.document_id != evidence.document_id:
                    continue
                text = hit.content
                if hit.parent_id is not None:
                    parent = chunks.parents_by_doc.get(hit.document_id, {}).get(hit.parent_id)
                    if parent is not None:
                        text = parent.content
                if ce.match_evidence_in_text(evidence, text):
                    ranks[evidence_id] = hit.rank
                    break
    return ranks


def _chunk_case_signature(
    question: ce.QuestionItem, dataset: ce.EvalDataset, chunks: ce.ChunksArtifact
) -> list[dict[str, object]]:
    """Fingerprint only chunk/parent units that contain one of this case's evidence items."""
    signature: list[dict[str, object]] = []
    evidence_ids = sorted({ev_id for ev_set in question.expected.evidence_sets for ev_id in ev_set})
    for evidence_id in evidence_ids:
        evidence = dataset.evidence[evidence_id]
        doc_id = evidence.document_id
        for parent_id, parent in sorted(chunks.parents_by_doc.get(doc_id, {}).items()):
            if ce.match_evidence_in_text(evidence, parent.content):
                signature.append(
                    {
                        "evidence_id": evidence_id,
                        "kind": "parent",
                        "unit_id": parent_id,
                        "start": parent.start,
                        "end": parent.end,
                        "content_sha256": _sha256(parent.content.encode("utf-8")),
                    }
                )
        for chunk in chunks.chunks:
            if chunk.document_id == doc_id and ce.match_evidence_in_text(evidence, chunk.content):
                signature.append(
                    {
                        "evidence_id": evidence_id,
                        "kind": "chunk",
                        "unit_id": chunk.chunk_id,
                        "parent_id": chunk.parent_id,
                        "start": chunk.start,
                        "end": chunk.end,
                        "content_sha256": _sha256(chunk.content.encode("utf-8")),
                    }
                )
    return signature


def _case_projection(
    question: ce.QuestionItem,
    dataset: ce.EvalDataset,
    chunks: ce.ChunksArtifact,
    stages: tuple[ce.QuestionRetrieval, ce.QuestionTruncated, ce.AnswerQuestionScore],
) -> dict[str, object]:
    retrieval, truncated, score = stages
    retrieved_ids = _retrieved_case_evidence_ids(question, dataset, chunks, retrieval)
    retrieved_set_satisfied = ce._has_complete_set(question.expected.evidence_sets, retrieved_ids)
    retrieved_complete_sets = [
        list(evidence_set)
        for evidence_set in question.expected.evidence_sets
        if evidence_set and all(evidence_id in retrieved_ids for evidence_id in evidence_set)
    ]
    retrieved_ranks = _retrieved_evidence_ranks(question, dataset, chunks, retrieval)
    return {
        "question_id": question.id,
        "chunk_signature": _chunk_case_signature(question, dataset, chunks),
        "retrieval_signature": [
            {
                "rank": hit.rank,
                "chunk_id": hit.chunk_id,
                "parent_id": hit.parent_id,
                "score": hit.score,
            }
            for hit in retrieval.hits
        ],
        "context_signature": [
            {
                "rank": item.original_rank,
                "chunk_id": item.chunk_id,
                "parent_id": item.parent_id,
                "tokens": item.tokens,
                "content_sha256": _sha256(item.content.encode("utf-8")),
            }
            for item in truncated.context.items
        ],
        "score_signature": {
            "satisfied": score.satisfied,
            "evidence_recall": score.evidence_recall,
            "mrr": score.mrr,
            "ndcg": score.ndcg,
            "first_hit_rank": score.first_hit_rank,
            "hit_evidence_ids": list(score.hit_evidence_ids),
            "matched_set_index": score.matched_set_index,
            "badcase_bucket": score.badcase_bucket,
            "badcase_detail": score.badcase_detail,
            "used_tokens": score.used_tokens,
        },
        "retrieved_set_satisfied": retrieved_set_satisfied,
        "retrieved_evidence_ids": sorted(retrieved_ids),
        "retrieved_evidence_ranks": retrieved_ranks,
        "retrieved_complete_evidence_sets": retrieved_complete_sets,
        "context_set_satisfied": score.satisfied,
        "used_tokens": score.used_tokens,
        "token_budget": truncated.context.token_budget,
        "first_budget_stop": _first_budget_stop(chunks, retrieval, truncated),
        "first_hit_rank": score.first_hit_rank,
        "hit_evidence_ids": list(score.hit_evidence_ids),
        "satisfied": score.satisfied,
        "badcase_bucket": score.badcase_bucket,
    }


def compare_case_projection(
    historical: Mapping[str, object], current: Mapping[str, object]
) -> dict[str, object]:
    """报告最早观察到的阶段差异，并将证据损失与候选秩变化分开。"""
    if historical.get("chunk_signature") != current.get("chunk_signature"):
        first_changed_stage: str | None = "chunks"
    elif historical.get("retrieval_signature") != current.get("retrieval_signature"):
        first_changed_stage = "retrieved"
    elif historical.get("context_signature") != current.get("context_signature"):
        first_changed_stage = "truncated"
    elif historical.get("score_signature") != current.get("score_signature"):
        first_changed_stage = "scored"
    else:
        first_changed_stage = None

    old_score = cast(Mapping[str, object], historical.get("score_signature") or {})
    new_score = cast(Mapping[str, object], current.get("score_signature") or {})
    old_satisfied = historical.get("satisfied", old_score.get("satisfied"))
    new_satisfied = current.get("satisfied", new_score.get("satisfied"))
    lost_answer = old_satisfied is True and new_satisfied is False
    retrieval_changed = historical.get("retrieval_signature") != current.get("retrieval_signature")
    context_changed = historical.get("context_signature") != current.get("context_signature")
    score_changed = historical.get("score_signature") != current.get("score_signature")
    if retrieval_changed:
        first_query_change_stage: str | None = "retrieved"
    elif context_changed:
        first_query_change_stage = "truncated"
    elif score_changed:
        first_query_change_stage = "scored"
    else:
        first_query_change_stage = None

    if lost_answer and current.get("retrieved_set_satisfied") is True:
        stop = current.get("first_budget_stop")
        ranks = current.get("retrieved_evidence_ranks")
        context_ids = current.get("hit_evidence_ids")
        complete_sets = current.get("retrieved_complete_evidence_sets")
        budget_explains_loss = False
        if (
            isinstance(stop, Mapping)
            and isinstance(stop.get("rank"), int)
            and isinstance(stop.get("tokens"), int)
            and isinstance(stop.get("remaining_tokens"), int)
            and isinstance(ranks, Mapping)
            and isinstance(context_ids, list)
            and isinstance(complete_sets, list)
            and isinstance(current.get("token_budget"), int)
            and isinstance(current.get("used_tokens"), int)
            and cast(int, stop["tokens"]) > cast(int, stop["remaining_tokens"])
            and 0 <= cast(int, current["used_tokens"]) <= cast(int, current["token_budget"])
        ):
            stop_rank = cast(int, stop["rank"])
            context_evidence = set(cast(list[object], context_ids))
            for evidence_set in complete_sets:
                if not isinstance(evidence_set, list):
                    continue
                missing_evidence = [
                    evidence_id
                    for evidence_id in evidence_set
                    if evidence_id not in context_evidence
                ]
                if missing_evidence and all(
                    isinstance(ranks.get(evidence_id), int)
                    and cast(int, ranks[evidence_id]) >= stop_rank
                    for evidence_id in missing_evidence
                ):
                    budget_explains_loss = True
                    break
    else:
        budget_explains_loss = False

    if not lost_answer:
        first_loss_stage: str | None = None
        if first_changed_stage is None:
            loss_reason_code = "no_observed_change"
        elif first_query_change_stage == "retrieved":
            loss_reason_code = "rank_changed_without_answer_loss"
        elif first_query_change_stage == "truncated":
            loss_reason_code = "context_changed_without_answer_loss"
        elif first_query_change_stage == "scored":
            loss_reason_code = "score_changed_without_answer_loss"
        else:
            loss_reason_code = "chunks_changed_without_answer_loss"
    elif current.get("retrieved_set_satisfied") is True:
        first_loss_stage = "truncated"
        loss_reason_code = (
            "retrieval_evidence_excluded_by_context_budget"
            if budget_explains_loss
            else "context_evidence_missing_without_budget_witness"
        )
    elif current.get("retrieved_set_satisfied") is False:
        first_loss_stage = "retrieved"
        loss_reason_code = "retrieval_missing_complete_evidence_set"
    else:
        first_loss_stage = "unknown"
        loss_reason_code = "loss_stage_unavailable"

    return {
        "first_changed_stage": first_changed_stage,
        "first_query_change_stage": first_query_change_stage,
        "first_loss_stage": first_loss_stage,
        "lost_answer": lost_answer,
        "loss_reason_code": loss_reason_code,
    }


def interpret_case_change(
    historical: Mapping[str, object],
    current: Mapping[str, object],
) -> dict[str, object]:
    """Derive the earliest changed stage and loss cause from this case's projections."""
    return compare_case_projection(historical, current)


def _stage_inputs(artifact_dir: Path) -> tuple[Path, Path, Path, Path]:
    return tuple(
        artifact_dir / name
        for name in ("chunks.json", "retrieved.json", "truncated_context.json", "scored.json")
    )  # type: ignore[return-value]


def _rebuild_stages(
    dataset: ce.EvalDataset, runs_dir: Path, parent_target_chars: int, token_budget: int, top_n: int
) -> tuple[ce.ChunksArtifact, ce.RetrievedArtifact, ce.TruncatedArtifact, ce.ScoredArtifact]:
    chunks = ce.run_stage_chunks(dataset, runs_dir, "D", parent_target_chars=parent_target_chars)
    retrieved = ce.run_stage_retrieved(dataset, chunks, top_n=top_n)
    truncated = ce.run_stage_truncated(chunks, retrieved, token_budget=token_budget)
    scored = ce.score_strategy(dataset, chunks, retrieved, truncated)
    return chunks, retrieved, truncated, scored


def _project_cases(
    dataset: ce.EvalDataset,
    chunks: ce.ChunksArtifact,
    retrieved: ce.RetrievedArtifact,
    truncated: ce.TruncatedArtifact,
    scored: ce.ScoredArtifact,
) -> dict[str, dict[str, object]]:
    retrieval_by_id = {item.question_id: item for item in retrieved.questions}
    truncated_by_id = {item.question_id: item for item in truncated.questions}
    score_by_id = {item.question_id: item for item in scored.answer_questions}
    return {
        question.id: _case_projection(
            question,
            dataset,
            chunks,
            (
                retrieval_by_id[question.id],
                truncated_by_id[question.id],
                score_by_id[question.id],
            ),
        )
        for question in dataset.questions
        if question.expected.outcome == "answer"
    }


def _small_case_summary(projection: Mapping[str, object]) -> dict[str, object]:
    return {
        key: projection.get(key)
        for key in (
            "satisfied",
            "retrieved_set_satisfied",
            "context_set_satisfied",
            "retrieved_evidence_ids",
            "retrieved_evidence_ranks",
            "hit_evidence_ids",
            "first_hit_rank",
            "used_tokens",
            "badcase_bucket",
        )
    }


def _quality_metrics(scored: ce.ScoredArtifact) -> dict[str, object]:
    return {key: scored.metrics[key] for key in ANSWER_METRICS}


def stage_fingerprints(
    stages: tuple[ce.ChunksArtifact, ce.RetrievedArtifact, ce.TruncatedArtifact, ce.ScoredArtifact],
) -> dict[str, str]:
    """Fingerprint all stage content in memory without writing raw artifacts."""
    chunks, retrieved, truncated, scored = stages
    return {
        "chunks": _sha256(ce.chunks_artifact_to_bytes(chunks)),
        "retrieved": _value_fingerprint(_retrieved_projection(retrieved)),
        "truncated": _sha256(ce.truncated_artifact_to_bytes(truncated)),
        "scored_quality": _value_fingerprint(_score_projection(scored)),
    }


def _first_budget_stop(
    chunks: ce.ChunksArtifact,
    retrieval: ce.QuestionRetrieval,
    truncated: ce.QuestionTruncated,
) -> dict[str, int] | None:
    """返回顺序截断遇到的首个超预算候选；只输出排名和计数。"""
    used_tokens = 0
    seen_parents: set[tuple[str, str]] = set()
    for hit in retrieval.hits:
        content, _, parent_key = ce._resolve_hit_context(hit, chunks.parents_by_doc)
        if parent_key is not None and parent_key in seen_parents:
            continue
        item_tokens = ce.estimate_tokens(content)
        if used_tokens and used_tokens + item_tokens > truncated.context.token_budget:
            return {
                "rank": hit.rank,
                "tokens": item_tokens,
                "remaining_tokens": truncated.context.token_budget - used_tokens,
            }
        used_tokens += item_tokens
        if parent_key is not None:
            seen_parents.add(parent_key)
    return None


def _evidence_context_details(
    question: ce.QuestionItem,
    dataset: ce.EvalDataset,
    chunks: ce.ChunksArtifact,
    retrieval: ce.QuestionRetrieval,
    truncated: ce.QuestionTruncated,
) -> dict[str, object]:
    details: list[dict[str, object]] = []
    selected_ranks = {item.original_rank for item in truncated.context.items}
    for evidence_id, rank in _retrieved_evidence_ranks(
        question, dataset, chunks, retrieval
    ).items():
        hit = next(hit for hit in retrieval.hits if hit.rank == rank)
        parent = chunks.parents_by_doc.get(hit.document_id, {}).get(hit.parent_id or "")
        content = parent.content if parent is not None else hit.content
        details.append(
            {
                "evidence_id": evidence_id,
                "rank": rank,
                "chunk_id": hit.chunk_id,
                "parent_id": hit.parent_id,
                "parent_chars": len(content),
                "estimated_tokens": ce.estimate_tokens(content),
                "selected_in_context": rank in selected_ranks,
            }
        )
    return {
        "evidence_candidates": details,
        "used_tokens": truncated.context.used_tokens,
        "token_budget": truncated.context.token_budget,
        "first_budget_stop": _first_budget_stop(chunks, retrieval, truncated),
    }


def _git_head() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _execution_fingerprints() -> list[dict[str, object]]:
    source_root = REPO_ROOT / "backend" / "src" / "quill_agent"
    files = (
        ("chunking_eval", EVAL_DIR / "chunking_eval.py"),
        ("chunking_challenge", EVAL_DIR / "chunking_challenge.py"),
        ("chunking", source_root / "chunking.py"),
        ("reading_doc", source_root / "reading_doc.py"),
        ("blocks", source_root / "blocks.py"),
        ("paper_registry", EVAL_DIR / "papers.py"),
    )
    return [_file_fingerprint(path, label) for label, path in files]


def _python_hash_seed() -> int | str:
    raw = os.environ.get("PYTHONHASHSEED")
    if raw is None or re.fullmatch(r"\d{1,10}", raw) is None:
        return "unknown"
    value = int(raw)
    return value if value <= 4_294_967_295 else "unknown"


def _missing_material_report(
    missing: Sequence[str], dataset_fingerprint: Mapping[str, object] | None = None
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "status": "missing_material",
        "missing": list(missing),
        "inputs": {
            "dataset": dict(dataset_fingerprint) if dataset_fingerprint is not None else None,
            "snapshot_count": 0,
            "archive_stage_count": 0,
        },
        "scores": None,
    }


def run_challenge(  # noqa: PLR0911 - each fail-closed status names a distinct evidence gap
    *,
    dataset_path: Path = ce.DEFAULT_DATASET,
    runs_dir: Path = ce.DEFAULT_RUNS_DIR,
    archive_dir: Path = ce.DEFAULT_OUT_DIR / "D",
    control_parent_target_chars: int = HISTORICAL_PARENT_TARGET_CHARS,
) -> dict[str, object]:
    """复算旧阶段、当前默认与单参数历史控制；缺证据时 fail closed。"""
    expected_archive = _stage_inputs(archive_dir)
    archive_summary_path = archive_dir.parent / "summary.json"
    if not dataset_path.is_file():
        return _missing_material_report(("dataset",))
    try:
        dataset_bytes = dataset_path.read_bytes()
    except OSError:
        return _missing_material_report(("dataset",))
    dataset_fingerprint = _bytes_fingerprint(dataset_bytes, "dataset")
    if dataset_fingerprint["sha256"] != HISTORICAL_DATASET_SHA256:
        return {
            "schema_version": 1,
            "status": "incompatible_dataset",
            "reason_code": "dataset_fingerprint_drift",
            "expected_sha256": HISTORICAL_DATASET_SHA256,
            "actual_sha256": dataset_fingerprint["sha256"],
            "scores": None,
        }
    dataset_root = _decode_json_object(dataset_bytes)
    if dataset_root is None or not _dataset_shape_is_valid(dataset_root):
        return {
            "schema_version": 1,
            "status": "invalid_dataset",
            "reason_code": "invalid_root_or_missing_rows",
            "scores": None,
        }
    try:
        dataset = ce.parse_dataset(dataset_root)
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        return {
            "schema_version": 1,
            "status": "invalid_dataset",
            "reason_code": "invalid_dataset_rows",
            "scores": None,
        }

    missing: list[str] = []
    for label, path in zip(
        ("archive_chunks", "archive_retrieved", "archive_truncated", "archive_scored"),
        expected_archive,
        strict=True,
    ):
        if not path.is_file():
            missing.append(label)
    if not archive_summary_path.is_file():
        missing.append("archive_summary")
    snapshot_paths: list[Path] = []
    for index, corpus_doc in enumerate(dataset.corpus, start=1):
        try:
            snapshot_path = ce.resolve_snapshot_path(corpus_doc, runs_dir)
        except FileNotFoundError:
            missing.append(f"snapshot_{index:02d}")
            continue
        try:
            snapshot_root = _decode_json_object(snapshot_path.read_bytes())
        except OSError:
            missing.append(f"snapshot_{index:02d}")
            continue
        if snapshot_root is None or not _snapshot_root_is_valid(snapshot_root):
            return {
                "schema_version": 1,
                "status": "invalid_snapshot",
                "reason_code": "invalid_root_or_missing_blocks",
                "document": f"document_{index:02d}",
                "scores": None,
            }
        snapshot_paths.append(snapshot_path)
    if missing:
        return _missing_material_report(missing, dataset_fingerprint)
    if control_parent_target_chars <= 0:
        return {
            "schema_version": 1,
            "status": "invalid_parameter",
            "missing": [],
            "reason": "control_parent_target_chars must be positive",
            "scores": None,
        }

    archive_chunks_path, archive_retrieved_path, archive_truncated_path, archive_scored_path = (
        expected_archive
    )
    archive_roots: dict[str, dict[str, object]] = {}
    archive_json_paths = {
        "chunks": archive_chunks_path,
        "retrieved": archive_retrieved_path,
        "truncated": archive_truncated_path,
        "scored": archive_scored_path,
        "summary": archive_summary_path,
    }
    try:
        for label, path in archive_json_paths.items():
            root = _decode_json_object(path.read_bytes())
            if root is None:
                return {
                    "schema_version": 1,
                    "status": "invalid_archive",
                    "reason_code": "non_object_or_malformed_json_root",
                    "archive_part": f"archive_{label}",
                    "scores": None,
                }
            archive_roots[label] = root
    except OSError:
        return _missing_material_report(("archive_stage",), dataset_fingerprint)
    if not _archive_shapes_are_valid(archive_roots, dataset):
        return {
            "schema_version": 1,
            "status": "invalid_archive",
            "reason_code": "missing_required_stage_rows",
            "scores": None,
        }

    try:
        archived_chunks = ce.load_chunks_artifact(archive_chunks_path)
        archived_retrieved = ce.load_retrieved_artifact(archive_retrieved_path, archived_chunks)
        archived_truncated = ce.load_truncated_artifact(archive_truncated_path)
        archived_score_payload = archive_roots["scored"]
        archived_summary = archive_roots["summary"]
    except (OSError, UnicodeDecodeError, KeyError, TypeError, ValueError, IndexError):
        return {
            "schema_version": 1,
            "status": "invalid_archive",
            "missing": [],
            "scores": None,
        }

    token_budget = archived_truncated.token_budget
    top_n = archived_retrieved.top_n
    if (
        archived_chunks.strategy != "D"
        or archived_retrieved.strategy != "D"
        or archived_truncated.strategy != "D"
        or archived_score_payload.get("strategy") != "D"
        or archived_summary.get("from_stage") != "scored"
        or archived_summary.get("token_budget") != 1500
        or archived_summary.get("top_n") != 50
        or token_budget != 1500
        or top_n != 50
        or archived_summary.get("dataset") != "eval/datasets/chunking-pilot.v1.json"
    ):
        return {
            "schema_version": 1,
            "status": "incompatible_archive",
            "reason_code": "archive_protocol_mismatch",
            "scores": None,
        }
    try:
        summary_strategies = cast(dict[str, object], archived_summary["strategies"])
        summary_d = cast(dict[str, object], summary_strategies["D"])
        summary_metrics = cast(dict[str, object], summary_d["metrics"])
    except (KeyError, TypeError):
        return {
            "schema_version": 1,
            "status": "invalid_archive",
            "reason_code": "summary_metrics_missing",
            "scores": None,
        }
    if summary_metrics != archived_score_payload.get("metrics"):
        return {
            "schema_version": 1,
            "status": "incompatible_archive",
            "reason_code": "summary_score_drift",
            "scores": None,
        }

    source_comparison: list[dict[str, object]] = []
    for index, corpus_doc in enumerate(dataset.corpus, start=1):
        try:
            current_reading, _ = ce.load_reading_doc_from_snapshot(corpus_doc, runs_dir)
        except (OSError, KeyError, TypeError, ValueError, UnicodeDecodeError, IndexError):
            return {
                "schema_version": 1,
                "status": "invalid_snapshot",
                "reason_code": "snapshot_rows_not_decodable",
                "document": f"document_{index:02d}",
                "scores": None,
            }
        archived_doc = archived_chunks.documents.get(corpus_doc.id)
        if archived_doc is None:
            archived_markdown_sha = None
        else:
            archived_markdown_sha = _sha256(archived_doc.markdown.encode("utf-8"))
        current_markdown_sha = _sha256(current_reading.markdown.encode("utf-8"))
        source_comparison.append(
            {
                "document": f"document_{index:02d}",
                "archived_markdown_sha256": archived_markdown_sha,
                "current_markdown_sha256": current_markdown_sha,
                "matches": archived_markdown_sha == current_markdown_sha,
            }
        )
    if not all(row["matches"] is True for row in source_comparison):
        return {
            "schema_version": 1,
            "status": "incompatible_sources",
            "reason_code": "normalized_markdown_fingerprint_drift",
            "inputs": {
                "dataset": dataset_fingerprint,
                "documents": source_comparison,
            },
            "scores": None,
        }

    archived_scored = ce.score_strategy(
        dataset, archived_chunks, archived_retrieved, archived_truncated
    )
    default_target = chunking_module.PARENT_TARGET_CHARS
    default_stages = _rebuild_stages(dataset, runs_dir, default_target, token_budget, top_n)
    control_stages = _rebuild_stages(
        dataset, runs_dir, control_parent_target_chars, token_budget, top_n
    )
    archive_cases = _project_cases(
        dataset, archived_chunks, archived_retrieved, archived_truncated, archived_scored
    )
    default_cases = _project_cases(dataset, *default_stages)
    control_cases = _project_cases(dataset, *control_stages)
    old_score_quality = {
        "metrics": {
            key: value
            for key, value in cast(dict[str, object], archived_score_payload["metrics"]).items()
            if key not in {"p50_ms", "p95_ms"}
        },
        "answer_questions": [
            {key: value for key, value in row.items() if key != "latency_ms"}
            for row in cast(list[dict[str, object]], archived_score_payload["answer_questions"])
        ],
        "abstain_questions": [
            {key: value for key, value in row.items() if key != "latency_ms"}
            for row in cast(list[dict[str, object]], archived_score_payload["abstain_questions"])
        ],
    }
    archive_replay_matches = _score_projection(archived_scored) == old_score_quality

    archived_fingerprints = {
        "chunks": _file_fingerprint(archive_chunks_path, "archive_chunks")["sha256"],
        "retrieved": _value_fingerprint(_retrieved_projection(archived_retrieved)),
        "truncated": _file_fingerprint(archive_truncated_path, "archive_truncated")["sha256"],
        "scored_quality": _value_fingerprint(_score_projection(archived_scored)),
    }

    def summarize_variant(
        label: str,
        target: int,
        stages: tuple[
            ce.ChunksArtifact, ce.RetrievedArtifact, ce.TruncatedArtifact, ce.ScoredArtifact
        ],
        cases: dict[str, dict[str, object]],
    ) -> dict[str, object]:
        stage_fps = stage_fingerprints(stages)
        case_rows = []
        for question in dataset.questions:
            if question.expected.outcome != "answer":
                continue
            old_case = archive_cases[question.id]
            new_case = cases[question.id]
            case_rows.append(
                {
                    "question_id": question.id,
                    "historical": _small_case_summary(old_case),
                    "candidate": _small_case_summary(new_case),
                    **compare_case_projection(old_case, new_case),
                }
            )
        return {
            "label": label,
            "parent_target_chars": target,
            "chunk_count": stages[0].stats["chunk_count"],
            "parent_count": stages[0].stats["parent_count"],
            "quality_metrics": _quality_metrics(stages[3]),
            "stage_fingerprints": stage_fps,
            "same_as_archive": {
                key: stage_fps[key] == archived_fingerprints[key] for key in archived_fingerprints
            },
            "first_changed_stage": next(
                (
                    key
                    for key in ("chunks", "retrieved", "truncated", "scored_quality")
                    if stage_fps[key] != archived_fingerprints[key]
                ),
                None,
            ),
            "cases": case_rows,
        }

    snapshots = [
        _file_fingerprint(path, f"snapshot_{index:02d}")
        for index, path in enumerate(snapshot_paths, start=1)
    ]
    archive_stage_fingerprints = {
        key: _file_fingerprint(path, f"archive_{key}")
        for key, path in zip(
            ("chunks", "retrieved", "truncated", "scored"), expected_archive, strict=True
        )
    }
    archive_file_fingerprints = {
        "summary": _file_fingerprint(archive_summary_path, "archive_summary"),
        **archive_stage_fingerprints,
    }
    control_stage_fingerprints = stage_fingerprints(control_stages)
    control_replay_matches = {
        key: control_stage_fingerprints[key] == archived_fingerprints[key]
        for key in archived_fingerprints
    }
    if not archive_replay_matches:
        return {
            "schema_version": 1,
            "status": "incompatible_scorer",
            "reason_code": "archived_stage_score_drift",
            "inputs": {"dataset": dataset_fingerprint, "documents": source_comparison},
            "scores": None,
        }
    if not all(control_replay_matches.values()):
        return {
            "schema_version": 1,
            "status": "incompatible_replay",
            "reason_code": "historical_parameter_control_did_not_replay_archive",
            "inputs": {
                "dataset": dataset_fingerprint,
                "documents": source_comparison,
                "archive": archive_file_fingerprints,
            },
            "control_stage_fingerprints": control_stage_fingerprints,
            "control_matches_archive": control_replay_matches,
            "scores": None,
        }
    default_summary = summarize_variant(
        "current_default", default_target, default_stages, default_cases
    )
    control_summary = summarize_variant(
        "historical_parameter_control",
        control_parent_target_chars,
        control_stages,
        control_cases,
    )
    stable_case_ids = [
        question_id
        for question_id, old_case in archive_cases.items()
        if old_case["satisfied"] is True and default_cases[question_id]["satisfied"] is True
    ]
    changed_case_ids = [
        question_id
        for question_id, old_case in archive_cases.items()
        if old_case["satisfied"] != default_cases[question_id]["satisfied"]
    ]
    q07 = next(
        question
        for question in dataset.questions
        if question.id == TRACE_QUESTION_ID and question.expected.outcome == "answer"
    )
    archive_retrieval_by_id = {item.question_id: item for item in archived_retrieved.questions}
    archive_truncated_by_id = {item.question_id: item for item in archived_truncated.questions}
    default_retrieval_by_id = {item.question_id: item for item in default_stages[1].questions}
    default_truncated_by_id = {item.question_id: item for item in default_stages[2].questions}
    q07_causal_trace = {
        "question_id": q07.id,
        "historical_parameter_control_matches_archive": (
            control_stages[0].stats["parent_count"] == archived_chunks.stats["parent_count"]
            and stage_fingerprints(control_stages)["chunks"] == archived_fingerprints["chunks"]
        ),
        "historical": _evidence_context_details(
            q07,
            dataset,
            archived_chunks,
            archive_retrieval_by_id[q07.id],
            archive_truncated_by_id[q07.id],
        ),
        "current_default": _evidence_context_details(
            q07,
            dataset,
            default_stages[0],
            default_retrieval_by_id[q07.id],
            default_truncated_by_id[q07.id],
        ),
        "interpretation": interpret_case_change(
            archive_cases[q07.id],
            default_cases[q07.id],
        ),
    }

    return {
        "schema_version": 1,
        "status": "completed",
        "inputs": {
            "dataset": dataset_fingerprint,
            "snapshots": snapshots,
            "source_documents": source_comparison,
            "archive": archive_file_fingerprints,
            "execution_files": _execution_fingerprints(),
            "git_head": _git_head(),
            "python": platform.python_version(),
            "python_hash_seed": _python_hash_seed(),
            "historical_parameter_change_commit": HISTORICAL_PARAMETER_CHANGE_COMMIT,
        },
        "protocol": {
            "strategy": "D",
            "answer_question_count": sum(q.expected.outcome == "answer" for q in dataset.questions),
            "abstain_question_count": sum(
                q.expected.outcome == "abstain" for q in dataset.questions
            ),
            "token_budget": token_budget,
            "top_n": top_n,
            "budget_unit": "estimated_tokens",
            "parent_target_unit": "characters",
            "parent_target_is_token_budget": False,
        },
        "negative_control": {
            "name": "archive_stage_replay_with_current_scorer",
            "quality_matches_archived_score": archive_replay_matches,
            "historical_parameter_control_matches_all_archive_stages": all(
                control_replay_matches.values()
            ),
            "latency_metrics_compared": False,
            "purpose": "检验评分逻辑是否导致旧 2/9 与新重建结果不同",
        },
        "stable_satisfied_case_ids": stable_case_ids,
        "satisfied_status_changed_case_ids": changed_case_ids,
        "q07_causal_trace": q07_causal_trace,
        "variants": [default_summary, control_summary],
        "scope_note": "10 题含 9 道 answer 与 1 道 abstain；逐题结果只证明本套件的对应差异，不外推为通用策略结论。",
    }


def build_arg_parser() -> argparse.ArgumentParser:
    """解析挑战归档、快照和历史父块字符目标的命令行参数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ce.DEFAULT_DATASET)
    parser.add_argument("--runs-dir", type=Path, default=ce.DEFAULT_RUNS_DIR)
    parser.add_argument("--archive-dir", type=Path, default=ce.DEFAULT_OUT_DIR / "D")
    parser.add_argument(
        "--control-parent-target-chars", type=int, default=HISTORICAL_PARENT_TARGET_CHARS
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """运行挑战并仅向 stdout 输出脱敏结构化结果。"""
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    try:
        report = run_challenge(
            dataset_path=args.dataset,
            runs_dir=args.runs_dir,
            archive_dir=args.archive_dir,
            control_parent_target_chars=args.control_parent_target_chars,
        )
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        AttributeError,
        RecursionError,
    ):
        report = {
            "schema_version": 1,
            "status": "invalid_input",
            "reason_code": "input_validation_failed",
            "scores": None,
        }
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 2 if report["status"] != "completed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
