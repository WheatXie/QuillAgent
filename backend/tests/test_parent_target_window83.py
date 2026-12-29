"""Synthetic-only contract checks for the ticket 83 protocol and window helper."""

from __future__ import annotations

import copy

import eval.parent_target_window83 as window83
import pytest
from eval.chunking_eval import ParentRecord, RetrievedHit, truncate_to_budget
from eval.parent_target_protocol import CharRange, strict_context_coverage
from eval.parent_target_window83 import (
    PairedGroupCounts,
    Window83Error,
    _percentile,
    _skip_overflow_window,
    aggregate_c_over_b_window_cpu_ratio,
    audit_b_c_window_pair,
    c_window_cpu_gate_passes,
    comparison_effective,
    load_registration,
    paired_group_bootstrap,
    registration_json_has_no_duplicate_keys,
    require_splits_disjoint,
    split_identity_overlap,
    synthetic_mapping_summary,
    validate_registration,
)


def _parent(parent_id: str, text: str) -> ParentRecord:
    return ParentRecord(
        parent_id=parent_id,
        document_id="synthetic-doc",
        file_id="synthetic-file",
        start=0,
        end=max(1, len(text)),
        content=text,
        section_path=(),
        source_locators=[],
    )


def _hit(rank: int, child_id: str, parent_id: str) -> RetrievedHit:
    return RetrievedHit(
        rank=rank,
        chunk_id=child_id,
        document_id="synthetic-doc",
        file_id="synthetic-file",
        score=1.0 / rank,
        parent_id=parent_id,
        content=f"synthetic child {child_id}",
        source_locators=[],
    )


def test_registration_is_locked_and_duplicate_json_keys_are_rejected() -> None:
    """Registration meaning is frozen, and duplicate JSON keys cannot be hidden."""
    registration = load_registration()
    locked_hash = validate_registration(registration)
    assert len(locked_hash) == 64
    changed = copy.deepcopy(registration)
    changed["selection"]["group_count"] = 51
    with pytest.raises(Window83Error, match="registration_sha256_mismatch"):
        validate_registration(changed)
    assert registration_json_has_no_duplicate_keys('{"arm":"A","arm":"B"}') is False
    assert registration_json_has_no_duplicate_keys('{"arm":"A","groups":52}') is True


def test_b_and_c_share_order_deduplicate_parents_and_skip_within_budget() -> None:
    """C skips an oversized later parent and keeps earlier/later parents in order."""
    parents = {
        "synthetic-doc": {
            "parent-a": _parent("parent-a", "alpha " * 4),
            "parent-b": _parent("parent-b", "beta " * 7),
            "parent-c": _parent("parent-c", "gamma " * 3),
        }
    }
    hits = (
        _hit(1, "child-a1", "parent-a"),
        _hit(2, "child-a2", "parent-a"),
        _hit(3, "child-b1", "parent-b"),
        _hit(4, "child-b2", "parent-b"),
        _hit(5, "child-c1", "parent-c"),
    )

    audit = audit_b_c_window_pair(hits, parents, token_budget=10)
    c_context, scanned = _skip_overflow_window(hits, parents, token_budget=10)

    assert audit.same_candidate_order
    assert tuple(item.parent_id for item in audit.b_items) == ("parent-a",)
    assert tuple(item.parent_id for item in audit.c_items) == ("parent-a", "parent-c")
    assert audit.b_used_tokens <= 10
    assert audit.c_used_tokens == 10
    assert audit.c_scanned_hits == 5
    assert scanned == 5
    assert c_context.items[0].matched_child_ids == ("child-a1", "child-a2")
    assert audit.c_items[0].tokens == audit.b_items[0].tokens
    assert audit.b_window_cpu_ns >= 0
    assert audit.c_window_cpu_ns >= 0


