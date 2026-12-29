"""Safe in-memory mapping seams for the preregistered parent-target diagnostic.

This module maps QASPER body paragraphs into the production ReadingDoc character
space. It deliberately does not retrieve, rank, truncate, score, or persist source
material; ticket 64 can consume its ranges without reimplementing alignment.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from quill_agent.blocks import Block, BlocksDoc
from quill_agent.reading_doc import ReadingDoc, build_reading_doc

REGISTRATION_PATH = (
    Path(__file__).resolve().parent / "registrations" / "parent-target-qasper-train-v0.3.v1.json"
)
GROUPING_PREFIX = "folio-63-qasper-train-v0.3-paper-groups-20261229"
EXPECTED_PAPERS = 888
EXPECTED_QUESTIONS = 2593
GROUP_SIZE = 8
EXPECTED_GROUPS = 111
EXPECTED_MEMBER_SHA256 = "9458bfe76074a8fa8d1685af02bcc73537aa6d338ad20591dfaff1946bc88bf4"
EXPECTED_MEMBER_BYTES = 31969387
EXPECTED_REGISTRATION_CANONICAL_SHA256 = (
    "4090ea3531454a81d893cd83e4cb7c13e5bbad68cd9e49eb6c4b8739eb60e443"
)


class ProtocolValidationError(ValueError):
    """A stable, content-free validation failure code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, order=True, slots=True)
class CharRange:
    """One full paragraph's half-open range in a single ReadingDoc."""

    document_id: str
    start: int
    end: int

    def __post_init__(self) -> None:
        if not self.document_id or self.start < 0 or self.end <= self.start:
            raise ProtocolValidationError("invalid_character_range")


@dataclass(frozen=True, slots=True)
class ParagraphSpan:
    """An opaque in-document paragraph ordinal and its verified character range."""

    ordinal: int
    char_range: CharRange


@dataclass(frozen=True, slots=True)
class PaperReadingMap:
    """ReadingDoc plus paragraph ranges; source text stays only in ``reading_doc``."""

    document_id: str
    reading_doc: ReadingDoc
    paragraphs: tuple[ParagraphSpan, ...]


@dataclass(frozen=True, slots=True)
class ReferenceMapping:
    """Separate usable annotation reference sets and aggregate alignment diagnostics."""

    usable_reference_sets: tuple[tuple[CharRange, ...], ...]
    counts: Mapping[str, int]
    exclusion_reason: str | None


@dataclass(frozen=True, slots=True)
class ContextCoverage:
    """Complete-set and partial-range coverage for one candidate/window projection."""

    complete_reference: bool
    partial_evidence: bool
    complete_reference_sets: int
    fully_covered_ranges: int


class ParentBounds(Protocol):
    """Structural bounds interface shared by stage-one parent records."""

    @property
    def start(self) -> int:
        """Inclusive start offset in the source ReadingDoc."""
        ...

    @property
    def end(self) -> int:
        """Exclusive end offset in the source ReadingDoc."""
        ...

    @property
    def content(self) -> str:
        """Exact content represented by the parent interval."""
        ...


@dataclass(frozen=True, slots=True)
class FixedPaperGroup:
    """One deterministic eight-paper cluster; paper IDs are internal only."""

    group_id: str
    paper_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SampleValidationSummary:
    """Aggregate-only result from checking the pinned source member's shape."""

    status: str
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


