"""One-shot, local long-evidence retrieval experiment with a safe result projection."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import resource
import signal
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager, redirect_stdout, suppress
from dataclasses import dataclass
from importlib import import_module
from io import StringIO
from pathlib import Path
from types import FrameType
from typing import Any, Protocol, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval.long_evidence09_protocol import (
    RESULT_FIELDS,
    SAFE_SYSTEM_FIELDS,
    STRATEGY_TIE_ORDER,
    EvidenceSpan,
    PageText,
    RetrievalIndex,
    RetrievalWindow,
    choose_confirmation_strategy,
    encoder_visible_end_offsets,
    evaluate_span,
    make_windows,
    normalize_page_text,
    rank_bundle,
    safe_case_projection,
    select_budgeted_evidence,
    selected_strategy_or_none,
    strategy_arms_for_phase,
)
from eval.long_evidence09_report import (
    _aggregate_scope,
    _case_count_view,
    _dispute_sensitivity,
    _finalize_safe_results,
    _per_paper_diagnostics,
    _scope_systems,
    _shorten_system_window_ids,
)

ROOT = Path(__file__).resolve().parents[1]
REGISTRATION_PATH = ROOT / "eval/datasets/long-evidence09.v2.registration.json"
REGISTRATION_ID = "folio-20261229-long-evidence09-v2"
REVIEW_SHA256 = "a0c3a02f4a371faccf19ce52885867a90bea5e0b1d8d917e99d85e410628f1c1"
REGISTERED_EXTERNAL_ROOT = ".local/share/folio/evals/long-evidence09-v2"


def _configure_numeric_threads() -> None:
    """Constrain numerical libraries only in the explicit run command process."""
    for thread_var in (
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "OMP_NUM_THREADS",
    ):
        os.environ[thread_var] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"


@dataclass(frozen=True)
class LocalIndexInputs:
    """Inputs for a separately scoped, given-source-paper diagnostic index."""

    case: Mapping[str, Any]
    docs: Mapping[str, str]
    windows: Mapping[str, RetrievalWindow]
    vectors: object
    ordered_ids: Sequence[str]
    index_type: Callable[[Mapping[str, str], object], RetrievalIndex]


class EncodedVectorBatch(Protocol):
    """Indexable normalized vectors returned by the local E5 encoder."""

    def __getitem__(self, index: int) -> object:
        """Return one query vector or the requested row from a batch."""
        ...


class TextEncoder(Protocol):
    """Small E5 encode interface used by the runner."""

    def encode(self, texts: list[str], prefix: str) -> EncodedVectorBatch:
        """Encode text with the registered query or passage prefix."""
        ...


@dataclass(frozen=True)
class RunParameters:
    """Resolved and lock-checked paths for exactly one registered phase."""

    split: str
    data_dir: Path
    library_dir: Path
    model_dir: Path
    output_path: Path
    run_root: Path
    registration: Mapping[str, Any]
    lock_results: Mapping[str, bool]
    frozen_dev_selection: Mapping[str, Any] | None
    registration_sha256: str
    started_wall: float
    started_cpu: float


def review_dispute_case_ids(review_path: Path, split: str) -> set[str]:
    """Project only the requested split's case ID and dispute-presence bit in memory."""
    if split not in {"dev", "holdout"}:
        raise ValueError("unsupported review split")
    review = json.loads(review_path.read_text(encoding="utf-8"))
    if not isinstance(review, dict) or review.get("review_id") != "evidence-v4-34":
        raise ValueError("unexpected review freeze")
    items = review.get("items")
    if not isinstance(items, list):
        raise ValueError("review freeze items are missing")
    disputed: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or item.get("split") != split:
            continue
        case_id = item.get("case_id")
        codes = item.get("dispute_codes")
        if not isinstance(case_id, str) or not isinstance(codes, list):
            raise ValueError("invalid review dispute projection")
        if codes:
            disputed.add(case_id)
    return disputed


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reserve_once(path: Path, registration_id: str, split: str) -> None:
    """Atomically consume a phase marker so interruption cannot authorize a rerun."""
    if split not in {"dev", "holdout"}:
        raise ValueError("unsupported one-shot phase")
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "registration_id": registration_id,
        "split": split,
        "consumed": True,
    }
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(record, stream, separators=(",", ":"))
        stream.write("\n")