def test_first_parent_overflow_is_strictly_empty_and_missing_d_parent_fails_closed() -> None:
    """First-item native fallback is separate, and D never falls back to child text."""
    oversized = _parent("parent-large", "oversized " * 20)
    parents = {
        "synthetic-doc": {
            "parent-large": oversized,
            "parent-next": _parent("parent-next", "next " * 2),
        }
    }
    hits = (
        _hit(1, "child-large-1", "parent-large"),
        _hit(2, "child-large-2", "parent-large"),
        _hit(3, "child-next", "parent-next"),
    )
    audit = audit_b_c_window_pair(hits, parents, token_budget=10)
    b_context = truncate_to_budget(hits, parents, token_budget=10)
    c_context, scanned = _skip_overflow_window(hits, parents, token_budget=10)
    assert audit.b_overflow_first and audit.c_overflow_first
    assert audit.b_used_tokens > 10 and audit.c_used_tokens > 10
    assert b_context.items[0].matched_child_ids == ("child-large-1", "child-large-2")
    assert c_context.items[0].matched_child_ids == b_context.items[0].matched_child_ids
    assert scanned == 3
    strict = strict_context_coverage(
        ((CharRange("synthetic-doc", 0, 4),),),
        (CharRange("synthetic-doc", 0, 100),),
        overflow_first=True,
    )
    assert not strict.complete_reference

    with pytest.raises(Window83Error, match="d_parent_missing"):
        audit_b_c_window_pair(hits, {"synthetic-doc": {}}, token_budget=10)


def test_zero_resolution_per_question_is_preserved_and_zero_aggregate_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clock that does not advance leaves a zero observation for aggregate gating."""
    monkeypatch.setattr(window83.time, "process_time_ns", lambda: 100)
    audit = audit_b_c_window_pair((), {}, token_budget=10)
    assert audit.b_window_cpu_ns == 0
    assert audit.c_window_cpu_ns == 0
    with pytest.raises(Window83Error, match="window_cpu_measurement_invalid"):
        aggregate_c_over_b_window_cpu_ratio(audit.b_window_cpu_ns, audit.c_window_cpu_ns)
    with pytest.raises(Window83Error, match="window_cpu_measurement_invalid"):
        aggregate_c_over_b_window_cpu_ratio(100, 0)
    with pytest.raises(Window83Error, match="window_cpu_measurement_invalid"):
        c_window_cpu_gate_passes(100, 0)


def test_overlap_gate_uses_only_normalized_ids_and_titles_and_returns_counts() -> None:
    """A literal overlap is caught without returning any identifier or title."""
    overlap = split_identity_overlap(
        {"paper-a": {"title": "  Ｔitle   One "}},
        {"paper-a": {"title": "Other"}},
        {"paper-b": {"title": "title one"}},
    )
    assert overlap.paper_id_count == 1
    assert overlap.normalized_title_count == 1
    assert "paper-a" not in repr(overlap)
    assert "title one" not in repr(overlap)
    with pytest.raises(Window83Error, match="split_overlap_detected"):
        require_splits_disjoint(
            {"paper-a": {"title": "  Ｔitle   One "}},
            {"paper-a": {"title": "Other"}},
            {"paper-b": {"title": "title one"}},
        )


def test_mapping_float_unmapped_and_ambiguous_rules_use_only_synthetic_literals() -> None:
    """Existing mapping seams keep text/FLOAT, duplicate, and missing cases separate."""
    usable_sets, mixed_float, unmapped_and_ambiguous = synthetic_mapping_summary()
    assert usable_sets == 1
    assert mixed_float == 1
    assert unmapped_and_ambiguous == 2
    assert "Synthetic evidence" not in repr((usable_sets, mixed_float, unmapped_and_ambiguous))


def test_bootstrap_uses_52_groups_fixed_seed_and_bonferroni_quantile_edges() -> None:
    """Both paired contrasts are deterministic and use the registered tail fractions."""
    groups = [PairedGroupCounts(eligible=10, a_successes=4, b_successes=5, c_successes=6)] * 52
    first = paired_group_bootstrap(groups)
    second = paired_group_bootstrap(groups)
    assert first == second
    assert first.seed == 830_084
    assert first.iterations == 10_000
    assert first.a_vs_b.point_difference == pytest.approx(0.1)
    assert first.b_vs_c.point_difference == pytest.approx(0.1)
    assert first.a_vs_b.lower_97_5 == pytest.approx(0.1)
    assert first.b_vs_c.upper_97_5 == pytest.approx(0.1)
    assert first.a_vs_b.valid_replicates == 10_000
    assert _percentile((0.0, 1.0, 2.0, 3.0), 0.25) == pytest.approx(0.75)
    assert _percentile(tuple(float(i) for i in range(100)), 0.0125) == pytest.approx(1.2375)
    assert comparison_effective(0.02, 0.0001, 0.02, True)
    assert not comparison_effective(0.02, 0.0001, 0.02, False)
    assert not comparison_effective(0.019, 0.0001, 0.02, True)
    assert aggregate_c_over_b_window_cpu_ratio(100, 250) == pytest.approx(2.5)
    assert c_window_cpu_gate_passes(100, 300)
    assert not c_window_cpu_gate_passes(100, 301)