def load_registration() -> dict[str, Any]:
    """Load the checked-in protocol object without opening any sample data."""
    try:
        value = json.loads(REGISTRATION_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProtocolValidationError("registration_unreadable") from exc
    if (
        not isinstance(value, dict)
        or value.get("protocol_id") != "parent-target-qasper-train-v0.3.v1"
    ):
        raise ProtocolValidationError("registration_invalid")
    return cast(dict[str, Any], value)


def canonical_registration_sha256(registration: Mapping[str, Any]) -> str:
    """Hash the complete JSON meaning while ignoring whitespace and key order."""
    try:
        canonical = json.dumps(
            registration,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProtocolValidationError("registration_not_canonical_json") from exc
    return hashlib.sha256(canonical).hexdigest()


def validate_protocol_registration(registration: Mapping[str, Any] | None = None) -> None:
    """Fail closed if checked-in choices drift from the executable protocol seam."""
    value = load_registration() if registration is None else registration
    if canonical_registration_sha256(value) != EXPECTED_REGISTRATION_CANONICAL_SHA256:
        raise ProtocolValidationError("registration_sha256_mismatch")
    source = value.get("source")
    selection = value.get("selection")
    grouping = selection.get("grouping_prefix") if isinstance(selection, Mapping) else None
    group_count = selection.get("group_count") if isinstance(selection, Mapping) else None
    papers_per_group = selection.get("papers_per_group") if isinstance(selection, Mapping) else None
    cache_locator = source.get("cache_locator") if isinstance(source, Mapping) else None
    task = value.get("task")
    budget = task.get("budget_vector") if isinstance(task, Mapping) else None
    arms = task.get("arms") if isinstance(task, Mapping) else None
    text_rules = value.get("text_and_alignment")
    exclusion_rules = (
        text_rules.get("mapping_exclusions") if isinstance(text_rules, Mapping) else None
    )
    metrics = value.get("denominators_and_metrics")
    costs = value.get("decision_and_cost")
    caps = costs.get("cost_caps") if isinstance(costs, Mapping) else None
    if (
        value.get("protocol_id") != "parent-target-qasper-train-v0.3.v1"
        or not isinstance(source, Mapping)
        or source.get("selected_member") != "qasper-train-v0.3.json"
        or source.get("selected_member_bytes") != EXPECTED_MEMBER_BYTES
        or source.get("selected_member_sha256") != EXPECTED_MEMBER_SHA256
        or source.get("expected_papers") != EXPECTED_PAPERS
        or source.get("expected_questions") != EXPECTED_QUESTIONS
        or group_count != EXPECTED_GROUPS
        or papers_per_group != GROUP_SIZE
        or grouping != GROUPING_PREFIX
        or not isinstance(budget, Mapping)
        or budget.get("questions_per_arm") != EXPECTED_QUESTIONS
        or budget.get("retrieval_calls_total") != EXPECTED_QUESTIONS * 2
        or budget.get("top_n_per_call") != 50
        or budget.get("context_token_budget") != 1500
        or not isinstance(arms, list)
        or [
            (arm.get("id"), arm.get("parent_target_chars"))
            for arm in arms
            if isinstance(arm, Mapping)
        ]
        != [("parent_1000", 1000), ("parent_1800", 1800)]
        or not isinstance(text_rules, Mapping)
        or not isinstance(text_rules.get("unique_mapping_rule"), str)
        or "boolean unanswerable field" not in text_rules["unique_mapping_rule"]
        or "evidence list of strings" not in text_rules["unique_mapping_rule"]
        or not isinstance(metrics, Mapping)
        or not isinstance(exclusion_rules, list)
        or "unanswerable_only" not in exclusion_rules
        or not isinstance(caps, Mapping)
        or caps.get("total_wall_clock_seconds") != 300
        or caps.get("parent_1800_search_text_utf8_bytes_growth_vs_1000_max") != 0.25
        or caps.get("parent_1800_chunk_count_growth_vs_1000_max") != 0.25
        or caps.get("parent_1800_total_bm25_query_cpu_ms_ratio_vs_1000_max") != 2.0
        or not isinstance(cache_locator, str)
        or cache_locator.startswith("/")
    ):
        raise ProtocolValidationError("registration_choice_mismatch")


def _paper_key(prefix: str, paper_id: str) -> str:
    digest = hashlib.sha256(prefix.encode("utf-8") + b"\0" + paper_id.encode("utf-8"))
    return digest.hexdigest()


def assign_fixed_groups(
    paper_ids: Sequence[str],
    *,
    prefix: str = GROUPING_PREFIX,
    group_size: int = GROUP_SIZE,
) -> tuple[FixedPaperGroup, ...]:
    """Sort paper-key hashes and partition them into fixed, opaque clusters."""
    if not prefix or group_size <= 0:
        raise ProtocolValidationError("invalid_grouping_parameters")
    if any(not isinstance(paper_id, str) or not paper_id for paper_id in paper_ids):
        raise ProtocolValidationError("invalid_paper_id")
    if len(set(paper_ids)) != len(paper_ids):
        raise ProtocolValidationError("duplicate_paper_id")
    if len(paper_ids) % group_size:
        raise ProtocolValidationError("paper_count_not_divisible_by_group_size")

    keyed = [(_paper_key(prefix, paper_id), paper_id) for paper_id in paper_ids]
    digests = [key for key, _ in keyed]
    if len(set(digests)) != len(digests):
        raise ProtocolValidationError("paper_group_key_collision")
    keyed.sort(key=lambda row: row[0])

    groups: list[FixedPaperGroup] = []
    for start in range(0, len(keyed), group_size):
        rows = keyed[start : start + group_size]
        cluster_material = "".join(key for key, _ in rows).encode("ascii")
        group_id = hashlib.sha256(cluster_material).hexdigest()[:16]
        groups.append(FixedPaperGroup(group_id, tuple(paper_id for _, paper_id in rows)))
    return tuple(groups)


def _block(
    *,
    block_id: str,
    order: int,
    text: str,
    kind: str,
    level: int,
    section_path: list[str],
) -> Block:
    """Build a markdown-origin block for the production ReadingDoc assembler."""
    return {
        "id": block_id,
        "page": 1,
        "source_order": order,
        "reading_order": order,
        "type": cast(Any, kind),
        "level": level,
        "bbox": [0.0, 0.0, 0.0, 0.0],
        "rects": [],
        "lines": [],
        "text": text,
        "markup": "",
        "markup_format": None,
        "cells": None,
        "asset_ref": None,
        "section_path": section_path,
        "content_source": "markdown",
        "geometry_source": "markdown",
        "type_source": "parser",
        "replaced_block_ids": [],
        "parse_revision": 1,
    }


def _text_paragraphs(paper: Mapping[str, Any]) -> list[tuple[str, str, int]]:
    full_text = paper.get("full_text")
    if full_text is None:
        return []
    if not isinstance(full_text, list):
        raise ProtocolValidationError("full_text_shape_invalid")
    result: list[tuple[str, str, int]] = []
    for section_ordinal, section in enumerate(full_text):
        if not isinstance(section, Mapping):
            raise ProtocolValidationError("section_shape_invalid")
        section_name = section.get("section_name")
        if section_name is not None and not isinstance(section_name, str):
            raise ProtocolValidationError("section_name_shape_invalid")
        section_label = section_name if isinstance(section_name, str) else ""
        paragraphs = section.get("paragraphs", [])
        if not isinstance(paragraphs, list):
            raise ProtocolValidationError("paragraphs_shape_invalid")
        for paragraph in paragraphs:
            if paragraph is None:
                continue
            if not isinstance(paragraph, str):
                raise ProtocolValidationError("paragraph_shape_invalid")
            if paragraph.strip():
                result.append((paragraph, section_label, section_ordinal))
    return result


def build_paper_reading_map(paper_id: str, paper: Mapping[str, Any]) -> PaperReadingMap:
    """Build the common in-memory ReadingDoc and verify each complete body range."""
    if not paper_id or not isinstance(paper, Mapping):
        raise ProtocolValidationError("paper_shape_invalid")
    document_id = "paper-" + hashlib.sha256(paper_id.encode("utf-8")).hexdigest()[:16]
    raw_paragraphs = _text_paragraphs(paper)
    blocks: list[Block] = []
    last_section_ordinal: int | None = None
    paragraph_block_ids: list[tuple[int, str, str]] = []
    order = 0

    for ordinal, (paragraph, section_name, section_ordinal) in enumerate(raw_paragraphs):
        if section_name and section_ordinal != last_section_ordinal:
            blocks.append(
                _block(
                    block_id=f"{document_id}-heading-{order:06d}",
                    order=order,
                    text=section_name,
                    kind="title",
                    level=1,
                    section_path=[section_name],
                )
            )
            order += 1
        last_section_ordinal = section_ordinal
        block_id = f"{document_id}-paragraph-{ordinal:06d}"
        blocks.append(
            _block(
                block_id=block_id,
                order=order,
                text=paragraph,
                kind="text",
                level=0,
                section_path=[section_name] if section_name else [],
            )
        )
        paragraph_block_ids.append((ordinal, block_id, paragraph))
        order += 1

    blocks_doc: BlocksDoc = {
        "file_id": document_id,
        "parse_revision": 1,
        "engine": "markdown",
        "page_count": 1,
        "pages": [],
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 0,
    }
    reading_doc = build_reading_doc(blocks_doc, file_hash="")
    by_block: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for span in reading_doc.spans:
        by_block[span.block_id].append((span.start, span.end))

    mapped: list[ParagraphSpan] = []
    for ordinal, block_id, paragraph in paragraph_block_ids:
        ranges = by_block.get(block_id, [])
        if not ranges:
            raise ProtocolValidationError("paragraph_range_missing")
        start = ranges[0][0]
        end = ranges[-1][1]
        if reading_doc.markdown[start:end].encode("utf-8") != paragraph.encode("utf-8"):
            raise ProtocolValidationError("paragraph_range_not_exact")
        mapped.append(ParagraphSpan(ordinal, CharRange(document_id, start, end)))
    return PaperReadingMap(document_id, reading_doc, tuple(mapped))


def normalize_evidence(text: str) -> str:
    """Normalize evidence only for exact whole-paragraph alignment."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def answer_annotations(question: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """Unwrap QASPER answer annotations without returning strings in diagnostics."""
    answers = question.get("answers", [])
    if not isinstance(answers, list):
        raise ProtocolValidationError("answers_shape_invalid")
    annotations: list[Mapping[str, Any]] = []
    for answer_row in answers:
        if not isinstance(answer_row, Mapping):
            raise ProtocolValidationError("answer_row_shape_invalid")
        answer = answer_row.get("answer")
        if isinstance(answer, Mapping):
            annotations.append(answer)
        elif "answer" in answer_row:
            raise ProtocolValidationError("answer_annotation_shape_invalid")
        else:
            annotations.append(answer_row)
    return tuple(annotations)


def map_reference_sets(
    paper_map: PaperReadingMap,
    annotations: Sequence[Mapping[str, Any]],
) -> ReferenceMapping:
    """Map each answer annotation independently to complete paragraph ranges."""
    paragraph_lookup: dict[str, list[CharRange]] = defaultdict(list)
    for paragraph in paper_map.paragraphs:
        raw = paper_map.reading_doc.markdown[paragraph.char_range.start : paragraph.char_range.end]
        normalized = normalize_evidence(raw)
        if normalized:
            paragraph_lookup[normalized].append(paragraph.char_range)

    counts: Counter[str] = Counter()
    usable_sets: list[tuple[CharRange, ...]] = []
    for annotation in annotations:
        if "unanswerable" not in annotation:
            raise ProtocolValidationError("unanswerable_flag_shape_invalid")
        if "evidence" not in annotation:
            raise ProtocolValidationError("evidence_shape_invalid")
        unanswerable = annotation.get("unanswerable", False)
        if not isinstance(unanswerable, bool):
            raise ProtocolValidationError("unanswerable_flag_shape_invalid")
        raw_evidence = annotation.get("evidence", [])
        if not isinstance(raw_evidence, list):
            raise ProtocolValidationError("evidence_shape_invalid")
        mapped: set[CharRange] = set()
        annotation_unmapped = False
        annotation_ambiguous = False
        saw_text = False
        saw_float = False
        for evidence in raw_evidence:
            if not isinstance(evidence, str):
                raise ProtocolValidationError("evidence_item_shape_invalid")
            if not evidence.strip():
                continue
            normalized = normalize_evidence(evidence)
            if normalized.startswith("FLOAT SELECTED"):
                counts["float_evidence_items"] += 1
                saw_float = True
                continue
            saw_text = True
            counts["text_evidence_items"] += 1
            matches = paragraph_lookup.get(normalized, [])
            if len(matches) == 1:
                mapped.add(matches[0])
            elif len(matches) == 0:
                counts["unmapped_evidence_items"] += 1
                annotation_unmapped = True
            else:
                counts["ambiguous_evidence_items"] += 1
                annotation_ambiguous = True

        if unanswerable:
            counts["unanswerable_annotations"] += 1
        else:
            counts["answerable_annotations"] += 1
        if saw_text and not unanswerable:
            counts["answerable_text_annotations"] += 1
        if saw_text and saw_float:
            counts["mixed_text_float_annotations"] += 1
        if not saw_text and not saw_float:
            counts["empty_annotations"] += 1
        if saw_text and mapped and (annotation_unmapped or annotation_ambiguous):
            counts["partial_alignment_sets"] += 1
        if (
            saw_text
            and not unanswerable
            and mapped
            and not annotation_unmapped
            and not annotation_ambiguous
        ):
            usable_sets.append(tuple(sorted(mapped)))

    counts["usable_reference_sets"] = len(usable_sets)
    counts["paragraphs"] = len(paper_map.paragraphs)

    reason: str | None = None
    if not usable_sets:
        if counts["unanswerable_annotations"] and not counts["answerable_text_annotations"]:
            reason = "unanswerable_only"
        elif counts["text_evidence_items"] == 0 and counts["float_evidence_items"] > 0:
            reason = "float_only"
        elif counts["text_evidence_items"] == 0:
            reason = "no_answer_or_empty_evidence"
        elif counts["unmapped_evidence_items"] and counts["ambiguous_evidence_items"]:
            reason = "mixed_without_usable_set"
        elif counts["ambiguous_evidence_items"]:
            reason = "ambiguous_only"
        elif counts["unmapped_evidence_items"]:
            reason = "unmapped_only"
        else:
            reason = "mixed_without_usable_set"
    return ReferenceMapping(tuple(usable_sets), dict(counts), reason)


def _valid_ranges(ranges: Sequence[CharRange]) -> None:
    if any(not item.document_id or item.start < 0 or item.end <= item.start for item in ranges):
        raise ProtocolValidationError("invalid_character_range")


def ranges_fully_covered(
    required_ranges: Sequence[CharRange], selected_ranges: Sequence[CharRange]
) -> bool:
    """Return true only when every complete required interval is in same-doc coverage."""
    if not required_ranges:
        return False
    _valid_ranges(required_ranges)
    _valid_ranges(selected_ranges)
    selected_by_document: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for item in selected_ranges:
        selected_by_document[item.document_id].append((item.start, item.end))

    merged_by_document: dict[str, list[tuple[int, int]]] = {}
    for document_id, spans in selected_by_document.items():
        merged: list[tuple[int, int]] = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        merged_by_document[document_id] = merged

    return all(
        any(
            selected_start <= required.start and selected_end >= required.end
            for selected_start, selected_end in merged_by_document.get(required.document_id, ())
        )
        for required in required_ranges
    )


def parent_ranges_for_ids(
    parent_refs: Sequence[tuple[str, str | None]],
    parents_by_doc: Mapping[str, Mapping[str, ParentBounds]],
    reading_docs: Mapping[str, ReadingDoc],
) -> tuple[CharRange, ...]:
    """Resolve parent refs after proving content equals its complete source slice."""
    ranges: set[CharRange] = set()
    for document_id, parent_id in parent_refs:
        if parent_id is None:
            continue
        parent = parents_by_doc.get(document_id, {}).get(parent_id)
        if parent is None:
            raise ProtocolValidationError("parent_range_missing")
        reading_doc = reading_docs.get(document_id)
        if reading_doc is None:
            raise ProtocolValidationError("reading_doc_missing")
        if parent.start < 0 or parent.end <= parent.start or parent.end > len(reading_doc.markdown):
            raise ProtocolValidationError("parent_range_out_of_bounds")
        if parent.content != reading_doc.markdown[parent.start : parent.end]:
            raise ProtocolValidationError("parent_content_mismatch")
        ranges.add(CharRange(document_id, parent.start, parent.end))
    return tuple(sorted(ranges))


def classify_context_coverage(
    reference_sets: Sequence[Sequence[CharRange]], selected_ranges: Sequence[CharRange]
) -> ContextCoverage:
    """Classify complete annotation sets separately from partial mapped evidence."""
    if not reference_sets:
        return ContextCoverage(False, False, 0, 0)
    complete_sets = sum(
        ranges_fully_covered(reference_set, selected_ranges) for reference_set in reference_sets
    )
    distinct_ranges = {item for reference_set in reference_sets for item in reference_set}
    fully_covered = sum(ranges_fully_covered((item,), selected_ranges) for item in distinct_ranges)
    complete = complete_sets > 0
    return ContextCoverage(
        complete_reference=complete,
        partial_evidence=fully_covered > 0 and not complete,
        complete_reference_sets=complete_sets,
        fully_covered_ranges=fully_covered,
    )


def strict_context_coverage(
    reference_sets: Sequence[Sequence[CharRange]],
    selected_ranges: Sequence[CharRange],
    *,
    overflow_first: bool,
) -> ContextCoverage:
    """Apply the registered strict-budget rule before checking full/partial coverage."""
    return classify_context_coverage(
        reference_sets,
        () if overflow_first else selected_ranges,
    )


def validate_registered_sample(papers: Mapping[str, Any]) -> SampleValidationSummary:
    """Validate only pinned sample shape, groups, and paragraph alignment aggregates."""
    validate_protocol_registration()
    if not isinstance(papers, Mapping) or len(papers) != EXPECTED_PAPERS:
        raise ProtocolValidationError("paper_count_mismatch")
    paper_ids = list(papers)
    if any(not isinstance(paper_id, str) or not paper_id for paper_id in paper_ids):
        raise ProtocolValidationError("paper_id_invalid")
    groups = assign_fixed_groups(paper_ids)
    if len(groups) != EXPECTED_GROUPS or any(
        len(group.paper_ids) != GROUP_SIZE for group in groups
    ):
        raise ProtocolValidationError("group_partition_mismatch")

    question_ids: set[str] = set()
    question_count = mapped_paragraphs = eligible = usable_sets = partial_sets = 0
    unmapped = ambiguous = floats = mixed_text_float = 0
    exclusions: Counter[str] = Counter()
    for paper_id, raw_paper in papers.items():
        if not isinstance(raw_paper, Mapping):
            raise ProtocolValidationError("paper_shape_invalid")
        paper_map = build_paper_reading_map(paper_id, raw_paper)
        mapped_paragraphs += len(paper_map.paragraphs)
        raw_questions = raw_paper.get("qas", [])
        if not isinstance(raw_questions, list):
            raise ProtocolValidationError("questions_shape_invalid")
        for question in raw_questions:
            if not isinstance(question, Mapping):
                raise ProtocolValidationError("question_shape_invalid")
            question_id = question.get("question_id")
            if not isinstance(question_id, str) or not question_id or question_id in question_ids:
                raise ProtocolValidationError("question_id_invalid_or_duplicate")
            question_ids.add(question_id)
            query = question.get("question")
            if not isinstance(query, str):
                raise ProtocolValidationError("question_text_shape_invalid")
            mapping = map_reference_sets(paper_map, answer_annotations(question))
            question_count += 1
            usable_sets += len(mapping.usable_reference_sets)
            partial_sets += mapping.counts.get("partial_alignment_sets", 0)
            unmapped += mapping.counts.get("unmapped_evidence_items", 0)
            ambiguous += mapping.counts.get("ambiguous_evidence_items", 0)
            floats += mapping.counts.get("float_evidence_items", 0)
            mixed_text_float += mapping.counts.get("mixed_text_float_annotations", 0)
            if mapping.usable_reference_sets:
                eligible += 1
            elif mapping.exclusion_reason:
                exclusions[mapping.exclusion_reason] += 1

    if question_count != EXPECTED_QUESTIONS:
        raise ProtocolValidationError("question_count_mismatch")
    if len(question_ids) != EXPECTED_QUESTIONS:
        raise ProtocolValidationError("question_id_uniqueness_mismatch")
    sizes = [len(group.paper_ids) for group in groups]
    return SampleValidationSummary(
        status="shape_and_mapping_ok",
        papers=len(papers),
        questions=question_count,
        groups=len(groups),
        group_size_min=min(sizes, default=0),
        group_size_max=max(sizes, default=0),
        mapped_paragraphs=mapped_paragraphs,
        eligible_questions=eligible,
        exclusion_counts=dict(sorted(exclusions.items())),
        usable_reference_sets=usable_sets,
        partial_alignment_sets=partial_sets,
        unmapped_evidence_items=unmapped,
        ambiguous_evidence_items=ambiguous,
        float_evidence_items=floats,
        mixed_text_float_annotations=mixed_text_float,
    )