def verified_dev_selection(
    run_root: Path, registration: Mapping[str, Any], registration_sha256: str
) -> dict[str, Any]:
    """Verify the lock and recompute selection from safe, text-free development rows."""
    paths = registration["paths"]
    dev_result_path = run_root / paths["development_output_relative"]
    lock_path = run_root / paths["development_selection_lock_relative"]
    if not dev_result_path.is_file() or not lock_path.is_file():
        raise ValueError("development result and selection lock are required")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if not isinstance(lock, dict):
        raise ValueError("development selection lock is malformed")
    if lock.get("registration_sha256") != registration_sha256:
        raise ValueError("development selection belongs to a different registration")
    if lock.get("dev_result_sha256") != _sha256(dev_result_path):
        raise ValueError("development result fingerprint does not match its lock")
    result = json.loads(dev_result_path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError("development result is malformed")
    if result.get("registration_sha256") != registration_sha256:
        raise ValueError("development result belongs to a different registration")
    if result.get("run") != {"split": "dev", "status": "complete"}:
        raise ValueError("development result is not a complete development run")
    if result.get("input", {}).get("missing_unknown") != 0:
        raise ValueError("development result contains missing trials")
    cases = result.get("cases")
    expected_cases = int(registration["run_limits"]["development_unique_cases"])
    if not isinstance(cases, list) or len(cases) != expected_cases:
        raise ValueError("development result does not contain the full registered case count")
    recomputed: dict[str, list[int]] = {method: [0, 0, 0, 0] for method in STRATEGY_TIE_ORDER}
    allowed_case_types = {"single_paper", "numeric_condition", "cross_paper", "abstain"}
    for idx, row in enumerate(cases, start=1):
        if not isinstance(row, dict) or set(row) != RESULT_FIELDS:
            raise ValueError("development result contains an unregistered case field")
        if row.get("case_code") != f"D{idx:03d}" or row.get("run_status") != "complete":
            raise ValueError("development result case order or completion state is invalid")
        if row.get("case_type") not in allowed_case_types:
            raise ValueError("development result case type is invalid")
        if row.get("answerability") not in {"answerable", "abstain"}:
            raise ValueError("development result answerability is invalid")
        spans = row.get("evidence_spans")
        systems = row.get("systems")
        if not isinstance(spans, list) or not isinstance(systems, dict):
            raise ValueError("development result case projection is malformed")
        if set(systems) != set(STRATEGY_TIE_ORDER):
            raise ValueError("development result case arms do not match registration")
        answerable = row["answerability"] == "answerable"
        unknown = row.get("unknown_judgment")
        if not isinstance(unknown, bool):
            raise ValueError("development result unknown-judgment flag is malformed")
        for span in spans:
            if (
                not isinstance(span, dict)
                or set(span) != {"paper", "page", "start", "end", "mapping_status"}
                or not isinstance(span.get("paper"), str)
                or re.fullmatch(r"P\d{3}", span["paper"]) is None
                or not all(type(span.get(field)) is int for field in ("page", "start", "end"))
                or span.get("mapping_status") not in {"mapped", "unresolved"}
            ):
                raise ValueError("development result evidence projection is malformed")
        for method in STRATEGY_TIE_ORDER:
            system = systems[method]
            if not isinstance(system, dict) or set(system) - SAFE_SYSTEM_FIELDS:
                raise ValueError("development result system projection is malformed")
            if not answerable:
                required = {
                    "ranked_top5",
                    "delivered_window_ids",
                    "retrieved_window_count",
                    "retrieval_nonempty_diagnostic_only",
                    "relevance_judgment",
                    "budget_tokens",
                    "budget_truncated",
                    "budget_truncated_at",
                }
                if not required <= set(system) or system.get("relevance_judgment") != "not_scored":
                    raise ValueError("development abstain diagnostic is incomplete")
                continue
            required = {
                "complete",
                "span_hits",
                "union_hits",
                "branch_union_hits",
                "span_failure_stages",
                "ranked_top5",
                "delivered_window_ids",
                "budget_tokens",
                "budget_truncated",
                "budget_truncated_at",
                "encoder_span_truncated_count",
            }
            if not required <= set(system):
                raise ValueError("development result system projection is incomplete")
            if not isinstance(system.get("complete"), bool):
                raise ValueError("development result lacks a complete-case judgment")
            hits = system.get("span_hits")
            if (
                not isinstance(hits, list)
                or len(hits) != len(spans)
                or any(not isinstance(hit, bool) for hit in hits)
            ):
                raise ValueError("development result span projection is incomplete")
            if not unknown:
                recomputed[method][0] += int(system["complete"])
                recomputed[method][2] += 1
            for span, hit in zip(spans, hits, strict=True):
                if span["mapping_status"] == "mapped":
                    recomputed[method][1] += int(hit)
                    recomputed[method][3] += 1
    expected_unique = int(registration["run_limits"]["development_unique_cases"])
    if (
        result.get("input", {}).get("unique_cases") != expected_unique
        or result.get("input", {}).get("completed_trials") != expected_unique
    ):
        raise ValueError("development run summary does not match its complete safe projection")
    answerability_counts: dict[str, int] = {}
    for row in cases:
        answerability = row["answerability"]
        answerability_counts[answerability] = answerability_counts.get(answerability, 0) + 1
    expected_unknown = sum(
        row["answerability"] == "answerable" and row["unknown_judgment"] for row in cases
    )
    if (
        result.get("input", {}).get("answerability_counts") != answerability_counts
        or result.get("input", {}).get("unknown_judgment") != expected_unknown
    ):
        raise ValueError("development unknown and answerability counts do not match safe rows")
    method_metrics = result.get("aggregate", {}).get("full_corpus", {}).get("systems", {})
    if set(method_metrics) != set(STRATEGY_TIE_ORDER):
        raise ValueError("development result does not contain all registered selection arms")
    selection_scores: dict[str, tuple[int, int, int, int]] = {}
    for method in STRATEGY_TIE_ORDER:
        metrics = method_metrics[method]
        if not isinstance(metrics, dict):
            raise ValueError("development aggregate metrics are malformed")
        required_counts = ("complete_cases", "complete_spans", "eligible_cases", "eligible_spans")
        if any(type(metrics.get(key)) is not int for key in required_counts):
            raise ValueError("development aggregate counts are malformed")
        selection_scores[method] = (
            int(metrics["complete_cases"]),
            int(metrics["complete_spans"]),
            int(metrics["eligible_cases"]),
            int(metrics["eligible_spans"]),
        )
        if selection_scores[method] != tuple(recomputed[method]):
            raise ValueError("development aggregate does not match its safe case rows")
    expected_lock_metrics = {
        method: {
            "complete_cases": scores[0],
            "complete_spans": scores[1],
            "eligible_cases": scores[2],
            "eligible_spans": scores[3],
        }
        for method, scores in recomputed.items()
    }
    if lock.get("selection_metrics") != expected_lock_metrics:
        raise ValueError("development selection lock metrics do not match its safe rows")
    expected_winner = selected_strategy_or_none("complete", 0, selection_scores)
    if expected_winner is None:
        raise ValueError("development result has no eligible selection denominator")
    expected_strategy, expected_diagnostic = choose_confirmation_strategy(
        expected_winner, selection_scores
    )
    result_selection = result.get("selection", {})
    if (
        result_selection.get("status") != "selected"
        or result_selection.get("development_winner") != expected_winner
        or result_selection.get("confirmation_strategy") != expected_strategy
        or result_selection.get("confirmation_is_challenger_diagnostic") is not expected_diagnostic
    ):
        raise ValueError("development result selection does not match frozen selection rules")
    if (
        lock.get("development_winner") != expected_winner
        or lock.get("confirmation_strategy") != expected_strategy
        or lock.get("confirmation_is_challenger_diagnostic") is not expected_diagnostic
    ):
        raise ValueError("development selection lock does not match its result")
    if lock.get("status") != "selected" or lock.get("run_status") != "complete":
        raise ValueError("development run did not complete with a frozen selection")
    if lock.get("missing_unknown") != 0:
        raise ValueError("development run contains missing trials")
    if (
        lock.get("eligible_cases") != recomputed["bm25"][2]
        or lock.get("eligible_spans") != recomputed["bm25"][3]
    ):
        raise ValueError("development selection denominator does not match its safe case rows")
    if recomputed["bm25"][2] <= 0 or recomputed["bm25"][3] <= 0:
        raise ValueError("development selection has no eligible denominator")
    strategy = lock.get("confirmation_strategy")
    if strategy not in {"rrf_03_07", "e5_dense"}:
        raise ValueError("development did not freeze one confirmation challenger")
    return lock


def _load_registration(path: Path = REGISTRATION_PATH) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("registration_id") != REGISTRATION_ID:
        raise ValueError("unexpected or missing registration")
    return value


def _lock_checks(
    data_dir: Path,
    library_dir: Path,
    model_dir: Path,
    registration: Mapping[str, Any],
    split: str,
) -> dict[str, bool]:
    """Validate frozen identity, review, source and permission seams without reporting details."""
    corpus_api = import_module("eval.evidence_corpus")
    validate_dataset = corpus_api.validate_dataset
    validate_review_freeze = corpus_api.validate_review_freeze

    expected = registration["locks"]
    assets = registration["assets"]
    identity_path = ROOT / "eval/datasets/evidence-v4/identity67-audit.v1.json"
    history_path = ROOT / "eval/datasets/industry.v1.json"
    metadata_path = data_dir / "papers.json"
    if _sha256(metadata_path) != expected["papers_json_sha256"]:
        raise ValueError("source manifest fingerprint mismatch")
    if _sha256(identity_path) != expected["identity67_audit_sha256"]:
        raise ValueError("identity audit fingerprint mismatch")
    if _sha256(history_path) != expected["history_manifest_sha256"]:
        raise ValueError("history manifest fingerprint mismatch")
    review = validate_review_freeze(
        data_dir,
        library_dir,
        data_dir / "review34.json",
        expected_review_sha256=expected["review34_sha256"],
    )
    corpus = validate_dataset(
        data_dir,
        library_dir,
        legacy_manifest_path=ROOT / "eval/datasets/industry.v1.json",
        require_target_size=True,
    )
    manifest = json.loads(metadata_path.read_text(encoding="utf-8"))
    paper_rows = manifest.get("papers") if isinstance(manifest, dict) else None
    expected_pdf_hashes = assets["source_pdf_sha256_by_filename"]
    metadata_pdf_hashes: dict[str, str] = {}
    split_counts: dict[str, int] = {"dev": 0, "holdout": 0}
    if not isinstance(paper_rows, list):
        raise ValueError("paper source metadata is malformed")
    for paper in paper_rows:
        if not isinstance(paper, dict) or not isinstance(paper.get("source_pdf"), dict):
            raise ValueError("paper source metadata is malformed")
        source = paper["source_pdf"]
        filename = source.get("local_filename")
        digest = source.get("sha256")
        paper_split = paper.get("split")
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or not isinstance(digest, str)
            or paper_split not in split_counts
        ):
            raise ValueError("paper source metadata is malformed")
        if filename in metadata_pdf_hashes:
            raise ValueError("paper source filenames are not unique")
        metadata_pdf_hashes[filename] = digest
        split_counts[paper_split] += 1
    pdf_files_match = metadata_pdf_hashes == expected_pdf_hashes and split_counts == {
        "dev": 12,
        "holdout": 12,
    }
    if pdf_files_match:
        pdf_files_match = all(
            _sha256(library_dir / filename) == digest
            for filename, digest in expected_pdf_hashes.items()
        )
    protocol_path = ROOT / "eval/datasets/rag-transfer.v1.json"
    rank_path = ROOT / "eval/rag_rank.py"
    encoder_path = ROOT / "eval/rag_encode.py"
    runner_path = Path(__file__).resolve()
    runner_versions = assets["runner_versions"]
    model_path = model_dir / "model_quantized.onnx"
    tokenizer_path = model_dir / "tokenizer.json"
    registered_retrieval_assets = assets["retrieval_assets_sha256"]
    retrieval_asset_paths = {
        "bm25": ROOT / "backend/src/quill_agent/retrieval/bm25.py",
        "hybrid_rank": ROOT / "backend/src/quill_agent/retrieval/hybrid.py",
        "retrieval_rank": rank_path,
        "encoder": encoder_path,
        "encoder_config": ROOT / "eval/datasets/rag-protocol.v1.json",
        "legacy_protocol": protocol_path,
        "rebuild": ROOT / "eval/rag_transfer_rebuild.py",
    }
    asset_checks = (
        _sha256(protocol_path) == assets["legacy_protocol"]["sha256"],
        _sha256(rank_path) == assets["retrieval_rank_sha256"],
        _sha256(encoder_path) == assets["encoder_script_sha256"],
        _sha256(runner_path) == runner_versions["evidence_runner_sha256"],
        _sha256(ROOT / "eval/long_evidence09_protocol.py")
        == runner_versions["protocol_helpers_sha256"],
        _sha256(ROOT / "eval/long_evidence09_report.py")
        == runner_versions["report_helpers_sha256"],
        _sha256(ROOT / "eval/evidence_corpus.py") == runner_versions["evidence_corpus_sha256"],
        _sha256(ROOT / "eval/identity67.py") == runner_versions["identity67_sha256"],
        _sha256(model_path) == assets["e5_model_sha256"],
        _sha256(tokenizer_path) == assets["e5_tokenizer_sha256"],
        assets.get("e5_dimensions") == 384,
        set(registered_retrieval_assets) == set(retrieval_asset_paths)
        and all(
            _sha256(retrieval_asset_paths[key]) == registered_retrieval_assets[key]
            for key in retrieval_asset_paths
        ),
    )
    identity_output: dict[str, Any] = {}
    captured = StringIO()
    with redirect_stdout(captured):
        identity67_main = import_module("eval.identity67").main
        exit_code = identity67_main([])
    identity_output = json.loads(captured.getvalue())
    source_and_locator = (
        corpus.get("dataset_id") == "evidence-v4"
        and corpus.get("paper_count") == 24
        and corpus.get("case_count") == 48
        and corpus.get("missing_count") == 0
        and corpus.get("history_check") == "recomputed"
    )
    split_papers_verified = pdf_files_match and split_counts.get(split) == 12
    return {
        "review_freeze": review.get("status") == "valid",
        "source_and_locator": source_and_locator,
        "review_is_model_review": review.get("reviewer_kind") == "model",
        "identity_scope_confirmed": identity_output.get("status")
        == "confirmed_within_checked_public_registration_keys",
        "identity_lock_command_succeeded": exit_code == 0,
        "retrieval_assets_match": all(asset_checks),
        "registered_public_pdf_set_match": pdf_files_match,
        "split_source_paper_count": split_papers_verified,
    }


