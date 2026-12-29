"""Synthetic-only contracts for the anonymous ticket 84 runner and verifier."""

from __future__ import annotations

import json
import time
from copy import deepcopy
from pathlib import Path
from typing import Any

import eval.parent_target_window84_run as window84
import pytest
from eval.parent_target_window84_snapshot import _validate_group, recompute_snapshot


def _synthetic_papers() -> dict[str, dict[str, Any]]:
    """Build 52 fixed groups of eight papers without consulting source data."""
    evidence = "Literal synthetic evidence anchor for the window runner."
    papers: dict[str, dict[str, Any]] = {}
    for index in range(416):
        questions: list[dict[str, Any]] = []
        if index == 0:
            questions = [
                {
                    "question_id": "synthetic-private-question-id",
                    "question": "What marks the synthetic evidence anchor?",
                    "answers": [{"answer": {"unanswerable": False, "evidence": [evidence]}}],
                },
                {
                    "question_id": "synthetic-private-exclusion-id",
                    "question": "Which detail is intentionally unavailable?",
                    "answers": [{"answer": {"unanswerable": True, "evidence": []}}],
                },
            ]
        papers[f"synthetic-paper-{index:03d}"] = {
            "title": f"Synthetic title {index}",
            "full_text": [
                {
                    "section_name": "Synthetic result",
                    "paragraphs": [
                        evidence if index == 0 else f"Neutral synthetic paragraph {index}."
                    ],
                }
            ],
            "qas": questions,
        }
    return papers


def _eligible_group_snapshot(tmp_path: Path) -> dict[str, Any]:
    archive = tmp_path / "group-controls.json"
    started = time.monotonic()
    return window84.execute_dataset(
        _synthetic_papers(),
        archive_path=archive,
        run_mode="synthetic_fixture",
        started_mono=started,
        deadline_mono=started + 300,
        expected_papers=416,
        expected_questions=2,
        expected_eligible_questions=1,
        expected_groups=52,
    )


