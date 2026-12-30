"""Local-only QASPER paragraph evidence retrieval comparison.

Raw source data stays in the user's external cache. The checked-in snapshot stores only
paper-scoped paragraph ordinals, rankings, counts, hashes, and aggregate metrics.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import io
import json
import math
import os
import random
import re
import secrets
import sys
import tarfile
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_PATH = ROOT / "eval" / "datasets" / "qasper-evidence.v1.protocol.json"
SNAPSHOT_PATH = ROOT / "eval" / "baselines" / "qasper-evidence.v1.json.gz"
CACHE_DIR = Path.home() / ".local/share/folio/evals/qasper"
PROTOCOL_SHA = "2fd5c86af68c0388027d02e17e47db8e0adf2356b9d7bb088257e5756b5e1321"
SNAPSHOT_SHA = "a79c6ebb2f47ac393fbaae142e3f980a29965fe3037fb1206036785c3d84f6f3"

sys.path[:0] = [str(ROOT / "eval"), str(ROOT / "backend" / "src")]
import case_ledger  # noqa: E402

_BM25_PATH = ROOT / "backend" / "src" / "quill_agent" / "retrieval" / "bm25.py"
_BM25_SPEC = importlib.util.spec_from_file_location("_folio_qasper_bm25", _BM25_PATH)
if _BM25_SPEC is None or _BM25_SPEC.loader is None:
    raise RuntimeError("cannot load production BM25 module")
_BM25_MODULE = importlib.util.module_from_spec(_BM25_SPEC)
_BM25_SPEC.loader.exec_module(_BM25_MODULE)
_build_postings = _BM25_MODULE._build_postings
_rank = _BM25_MODULE._rank
tokenize_bilingual = _BM25_MODULE.tokenize_bilingual


def normalize_evidence(text: str) -> str:
    """Normalize only Unicode compatibility forms and whitespace for exact mapping."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def align_annotations(
    paragraphs: Sequence[str], annotations: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Map QASPER annotations to unique paragraph ordinals and expose disjoint coverage."""
    normalized: dict[str, list[int]] = defaultdict(list)
    for ordinal, paragraph in enumerate(paragraphs):
        key = normalize_evidence(paragraph)
        if key:
            normalized[key].append(ordinal)

    reference_ids: list[list[int]] = []
    text_count = unique_count = float_count = unmapped_count = ambiguous_count = 0
    unanswerable_count = empty_count = 0
    has_ambiguous = False
    has_unmapped = False
    has_float = False
    annotation_kinds: set[str] = set()

    for annotation in annotations:
        raw_evidence = annotation.get("evidence", [])
        evidence_items = raw_evidence if isinstance(raw_evidence, list) else []
        mapped: set[int] = set()
        saw_text = saw_float = False
        for raw_item in evidence_items:
            if not isinstance(raw_item, str) or not raw_item.strip():
                continue
            item = normalize_evidence(raw_item)
            if item.startswith("FLOAT SELECTED"):
                float_count += 1
                saw_float = has_float = True
                continue
            text_count += 1
            saw_text = True
            matches = normalized.get(item, [])
            if len(matches) == 1:
                mapped.add(matches[0])
                unique_count += 1
            elif len(matches) == 0:
                unmapped_count += 1
                has_unmapped = True
            else:
                ambiguous_count += 1
                has_ambiguous = True
        if bool(annotation.get("unanswerable", False)):
            unanswerable_count += 1
            annotation_kinds.add("unanswerable")
        elif not saw_text and not saw_float:
            empty_count += 1
            annotation_kinds.add("empty")
        elif saw_text:
            annotation_kinds.add("text")
        elif saw_float:
            annotation_kinds.add("float")
        if mapped:
            reference_ids.append(sorted(mapped))

    if reference_ids:
        category = "eligible_text"
    elif has_ambiguous:
        category = "ambiguous_only"
    elif has_unmapped:
        category = "unmapped_only"
    elif has_float:
        category = "float_only"
    else:
        category = "unanswerable_or_empty"

    return {
        "category": category,
        "reference_paragraph_ids": reference_ids,
        "mixed_annotations": len(annotation_kinds) > 1,
        "counts": {
            "text_evidence": text_count,
            "unique_text_evidence": unique_count,
            "float_evidence": float_count,
            "unmapped_text_evidence": unmapped_count,
            "ambiguous_text_evidence": ambiguous_count,
            "unanswerable_annotations": unanswerable_count,
            "empty_annotations": empty_count,
        },
    }


def score_ranked_paragraphs(
    ranked_ids: Sequence[int], reference_ids: Sequence[Sequence[int]], *, top_k: int = 5
) -> dict[str, float | bool]:
    """Score an ordered paragraph list against separate annotation reference sets."""
    if top_k <= 0:
        raise ValueError("top_k must be positive")
    top = list(dict.fromkeys(ranked_ids))[:top_k]
    references = [set(ref) for ref in reference_ids if ref]
    if not references:
        return {
            "best_reference_recall": 0.0,
            "best_reference_f1": 0.0,
            "best_reference_mrr": 0.0,
            "hit_at_1": False,
            "union_hit": False,
            "union_recall": 0.0,
        }
    best_recall = best_f1 = best_mrr = 0.0
    union = set().union(*references)
    for reference in references:
        hits = set(top) & reference
        recall = len(hits) / len(reference)
        precision = len(hits) / len(top) if top else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        ranks = [index + 1 for index, paragraph_id in enumerate(top) if paragraph_id in reference]
        reciprocal_rank = 1.0 / min(ranks) if ranks else 0.0
        best_recall = max(best_recall, recall)
        best_f1 = max(best_f1, f1)
        best_mrr = max(best_mrr, reciprocal_rank)
    union_hits = set(top) & union
    return {
        "best_reference_recall": best_recall,
        "best_reference_f1": best_f1,
        "best_reference_mrr": best_mrr,
        "hit_at_1": bool(top and top[0] in union),
        "union_hit": bool(union_hits),
        "union_recall": len(union_hits) / len(union),
    }


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _protocol() -> dict[str, Any]:
    raw = PROTOCOL_PATH.read_bytes()
    if _sha256(raw) != PROTOCOL_SHA:
        raise ValueError("QASPER protocol hash mismatch")
    return json.loads(raw)


def _load_locked_source(cache_dir: Path) -> tuple[dict[str, Any], str]:
    """Read only the pinned dev member from the verified official archive."""
    protocol = _protocol()
    archive_path = cache_dir / "qasper-train-dev-v0.3.tgz"
    if not archive_path.is_file():
        raise FileNotFoundError("missing official QASPER archive")
    archive_bytes = archive_path.read_bytes()
    if _sha256(archive_bytes) != protocol["source"]["archive_sha256"]:
        raise ValueError("official QASPER archive SHA-256 mismatch")
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        member = archive.extractfile(protocol["source"]["selected_member"])
        if member is None:
            raise ValueError("pinned QASPER dev member is missing")
        raw = member.read()
    data_sha = _sha256(raw)
    if data_sha != protocol["source"]["selected_member_sha256"]:
        raise ValueError("official QASPER dev member SHA-256 mismatch")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("QASPER dev JSON must be a paper keyed object")
    return parsed, data_sha


def _flatten_paragraphs(paper: Mapping[str, Any]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    sections = paper.get("full_text", [])
    if not isinstance(sections, list):
        return result
    for section in sections:
        if not isinstance(section, dict):
            continue
        name = section.get("section_name")
        section_name = name if isinstance(name, str) else ""
        paragraphs = section.get("paragraphs", [])
        if not isinstance(paragraphs, list):
            continue
        for paragraph in paragraphs:
            if isinstance(paragraph, str) and paragraph.strip():
                result.append((paragraph, section_name))
    return result


def _answer_annotations(question: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_answers = question.get("answers", [])
    if not isinstance(raw_answers, list):
        return []
    annotations: list[dict[str, Any]] = []
    for item in raw_answers:
        if not isinstance(item, dict):
            continue
        answer = item.get("answer")
        if isinstance(answer, dict):
            annotations.append(answer)
    return annotations


def rank_paper_questions(
    paper_id: str,
    paragraphs: Sequence[tuple[str, str]],
    questions: Sequence[Mapping[str, Any]],
    *,
    with_section: bool,
) -> tuple[dict[str, list[int]], int, float, dict[str, dict[str, Any]]]:
    """Build one paper-local production BM25 index and rank only that paper's questions."""
    documents = [
        (f"{ordinal:08d}", f"{section}\n{body}" if with_section and section else body)
        for ordinal, (body, section) in enumerate(paragraphs)
    ]
    term_count = sum(len(tokenize_bilingual(text)) for _, text in documents)
    postings = _build_postings(documents)
    rankings: dict[str, list[int]] = {}
    elapsed_by_task: dict[str, dict[str, Any]] = {}
    elapsed_total = 0.0
    paper_tag = f"p-{_sha256(paper_id.encode('utf-8'))[:12]}"
    for index, question in enumerate(questions, 1):
        qid = question.get("question_id")
        raw_qid = qid if isinstance(qid, str) else ""
        task_id = f"q-{_sha256(f'{paper_id}\0{raw_qid}\0{index}'.encode())[:16]}"
        query = question.get("question")
        query_text = query if isinstance(query, str) else ""
        t0 = time.perf_counter()
        ranked = _rank(
            documents,
            Counter(tokenize_bilingual(query_text)),
            postings,
            5,
            (1.5, 0.75),
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        elapsed_total += latency_ms
        ranking = [int(doc_id) for doc_id, _ in ranked]
        rankings[task_id] = ranking
        elapsed_by_task[task_id] = {"paper_group_id": paper_tag, "latency_ms": latency_ms}
    return rankings, term_count, elapsed_total, elapsed_by_task


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * pct / 100.0
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _cluster_bootstrap(
    cases: Sequence[Mapping[str, Any]], metric: str, *, seed: int, samples: int
) -> list[float]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for case in cases:
        if case["coverage_category"] != "eligible_text":
            continue
        grouped[str(case["paper_group_id"])].append(
            float(case["scores"]["section_context"][metric]) - float(case["scores"]["body"][metric])
        )
    cluster_values = list(grouped.values())
    if not cluster_values:
        return []
    rng = random.Random(seed)
    results: list[float] = []
    for _ in range(samples):
        total = count = 0
        for _ in cluster_values:
            cluster = cluster_values[rng.randrange(len(cluster_values))]
            total += sum(cluster)
            count += len(cluster)
        results.append(total / count if count else 0.0)
    return results


def _aggregate(cases: Sequence[Mapping[str, Any]], arm: str) -> dict[str, float | int]:
    eligible = [case for case in cases if case["coverage_category"] == "eligible_text"]
    if not eligible:
        return {
            "eligible_questions": 0,
            "recall_at_5": 0.0,
            "hit_at_1": 0.0,
            "mrr_at_5": 0.0,
            "f1_at_5": 0.0,
            "union_hit_at_5": 0.0,
            "union_recall_at_5": 0.0,
        }
    return {
        "eligible_questions": len(eligible),
        "recall_at_5": _mean([float(c["scores"][arm]["best_reference_recall"]) for c in eligible]),
        "hit_at_1": _mean([float(c["scores"][arm]["hit_at_1"]) for c in eligible]),
        "mrr_at_5": _mean([float(c["scores"][arm]["best_reference_mrr"]) for c in eligible]),
        "f1_at_5": _mean([float(c["scores"][arm]["best_reference_f1"]) for c in eligible]),
        "union_hit_at_5": _mean([float(c["scores"][arm]["union_hit"]) for c in eligible]),
        "union_recall_at_5": _mean([float(c["scores"][arm]["union_recall"]) for c in eligible]),
    }


def _classify_delta(delta: float, lower: float, hit_delta: float) -> str:
    if delta >= 0.02 and lower > 0 and hit_delta >= -0.01:
        return "better"
    if delta <= -0.02 or hit_delta <= -0.02:
        return "degraded"
    if abs(delta) < 0.02 and lower <= 0 and hit_delta > -0.02:
        return "practically_tied"
    return "inconclusive"


def _make_ledger(cases: Sequence[Mapping[str, Any]], arm: str, dataset_sha: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for case in cases:
        base: dict[str, Any] = {
            "task_id": case["task_id"],
            "attempt": 1,
            "paper_group_id": case["paper_group_id"],
        }
        if case["coverage_category"] != "eligible_text":
            base["status"] = "skipped"
            base["ticket"] = "qasp-" + str(case["coverage_category"]).replace("_only", "")[:30]
        else:
            base["latency_ms"] = round(float(case["latency_ms"][arm]), 4)
            recall = float(case["scores"][arm]["best_reference_recall"])
            if recall >= 1.0:
                base["status"] = "passed"
            else:
                base["status"] = "failed"
                base["ticket"] = "qasp-zero" if recall == 0 else "qasp-partial"
                base["failure"] = {
                    "earliest_stage": "retrieval",
                    "evidence_sha256": case["evidence_sha256"],
                    "unknown_items": [],
                }
        rows.append(base)
    report = case_ledger.build_ledger(
        {
            "dataset": "qasper-dev-v0.3",
            "dataset_sha256": dataset_sha,
            "scope": "dev",
            "comparability_key": "qasper-evidence-v1-dev1005-bm25-top5",
            "unit": "trial",
            "environment": "offline",
            "source": "local_execution",
            "version": "quill-bm25-v1",
            "variant": arm,
            "run_id": "qasp-" + ("body-v1" if arm == "body" else "section-v1"),
        },
        rows,
        total_trials=len(cases),
    )
    case_ledger.validate_ledger(report)
    return report


def run_local(cache_dir: Path = CACHE_DIR) -> dict[str, Any]:
    """Execute both locked BM25 variants against the official dev split once."""
    started = time.perf_counter()
    protocol = _protocol()
    data, data_sha = _load_locked_source(cache_dir)
    if len(data) != protocol["selection"]["expected_papers"]:
        raise ValueError("unexpected QASPER dev paper denominator")
    if any(not isinstance(paper, dict) for paper in data.values()):
        raise ValueError("invalid QASPER paper record")

    cases: list[dict[str, Any]] = []
    arm_timings = {"body": 0.0, "section_context": 0.0}
    index_terms = {"body": 0, "section_context": 0}
    index_builds = 0
    question_ids: set[tuple[str, str]] = set()
    for paper_key, paper in sorted(data.items(), key=lambda item: str(item[0])):
        paper_id_value = paper.get("id", paper_key)
        paper_id = paper_id_value if isinstance(paper_id_value, str) else str(paper_key)
        paragraphs = _flatten_paragraphs(paper)
        raw_questions = paper.get("qas", [])
        if not isinstance(raw_questions, list):
            raise ValueError("invalid QASPER questions field")
        questions = [q for q in raw_questions if isinstance(q, dict)]
        arm_results: dict[str, tuple[dict[str, list[int]], dict[str, dict[str, Any]]]] = {}
        for arm, with_section in (("body", False), ("section_context", True)):
            rankings, terms, elapsed, task_meta = rank_paper_questions(
                paper_id, paragraphs, questions, with_section=with_section
            )
            arm_results[arm] = (rankings, task_meta)
            arm_timings[arm] += elapsed
            index_terms[arm] += terms
            index_builds += 1
        paper_group_id = f"p-{_sha256(paper_id.encode('utf-8'))[:12]}"
        for q_index, question in enumerate(questions, 1):
            qid_value = question.get("question_id")
            qid = qid_value if isinstance(qid_value, str) else ""
            qid_key = (paper_id, qid)
            if not qid or qid_key in question_ids:
                raise ValueError("missing or duplicate QASPER question id")
            question_ids.add(qid_key)
            task_id = f"q-{_sha256(f'{paper_id}\0{qid}\0{q_index}'.encode())[:16]}"
            annotations = _answer_annotations(question)
            aligned = align_annotations([body for body, _ in paragraphs], annotations)
            rankings = {arm: arm_results[arm][0][task_id] for arm in arm_results}
            scores: dict[str, dict[str, float | bool]] = {}
            if aligned["category"] == "eligible_text":
                for arm in ("body", "section_context"):
                    scores[arm] = score_ranked_paragraphs(
                        rankings[arm], aligned["reference_paragraph_ids"], top_k=5
                    )
            annotation_digest = json.dumps(
                {"question_id": qid, "annotations": annotations, "rankings": rankings},
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            task_meta = arm_results["body"][1][task_id]
            cases.append(
                {
                    "task_id": task_id,
                    "paper_group_id": paper_group_id,
                    "coverage_category": aligned["category"],
                    "mixed_annotations": bool(aligned["mixed_annotations"]),
                    "alignment_counts": aligned["counts"],
                    "annotation_count": len(annotations),
                    "reference_paragraph_ids": aligned["reference_paragraph_ids"],
                    "ranked_paragraph_ids": rankings,
                    "scores": scores,
                    "latency_ms": {
                        "body": arm_results["body"][1][task_id]["latency_ms"],
                        "section_context": arm_results["section_context"][1][task_id]["latency_ms"],
                    },
                    "evidence_sha256": _sha256(annotation_digest),
                }
            )
        if time.perf_counter() - started > 15 * 60:
            raise TimeoutError("QASPER run exceeded registered 15-minute cap")

    expected_questions = protocol["selection"]["expected_unique_questions"]
    if len(cases) != expected_questions or len(question_ids) != expected_questions:
        raise ValueError("unexpected QASPER dev question denominator")
    coverage_counts = Counter(case["coverage_category"] for case in cases)
    if sum(coverage_counts.values()) != expected_questions:
        raise ValueError("QASPER coverage partition does not conserve denominator")
    if any(
        case["coverage_category"] == "eligible_text" and not case["reference_paragraph_ids"]
        for case in cases
    ):
        raise ValueError("eligible QASPER case has no mapped text reference")

    body = _aggregate(cases, "body")
    section = _aggregate(cases, "section_context")
    delta = {
        metric: float(section[metric]) - float(body[metric])
        for metric in ("recall_at_5", "hit_at_1", "mrr_at_5", "f1_at_5")
    }
    bootstrap = _cluster_bootstrap(cases, "best_reference_recall", seed=330033, samples=10000)
    interval = [_percentile(bootstrap, 2.5), _percentile(bootstrap, 97.5)]
    classification = _classify_delta(delta["recall_at_5"], interval[0], delta["hit_at_1"])
    ledgers = {arm: _make_ledger(cases, arm, data_sha) for arm in ("body", "section_context")}
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    report: dict[str, Any] = {
        "schema": "qasper-evidence.snapshot.v1",
        "intent": "candidate_diagnostic",
        "source": "local_execution",
        "dataset": {
            "name": "QASPER",
            "version": "0.3.0",
            "split": "dev",
            "license": "CC BY 4.0",
            "papers": len(data),
            "questions": len(cases),
            "dataset_sha256": data_sha,
            "protocol_sha256": PROTOCOL_SHA,
            "huggingface_commit": protocol["source"]["huggingface_commit"],
            "archive_sha256": protocol["source"]["archive_sha256"],
        },
        "coverage": {
            "all_dev_questions": len(cases),
            "partition": {
                key: coverage_counts.get(key, 0)
                for key in (
                    "eligible_text",
                    "ambiguous_only",
                    "unmapped_only",
                    "float_only",
                    "unanswerable_or_empty",
                )
            },
            "questions_with_any_textual_evidence": sum(
                1 for case in cases if case["alignment_counts"]["text_evidence"] > 0
            ),
            "eligible_retrieval_denominator": coverage_counts.get("eligible_text", 0),
            "mixed_annotation_questions": sum(1 for case in cases if case["mixed_annotations"]),
            "annotation_counts": {
                key: sum(int(case["alignment_counts"][key]) for case in cases)
                for key in (
                    "text_evidence",
                    "unique_text_evidence",
                    "float_evidence",
                    "unmapped_text_evidence",
                    "ambiguous_text_evidence",
                    "unanswerable_annotations",
                    "empty_annotations",
                )
            },
        },
        "budget": {
            "retrieval_calls": len(cases) * 2,
            "retrieval_calls_per_arm": len(cases),
            "paper_local_index_builds": index_builds,
            "top_k": 5,
            "bm25_k1": 1.5,
            "bm25_b": 0.75,
            "vector_rerank_generation_calls": 0,
            "external_model_calls": 0,
            "indexed_terms": index_terms,
            "retrieval_latency_ms_by_arm": arm_timings,
            "elapsed_wall_ms": elapsed_ms,
        },
        "metrics": {
            "body": body,
            "section_context": section,
            "section_minus_body": delta,
            "primary_recall_at_5_cluster_bootstrap_95pct": interval,
            "bootstrap": {"samples": 10000, "seed": 330033, "cluster": "paper_group_id"},
            "classification": classification,
            "interpretation": "QASPER dev local lexical evidence retrieval only; best-reference is optimistic across annotators. Not answer/model/deployment performance.",
        },
        "cases": cases,
        "case_ledgers": ledgers,
        "supplementary_overlap_audit": {
            "eval_industry_96_exact_id_title_doi_persistent_alias_matches": 0,
            "evidence_v4_plos_24_title_doi_known_preprint_alias_matches": 0,
            "method": "metadata-only exact normalized title and available identifier/alias checks; no question content inspected; no cases removed",
            "citation_graph": "not available",
        },
    }
    validate_snapshot(report, verify_ledger=True)
    return report


def _check_shape(value: object, template: object) -> None:
    """Only numeric measurements may vary within the pinned summary and score schema."""
    if type(value) is not type(template):
        raise ValueError("invalid QASPER field type")
    if isinstance(value, dict) and isinstance(template, dict):
        if value.keys() != template.keys():
            raise ValueError("unexpected or missing QASPER field")
        for key, item in value.items():
            _check_shape(item, template[key])
    elif isinstance(value, list) and isinstance(template, list):
        for item, expected in zip(value, template, strict=True):
            _check_shape(item, expected)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("nonfinite QASPER measurement")
    elif isinstance(value, str) and value != template:
        raise ValueError("unexpected QASPER text")


def _check_case(case: dict[str, Any], original: dict[str, Any]) -> None:
    if not isinstance(case, dict) or case.keys() != original.keys():
        raise ValueError("missing field or raw QASPER text field in sanitized snapshot")
    changing = {"scores", "latency_ms", "ranked_paragraph_ids", "evidence_sha256"}
    for key in original.keys() - changing:
        if case[key] != original[key]:
            raise ValueError("QASPER locked case mismatch")
    _check_shape(case["scores"], original["scores"])
    _check_shape(case["latency_ms"], original["latency_ms"])
    digest = case["evidence_sha256"]
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("invalid QASPER evidence digest")
    rankings = case["ranked_paragraph_ids"]
    if not isinstance(rankings, dict) or rankings.keys() != original["ranked_paragraph_ids"].keys():
        raise ValueError("invalid QASPER ranking arms")
    for ids in rankings.values():
        if (
            not isinstance(ids, list)
            or len(ids) > 5
            or any(type(i) is not int or i < 0 for i in ids)
        ):
            raise ValueError("invalid QASPER paragraph ordinals")


def _validate_fields(snapshot: Mapping[str, Any]) -> None:
    """Use the immutable v1 artifact as the field allowlist, without pinning new scores."""
    frozen = load_snapshot(SNAPSHOT_PATH)
    if "execution_attempts" not in snapshot:
        frozen.pop("execution_attempts")
    elif snapshot["execution_attempts"] != frozen["execution_attempts"]:
        raise ValueError("unverified QASPER execution history")
    if snapshot.keys() != frozen.keys():
        raise ValueError("unexpected or missing QASPER snapshot field")
    for key in frozen.keys() - {"cases", "case_ledgers", "metrics", "budget"}:
        if snapshot[key] != frozen[key]:
            raise ValueError("QASPER locked metadata mismatch")
    metrics = snapshot["metrics"]
    if not isinstance(metrics, dict) or metrics.get("classification") not in (
        "better",
        "degraded",
        "practically_tied",
        "inconclusive",
    ):
        raise ValueError("invalid QASPER classification")
    frozen["metrics"]["classification"] = metrics["classification"]
    _check_shape(metrics, frozen["metrics"])
    _check_shape(snapshot["budget"], frozen["budget"])
    cases = snapshot["cases"]
    if not isinstance(cases, list):
        raise ValueError("invalid QASPER cases")
    for case, original in zip(cases, frozen["cases"], strict=True):
        _check_case(case, original)
    expected = {
        arm: _make_ledger(cases, arm, frozen["dataset"]["dataset_sha256"])
        for arm in ("body", "section_context")
    }
    if snapshot["case_ledgers"] != expected:
        raise ValueError("QASPER ledger mismatch")


def validate_snapshot(snapshot: Mapping[str, Any], *, verify_ledger: bool = False) -> None:
    """Verify the sanitized snapshot's source lock, coverage, scores, and ledgers."""
    if snapshot.get("schema") != "qasper-evidence.snapshot.v1":
        raise ValueError("unsupported QASPER snapshot schema")
    protocol = _protocol()
    if snapshot.get("dataset", {}).get("protocol_sha256") != PROTOCOL_SHA:
        raise ValueError("QASPER protocol hash mismatch")
    if (
        snapshot.get("dataset", {}).get("dataset_sha256")
        != protocol["source"]["selected_member_sha256"]
    ):
        raise ValueError("QASPER dataset hash mismatch")
    if snapshot.get("source") != "local_execution":
        raise ValueError("QASPER snapshot must retain its original execution source")
    _validate_fields(snapshot)
    cases = snapshot.get("cases")
    if (
        not isinstance(cases, list)
        or len(cases) != protocol["selection"]["expected_unique_questions"]
    ):
        raise ValueError("QASPER snapshot case denominator mismatch")
    coverage = snapshot.get("coverage")
    if not isinstance(coverage, dict):
        raise ValueError("QASPER snapshot coverage missing")
    partition = coverage.get("partition")
    if not isinstance(partition, dict) or sum(partition.values()) != len(cases):
        raise ValueError("QASPER snapshot coverage does not conserve denominator")
    expected_partition = Counter(str(case.get("coverage_category")) for case in cases)
    if any(partition.get(key, 0) != expected_partition.get(key, 0) for key in partition):
        raise ValueError("QASPER snapshot coverage partition mismatch")
    for case in cases:
        category = case.get("coverage_category")
        if category == "eligible_text":
            references = case.get("reference_paragraph_ids")
            if not isinstance(references, list) or not references:
                raise ValueError("eligible QASPER snapshot case has no reference ids")
            for arm in ("body", "section_context"):
                score = score_ranked_paragraphs(
                    case["ranked_paragraph_ids"][arm], references, top_k=5
                )
                stored = case["scores"][arm]
                for key, value in score.items():
                    if abs(float(stored[key]) - float(value)) > 1e-12:
                        raise ValueError("QASPER per-case score mismatch")
    recomputed_body = _aggregate(cases, "body")
    recomputed_section = _aggregate(cases, "section_context")
    stored_metrics = snapshot.get("metrics", {})
    for arm, expected in (("body", recomputed_body), ("section_context", recomputed_section)):
        for key, value in expected.items():
            if abs(float(stored_metrics[arm][key]) - float(value)) > 1e-12:
                raise ValueError("QASPER aggregate metric mismatch")
    recomputed_delta = {
        key: float(recomputed_section[key]) - float(recomputed_body[key])
        for key in ("recall_at_5", "hit_at_1", "mrr_at_5", "f1_at_5")
    }
    for key, value in recomputed_delta.items():
        if abs(float(stored_metrics["section_minus_body"][key]) - value) > 1e-12:
            raise ValueError("QASPER paired delta mismatch")
    bootstrap = _cluster_bootstrap(cases, "best_reference_recall", seed=330033, samples=10000)
    interval = [_percentile(bootstrap, 2.5), _percentile(bootstrap, 97.5)]
    stored_interval = stored_metrics["primary_recall_at_5_cluster_bootstrap_95pct"]
    if any(
        abs(float(actual) - expected) > 1e-12
        for actual, expected in zip(stored_interval, interval, strict=True)
    ):
        raise ValueError("QASPER cluster-bootstrap interval mismatch")
    expected_classification = _classify_delta(
        recomputed_delta["recall_at_5"], interval[0], recomputed_delta["hit_at_1"]
    )
    if stored_metrics["classification"] != expected_classification:
        raise ValueError("QASPER preregistered classification mismatch")
    if verify_ledger:
        for arm in ("body", "section_context"):
            case_ledger.validate_ledger(snapshot["case_ledgers"][arm])


def replay_snapshot(snapshot_path: Path | None = None) -> dict[str, Any]:
    """Recompute and return the compact, sanitized CI view of a frozen run."""
    snapshot = load_snapshot(snapshot_path)
    validate_snapshot(snapshot, verify_ledger=True)
    return {
        "source": "frozen_replay",
        "snapshot_sha256": SNAPSHOT_SHA,
        "dataset": snapshot["dataset"],
        "coverage": snapshot["coverage"],
        "metrics": snapshot["metrics"],
        "budget": snapshot["budget"],
        "recomputed": True,
        "raw_source_required": False,
    }


def load_snapshot(snapshot_path: Path | None = None) -> dict[str, Any]:
    """Verify compressed bytes before decoding any claimed frozen snapshot."""
    raw = (snapshot_path or SNAPSHOT_PATH).read_bytes()
    if _sha256(raw) != SNAPSHOT_SHA:
        raise ValueError("QASPER snapshot hash mismatch")
    return json.loads(gzip.decompress(raw))


def _local_report(path: Path, cache: Path) -> dict[str, Any]:
    """Publish a complete new file in the checked directory, even with concurrent writers."""
    parent = path.parent.resolve(strict=True)
    protected = (ROOT / "eval", cache.resolve(), CACHE_DIR.resolve())
    if (
        path.name in {"", "..", PROTOCOL_PATH.name, SNAPSHOT_PATH.name}
        or any(parent.is_relative_to(directory) for directory in protected)
        or any(part.is_symlink() and part.parent != Path(part.anchor) for part in path.parents)
        or path.is_symlink()
        or path.exists()
    ):
        raise ValueError("unsafe QASPER output")
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        result = run_local(cache)
        if "execution_attempts" in result:
            raise ValueError("new runs cannot inherit archived attempts")
        _validate_fields(result)
        payload = (json.dumps(result, allow_nan=False, separators=(",", ":")) + "\n").encode()
        if path.name.endswith(".gz"):
            payload = gzip.compress(payload, compresslevel=9, mtime=0)
        _publish(directory, path.name, payload)
    finally:
        os.close(directory)
    return {
        "source": "local_execution",
        "snapshot_sha256": _sha256(payload),
        "metrics": result["metrics"],
        "coverage": result["coverage"],
        "budget": result["budget"],
    }


def _publish(directory: int, name: str, payload: bytes) -> None:
    temporary = f".qasper-{secrets.token_hex(16)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        os.unlink(temporary, dir_fd=directory)


def main() -> int:
    """Run the preregistered local comparison or replay its sanitized snapshot."""
    parser = argparse.ArgumentParser(
        prog="qasper_evidence.py", description=__doc__, allow_abbrev=False, exit_on_error=False
    )
    parser.add_argument(
        "--run-local", action="store_true", help="execute the one registered QASPER dev run"
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=CACHE_DIR,
        help="directory containing the locked public archive",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        help="pinned replay input, or a new local output in an existing directory outside eval and cache",
    )
    # argparse's default diagnostics include the untrusted tokens and their values.
    try:
        args, extras = parser.parse_known_args()
    except argparse.ArgumentError:
        parser.error("invalid option syntax, see --help")
    if extras:
        parser.error("unexpected arguments, see --help")
    if args.run_local and args.snapshot is None:
        parser.error("--run-local requires an explicit new --snapshot")
    try:
        if args.run_local:
            report = _local_report(args.snapshot, args.cache_dir)
        else:
            report = replay_snapshot(args.snapshot)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, tarfile.TarError):
        parser.error("QASPER resource, snapshot validation or isolated output failed")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
