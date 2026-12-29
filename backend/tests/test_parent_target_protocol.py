"""Synthetic public-seam tests for the registered parent-target protocol."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest
from eval.chunking_eval import BM25Index, ChunkRecord, ParentRecord, truncate_to_budget
from eval.parent_target_protocol import (
    CharRange,
    ProtocolValidationError,
    answer_annotations,
    assign_fixed_groups,
    build_paper_reading_map,
    load_registration,
    map_reference_sets,
    parent_ranges_for_ids,
    ranges_fully_covered,
    strict_context_coverage,
    validate_protocol_registration,
)

from quill_agent.chunking import chunk_reading_doc


def test_fixed_groups_ignore_input_order_and_use_whole_papers() -> None:
    """Cluster membership is stable when source enumeration order changes."""
    paper_ids = [f"paper-{index:02d}" for index in range(16)]
    forward = assign_fixed_groups(paper_ids, group_size=8)
    reverse = assign_fixed_groups(list(reversed(paper_ids)), group_size=8)

    assert forward == reverse
    assert len(forward) == 2
    assert all(len(group.paper_ids) == 8 for group in forward)
    assert {paper_id for group in forward for paper_id in group.paper_ids} == set(paper_ids)


def test_protocol_file_matches_executable_choices_and_rejects_drift() -> None:
    """The checked-in protocol locks the same source, arms, denominator, and caps."""
    registered = load_registration()
    validate_protocol_registration(registered)

    reordered = dict(reversed(list(registered.items())))
    validate_protocol_registration(reordered)

    changed_cases = []
    changed = copy.deepcopy(registered)
    changed["task"]["arms"][0]["strategy"] = "C"
    changed_cases.append(changed)
    changed = copy.deepcopy(registered)
    changed["decision_and_cost"]["cost_caps"]["total_wall_clock_seconds"] = False
    changed_cases.append(changed)
    changed = copy.deepcopy(registered)
    changed["stop_conditions"].append("new rule")
    changed_cases.append(changed)
    changed = copy.deepcopy(registered)
    changed["denominators_and_metrics"]["primary_metric"] = "different target"
    changed_cases.append(changed)
    changed = copy.deepcopy(registered)
    changed["denominators_and_metrics"]["uncertainty"] = "different seed or interval"
    changed_cases.append(changed)
    changed = copy.deepcopy(registered)
    changed["task"]["budget_vector"]["top_n_per_call"] = 0
    changed_cases.append(changed)
    for candidate in changed_cases:
        with pytest.raises(ProtocolValidationError, match="registration_sha256_mismatch"):
            validate_protocol_registration(candidate)


def test_paper_mapping_keeps_complete_unicode_paragraph_ranges() -> None:
    """Offsets address the full raw paragraph, including internal newlines."""
    body = "First line with café.\nSecond line keeps the full paragraph."
    paper_map = build_paper_reading_map(
        "synthetic-paper",
        {"full_text": [{"section_name": "Method", "paragraphs": [body, "Other evidence."]}]},
    )

    paragraph = paper_map.paragraphs[0]
    assert (
        paper_map.reading_doc.markdown[paragraph.char_range.start : paragraph.char_range.end]
        == body
    )
    assert "# Method" in paper_map.reading_doc.markdown
    assert paragraph.char_range.start > paper_map.reading_doc.markdown.index("# Method")
    assert paragraph.char_range.end - paragraph.char_range.start == len(body)


def test_reference_sets_stay_separate_and_incomplete_alignment_is_not_usable() -> None:
    """A partial annotation cannot be merged into a different complete set."""
    paper_map = build_paper_reading_map(
        "synthetic-paper",
        {
            "full_text": [
                {"section_name": "Results", "paragraphs": ["Alpha evidence.", "Beta evidence."]}
            ]
        },
    )
    annotations = answer_annotations(
        {
            "answers": [
                {
                    "answer": {
                        "unanswerable": False,
                        "evidence": ["Alpha evidence.", "Beta evidence."],
                    }
                },
                {
                    "answer": {
                        "unanswerable": False,
                        "evidence": ["Beta evidence."],
                    }
                },
                {
                    "answer": {
                        "unanswerable": False,
                        "evidence": ["Alpha evidence.", "Missing paragraph."],
                    }
                },
            ]
        }
    )
    mapping = map_reference_sets(paper_map, annotations)

    assert len(mapping.usable_reference_sets) == 2
    assert len(mapping.usable_reference_sets[0]) == 2
    assert len(mapping.usable_reference_sets[1]) == 1
    assert mapping.counts["partial_alignment_sets"] == 1
    assert mapping.counts["unmapped_evidence_items"] == 1
    assert mapping.exclusion_reason is None


def test_duplicate_paragraph_alignment_is_ambiguous_and_never_credited() -> None:
    """Repeated normalized paragraphs never create a guessed gold location."""
    paper_map = build_paper_reading_map(
        "synthetic-paper",
        {
            "full_text": [
                {"section_name": "A", "paragraphs": ["Repeated evidence."]},
                {"section_name": "B", "paragraphs": ["Repeated evidence."]},
            ]
        },
    )
    mapping = map_reference_sets(
        paper_map,
        ({"unanswerable": False, "evidence": ["Repeated evidence."]},),
    )

    assert mapping.usable_reference_sets == ()
    assert mapping.counts["ambiguous_evidence_items"] == 1
    assert mapping.exclusion_reason == "ambiguous_only"


def test_unanswerable_annotations_are_excluded_but_answerable_alternatives_remain() -> None:
    """Unanswerable evidence cannot create an eligible answer reference set."""
    paper_map = build_paper_reading_map(
        "synthetic-paper",
        {"full_text": [{"section_name": "Results", "paragraphs": ["Visible result."]}]},
    )
    only_unanswerable = map_reference_sets(
        paper_map, ({"unanswerable": True, "evidence": ["Visible result."]},)
    )
    mixed_annotations = map_reference_sets(
        paper_map,
        (
            {"unanswerable": True, "evidence": ["Visible result."]},
            {"unanswerable": False, "evidence": ["Visible result."]},
        ),
    )

    assert only_unanswerable.usable_reference_sets == ()
    assert only_unanswerable.exclusion_reason == "unanswerable_only"
    assert len(mixed_annotations.usable_reference_sets) == 1


def test_mixed_text_and_float_is_counted_but_only_text_is_mapped() -> None:
    """Text coverage does not imply that a figure or table was fully recovered."""
    paper_map = build_paper_reading_map(
        "synthetic-paper",
        {"full_text": [{"section_name": "Results", "paragraphs": ["Visible result."]}]},
    )
    mapping = map_reference_sets(
        paper_map,
        ({"unanswerable": False, "evidence": ["Visible result.", "FLOAT SELECTED table 1"]},),
    )

    assert len(mapping.usable_reference_sets) == 1
    assert mapping.counts["mixed_text_float_annotations"] == 1
    assert mapping.counts["float_evidence_items"] == 1


def test_malformed_evidence_and_unanswerable_flags_fail_closed() -> None:
    """Schema errors never silently alter the registered eligible denominator."""
    paper_map = build_paper_reading_map(
        "synthetic-paper",
        {"full_text": [{"section_name": "Results", "paragraphs": ["Visible result."]}]},
    )

    with pytest.raises(ProtocolValidationError, match="evidence_item_shape_invalid"):
        map_reference_sets(paper_map, ({"unanswerable": False, "evidence": [None]},))
    with pytest.raises(ProtocolValidationError, match="unanswerable_flag_shape_invalid"):
        map_reference_sets(paper_map, ({"unanswerable": "false", "evidence": []},))
    with pytest.raises(ProtocolValidationError, match="unanswerable_flag_shape_invalid"):
        map_reference_sets(paper_map, ({"evidence": []},))
    with pytest.raises(ProtocolValidationError, match="evidence_shape_invalid"):
        map_reference_sets(paper_map, ({"unanswerable": False, "evidence": None},))
    with pytest.raises(ProtocolValidationError, match="evidence_shape_invalid"):
        map_reference_sets(paper_map, ({"unanswerable": False},))


def test_ranges_require_full_same_document_coverage_and_overflow_is_empty() -> None:
    """Coverage needs every character, and strict overflow contributes no range."""
    required = CharRange("paper-a", 10, 20)
    touching = (CharRange("paper-a", 10, 15), CharRange("paper-a", 15, 20))
    wrong_document = (CharRange("paper-b", 10, 30),)

    assert ranges_fully_covered((required,), touching)
    assert not ranges_fully_covered((required,), (CharRange("paper-a", 10, 19),))
    assert not ranges_fully_covered((required,), wrong_document)
    strict = strict_context_coverage(
        ((required,),), (CharRange("paper-a", 10, 20),), overflow_first=True
    )
    native = strict_context_coverage(
        ((required,),), (CharRange("paper-a", 10, 20),), overflow_first=False
    )
    assert not strict.complete_reference
    assert native.complete_reference
    partial = strict_context_coverage(
        ((required, CharRange("paper-a", 30, 40)),),
        (required,),
        overflow_first=False,
    )
    assert not partial.complete_reference
    assert partial.partial_evidence


def test_real_d_chunker_bm25_and_budget_seams_accept_synthetic_paper() -> None:
    """Both parent targets reuse D, BM25 top-50, parent resolution, and truncation."""
    paragraph_texts = [
        f"synthetic marker-{index:02d}. " + ("ordinary context words. " * 24) for index in range(16)
    ]
    paper_map = build_paper_reading_map(
        "synthetic-paper",
        {"full_text": [{"section_name": "Results", "paragraphs": paragraph_texts}]},
    )
    chunks_1000 = chunk_reading_doc(
        paper_map.reading_doc, strategy="D", doc_title="", parent_target_chars=1000
    )
    chunks_1800 = chunk_reading_doc(
        paper_map.reading_doc, strategy="D", doc_title="", parent_target_chars=1800
    )
    assert chunks_1000.chunks
    assert chunks_1800.chunks
    assert len(chunks_1000.parents) > len(chunks_1800.parents)

    doc_id = paper_map.document_id
    records = [
        ChunkRecord(
            chunk_id=chunk.chunk_id,
            strategy="D",
            document_id=doc_id,
            file_id=chunk.file_id,
            start=chunk.start,
            end=chunk.end,
            content=chunk.content,
            search_text=chunk.search_text,
            section_path=chunk.section_path,
            parent_id=chunk.parent_id,
            source_locators=list(chunk.source_locators),
        )
        for chunk in chunks_1000.chunks
    ]
    parents = {
        parent_id: ParentRecord(
            parent_id=parent.parent_id,
            document_id=doc_id,
            file_id=parent.file_id,
            start=parent.start,
            end=parent.end,
            content=parent.content,
            section_path=parent.section_path,
            source_locators=list(parent.source_locators),
        )
        for parent_id, parent in chunks_1000.parents.items()
    }
    hits, _ = BM25Index(records).search("synthetic marker-07", top_n=50)
    context = truncate_to_budget(hits, {doc_id: parents}, token_budget=1500)
    selected_ranges = parent_ranges_for_ids(
        [(item.document_id, item.parent_id) for item in context.items],
        {doc_id: parents},
        {doc_id: paper_map.reading_doc},
    )

    assert hits
    assert len(hits) <= 50
    assert context.used_tokens <= 1500 or context.overflow_first
    assert all(item.parent_id in parents for item in context.items if item.parent_id is not None)
    assert all(item.document_id == doc_id for item in selected_ranges)

    parent_id, parent = next(iter(parents.items()))
    invalid_parent = replace(parent, content=parent.content + " altered")
    with pytest.raises(ProtocolValidationError, match="parent_content_mismatch"):
        parent_ranges_for_ids(
            [(doc_id, parent_id)],
            {doc_id: {parent_id: invalid_parent}},
            {doc_id: paper_map.reading_doc},
        )