def test_runner_keeps_only_group_aggregates_and_retrieves_shared_b_candidates_once(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One eligible question uses A and B retrievals; C shares B's ordered hits."""
    real_search = window84.parent_run.BM25Index.search
    search_count = 0

    def counted_search(self: object, query: str, *, top_n: int) -> tuple[list[object], float]:
        nonlocal search_count
        search_count += 1
        return real_search(self, query, top_n=top_n)  # type: ignore[arg-type]

    monkeypatch.setattr(window84.parent_run.BM25Index, "search", counted_search)
    archive = tmp_path / "snapshot.json"
    started = time.monotonic()
    snapshot = window84.execute_dataset(
        _synthetic_papers(),
        archive_path=archive,
        run_mode="synthetic_fixture",
        started_mono=started,
        deadline_mono=started + 300,
        expected_papers=416,
        expected_questions=2,
        expected_eligible_questions=1,
        expected_groups=52,
    )

    assert snapshot["status"] == "completed", snapshot["failure_code"]
    assert snapshot["counts"]["eligible_questions"] == 1
    assert snapshot["counts"]["exclusions"] == {"unanswerable_only": 1}
    assert snapshot["counts"]["physical_bm25_calls"] == {
        "A": 1,
        "B": 1,
        "C_additional": 0,
        "total": 2,
    }
    assert snapshot["counts"]["logical_arm_candidate_uses"] == 3
    assert search_count == 2
    assert len(snapshot["groups"]) == 52
    assert sum(group["eligible"] for group in snapshot["groups"]) == 1
    assert sum(sum(group["transitions"]["A_to_B"].values()) for group in snapshot["groups"]) == 1
    assert sum(sum(group["transitions"]["B_to_C"].values()) for group in snapshot["groups"]) == 1
    assert sum(group["audit"]["shared_order_pairs"] for group in snapshot["groups"]) == 1
    assert snapshot["summary"]["regression_patterns"]["A_to_B"]["no_observed_pair_delta"] == 1
    assert (
        sum(snapshot["groups"][0]["failure_modes"]["A"].values())
        == snapshot["groups"][0]["processed_eligible"]
    )

    encoded = archive.read_text(encoding="ascii")
    assert "synthetic-private-question-id" not in encoded
    assert "synthetic-private-exclusion-id" not in encoded
    assert "What marks the synthetic evidence anchor?" not in encoded
    assert "Literal synthetic evidence anchor" not in encoded
    assert "rows.jsonl" not in encoded
    assert not archive.with_name("rows.jsonl").exists()
    assert recompute_snapshot(archive)["eligible_denominator"] == 1


def test_anonymous_recompute_rejects_hash_or_group_transition_tampering(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """The verifier checks pinned member hashes and aggregate transition sums."""
    archive = tmp_path / "snapshot.json"
    started = time.monotonic()
    snapshot = window84.execute_dataset(
        _synthetic_papers(),
        archive_path=archive,
        run_mode="synthetic_fixture",
        started_mono=started,
        deadline_mono=started + 300,
        expected_papers=416,
        expected_questions=2,
        expected_eligible_questions=1,
        expected_groups=52,
    )
    recomputed = recompute_snapshot(archive)
    assert recomputed["eligible_denominator"] == 1
    assert recomputed["group_count"] == 52
    assert recomputed["bootstrap"]["seed"] == 830084
    assert "A_vs_C" not in json.dumps(recomputed)

    tampered = json.loads(json.dumps(snapshot))
    tampered["source"]["selected_member_sha256"] = "0" * 64
    bad_hash = tmp_path / "bad-hash.json"
    bad_hash.write_text(json.dumps(tampered), encoding="ascii")
    with pytest.raises(window84.Run84Error, match="source_member_pin_mismatch"):
        recompute_snapshot(bad_hash)

    tampered = json.loads(json.dumps(snapshot))
    group = next(row for row in tampered["groups"] if row["eligible"])
    group["transitions"]["B_to_C"]["strict_to_outside"] += 1
    bad_transition = tmp_path / "bad-transition.json"
    bad_transition.write_text(json.dumps(tampered), encoding="ascii")
    with pytest.raises(window84.Run84Error, match="group_transition_conservation_failed"):
        recompute_snapshot(bad_transition)

    tampered = json.loads(json.dumps(snapshot))
    group = next(row for row in tampered["groups"] if row["eligible"])
    table = group["transitions"]["A_to_B"]
    observed = next(key for key, count in table.items() if count)
    table[observed] -= 1
    table["outside_to_outside"] += 1
    bad_marginal = tmp_path / "bad-marginal.json"
    bad_marginal.write_text(json.dumps(tampered), encoding="ascii")
    with pytest.raises(window84.Run84Error, match="group_transition_marginal_mismatch"):
        recompute_snapshot(bad_marginal)


def test_group_aggregate_window_cpu_gate_allows_zero_per_question_cost() -> None:
    """A zero observation is retained; only the aggregate B/C totals are gated."""
    assert window84.aggregate_window_cpu_gate([0, 100], [0, 250]) == (2.5, True)
    assert window84.aggregate_window_cpu_gate([0, 0], [0, 0]) == (None, False)


def test_invalid_single_use_authorization_creates_no_formal_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A rehearsal marker is rejected before source access or run-root creation."""
    marker_path = tmp_path / "authorization.json"
    root = tmp_path / "formal-root"
    marker_path.write_text(
        json.dumps(
            {
                "authorization_id": "qasper-test-v0.3-window84-single-use.v1",
                "status": "rehearsal",
                "base_protocol_sha256": "6cf828dfb37219d9a299d306338113dcadc6ae2fa38ddf906acc7d59f8e4d271",
                "interpretation_sha256": window84.INTERPRETATION_SHA256,
                "runner_snapshot_sha256": "0" * 64,
                "measurement_root_key": window84.MEASUREMENT_ROOT_KEY,
                "synthetic_tests_passed_at_utc": "2026-12-29T00:00:00Z",
                "formal_run_authorized": False,
            }
        ),
        encoding="ascii",
    )
    monkeypatch.setattr(window84, "AUTHORIZATION_PATH", marker_path)
    monkeypatch.setattr(window84, "MEASUREMENT_ROOT", root)
    monkeypatch.setattr(
        window84.window83,
        "_read_test_papers",
        lambda: pytest.fail("the rejected marker must not open the registered source"),
    )

    assert window84.main(["--run-local"]) == 2
    assert "single_use_authorization_mismatch" in capsys.readouterr().out
    assert not root.exists()
    assert not (root / "run.lock").exists()


def test_preflight_failure_preserves_locked_denominator_and_missing_gap(tmp_path: Path) -> None:
    """A registered preflight failure reports all 1289 expected questions as missing."""
    archive = tmp_path / "snapshot.json"
    started = time.monotonic()
    snapshot = window84.write_preflight_gap_snapshot(
        archive,
        started_at_utc="2026-12-29T00:00:00Z",
        started_mono=started,
        failure_code="source_member_pin_mismatch",
        lock_sha256="a" * 64,
    )
    summary = recompute_snapshot(archive)
    assert snapshot["status"] == "failed"
    assert summary["eligible_denominator"] == 1289
    assert summary["completed_eligible"] == 0
    assert summary["missing_eligible"] == 1289
    assert summary["physical_bm25_calls"]["total"] == 0
    assert summary["qualification_state"] == "locked_expected_not_observed"


def test_group_reviewer_rejects_transition_pattern_budget_and_scan_counterexamples(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Adversarial group-only mutations must fail the exact audit invariant."""
    snapshot = _eligible_group_snapshot(tmp_path)
    source = next(row for row in snapshot["groups"] if row["eligible"])

    wrong_pattern = deepcopy(source)
    wrong_pattern["regression_patterns"]["B_to_C"]["both_strict"] = 0
    wrong_pattern["regression_patterns"]["B_to_C"]["both_non_strict"] = 1
    with pytest.raises(window84.Run84Error, match="b_to_c_pattern_transition_mismatch"):
        _validate_group(wrong_pattern)

    strict_regression = deepcopy(source)
    strict_regression["arms"]["C"]["strict_complete"] = 0
    strict_regression["arms"]["C"]["strict_partial"] = 1
    strict_regression["arms"]["C"]["native_complete"] = 0
    strict_regression["failure_modes"]["C"]["strict_complete"] = 0
    strict_regression["failure_modes"]["C"]["top50_reachable_not_fully_windowed"] = 1
    strict_regression["transitions"]["B_to_C"]["strict_to_strict"] = 0
    strict_regression["transitions"]["B_to_C"]["strict_to_partial"] = 1
    strict_regression["regression_patterns"]["B_to_C"]["both_strict"] = 0
    strict_regression["regression_patterns"]["B_to_C"]["strict_regression"] = 1
    with pytest.raises(window84.Run84Error, match="b_to_c_state_monotonicity_failed"):
        _validate_group(strict_regression)

    partial_to_outside = deepcopy(source)
    partial_to_outside["arms"]["B"]["strict_complete"] = 0
    partial_to_outside["arms"]["B"]["strict_partial"] = 1
    partial_to_outside["arms"]["B"]["native_complete"] = 0
    partial_to_outside["arms"]["C"]["strict_complete"] = 0
    partial_to_outside["arms"]["C"]["strict_outside"] = 1
    partial_to_outside["arms"]["C"]["native_complete"] = 0
    partial_to_outside["failure_modes"]["B"]["strict_complete"] = 0
    partial_to_outside["failure_modes"]["B"]["top50_reachable_not_fully_windowed"] = 1
    partial_to_outside["failure_modes"]["C"]["strict_complete"] = 0
    partial_to_outside["failure_modes"]["C"]["outside_top50"] = 1
    partial_to_outside["transitions"]["A_to_B"]["strict_to_strict"] = 0
    partial_to_outside["transitions"]["A_to_B"]["strict_to_partial"] = 1
    partial_to_outside["transitions"]["B_to_C"]["strict_to_strict"] = 0
    partial_to_outside["transitions"]["B_to_C"]["partial_to_outside"] = 1
    partial_to_outside["regression_patterns"]["A_to_B"]["no_observed_pair_delta"] = 0
    partial_to_outside["regression_patterns"]["A_to_B"]["window_only_delta"] = 1
    partial_to_outside["a_to_b_regressions"]["b_top50_reachable_not_fully_windowed"] = 1
    partial_to_outside["regression_patterns"]["B_to_C"]["both_strict"] = 0
    partial_to_outside["regression_patterns"]["B_to_C"]["both_non_strict"] = 1
    with pytest.raises(window84.Run84Error, match="b_to_c_state_monotonicity_failed"):
        _validate_group(partial_to_outside)

    too_few_c_items = deepcopy(source)
    too_few_c_items["audit"]["c_parent_items_total"] -= 1
    with pytest.raises(window84.Run84Error, match="group_audit_bound_invalid"):
        _validate_group(too_few_c_items)

    max_over_total = deepcopy(source)
    max_over_total["audit"]["max_scanned_hits_per_question"] += 1
    with pytest.raises(window84.Run84Error, match="group_audit_bound_invalid"):
        _validate_group(max_over_total)

    scan_total_over_cap = deepcopy(source)
    scan_total_over_cap["audit"]["scanned_hits_total"] = 51
    with pytest.raises(window84.Run84Error, match="group_audit_bound_invalid"):
        _validate_group(scan_total_over_cap)

    native_success_outside_overflow = deepcopy(source)
    native_success_outside_overflow["arms"]["A"]["strict_complete"] = 0
    native_success_outside_overflow["arms"]["A"]["strict_partial"] = 1
    with pytest.raises(window84.Run84Error, match="arm_overflow_accounting_failed"):
        _validate_group(native_success_outside_overflow)

    overflow_more_than_processed = deepcopy(source)
    overflow_more_than_processed["arms"]["A"]["overflow_first"] = 2
    with pytest.raises(window84.Run84Error, match="arm_overflow_accounting_failed"):
        _validate_group(overflow_more_than_processed)

    over_budget_without_overflow = deepcopy(source)
    over_budget_without_overflow["arms"]["A"]["used_tokens_total"] = 1501
    with pytest.raises(window84.Run84Error, match="arm_token_budget_accounting_failed"):
        _validate_group(over_budget_without_overflow)

    b_c_overflow_mismatch = deepcopy(source)
    b_c_overflow_mismatch["arms"]["B"]["strict_complete"] = 0
    b_c_overflow_mismatch["arms"]["B"]["strict_partial"] = 1
    b_c_overflow_mismatch["arms"]["B"]["overflow_first"] = 1
    b_c_overflow_mismatch["arms"]["B"]["extra_estimated_tokens"] = 100
    b_c_overflow_mismatch["arms"]["B"]["overflow_native_tokens_total"] = 1600
    b_c_overflow_mismatch["arms"]["B"]["used_tokens_total"] = 1600
    b_c_overflow_mismatch["failure_modes"]["B"]["strict_complete"] = 0
    b_c_overflow_mismatch["failure_modes"]["B"]["first_parent_overflow"] = 1
    b_c_overflow_mismatch["transitions"]["A_to_B"]["strict_to_strict"] = 0
    b_c_overflow_mismatch["transitions"]["A_to_B"]["strict_to_partial"] = 1
    b_c_overflow_mismatch["transitions"]["B_to_C"]["strict_to_strict"] = 0
    b_c_overflow_mismatch["transitions"]["B_to_C"]["partial_to_strict"] = 1
    b_c_overflow_mismatch["regression_patterns"]["A_to_B"]["no_observed_pair_delta"] = 0
    b_c_overflow_mismatch["regression_patterns"]["A_to_B"]["window_only_delta"] = 1
    b_c_overflow_mismatch["regression_patterns"]["B_to_C"]["both_strict"] = 0
    b_c_overflow_mismatch["regression_patterns"]["B_to_C"]["strict_gain"] = 1
    b_c_overflow_mismatch["a_to_b_regressions"]["b_first_parent_overflow"] = 1
    with pytest.raises(window84.Run84Error, match="b_to_c_overflow_mismatch"):
        _validate_group(b_c_overflow_mismatch)
