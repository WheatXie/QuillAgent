"""Ticket 83 registration, structural precheck, and synthetic window seams.

The real-source entry point returns aggregate structure only. It does not build an
index, retrieve, score, or persist QASPER content. The window helpers accept only
caller-provided candidates and are exercised here with synthetic literals.
"""

from __future__ import annotations

import hashlib
import io
import itertools
import json
import random
import tarfile
import time
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from eval.chunking_eval import (
    ParentRecord,
    RetrievedHit,
    TruncatedContext,
    TruncatedItem,
    _merge_parent_child_hit,
    _resolve_hit_context,
    estimate_tokens,
    truncate_to_budget,
)
from eval.parent_target_protocol import (
    answer_annotations,
    assign_fixed_groups,
    build_paper_reading_map,
    map_reference_sets,
)

REGISTRATION_PATH = (
    Path(__file__).resolve().parent / "registrations" / ("qasper-test-v0.3-window83.v1.json")
)
EXPECTED_REGISTRATION_SHA256 = "6cf828dfb37219d9a299d306338113dcadc6ae2fa38ddf906acc7d59f8e4d271"
EXPECTED_OVERLAP_PROJECTION_SHA256 = (
    "997fa6993d3291f40623ff1d34c9be8b1ec009fe12b9a6247677b60ed5ab9e27"
)
GROUPING_PREFIX = "folio-83-qasper-test-v0.3-paper-groups-20261229"
GROUP_SIZE = 8
EXPECTED_PAPERS = 416
EXPECTED_QUESTIONS = 1451
EXPECTED_GROUPS = 52
EXPECTED_TEST_ARCHIVE_BYTES = 3_865_061
EXPECTED_TEST_ARCHIVE_SHA256 = "72a52a41193e2838b8074f80ac074b94f956b84886c36a61c58a7df4171bdd72"
EXPECTED_TEST_MEMBER = "qasper-test-v0.3.json"
EXPECTED_TEST_MEMBER_BYTES = 18_078_957
EXPECTED_TEST_MEMBER_SHA256 = "6e29ad410e6e39aa1936017fb965b30a20eb2e7751997f55b97c9d281aa884e5"
BOOTSTRAP_ITERATIONS = 10_000
BOOTSTRAP_SEED = 830_084
CONTEXT_TOKEN_BUDGET = 1_500
TOP_N = 50
MAX_C_OVER_B_WINDOW_CPU_RATIO = 3.0


