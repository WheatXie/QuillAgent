"""Contracts for the static assessment matrix and its QA command."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from qa_lib.assessment import (
    format_assessment_text,
    load_assessment_matrix,
    review_assessment,
    validate_assessment_matrix,
)
from qa_lib.cli import main


def _chunking_summary() -> dict[str, Any]:
    return {
        "run_id": "synthetic-assessment-regression",
        "git": {"commit": "fixture"},
        "status": "passed",
        "steps": [
            {
                "name": "eval:chunking",
                "kind": "offline_eval",
                "status": "passed",
                "exit_code": 0,
                "metrics": [],
            }
        ],
    }


def _chunking_comparison() -> dict[str, Any]:
    keys = ("strategy_d_satisfied", "strategy_d_mrr", "strategy_d_ndcg")
    return {
        "run_id": "synthetic-assessment-regression",
        "git_commit": "fixture",
        "comparisons": [
            {
                "baseline_id": "stage1-chunking-v1",
                "comparable": True,
                "metrics": [
                    {"key": key, "comparable": True, "verdict": "regressed"} for key in keys
                ],
            }
        ],
        "gate": {
            "archive_passed": False,
            "product_eligible": False,
            "failures": [f"stage1-chunking-v1/{key}: 指标退步" for key in keys],
        },
    }


def test_matrix_is_complete_but_quality_without_a_report_is_not_evaluated() -> None:
    """A complete static inventory does not claim quality passed."""
    matrix = load_assessment_matrix()

    assert len(matrix["modules"]) == 21
    assert sum(row["kind"] == "core" for row in matrix["modules"]) == 16
    assert sum(row["kind"] == "extension" for row in matrix["modules"]) == 5

    review = review_assessment(matrix)
    assert review["matrix_complete"] is True
    assert review["quality_status"] == "not_evaluated"
    assert review["evidence_type"] == "static_matrix_only"
    assert review["aggregate_score"] is None
    assert review["product_eligibility"] == "not_assessed"


def test_matrix_rejects_silently_removed_module() -> None:
    """The fixed core and extension ID set rejects a deleted row."""
    matrix = deepcopy(load_assessment_matrix())
    matrix["modules"].pop()

    with pytest.raises(ValueError, match="matrix_module_ids"):
        validate_assessment_matrix(matrix)


def test_matrix_rejects_silently_removed_evidence_reference() -> None:
    """Every row must retain at least one evidence reference."""
    matrix = deepcopy(load_assessment_matrix())
    matrix["modules"][0]["legacy_refs"] = []

    with pytest.raises(ValueError, match="matrix_legacy_refs"):
        validate_assessment_matrix(matrix)


def test_matrix_rejects_nonexistent_evidence_reference() -> None:
    """An arbitrary missing path cannot stand in for evidence."""
    matrix = deepcopy(load_assessment_matrix())
    matrix["modules"][0]["legacy_refs"] = ["eval/does-not-exist.py"]

    with pytest.raises(ValueError, match="matrix_reference_missing"):
        validate_assessment_matrix(matrix)


def test_supplemental_spec_reference_cannot_stand_in_for_technical_evidence() -> None:
    """The optional ignored spec needs a stable technical source beside it."""
    matrix = deepcopy(load_assessment_matrix())
    extension = next(row for row in matrix["modules"] if row["kind"] == "extension")
    extension["legacy_refs"] = ["docs/specs/folio-20261229/EVALUATION.md"]

    with pytest.raises(ValueError, match="matrix_reference_missing"):
        validate_assessment_matrix(matrix)


def test_matrix_rejects_unregistered_suite_id() -> None:
    """The static matrix accepts only IDs registered in the QA catalog."""
    matrix = deepcopy(load_assessment_matrix())
    row = next(row for row in matrix["modules"] if row["id"] == "chunking")
    row["local_run"]["eval_ids"] = ["XYZ-PLACEHOLDER-11"]

    with pytest.raises(ValueError, match="assessment_suite_mapping"):
        validate_assessment_matrix(matrix)


def test_matrix_requires_explicit_reason_for_missing_denominator() -> None:
    """A missing denominator must state why it is unavailable."""
    matrix = deepcopy(load_assessment_matrix())
    extension = next(row for row in matrix["modules"] if row["kind"] == "extension")
    extension["denominators"] = {"status": "not_established", "items": [], "reason": ""}

    with pytest.raises(ValueError, match="denominator_reason"):
        validate_assessment_matrix(matrix)


def test_matrix_rejects_unexplained_missing_numeric_denominator() -> None:
    """Each unknown denominator component needs its own explanation."""
    matrix = deepcopy(load_assessment_matrix())
    row = next(row for row in matrix["modules"] if row["id"] == "document_parse_ocr")
    row["denominators"]["items"][0].pop("null_reason")

    with pytest.raises(ValueError, match="denominator_null_reason"):
        validate_assessment_matrix(matrix)


def test_matrix_rejects_eligible_count_larger_than_its_trial_denominator() -> None:
    """Eligible samples cannot exceed the trial count."""
    matrix = deepcopy(load_assessment_matrix())
    row = next(row for row in matrix["modules"] if row["id"] == "chunking")
    row["denominators"]["items"][0]["eligible"] = 11

    with pytest.raises(ValueError, match="denominator_eligible_exceeds_trials"):
        validate_assessment_matrix(matrix)


def test_executed_suite_cannot_drop_its_evidence_type() -> None:
    """An executed suite must keep its evidence source type."""
    matrix = deepcopy(load_assessment_matrix())
    row = next(row for row in matrix["modules"] if row["id"] == "chunking")
    row["evidence_types"] = []

    with pytest.raises(ValueError, match="matrix_executed_without_evidence"):
        validate_assessment_matrix(matrix)


def test_agent_state_is_recorded_as_executed_synthetic_script_not_live_model() -> None:
    """Local synthetic execution stays distinct from historical live-model evidence."""
    matrix = load_assessment_matrix()
    row = next(row for row in matrix["modules"] if row["id"] == "agent_state_trace")

    assert row["actual_status"] == "executed"
    assert row["local_status"] == "executed"
    assert "live_model" in row["evidence_types"]
    assert row["local_run"]["evidence_types"] == ["synthetic", "local_execution", "frozen_replay"]
    assert "not a live-model run" in row["local_run"]["note"]


def test_candidate_suite_is_separate_from_offline_module_evaluations() -> None:
    """The research-goal candidate is not counted as an offline eval suite."""
    matrix = load_assessment_matrix()
    snapshot = matrix["assessment_snapshot"]
    offline_ids = {eval_id for row in matrix["modules"] for eval_id in row["local_run"]["eval_ids"]}

    assert snapshot["candidate_eval_ids"] == ["research-goal"]
    assert "research-goal" not in offline_ids
    assert snapshot["candidate_passed"] is True
    assert snapshot["product_eligible"] is False
    assert len(offline_ids) == snapshot["offline_eval_suites"] == 24
    assert len(offline_ids | set(snapshot["candidate_eval_ids"])) == snapshot["step_count"] == 25


def test_matching_snapshot_checks_all_suite_ids_and_candidate_gate() -> None:
    """The reviewed snapshot aligns all 24 offline suites and its candidate."""
    matrix = load_assessment_matrix()
    snapshot = matrix["assessment_snapshot"]
    expected = {
        eval_id for row in matrix["modules"] for eval_id in row["local_run"]["eval_ids"]
    } | set(snapshot["candidate_eval_ids"])
    summary = {
        "run_id": snapshot["run_id"],
        "status": "passed",
        "git": {"commit": snapshot["git_commit"]},
        "candidate_gate": {
            "intent": "candidate_admission",
            "scope": snapshot["candidate_scope"],
            "candidate_passed": snapshot["candidate_passed"],
            "product_eligible": snapshot["product_eligible"],
        },
    }

    review = review_assessment(matrix, attached=(summary, {eval_id: {} for eval_id in expected}))

    assert review["run_evidence"]["snapshot_aligned"] is True
    assert review["run_evidence"]["attachment_suite_count"] == 25


def test_matching_snapshot_rejects_missing_mapped_suite() -> None:
    """An incomplete attachment set fails snapshot alignment."""
    matrix = load_assessment_matrix()
    snapshot = matrix["assessment_snapshot"]
    expected = {
        eval_id for row in matrix["modules"] for eval_id in row["local_run"]["eval_ids"]
    } | set(snapshot["candidate_eval_ids"])
    summary = {
        "run_id": snapshot["run_id"],
        "candidate_gate": {
            "intent": "candidate_admission",
            "scope": snapshot["candidate_scope"],
            "candidate_passed": snapshot["candidate_passed"],
            "product_eligible": snapshot["product_eligible"],
        },
    }
    details = {eval_id: {} for eval_id in expected}
    details.pop("qasper-evidence")

    with pytest.raises(ValueError, match="assessment_snapshot_suite_mapping"):
        review_assessment(matrix, attached=(summary, details))


def test_performed_human_review_requires_a_consistent_sample_count() -> None:
    """A performed review requires a positive count within its denominator."""
    matrix = deepcopy(load_assessment_matrix())
    matrix["modules"][0]["human_review"] = {
        "status": "performed",
        "reviewed_cases": 0,
        "denominator": 8,
        "gap": "Fixture inconsistency.",
    }

    with pytest.raises(ValueError, match="human_review_performed_count"):
        validate_assessment_matrix(matrix)


def test_strict_compare_surfaces_declared_metric_regression_without_claiming_recalculation() -> (
    None
):
    """A strict comparison reports regression without claiming item-level scoring."""
    matrix = load_assessment_matrix()
    review = review_assessment(
        matrix, attached=(_chunking_summary(), {}), archive_comparison=_chunking_comparison()
    )

    assert review["matrix_complete"] is True
    assert review["quality_status"] == "archive_regressed"
    assert review["evidence_type"] == "declared_summary_metrics"
    assert review["metric_recalculation"] == "not_performed"
    assert review["archive_compare"]["gate"]["archive_passed"] is False
    assert len(review["archive_compare"]["gate"]["failures"]) == 3
    assert review["aggregate_score"] is None
    assert review["product_eligibility"] == "not_assessed"


def test_cli_without_summary_reports_inventory_only(capsys: pytest.CaptureFixture[str]) -> None:
    """The command reports a complete inventory and unmeasured quality."""

    status = main(["assessment", "--json"])
    output = capsys.readouterr().out
    assert status == 0
    assert '"quality_status": "not_evaluated"' in output
    assert '"matrix_complete": true' in output


def test_human_matrix_output_shows_snapshot_candidate_threshold_and_stability() -> None:
    """Human output exposes per-row threshold and stability context."""
    review = review_assessment(load_assessment_matrix())

    output = format_assessment_text(review)

    assert "非本次报告状态" in output
    assert "candidate_passed=" in output
    assert "稳定性：" in output
    assert "质量门槛：" in output


def test_cli_rejects_missing_summary_attachment(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Invalid attachment evidence fails without echoing the input path."""

    status = main(["assessment", "--summary", str(tmp_path / "summary.json"), "--json"])
    output = capsys.readouterr().out
    assert status == 2
    assert '"quality_status": "archive_incomplete"' in output
    assert '"issues": [' in output
    assert str(tmp_path) not in output