def _load_manifest(data_dir: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    raw = json.loads((data_dir / "papers.json").read_text(encoding="utf-8"))
    papers = raw.get("papers") if isinstance(raw, dict) else None
    if not isinstance(papers, list):
        raise ValueError("paper manifest is not a list")
    by_id: dict[str, dict[str, Any]] = {}
    for paper in papers:
        if not isinstance(paper, dict) or not isinstance(paper.get("paper_group_id"), str):
            raise ValueError("invalid paper metadata")
        by_id[paper["paper_group_id"]] = paper
    return by_id, raw


def _extract_pages(
    paper_ids: Sequence[str], paper_metadata: Mapping[str, Mapping[str, Any]], library_dir: Path
) -> tuple[list[PageText], dict[str, str], dict[str, int]]:
    pymupdf = import_module("pymupdf")

    pages: list[PageText] = []
    text_hashes: dict[str, str] = {}
    page_counts: dict[str, int] = {}
    for paper_id in sorted(set(paper_ids)):
        paper = paper_metadata[paper_id]
        source_pdf = paper["source_pdf"]
        filename = source_pdf["local_filename"]
        path = library_dir / filename
        raw_digest = _sha256(path)
        if raw_digest != source_pdf["sha256"]:
            raise ValueError("source PDF fingerprint mismatch")
        page_texts: list[str] = []
        with pymupdf.open(path) as document:
            page_counts[paper_id] = len(document)
            for page_no, page in enumerate(document, start=1):
                raw_text = page.get_text("text", sort=True)
                if not isinstance(raw_text, str):
                    raise ValueError("PDF text extraction returned a non-text value")
                normalized = normalize_page_text(raw_text)
                pages.append(PageText(paper_id, page_no, normalized))
                page_texts.append(normalized)
        text_hashes[paper_id] = hashlib.sha256(
            "\n\f\n".join(page_texts).encode("utf-8")
        ).hexdigest()
    return pages, text_hashes, page_counts


def _normalize_locator(text: str) -> str:
    value = normalize_page_text(text).casefold()
    mapped: list[str] = []
    index = 0
    hyphens = {"-", "‐", "‑", "‒", "–"}
    while index < len(value):
        char = value[index]
        if char in hyphens and mapped and mapped[-1].isalnum():
            following = index + 1
            while following < len(value) and value[following].isspace():
                following += 1
            if following < len(value) and value[following].isalnum():
                index = following
                continue
        mapped.append(char)
        index += 1
    return "".join(mapped)


def _folded_source_map(text: str) -> tuple[str, list[int], list[int]]:
    folded: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for source_index, source_char in enumerate(text):
        for folded_char in source_char.casefold():
            folded.append(folded_char)
            starts.append(source_index)
            ends.append(source_index + 1)
    kept_chars: list[str] = []
    kept_starts: list[int] = []
    kept_ends: list[int] = []
    index = 0
    hyphens = {"-", "‐", "‑", "‒", "–"}
    while index < len(folded):
        char = folded[index]
        if char in hyphens and kept_chars and kept_chars[-1].isalnum():
            following = index + 1
            while following < len(folded) and folded[following].isspace():
                following += 1
            if following < len(folded) and folded[following].isalnum():
                index = following
                continue
        kept_chars.append(char)
        kept_starts.append(starts[index])
        kept_ends.append(ends[index])
        index += 1
    return "".join(kept_chars), kept_starts, kept_ends


def map_locator_span(
    paper_id: str, page: int, quote: str, page_texts: Mapping[tuple[str, int], str]
) -> EvidenceSpan:
    """Map one short locator quote back to unique normalized PDF page offsets."""
    page_text = page_texts.get((paper_id, page))
    if not page_text:
        return EvidenceSpan(paper_id, page, 0, 0, "unresolved")
    normalized_page, source_starts, source_ends = _folded_source_map(page_text)
    needle = _normalize_locator(quote)
    if not needle:
        return EvidenceSpan(paper_id, page, 0, 0, "unresolved")
    starts: list[int] = []
    offset = 0
    while True:
        found = normalized_page.find(needle, offset)
        if found < 0:
            break
        starts.append(found)
        offset = found + 1
    if len(starts) != 1:
        return EvidenceSpan(paper_id, page, 0, 0, "unresolved")
    folded_start = starts[0]
    folded_end = folded_start + len(needle) - 1
    start = source_starts[folded_start]
    end = source_ends[folded_end]
    return EvidenceSpan(paper_id, page, start, end, "mapped")


def _case_targets(
    case: Mapping[str, Any], page_texts: Mapping[tuple[str, int], str]
) -> list[EvidenceSpan]:
    result: list[EvidenceSpan] = []
    evidence = case.get("evidence")
    if not isinstance(evidence, list):
        raise ValueError("case evidence is malformed")
    seen: set[tuple[str, int, int, int, str]] = set()
    for item in evidence:
        if not isinstance(item, dict):
            raise ValueError("case evidence row is malformed")
        paper_id = item.get("paper_group_id")
        page = item.get("pdf_page")
        quote = item.get("locator_quote")
        if not isinstance(paper_id, str) or not isinstance(page, int) or not isinstance(quote, str):
            raise ValueError("case locator fields are malformed")
        span = map_locator_span(paper_id, page, quote, page_texts)
        marker = (span.paper_id, span.page, span.start, span.end, span.mapping_status)
        if span.mapping_status != "mapped" or marker not in seen:
            seen.add(marker)
            result.append(span)
    return result


@contextmanager
def _hard_time_limits(wall_seconds: int, cpu_seconds: int):
    """Raise in the main thread when either preregistered run budget is exhausted."""
    if not hasattr(signal, "setitimer") or not hasattr(signal, "ITIMER_PROF"):
        raise RuntimeError("this one-shot runner needs POSIX interval timers")
    old_alarm_handler = signal.signal(signal.SIGALRM, _raise_budget_timeout)
    old_cpu_handler = signal.signal(signal.SIGPROF, _raise_budget_timeout)
    old_wall_timer = signal.getitimer(signal.ITIMER_REAL)
    old_cpu_timer = signal.getitimer(signal.ITIMER_PROF)
    signal.setitimer(signal.ITIMER_REAL, wall_seconds)
    signal.setitimer(signal.ITIMER_PROF, cpu_seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, *old_wall_timer)
        signal.setitimer(signal.ITIMER_PROF, *old_cpu_timer)
        signal.signal(signal.SIGALRM, old_alarm_handler)
        signal.signal(signal.SIGPROF, old_cpu_handler)


class _RunBudgetTimeoutError(RuntimeError):
    pass


def _raise_budget_timeout(_signum: int, _frame: FrameType | None) -> None:
    raise _RunBudgetTimeoutError("preregistered wall or CPU budget exhausted")


def _safe_external_root(run_root: Path, *, expected_root: Path | None = None) -> Path:
    if not run_root.is_absolute():
        raise ValueError("run root must be an explicit absolute external path")
    resolved = run_root.resolve()
    allowed = expected_root or Path.home() / REGISTERED_EXTERNAL_ROOT
    if resolved != allowed.resolve():
        raise ValueError("run root must be the single registered external phase directory")
    try:
        resolved.relative_to(ROOT.resolve())
    except ValueError:
        return resolved
    raise ValueError("run root cannot be inside the repository")


def _relative_run_path(run_root: Path, registration: Mapping[str, Any], key: str) -> Path:
    relative = Path(registration["paths"][key])
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("registered external paths must be relative descendants")
    return run_root / relative


def _load_cases(data_dir: Path, split: str) -> list[dict[str, Any]]:
    path = data_dir / f"{split}.jsonl"
    rows: list[dict[str, Any]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip():
            continue
        item = json.loads(raw_line)
        if not isinstance(item, dict) or item.get("split") != split:
            raise ValueError("case split identity mismatch")
        rows.append(item)
    return rows


def _vector_subset(
    vectors: object, ordered_ids: Sequence[str], subset_ids: Sequence[str]
) -> object:
    numpy = import_module("numpy")
    by_id = {window_id: index for index, window_id in enumerate(ordered_ids)}
    indices = numpy.asarray(
        [by_id[window_id] for window_id in sorted(subset_ids)], dtype=numpy.int64
    )
    return cast(Any, vectors)[indices]


def _encode_without_progress(
    encoder: TextEncoder, texts: list[str], prefix: str
) -> EncodedVectorBatch:
    """Discard encoder progress lines without buffering page or query text."""
    with Path(os.devnull).open("w", encoding="utf-8") as sink, redirect_stdout(sink):
        return encoder.encode(texts, prefix)


def _dev_selection_lock(
    run_root: Path,
    registration: Mapping[str, Any],
    registration_sha256: str,
    result: Mapping[str, Any],
) -> dict[str, Any] | None:
    selection = result.get("selection")
    if not isinstance(selection, dict) or selection.get("status") != "selected":
        return None
    aggregate = result["aggregate"]["full_corpus"]["systems"]
    frozen_strategy = selection["confirmation_strategy"]
    lock = {
        "schema_version": 1,
        "registration_sha256": registration_sha256,
        "dev_result_sha256": _sha256(
            _relative_run_path(run_root, registration, "development_output_relative")
        ),
        "status": "selected",
        "run_status": result["run"]["status"],
        "missing_unknown": result["input"]["missing_unknown"],
        "eligible_cases": aggregate["bm25"]["eligible_cases"],
        "eligible_spans": aggregate["bm25"]["eligible_spans"],
        "development_winner": selection["development_winner"],
        "confirmation_strategy": frozen_strategy,
        "confirmation_is_challenger_diagnostic": selection["confirmation_is_challenger_diagnostic"],
        "selection_metrics": {
            strategy: {
                "complete_cases": aggregate[strategy]["complete_cases"],
                "eligible_cases": aggregate[strategy]["eligible_cases"],
                "complete_spans": aggregate[strategy]["complete_spans"],
                "eligible_spans": aggregate[strategy]["eligible_spans"],
            }
            for strategy in STRATEGY_TIE_ORDER
        },
    }
    _write_result(
        _relative_run_path(run_root, registration, "development_selection_lock_relative"), lock
    )
    return lock


def _dev_selection_before_confirmation(
    run_root: Path, registration: Mapping[str, Any]
) -> tuple[dict[str, Any], str]:
    registration_sha256 = _sha256(REGISTRATION_PATH)
    lock = verified_dev_selection(run_root, registration, registration_sha256)
    winner = lock.get("development_winner")
    challenger = lock.get("confirmation_strategy")
    diagnostic = lock.get("confirmation_is_challenger_diagnostic")
    if winner == "bm25":
        if diagnostic is not True or challenger not in {"rrf_03_07", "e5_dense"}:
            raise ValueError("BM25-win diagnostic challenger lock is invalid")
    elif winner in {"rrf_03_07", "e5_dense"}:
        if diagnostic is not False or challenger != winner:
            raise ValueError("selected development arm lock is invalid")
    else:
        raise ValueError("development winner is not registered")
    return lock, registration_sha256


def _write_result(path: Path, data: Mapping[str, Any]) -> None:
    """Create an allowlisted JSON projection without overwriting any prior artifact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        raise FileExistsError("registered result path is already consumed")
    cases = data.get("cases")
    if isinstance(cases, list) and any(set(row) != RESULT_FIELDS for row in cases):
        raise ValueError("result contains an unregistered case field")
    safe = json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))
    temporary_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(temporary_path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(safe, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            stream.write("\n")
        os.link(temporary_path, path)
    finally:
        with suppress(FileNotFoundError):
            temporary_path.unlink()


def _registration_v2(data_dir: Path, library_dir: Path, output_path: Path) -> dict[str, Any]:
    """Build the corrected v2 lock from file digests plus the public review-freeze seam."""
    corpus_api = import_module("eval.evidence_corpus")
    validate_dataset = corpus_api.validate_dataset
    validate_review_freeze = corpus_api.validate_review_freeze

    v1_path = ROOT / "eval/datasets/long-evidence09.v1.registration.json"
    v1 = json.loads(v1_path.read_text(encoding="utf-8"))
    freeze = validate_review_freeze(
        data_dir,
        library_dir,
        data_dir / "review34.json",
        expected_review_sha256=REVIEW_SHA256,
    )
    if freeze.get("status") != "valid" or freeze.get("reviewer_kind") != "model":
        raise ValueError("independent review freeze is not valid for registration")
    computed = {
        "dev.jsonl": _sha256(data_dir / "dev.jsonl"),
        "holdout.jsonl": _sha256(data_dir / "holdout.jsonl"),
    }
    if computed != freeze["final_annotation_sha256"]:
        raise ValueError("annotation file hashes do not match the independent review freeze")
    corpus = validate_dataset(
        data_dir,
        library_dir,
        legacy_manifest_path=ROOT / "eval/datasets/industry.v1.json",
        require_target_size=True,
    )
    if not (
        corpus.get("dataset_id") == "evidence-v4"
        and corpus.get("paper_count") == 24
        and corpus.get("case_count") == 48
        and corpus.get("missing_count") == 0
        and corpus.get("history_check") == "recomputed"
    ):
        raise ValueError("source and locator lock did not pass expected full-cohort booleans")
    corrected = json.loads(json.dumps(v1))
    corrected["schema_version"] = 2
    corrected["registration_id"] = REGISTRATION_ID
    corrected["status"] = "locked_before_development_run"
    corrected["supersedes"] = {
        "registration_id": v1["registration_id"],
        "registration_sha256": _sha256(v1_path),
        "reason": "The prior dev annotation digest contained a transcription error; v2 obtains both split digests from file bytes and the independent review-freeze API.",
    }
    corrected["locks"] = {
        "review34_sha256": REVIEW_SHA256,
        "dev_jsonl_sha256": computed["dev.jsonl"],
        "holdout_jsonl_sha256": computed["holdout.jsonl"],
        "papers_json_sha256": _sha256(data_dir / "papers.json"),
        "history_manifest_sha256": _sha256(ROOT / "eval/datasets/industry.v1.json"),
        "identity67_audit_sha256": _sha256(
            ROOT / "eval/datasets/evidence-v4/identity67-audit.v1.json"
        ),
        "source_key_fingerprint": v1["locks"]["source_key_fingerprint"],
        "identity67_required_status": v1["locks"]["identity67_required_status"],
        "required_checks": v1["locks"]["required_checks"],
    }
    manifest = json.loads((data_dir / "papers.json").read_text(encoding="utf-8"))
    paper_rows = manifest["papers"]
    source_pdf_hashes = {
        paper["source_pdf"]["local_filename"]: paper["source_pdf"]["sha256"] for paper in paper_rows
    }
    if len(source_pdf_hashes) != 24:
        raise ValueError("registration requires 24 unique public source PDFs")
    corrected["assets"]["source_pdf_sha256_by_filename"] = source_pdf_hashes
    corrected["assets"]["retrieval_assets_sha256"] = {
        "bm25": _sha256(ROOT / "backend/src/quill_agent/retrieval/bm25.py"),
        "hybrid_rank": _sha256(ROOT / "backend/src/quill_agent/retrieval/hybrid.py"),
        "retrieval_rank": _sha256(ROOT / "eval/rag_rank.py"),
        "encoder": _sha256(ROOT / "eval/rag_encode.py"),
        "encoder_config": _sha256(ROOT / "eval/datasets/rag-protocol.v1.json"),
        "legacy_protocol": _sha256(ROOT / "eval/datasets/rag-transfer.v1.json"),
        "rebuild": _sha256(ROOT / "eval/rag_transfer_rebuild.py"),
    }
    corrected["assets"]["runner_versions"] = {
        "evidence_runner_sha256": _sha256(Path(__file__).resolve()),
        "protocol_helpers_sha256": _sha256(ROOT / "eval/long_evidence09_protocol.py"),
        "report_helpers_sha256": _sha256(ROOT / "eval/long_evidence09_report.py"),
        "evidence_corpus_sha256": _sha256(ROOT / "eval/evidence_corpus.py"),
        "identity67_sha256": _sha256(ROOT / "eval/identity67.py"),
    }
    corrected["assets"]["model_directory_relative_to_home"] = (
        ".local/share/folio/evals/rag-assets/e5"
    )
    corrected["metrics"]["failure_order"] = [
        "locator_unresolved",
        "single_window_unreachable",
        "candidate_not_top40",
        "fusion_below_top40",
        "ranked_below_top5",
        "budget_truncated",
    ]
    corrected["metrics"]["encoder_truncation_diagnostic"] = (
        "report whether E5's 512-token input contains each full target span; this is a visibility diagnostic, not a causal failure stage, and BM25 uses the full window text"
    )
    corrected["privacy"]["persist"] = [
        "aggregate counts and rates",
        "short case codes, case type, and answerability",
        "source paper short codes, PDF pages, and normalized-character offsets",
        "top-five and actually delivered paper:page:start window coordinates only",
        "failure-stage codes, encoder visibility counts, budget estimates, hashes, and resource measurements",
    ]
    corrected["privacy"]["never_persist"] = [
        "question text, answer text, locator quote text, and candidate passage text",
        "embeddings, rank scores, complete candidate lists, or top-forty lists",
        "review item IDs or per-case review conclusions",
    ]
    corrected["paths"] = {
        "external_root_relative_to_home": REGISTERED_EXTERNAL_ROOT,
        "development_output_relative": "09-dev-result.v2.json",
        "development_consumed_marker_relative": "09-dev-consumed.v2.json",
        "development_selection_lock_relative": "09-dev-selection.v2.lock.json",
        "confirmation_input_relative": "09-confirmation-input/evidence-v4",
        "confirmation_output_relative": "09-confirmation-result.v2.json",
        "confirmation_consumed_marker_relative": "09-confirmation-consumed.v2.json",
    }
    corrected["run_limits"] = {
        "development_unique_cases": 24,
        "confirmation_unique_cases": 24,
        "max_wall_seconds": 900,
        "max_process_cpu_seconds": 3600,
        "evidence_budget_estimated_tokens": 5000,
    }
    if output_path.exists() or output_path.is_symlink():
        raise FileExistsError("v2 preregistration already exists")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as stream:
        json.dump(corrected, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    return {
        "registration_id": REGISTRATION_ID,
        "registration_sha256": _sha256(output_path),
        "review_freeze_valid": freeze.get("status") == "valid",
        "annotation_hashes_match_freeze": True,
        "source_locator_cohort_valid": True,
    }


def _make_local_index(
    inputs: LocalIndexInputs,
) -> tuple[RetrievalIndex | None, list[RetrievalWindow]]:
    source_ids = inputs.case.get("paper_group_ids")
    if not isinstance(source_ids, list) or not source_ids:
        return None, []
    selected_ids = [
        window_id
        for window_id in sorted(inputs.docs)
        if inputs.windows[window_id].paper_id in source_ids
    ]
    local_docs = {window_id: inputs.docs[window_id] for window_id in selected_ids}
    local_vectors = _vector_subset(inputs.vectors, inputs.ordered_ids, selected_ids)
    return inputs.index_type(local_docs, local_vectors), [
        inputs.windows[key] for key in selected_ids
    ]


def _run_scored_split(run: RunParameters) -> dict[str, Any]:
    split = run.split
    data_dir = run.data_dir
    library_dir = run.library_dir
    model_dir = run.model_dir
    output_path = run.output_path
    run_root = run.run_root
    registration = run.registration
    lock_results = run.lock_results
    frozen_dev_selection = run.frozen_dev_selection
    registration_sha256 = run.registration_sha256
    paper_by_id, _manifest = _load_manifest(data_dir)
    all_cases = _load_cases(data_dir, split)
    paper_ids = sorted(
        {
            paper_id
            for case in all_cases
            for paper_id in case.get("paper_group_ids", [])
            if isinstance(paper_id, str)
        }
    )
    if len(paper_ids) != 12 or any(paper_by_id[key].get("split") != split for key in paper_ids):
        raise ValueError("the scored split must use exactly its own twelve source papers")
    paper_codes = {paper_id: f"P{idx:03d}" for idx, paper_id in enumerate(paper_ids, start=1)}
    pages, text_hashes, page_counts = _extract_pages(paper_ids, paper_by_id, library_dir)
    page_texts = {(page.paper_id, page.page): page.text for page in pages}
    windows = make_windows(pages)
    window_by_id = {window.window_id: window for window in windows}
    docs = {window.window_id: window.text for window in windows}

    sys.path.insert(0, str(ROOT / "eval"))
    rag_encode = import_module("rag_encode")
    rag_rank = import_module("rag_rank")
    model = rag_encode.Encoder(model_dir)
    ordered_ids = sorted(docs)
    passage_started = time.perf_counter()
    encoder_visible_ends = encoder_visible_end_offsets(model.tokenizer, windows)
    passage_vectors = _encode_without_progress(
        model, [docs[key] for key in ordered_ids], "passage: "
    )
    passage_shape = getattr(passage_vectors, "shape", None)
    if passage_shape is None or tuple(passage_shape) != (len(ordered_ids), 384):
        raise ValueError("E5 passage vector dimension does not match the locked 384-dim model")
    index_type = cast(Callable[[Mapping[str, str], object], RetrievalIndex], rag_rank.Index)
    full_index = index_type(docs, passage_vectors)
    passage_seconds = time.perf_counter() - passage_started
    methods = list(strategy_arms_for_phase(split, frozen_dev_selection))
    dispute_ids = review_dispute_case_ids(data_dir / "review34.json", split)
    completed_results: dict[int, dict[str, Any]] = {}
    completed_case_ids: set[str] = set()
    full_query_retrieval_calls = 0
    local_query_retrieval_calls = 0
    query_embedding_calls = 0

    for idx, case in enumerate(all_cases, start=1):
        case_id = case["case_id"]
        case_code = f"{split[:1].upper()}{idx:03d}"
        case_type = case["case_type"]
        answerability = case["answerability"]
        query = str(case.get("question_zh") or "")
        query_vector = _encode_without_progress(model, [query], "query: ")[0]
        if tuple(getattr(query_vector, "shape", ())) != (384,):
            raise ValueError("E5 query vector dimension does not match the locked model")
        query_embedding_calls += 1
        full_bundle = rank_bundle(full_index, query, query_vector, methods, branch_depth=40)
        full_query_retrieval_calls += 1
        spans = _case_targets(case, page_texts) if answerability == "answerable" else []
        full_systems = _scope_systems(
            query,
            spans,
            full_bundle,
            windows,
            window_by_id=window_by_id,
            encoder_visible_ends=encoder_visible_ends,
        )
        safe_full_systems = _shorten_system_window_ids(full_systems, window_by_id, paper_codes)

        paper_systems: dict[str, dict[str, Any]] = {}
        if answerability == "answerable":
            local_index, local_candidates = _make_local_index(
                LocalIndexInputs(
                    case=case,
                    docs=docs,
                    windows=window_by_id,
                    vectors=passage_vectors,
                    ordered_ids=ordered_ids,
                    index_type=index_type,
                )
            )
            if local_index is not None:
                local_bundle = rank_bundle(
                    local_index, query, query_vector, methods, branch_depth=40
                )
                local_query_retrieval_calls += 1
                local_window_map = {window.window_id: window for window in local_candidates}
                paper_systems = _scope_systems(
                    query,
                    spans,
                    local_bundle,
                    local_candidates,
                    window_by_id=local_window_map,
                    encoder_visible_ends=encoder_visible_ends,
                )
                paper_systems = _shorten_system_window_ids(
                    paper_systems, local_window_map, paper_codes
                )
        unknown = answerability == "answerable" and any(
            span.mapping_status != "mapped" for span in spans
        )
        safe_spans = [
            EvidenceSpan(
                paper_codes[span.paper_id], span.page, span.start, span.end, span.mapping_status
            )
            for span in spans
        ]
        safe = safe_case_projection(
            case_code,
            case_type,
            answerability,
            safe_spans,
            safe_full_systems,
            unknown_judgment=unknown,
            paper_locator=paper_systems,
        )
        if set(safe) != RESULT_FIELDS:
            raise ValueError("safe result projection schema drift")
        safe["_disputed_internal"] = case_id in dispute_ids
        safe["_case_id_internal"] = case_id
        completed_results[idx] = safe
        completed_case_ids.add(case_id)

    results: list[dict[str, Any]] = []
    for idx, case in enumerate(all_cases, start=1):
        if idx in completed_results:
            results.append(completed_results[idx])
            continue
        results.append(
            safe_case_projection(
                f"{split[:1].upper()}{idx:03d}",
                case["case_type"],
                case["answerability"],
                (),
                {},
                unknown_judgment=True,
                run_status="missing_unknown",
            )
        )
    missing = len(all_cases) - len(completed_results)
    results, disputed_codes = _finalize_safe_results(results)
    full_aggregate = _aggregate_scope(results, methods, "full_corpus")
    local_aggregate = _aggregate_scope(results, methods, "paper_locator")
    pairwise = full_aggregate["pairwise"]
    group_summary = full_aggregate["groups"]
    answerability_counts = _case_count_view(all_cases)
    aggregate = {
        "methods": methods,
        "full_corpus": full_aggregate,
        "given_source_paper_diagnostic": local_aggregate,
        "abstain_retrieval_diagnostic": {
            strategy: {
                "unique_cases": sum(row["answerability"] == "abstain" for row in results),
                "completed_trials": sum(
                    row["answerability"] == "abstain" and row["run_status"] == "complete"
                    for row in results
                ),
                "nonempty_retrievals": sum(
                    bool(row["systems"].get(strategy, {}).get("retrieval_nonempty_diagnostic_only"))
                    for row in results
                ),
                "relevance_judgment": "not_scored",
            }
            for strategy in methods
        },
        "paired_comparison": pairwise,
        "paired_groups": {
            case_type: group_summary[case_type]["pairwise"]
            for case_type in ("single_paper", "numeric_condition", "cross_paper")
        },
        "per_paper_failure_diagnostics": _per_paper_diagnostics(results, methods, "full_corpus"),
        "given_paper_per_paper_diagnostic": _per_paper_diagnostics(
            results, methods, "paper_locator"
        ),
    }
    selection: dict[str, Any]
    if split == "dev":
        system_metrics = full_aggregate["systems"]
        selection_scores = {
            strategy: (
                system_metrics[strategy]["complete_cases"],
                system_metrics[strategy]["complete_spans"],
                system_metrics[strategy]["eligible_cases"],
                system_metrics[strategy]["eligible_spans"],
            )
            for strategy in STRATEGY_TIE_ORDER
        }
        winner = selected_strategy_or_none(
            "complete" if missing == 0 else "incomplete", missing, selection_scores
        )
        if winner is None:
            selection = {
                "status": "not_selected",
                "reason": "incomplete_run_or_zero_eligible_denominator",
            }
        else:
            confirmation_strategy, challenger_diagnostic = choose_confirmation_strategy(
                winner, selection_scores
            )
            selection = {
                "status": "selected",
                "development_winner": winner,
                "confirmation_strategy": confirmation_strategy,
                "confirmation_is_challenger_diagnostic": challenger_diagnostic,
            }
    else:
        if frozen_dev_selection is None:
            raise ValueError("confirmation run requires an independently verified dev lock")
        selection = {
            "status": "frozen_from_development",
            "development_winner": frozen_dev_selection["development_winner"],
            "confirmation_strategy": frozen_dev_selection["confirmation_strategy"],
            "confirmation_is_challenger_diagnostic": frozen_dev_selection[
                "confirmation_is_challenger_diagnostic"
            ],
        }
    cpu_usage = resource.getrusage(resource.RUSAGE_SELF)
    peak_rss_bytes = cpu_usage.ru_maxrss if sys.platform == "darwin" else cpu_usage.ru_maxrss * 1024
    result = {
        "schema_version": 2,
        "registration_id": registration["registration_id"],
        "registration_sha256": registration_sha256,
        "execution_source": "local_execution",
        "judgment_source": "deterministic_locator_projection",
        "reviewer_kind": "model",
        "run": {"split": split, "status": "complete" if missing == 0 else "incomplete"},
        "locks": dict(lock_results),
        "input": {
            "unique_cases": len(all_cases),
            "answerability_counts": answerability_counts,
            "completed_trials": len(completed_results),
            "missing_unknown": missing,
            "unknown_judgment": sum(
                row["answerability"] == "answerable" and row["unknown_judgment"] for row in results
            ),
            "source_papers": len(paper_ids),
            "source_pages": sum(page_counts.values()),
            "candidate_windows": len(windows),
            "source_page_counts": {paper_codes[key]: count for key, count in page_counts.items()},
            "normalized_text_sha256_by_paper": {
                paper_codes[key]: digest for key, digest in text_hashes.items()
            },
            "retrieval_candidate_set_sha256": hashlib.sha256(
                "\n".join(sorted(window_by_id)).encode("utf-8")
            ).hexdigest(),
        },
        "selection": selection,
        "aggregate": aggregate,
        "dispute_sensitivity_excluding_disputed": _dispute_sensitivity(
            results, methods, disputed_codes
        ),
        "resource": {
            "elapsed_seconds": time.perf_counter() - run.started_wall,
            "cpu_seconds": time.process_time() - run.started_cpu,
            "peak_rss_bytes": peak_rss_bytes,
            "passage_embedding_seconds": passage_seconds,
            "query_embedding_calls": query_embedding_calls,
            "full_corpus_retrieval_calls": full_query_retrieval_calls,
            "given_paper_retrieval_calls": local_query_retrieval_calls,
            "threads": {"processes": 1, "onnx_intra_op": 4, "other_numeric_libraries": 1},
            "window_encode_max_tokens": 512,
            "encoder_truncated_window_count": sum(
                encoder_visible_ends[key] < window.end - window.start
                for key, window in window_by_id.items()
            ),
            "evidence_budget_estimate_tokens": 5_000,
            "generation_calls": 0,
            "rerank_calls": 0,
        },
        "cases": results,
    }
    _write_result(output_path, result)
    if split == "dev":
        _dev_selection_lock(run_root, registration, registration_sha256, result)
    return result


def _write_incomplete_result(run: RunParameters, reason: str) -> dict[str, Any]:
    split = run.split
    registration = run.registration
    output_path = run.output_path
    registration_sha256 = run.registration_sha256
    lock_results = run.lock_results
    expected_cases_key = (
        "development_unique_cases" if split == "dev" else "confirmation_unique_cases"
    )
    expected_cases = int(registration["run_limits"][expected_cases_key])
    result = {
        "schema_version": 2,
        "registration_id": registration["registration_id"],
        "registration_sha256": registration_sha256,
        "execution_source": "local_execution",
        "judgment_source": "deterministic_locator_projection",
        "reviewer_kind": "model",
        "run": {"split": split, "status": "incomplete", "stop_reason": reason},
        "locks": dict(lock_results),
        "input": {
            "unique_cases": expected_cases,
            "completed_trials": None,
            "missing_unknown": expected_cases,
            "executed_before_timeout": "unknown",
        },
        "selection": {
            "status": "not_selected",
            "reason": reason,
        },
        "resource": {
            "elapsed_seconds": time.perf_counter() - run.started_wall,
            "cpu_seconds": time.process_time() - run.started_cpu,
            "max_wall_seconds": 900,
            "max_process_cpu_seconds": 3600,
        },
        "cases": [],
    }
    _write_result(output_path, result)
    return result


def run_registered(
    split: str,
    *,
    run_root: Path,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Consume one fixed phase marker and run only its explicitly registered data split."""
    if split not in {"dev", "holdout"}:
        raise ValueError("split is not registered")
    _configure_numeric_threads()
    safe_root = _safe_external_root(run_root)
    registration = _load_registration()
    registration_sha256 = _sha256(REGISTRATION_PATH)
    library_dir = ROOT / "study/benchmarks/evidence-v4/library"
    model_dir = Path.home() / registration["assets"]["model_directory_relative_to_home"]
    if split == "dev":
        resolved_data_dir = ROOT / "eval/datasets/evidence-v4"
        output_path = _relative_run_path(safe_root, registration, "development_output_relative")
        marker_path = _relative_run_path(
            safe_root, registration, "development_consumed_marker_relative"
        )
        frozen_dev_selection = None
    else:
        if data_dir is None or not data_dir.is_absolute():
            raise ValueError("confirmation requires an explicit separate absolute input path")
        expected_data_dir = _relative_run_path(
            safe_root, registration, "confirmation_input_relative"
        )
        if data_dir.resolve() != expected_data_dir.resolve():
            raise ValueError("confirmation data path does not match the separate external run root")
        frozen_dev_selection, registration_sha256 = _dev_selection_before_confirmation(
            safe_root, registration
        )
        resolved_data_dir = data_dir
        output_path = _relative_run_path(safe_root, registration, "confirmation_output_relative")
        marker_path = _relative_run_path(
            safe_root, registration, "confirmation_consumed_marker_relative"
        )
    if (
        output_path.exists()
        or output_path.is_symlink()
        or marker_path.exists()
        or marker_path.is_symlink()
    ):
        raise FileExistsError("registered phase output or consumed marker already exists")
    started_wall = time.perf_counter()
    started_cpu = time.process_time()
    lock_results: dict[str, bool] = {}
    reserved = False
    run_parameters = RunParameters(
        split=split,
        data_dir=resolved_data_dir,
        library_dir=library_dir,
        model_dir=model_dir,
        output_path=output_path,
        run_root=safe_root,
        registration=registration,
        lock_results=lock_results,
        frozen_dev_selection=frozen_dev_selection,
        registration_sha256=registration_sha256,
        started_wall=started_wall,
        started_cpu=started_cpu,
    )
    try:
        reserve_once(marker_path, registration["registration_id"], split)
        reserved = True
        with _hard_time_limits(900, 3600):
            lock_results = _lock_checks(
                data_dir=resolved_data_dir,
                library_dir=library_dir,
                model_dir=model_dir,
                registration=registration,
                split=split,
            )
            if not all(lock_results.values()):
                raise ValueError("one or more registered lock checks failed")
            run_parameters = RunParameters(
                split=split,
                data_dir=resolved_data_dir,
                library_dir=library_dir,
                model_dir=model_dir,
                output_path=output_path,
                run_root=safe_root,
                registration=registration,
                lock_results=lock_results,
                frozen_dev_selection=frozen_dev_selection,
                registration_sha256=registration_sha256,
                started_wall=started_wall,
                started_cpu=started_cpu,
            )
            return _run_scored_split(run_parameters)
    except _RunBudgetTimeoutError:
        if not reserved:
            raise
        return _write_incomplete_result(run_parameters, "hard_budget_timeout")
    except Exception:
        if not reserved:
            raise
        return _write_incomplete_result(run_parameters, "execution_failure_state_unknown")


def _check_preflight(split: str, run_root: Path, data_dir: Path | None) -> dict[str, Any]:
    registration = _load_registration()
    safe_root = _safe_external_root(run_root)
    registration_sha256 = _sha256(REGISTRATION_PATH)
    frozen_dev_selection = None
    if split == "dev":
        source_dir = ROOT / "eval/datasets/evidence-v4"
    else:
        if data_dir is None or not data_dir.is_absolute():
            raise ValueError("confirmation preflight requires its explicit external data path")
        expected_data_dir = _relative_run_path(
            safe_root, registration, "confirmation_input_relative"
        )
        if data_dir.resolve() != expected_data_dir.resolve():
            raise ValueError("confirmation preflight data path is not the registered external path")
        frozen_dev_selection, registration_sha256 = _dev_selection_before_confirmation(
            safe_root, registration
        )
        source_dir = data_dir
    lock_results = _lock_checks(
        source_dir,
        ROOT / "study/benchmarks/evidence-v4/library",
        Path.home() / registration["assets"]["model_directory_relative_to_home"],
        registration,
        split,
    )
    return {
        "registration_sha256": registration_sha256,
        "checks": lock_results,
        "all_passed": all(lock_results.values()),
        "selection_verified_before_confirmation_input": split == "holdout"
        and frozen_dev_selection is not None,
        "run_marker_exists": (
            _relative_run_path(
                safe_root,
                registration,
                "development_consumed_marker_relative"
                if split == "dev"
                else "confirmation_consumed_marker_relative",
            ).exists()
        ),
    }


def _protocol_summary() -> dict[str, Any]:
    registration = _load_registration()
    return {
        "status": registration["status"],
        "registration_id": registration["registration_id"],
        "registration_sha256": _sha256(REGISTRATION_PATH),
        "reads_dataset": False,
        "opens_confirmation_questions": False,
        "methods": list(STRATEGY_TIE_ORDER),
        "confirmation_runs": registration["scope"]["confirmation_runs"],
    }


def _synthetic_protocol_check() -> dict[str, Any]:
    """Short deterministic command substitute; never reads a repository dataset or PDF."""
    page = PageText("S001", 1, "甲" * 1_580)
    candidates = make_windows([page])
    target = EvidenceSpan("S001", 1, 600, 920, "mapped")
    span = evaluate_span(
        target,
        candidates,
        branch_top40=candidates,
        strategy_top5=candidates[:2],
        delivered=candidates[:2],
        method="bm25",
    )
    selection = select_budgeted_evidence("问", candidates, token_limit=1_010)

    class FakeIndex:
        calls = 0

        def retrieve(
            self, query: str, vector: object
        ) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
            del query, vector
            self.calls += 1
            lexical = [("S001:1:0", 1.0), ("S001:1:680", 0.5)]
            dense = [("S001:1:680", 0.9), ("S001:1:0", 0.4)]
            return lexical, dense

    fake_index = FakeIndex()
    ranked = rank_bundle(fake_index, "synthetic query", object(), ("bm25", "rrf_03_07"))
    dev_lock_ok = (
        selected_strategy_or_none(
            "complete",
            0,
            {"bm25": (1, 1, 1, 1), "e5_dense": (0, 0, 1, 1), "rrf_03_07": (1, 1, 1, 1)},
        )
        == "bm25"
    )
    missing_blocks_choice = (
        selected_strategy_or_none(
            "incomplete",
            1,
            {"bm25": (1, 1, 1, 1), "e5_dense": (1, 1, 1, 1), "rrf_03_07": (1, 1, 1, 1)},
        )
        is None
    )
    checks = {
        "window_and_offset_check": [(window.start, window.end) for window in candidates]
        == [(0, 900), (680, 1_580)],
        "overlap_union_separate": span.union_hit and not span.single_window_hit,
        "budget_stops_before_next_full_window": len(selection.window_ids) == 1
        and selection.truncated_at is not None,
        "single_index_retrieve_call": fake_index.calls == 1,
        "requested_methods_only": set(ranked["top5"]) == {"bm25", "rrf_03_07"},
        "method_top40_isolated": ranked["top40"]["bm25"] != ranked["top40"]["rrf_03_07"],
        "incomplete_run_not_selected": missing_blocks_choice,
        "positive_denominator_selects_once": dev_lock_ok,
    }
    checks["all_passed"] = all(checks.values())
    return checks


def main(argv: Sequence[str] | None = None) -> int:
    """Run safe lock/report commands while suppressing protected-row exception details."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("protocol-summary", help="read only the preregistration file")
    subparsers.add_parser("synthetic-check", help="run deterministic in-memory negative controls")
    register = subparsers.add_parser(
        "register-v2", help="create the corrected lock from pinned digests"
    )
    register.add_argument("--data-dir", type=Path, required=True)
    register.add_argument("--library-dir", type=Path, required=True)
    register.add_argument("--output", type=Path, default=REGISTRATION_PATH)
    preflight = subparsers.add_parser("preflight", help="report aggregate lock booleans")
    preflight.add_argument("--split", choices=("dev", "holdout"), required=True)
    preflight.add_argument("--run-root", type=Path, required=True)
    preflight.add_argument("--data-dir", type=Path)
    run = subparsers.add_parser("run", help="consume one registered phase exactly once")
    run.add_argument("--split", choices=("dev", "holdout"), required=True)
    run.add_argument("--run-root", type=Path, required=True)
    run.add_argument("--data-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "protocol-summary":
            report = _protocol_summary()
        elif args.command == "synthetic-check":
            report = _synthetic_protocol_check()
        elif args.command == "register-v2":
            report = _registration_v2(args.data_dir, args.library_dir, args.output)
        elif args.command == "preflight":
            report = _check_preflight(args.split, args.run_root, args.data_dir)
        else:
            result = run_registered(args.split, run_root=args.run_root, data_dir=args.data_dir)
            print(
                json.dumps(
                    {
                        "status": result["run"]["status"],
                        "split": result["run"]["split"],
                        "input": result["input"],
                        "selection": result["selection"],
                    },
                    sort_keys=True,
                )
            )
            return 0 if result["run"]["status"] == "complete" else 2
    except Exception:  # noqa: BLE001 — safe CLI suppression avoids leaking protected row details.
        print(
            json.dumps({"status": "blocked_or_incomplete", "details": "suppressed_by_safe_runner"})
        )
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0 if report.get("all_passed", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