class Window83Error(ValueError):
    """Content-free stable failure code for registration and structural checks."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class IdentityOverlap:
    """Counts only; never includes a paper identifier or title."""

    paper_id_count: int
    normalized_title_count: int


@dataclass(frozen=True, slots=True)
class StructuralPrecheckSummary:
    """Aggregate-only test-member shape and qualification result."""

    status: str
    test_archive_bytes: int
    test_archive_sha256: str
    test_member_bytes: int
    test_member_sha256: str
    overlap_projection_sha256: str
    paper_id_overlap_count: int
    normalized_title_overlap_count: int
    papers: int
    questions: int
    groups: int
    group_size_min: int
    group_size_max: int
    mapped_paragraphs: int
    eligible_questions: int
    exclusion_counts: Mapping[str, int]
    usable_reference_sets: int
    partial_alignment_sets: int
    unmapped_evidence_items: int
    ambiguous_evidence_items: int
    float_evidence_items: int
    mixed_text_float_annotations: int


@dataclass(frozen=True, slots=True)
class WindowItem:
    """Opaque selected context identity and estimated size; no source text."""

    document_id: str
    parent_id: str | None
    chunk_id: str
    tokens: int

    @property
    def key(self) -> tuple[str, str, str]:
        """Return an opaque deduplication key for this selected context item."""
        if self.parent_id is None:
            return (self.document_id, "child", self.chunk_id)
        return (self.document_id, "parent", self.parent_id)


@dataclass(frozen=True, slots=True)
class WindowAudit:
    """B/C order, retention, budget, and like-for-like CPU observations."""

    same_candidate_order: bool
    b_items: tuple[WindowItem, ...]
    c_items: tuple[WindowItem, ...]
    b_used_tokens: int
    c_used_tokens: int
    b_overflow_first: bool
    c_overflow_first: bool
    c_scanned_hits: int
    b_window_cpu_ns: int
    c_window_cpu_ns: int


@dataclass(frozen=True, slots=True)
class PairedGroupCounts:
    """Synthetic-testable group aggregates; one denominator shared by all arms."""

    eligible: int
    a_successes: int
    b_successes: int
    c_successes: int


@dataclass(frozen=True, slots=True)
class BootstrapInterval:
    """Point estimate and fixed Bonferroni percentile interval."""

    comparison: str
    point_difference: float
    lower_97_5: float
    upper_97_5: float
    valid_replicates: int


@dataclass(frozen=True, slots=True)
class BootstrapSummary:
    """The two allowed single-factor contrasts, with no A/C decision field."""

    a_vs_b: BootstrapInterval
    b_vs_c: BootstrapInterval
    seed: int
    iterations: int


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise Window83Error("duplicate_json_key")
        value[key] = item
    return value


def _canonical_json(value: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise Window83Error("registration_not_canonical_json") from exc


def canonical_registration_sha256(registration: Mapping[str, Any]) -> str:
    """Hash registration meaning, ignoring whitespace and key order."""
    return hashlib.sha256(_canonical_json(registration)).hexdigest()


def load_registration() -> dict[str, Any]:
    """Load the preregistration while rejecting duplicate JSON object keys."""
    try:
        parsed = json.loads(
            REGISTRATION_PATH.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
    except Window83Error:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Window83Error("registration_unreadable") from exc
    if not isinstance(parsed, dict):
        raise Window83Error("registration_shape_invalid")
    return cast(dict[str, Any], parsed)


def validate_registration(registration: Mapping[str, Any] | None = None) -> str:
    """Fail closed unless the exact preregistered hypotheses and hashes remain locked."""
    value = load_registration() if registration is None else registration
    digest = canonical_registration_sha256(value)
    if digest != EXPECTED_REGISTRATION_SHA256:
        raise Window83Error("registration_sha256_mismatch")
    if value.get("protocol_id") != "qasper-test-v0.3-window83.v1":
        raise Window83Error("registration_choice_mismatch")
    source = value.get("source")
    if not isinstance(source, Mapping):
        raise Window83Error("registration_choice_mismatch")
    if (
        source.get("selected_member") != EXPECTED_TEST_MEMBER
        or source.get("selected_member_bytes") != EXPECTED_TEST_MEMBER_BYTES
        or source.get("selected_member_sha256") != EXPECTED_TEST_MEMBER_SHA256
        or source.get("expected_papers") != EXPECTED_PAPERS
        or source.get("expected_questions") != EXPECTED_QUESTIONS
        or source.get("overlap_reference_projection_sha256") != EXPECTED_OVERLAP_PROJECTION_SHA256
    ):
        raise Window83Error("registration_choice_mismatch")
    return digest


def normalize_title(title: str) -> str:
    """Normalize titles for exact cross-split comparison only."""
    return " ".join(unicodedata.normalize("NFKC", title).split()).casefold()


def _identity_projection(papers: Mapping[str, Any]) -> list[tuple[str, str]]:
    projection: list[tuple[str, str]] = []
    for paper_id, paper in papers.items():
        if not isinstance(paper_id, str) or not paper_id or not isinstance(paper, Mapping):
            raise Window83Error("paper_identity_shape_invalid")
        title = paper.get("title")
        if not isinstance(title, str):
            raise Window83Error("paper_title_shape_invalid")
        projection.append((paper_id, normalize_title(title)))
    if len({paper_id for paper_id, _ in projection}) != len(projection):
        raise Window83Error("duplicate_paper_id")
    return sorted(projection)


def overlap_projection_sha256(
    train_papers: Mapping[str, Any], dev_papers: Mapping[str, Any]
) -> str:
    """Hash only sorted train/dev ID and normalized-title pairs."""
    projection = {
        "dev": _identity_projection(dev_papers),
        "train": _identity_projection(train_papers),
    }
    return hashlib.sha256(_canonical_json(projection)).hexdigest()


def split_identity_overlap(
    test_papers: Mapping[str, Any],
    train_papers: Mapping[str, Any],
    dev_papers: Mapping[str, Any],
) -> IdentityOverlap:
    """Compare only IDs and normalized titles and return aggregate overlap counts."""
    test_projection = _identity_projection(test_papers)
    train_projection = _identity_projection(train_papers)
    dev_projection = _identity_projection(dev_papers)
    test_ids = {paper_id for paper_id, _ in test_projection}
    prior_ids = {paper_id for paper_id, _ in (*train_projection, *dev_projection)}
    test_titles = {title for _, title in test_projection if title}
    prior_titles = {title for _, title in (*train_projection, *dev_projection) if title}
    return IdentityOverlap(
        paper_id_count=len(test_ids & prior_ids),
        normalized_title_count=len(test_titles & prior_titles),
    )


def require_splits_disjoint(
    test_papers: Mapping[str, Any],
    train_papers: Mapping[str, Any],
    dev_papers: Mapping[str, Any],
) -> IdentityOverlap:
    """Stop before mapping if either registered structural identity overlaps."""
    overlap = split_identity_overlap(test_papers, train_papers, dev_papers)
    if overlap.paper_id_count or overlap.normalized_title_count:
        raise Window83Error("split_overlap_detected")
    return overlap


def _parse_json_member(raw: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_object)
    except Window83Error:
        raise
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise Window83Error("selected_member_json_invalid") from exc
    if not isinstance(parsed, dict):
        raise Window83Error("selected_member_shape_invalid")
    return cast(dict[str, Any], parsed)


def _read_member_from_tar(tar: tarfile.TarFile, member_name: str) -> bytes:
    try:
        member = tar.getmember(member_name)
        stream = tar.extractfile(member)
        if stream is None:
            raise Window83Error("selected_member_unreadable")
        with stream:
            return stream.read()
    except Window83Error:
        raise
    except (KeyError, OSError, tarfile.TarError) as exc:
        raise Window83Error("selected_member_unreadable") from exc


def _read_test_papers() -> tuple[dict[str, Any], int, str, int, str]:
    archive_path = (
        Path.home()
        / ".local"
        / "share"
        / "folio"
        / "evals"
        / "qasper-test-v03-83"
        / "qasper-test-and-evaluator-v0.3.tgz"
    )
    try:
        archive_bytes = archive_path.read_bytes()
    except OSError as exc:
        raise Window83Error("test_archive_unreadable") from exc
    archive_digest = hashlib.sha256(archive_bytes).hexdigest()
    if (
        len(archive_bytes) != EXPECTED_TEST_ARCHIVE_BYTES
        or archive_digest != EXPECTED_TEST_ARCHIVE_SHA256
    ):
        raise Window83Error("test_archive_hash_or_size_mismatch")
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tar:
            member_bytes = _read_member_from_tar(tar, EXPECTED_TEST_MEMBER)
    except Window83Error:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise Window83Error("test_archive_invalid") from exc
    member_digest = hashlib.sha256(member_bytes).hexdigest()
    if (
        len(member_bytes) != EXPECTED_TEST_MEMBER_BYTES
        or member_digest != EXPECTED_TEST_MEMBER_SHA256
    ):
        raise Window83Error("test_member_hash_or_size_mismatch")
    return (
        _parse_json_member(member_bytes),
        len(archive_bytes),
        archive_digest,
        len(member_bytes),
        member_digest,
    )


def _read_train_dev_identity() -> tuple[dict[str, Any], dict[str, Any]]:
    archive_path = (
        Path.home()
        / ".local"
        / "share"
        / "folio"
        / "evals"
        / "qasper"
        / "qasper-train-dev-v0.3.tgz"
    )
    try:
        with tarfile.open(archive_path, mode="r:gz") as tar:
            train_bytes = _read_member_from_tar(tar, "qasper-train-v0.3.json")
            dev_bytes = _read_member_from_tar(tar, "qasper-dev-v0.3.json")
    except Window83Error:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise Window83Error("overlap_reference_unreadable") from exc
    return _parse_json_member(train_bytes), _parse_json_member(dev_bytes)


def _qualify_test_papers(papers: Mapping[str, Any]) -> StructuralPrecheckSummary:
    if len(papers) != EXPECTED_PAPERS:
        raise Window83Error("test_paper_count_mismatch")
    groups = assign_fixed_groups(tuple(papers), prefix=GROUPING_PREFIX, group_size=GROUP_SIZE)
    if len(groups) != EXPECTED_GROUPS or any(
        len(group.paper_ids) != GROUP_SIZE for group in groups
    ):
        raise Window83Error("test_group_partition_mismatch")

    question_count = 0
    mapped_paragraphs = 0
    eligible_questions = 0
    usable_reference_sets = 0
    partial_alignment_sets = 0
    unmapped_evidence_items = 0
    ambiguous_evidence_items = 0
    float_evidence_items = 0
    mixed_text_float_annotations = 0
    exclusions: Counter[str] = Counter()

    for paper_id, raw_paper in papers.items():
        if not isinstance(raw_paper, Mapping):
            raise Window83Error("paper_shape_invalid")
        paper_map = build_paper_reading_map(paper_id, raw_paper)
        mapped_paragraphs += len(paper_map.paragraphs)
        questions = raw_paper.get("qas", [])
        if not isinstance(questions, list):
            raise Window83Error("question_list_shape_invalid")
        for question in questions:
            if not isinstance(question, Mapping):
                raise Window83Error("question_row_shape_invalid")
            mapping = map_reference_sets(paper_map, answer_annotations(question))
            question_count += 1
            usable_reference_sets += len(mapping.usable_reference_sets)
            partial_alignment_sets += mapping.counts.get("partial_alignment_sets", 0)
            unmapped_evidence_items += mapping.counts.get("unmapped_evidence_items", 0)
            ambiguous_evidence_items += mapping.counts.get("ambiguous_evidence_items", 0)
            float_evidence_items += mapping.counts.get("float_evidence_items", 0)
            mixed_text_float_annotations += mapping.counts.get("mixed_text_float_annotations", 0)
            if mapping.usable_reference_sets:
                eligible_questions += 1
            elif mapping.exclusion_reason:
                exclusions[mapping.exclusion_reason] += 1

    if question_count != EXPECTED_QUESTIONS:
        raise Window83Error("test_question_count_mismatch")
    group_sizes = [len(group.paper_ids) for group in groups]
    return StructuralPrecheckSummary(
        status="shape_and_mapping_ok",
        test_archive_bytes=EXPECTED_TEST_ARCHIVE_BYTES,
        test_archive_sha256=EXPECTED_TEST_ARCHIVE_SHA256,
        test_member_bytes=EXPECTED_TEST_MEMBER_BYTES,
        test_member_sha256=EXPECTED_TEST_MEMBER_SHA256,
        overlap_projection_sha256=EXPECTED_OVERLAP_PROJECTION_SHA256,
        paper_id_overlap_count=0,
        normalized_title_overlap_count=0,
        papers=len(papers),
        questions=question_count,
        groups=len(groups),
        group_size_min=min(group_sizes, default=0),
        group_size_max=max(group_sizes, default=0),
        mapped_paragraphs=mapped_paragraphs,
        eligible_questions=eligible_questions,
        exclusion_counts=dict(sorted(exclusions.items())),
        usable_reference_sets=usable_reference_sets,
        partial_alignment_sets=partial_alignment_sets,
        unmapped_evidence_items=unmapped_evidence_items,
        ambiguous_evidence_items=ambiguous_evidence_items,
        float_evidence_items=float_evidence_items,
        mixed_text_float_annotations=mixed_text_float_annotations,
    )


def precheck_registered_test_source() -> StructuralPrecheckSummary:
    """Verify prelocked hashes, disjoint IDs/titles, groups, and eligibility counts."""
    validate_registration()
    papers, _, _, _, _ = _read_test_papers()
    test_projection = _identity_projection(papers)
    if len(test_projection) != EXPECTED_PAPERS:
        raise Window83Error("test_paper_count_mismatch")
    train_papers, dev_papers = _read_train_dev_identity()
    projection_digest = overlap_projection_sha256(train_papers, dev_papers)
    if projection_digest != EXPECTED_OVERLAP_PROJECTION_SHA256:
        raise Window83Error("overlap_reference_hash_mismatch")
    require_splits_disjoint(papers, train_papers, dev_papers)
    return _qualify_test_papers(papers)


def _hit_signature(hits: Sequence[RetrievedHit]) -> tuple[tuple[int, str, str, str | None], ...]:
    return tuple((hit.rank, hit.chunk_id, hit.document_id, hit.parent_id) for hit in hits)


def _window_item_from_native(item: TruncatedItem) -> WindowItem:
    return WindowItem(
        document_id=item.document_id,
        parent_id=item.parent_id,
        chunk_id=item.chunk_id,
        tokens=item.tokens,
    )


def _skip_overflow_window(
    hits: Sequence[RetrievedHit],
    parents_by_doc: Mapping[str, Mapping[str, ParentRecord]],
    token_budget: int,
) -> tuple[TruncatedContext, int]:
    if len(hits) > TOP_N:
        raise Window83Error("candidate_cap_exceeded")
    selected: list[TruncatedItem] = []
    parent_slot: dict[tuple[str, str], int] = {}
    handled_parents: set[tuple[str, str]] = set()
    used_tokens = 0
    overflow_first = False
    scanned = 0
    for hit in hits:
        scanned += 1
        content, locators, parent_key = _resolve_hit_context(hit, parents_by_doc)
        if parent_key is None:
            raise Window83Error("d_parent_missing")
        if parent_key in handled_parents:
            slot = parent_slot.get(parent_key)
            if slot is not None:
                selected[slot] = _merge_parent_child_hit(selected[slot], hit)
            continue
        handled_parents.add(parent_key)
        item_tokens = estimate_tokens(content)
        if not selected and item_tokens > token_budget:
            overflow_first = True
            parent_slot[parent_key] = len(selected)
            selected.append(
                TruncatedItem(
                    original_rank=hit.rank,
                    chunk_id=hit.chunk_id,
                    matched_child_ids=(hit.chunk_id,),
                    document_id=hit.document_id,
                    file_id=hit.file_id,
                    parent_id=hit.parent_id,
                    score=hit.score,
                    tokens=item_tokens,
                    content=content,
                    child_contents=(hit.content,),
                    source_locators=locators,
                    child_source_locators=list(hit.source_locators),
                )
            )
            used_tokens += item_tokens
            continue
        if selected and used_tokens + item_tokens > token_budget:
            continue
        parent_slot[parent_key] = len(selected)
        selected.append(
            TruncatedItem(
                original_rank=hit.rank,
                chunk_id=hit.chunk_id,
                matched_child_ids=(hit.chunk_id,),
                document_id=hit.document_id,
                file_id=hit.file_id,
                parent_id=hit.parent_id,
                score=hit.score,
                tokens=item_tokens,
                content=content,
                child_contents=(hit.content,),
                source_locators=locators,
                child_source_locators=list(hit.source_locators),
            )
        )
        used_tokens += item_tokens
    return (
        TruncatedContext(selected, used_tokens, token_budget, overflow_first),
        scanned,
    )


def audit_b_c_window_pair(
    hits: Sequence[RetrievedHit],
    parents_by_doc: Mapping[str, Mapping[str, ParentRecord]],
    token_budget: int = CONTEXT_TOKEN_BUDGET,
) -> WindowAudit:
    """Run B through the original stop function and C on that same ordered hit list.

    Both CPU clocks cover parent resolution, parent deduplication, token estimation,
    budget decisions, and selected-window construction. BM25 retrieval is outside
    both clocks and is passed in once as the shared immutable candidate sequence.
    """
    if len(hits) > TOP_N:
        raise Window83Error("candidate_cap_exceeded")
    if tuple(hit.rank for hit in hits) != tuple(range(1, len(hits) + 1)):
        raise Window83Error("candidate_rank_order_invalid")
    if any(
        hit.parent_id is None or parents_by_doc.get(hit.document_id, {}).get(hit.parent_id) is None
        for hit in hits
    ):
        raise Window83Error("d_parent_missing")
    candidates = tuple(hits)
    source_order = _hit_signature(candidates)
    b_start = time.process_time_ns()
    b_context: TruncatedContext = truncate_to_budget(candidates, parents_by_doc, token_budget)
    b_cpu_ns = time.process_time_ns() - b_start
    order_after_b = _hit_signature(candidates)
    c_start = time.process_time_ns()
    c_context, c_scanned_hits = _skip_overflow_window(candidates, parents_by_doc, token_budget)
    c_cpu_ns = time.process_time_ns() - c_start
    order_after_c = _hit_signature(candidates)
    same_candidate_order = source_order == order_after_b == order_after_c
    if not same_candidate_order:
        raise Window83Error("candidate_order_mutated")
    b_items = tuple(_window_item_from_native(item) for item in b_context.items)
    c_items = tuple(_window_item_from_native(item) for item in c_context.items)
    b_keys = tuple(item.key for item in b_items)
    c_keys = tuple(item.key for item in c_items)
    b_key_set = set(b_keys)
    if not b_key_set.issubset(set(c_keys)):
        raise Window83Error("b_to_c_retention_regressed")
    if tuple(key for key in c_keys if key in b_key_set) != b_keys:
        raise Window83Error("b_to_c_relative_order_regressed")
    if b_context.overflow_first != c_context.overflow_first:
        raise Window83Error("first_overflow_mismatch")
    if not b_context.overflow_first and b_context.used_tokens > token_budget:
        raise Window83Error("b_token_budget_exceeded")
    candidate_positions: dict[tuple[str, str, str], int] = {}
    for position, hit in enumerate(candidates):
        key = (hit.document_id, "parent", hit.parent_id or "")
        candidate_positions.setdefault(key, position)
    b_positions = tuple(candidate_positions[item.key] for item in b_items)
    c_positions = tuple(candidate_positions[item.key] for item in c_items)
    if any(left >= right for left, right in itertools.pairwise(b_positions)):
        raise Window83Error("b_candidate_relative_order_invalid")
    if any(left >= right for left, right in itertools.pairwise(c_positions)):
        raise Window83Error("c_candidate_relative_order_invalid")
    if not c_context.overflow_first and c_context.used_tokens > token_budget:
        raise Window83Error("c_token_budget_exceeded")
    if c_scanned_hits > TOP_N:
        raise Window83Error("candidate_scan_cap_exceeded")
    c_by_key = {(item.document_id, item.parent_id): item for item in c_context.items}
    for b_item in b_context.items:
        c_item = c_by_key.get((b_item.document_id, b_item.parent_id))
        if (
            c_item is None
            or c_item.content != b_item.content
            or c_item.tokens != b_item.tokens
            or c_item.original_rank != b_item.original_rank
            or c_item.chunk_id != b_item.chunk_id
            or c_item.file_id != b_item.file_id
            or c_item.score != b_item.score
            or c_item.source_locators != b_item.source_locators
            or not _is_subsequence(b_item.matched_child_ids, c_item.matched_child_ids)
            or not _is_subsequence(b_item.child_contents, c_item.child_contents)
            or not _is_subsequence(b_item.child_source_locators, c_item.child_source_locators)
        ):
            raise Window83Error("b_parent_context_changed_in_c")
    return WindowAudit(
        same_candidate_order=same_candidate_order,
        b_items=b_items,
        c_items=c_items,
        b_used_tokens=b_context.used_tokens,
        c_used_tokens=c_context.used_tokens,
        b_overflow_first=b_context.overflow_first,
        c_overflow_first=c_context.overflow_first,
        c_scanned_hits=c_scanned_hits,
        b_window_cpu_ns=b_cpu_ns,
        c_window_cpu_ns=c_cpu_ns,
    )


def _is_subsequence(required: Sequence[Any], observed: Sequence[Any]) -> bool:
    """Check that every original child match remains in its C order."""
    observed_index = 0
    for item in observed:
        if observed_index < len(required) and item == required[observed_index]:
            observed_index += 1
    return observed_index == len(required)


def aggregate_c_over_b_window_cpu_ratio(b_cpu_ns: int, c_cpu_ns: int) -> float:
    """Compare aggregate like-for-like CPU totals, never per-question ratios."""
    if b_cpu_ns <= 0 or c_cpu_ns <= 0:
        raise Window83Error("window_cpu_measurement_invalid")
    return c_cpu_ns / b_cpu_ns


def c_window_cpu_gate_passes(b_cpu_ns: int, c_cpu_ns: int) -> bool:
    """Apply the registered three-times aggregate window-processing CPU cap."""
    return aggregate_c_over_b_window_cpu_ratio(b_cpu_ns, c_cpu_ns) <= (
        MAX_C_OVER_B_WINDOW_CPU_RATIO
    )


def _percentile(values: Sequence[float], fraction: float) -> float:
    """Linear-interpolated percentile, matching the registered finite sample rule."""
    if not values or not 0.0 <= fraction <= 1.0:
        raise Window83Error("bootstrap_percentile_input_invalid")
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _delta_for_sample(
    groups: Sequence[PairedGroupCounts],
    sampled_indices: Sequence[int],
    control: str,
    treatment: str,
) -> float | None:
    eligible = sum(groups[index].eligible for index in sampled_indices)
    if eligible <= 0:
        return None
    control_successes = sum(
        getattr(groups[index], f"{control}_successes") for index in sampled_indices
    )
    treatment_successes = sum(
        getattr(groups[index], f"{treatment}_successes") for index in sampled_indices
    )
    return (treatment_successes - control_successes) / eligible


def paired_group_bootstrap(groups: Sequence[PairedGroupCounts]) -> BootstrapSummary:
    """Compute the two preregistered 52-group paired percentile intervals."""
    if len(groups) != EXPECTED_GROUPS:
        raise Window83Error("bootstrap_group_count_mismatch")
    for group in groups:
        if group.eligible < 0 or any(
            successes < 0 or successes > group.eligible
            for successes in (group.a_successes, group.b_successes, group.c_successes)
        ):
            raise Window83Error("bootstrap_group_counts_invalid")
    total_eligible = sum(group.eligible for group in groups)
    if total_eligible <= 0:
        raise Window83Error("bootstrap_has_no_eligible_questions")
    point_ab = sum(group.b_successes - group.a_successes for group in groups) / total_eligible
    point_bc = sum(group.c_successes - group.b_successes for group in groups) / total_eligible
    rng = random.Random(BOOTSTRAP_SEED)
    deltas_ab: list[float] = []
    deltas_bc: list[float] = []
    for _ in range(BOOTSTRAP_ITERATIONS):
        indices = [rng.randrange(EXPECTED_GROUPS) for _ in range(EXPECTED_GROUPS)]
        delta_ab = _delta_for_sample(groups, indices, "a", "b")
        delta_bc = _delta_for_sample(groups, indices, "b", "c")
        if delta_ab is not None and delta_bc is not None:
            deltas_ab.append(delta_ab)
            deltas_bc.append(delta_bc)
    if not deltas_ab or len(deltas_ab) != len(deltas_bc):
        raise Window83Error("bootstrap_has_no_valid_replicates")
    return BootstrapSummary(
        a_vs_b=BootstrapInterval(
            "A_vs_B",
            point_ab,
            _percentile(deltas_ab, 0.0125),
            _percentile(deltas_ab, 0.9875),
            len(deltas_ab),
        ),
        b_vs_c=BootstrapInterval(
            "B_vs_C",
            point_bc,
            _percentile(deltas_bc, 0.0125),
            _percentile(deltas_bc, 0.9875),
            len(deltas_bc),
        ),
        seed=BOOTSTRAP_SEED,
        iterations=BOOTSTRAP_ITERATIONS,
    )


def comparison_effective(
    point_difference: float,
    lower_bound: float,
    minimum_useful_change: float,
    cost_and_safety_pass: bool,
) -> bool:
    """Apply the registered point, lower-bound, and gate criteria exactly."""
    return point_difference >= minimum_useful_change and lower_bound > 0.0 and cost_and_safety_pass


def synthetic_mapping_summary() -> tuple[int, int, int]:
    """Tiny literal control for text/FLOAT, unmapped and ambiguous mapping paths."""
    paper_map = build_paper_reading_map(
        "synthetic-paper-83",
        {
            "full_text": [
                {"section_name": "Result", "paragraphs": ["Synthetic evidence A.", "Repeated."]},
                {"section_name": "Appendix", "paragraphs": ["Repeated."]},
            ]
        },
    )
    mapped = map_reference_sets(
        paper_map,
        (
            {
                "unanswerable": False,
                "evidence": ["Synthetic evidence A.", "FLOAT SELECTED table 1"],
            },
            {"unanswerable": False, "evidence": ["Repeated."]},
            {"unanswerable": False, "evidence": ["Absent synthetic evidence."]},
        ),
    )
    return (
        len(mapped.usable_reference_sets),
        mapped.counts.get("mixed_text_float_annotations", 0),
        mapped.counts.get("ambiguous_evidence_items", 0)
        + mapped.counts.get("unmapped_evidence_items", 0),
    )


def registration_json_has_no_duplicate_keys(raw_json: str) -> bool:
    """Small public-test seam; never echoes the supplied JSON string."""
    try:
        value = json.loads(raw_json, object_pairs_hook=_unique_object)
    except (Window83Error, json.JSONDecodeError):
        return False
    return isinstance(value, dict)
