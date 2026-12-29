"""QASPER evidence alignment/scoring contract on text-free literal fixtures."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qasper_evidence as qasper


def test_alignment_separates_unique_float_unmapped_and_ambiguous_evidence() -> None:
    """Keep non-paragraph evidence out of unique paragraph alignment."""
    aligned = qasper.align_annotations(
        ["The relevant paragraph.", "Repeated passage.", "Repeated passage."],
        [
            {
                "unanswerable": False,
                "evidence": [
                    "The  relevant\nparagraph.",
                    "FLOAT SELECTED: Table 1",
                    "not present in the paper",
                    "Repeated passage.",
                ],
            }
        ],
    )

    assert aligned["category"] == "eligible_text"
    assert aligned["reference_paragraph_ids"] == [[0]]
    assert aligned["counts"] == {
        "text_evidence": 3,
        "unique_text_evidence": 1,
        "float_evidence": 1,
        "unmapped_text_evidence": 1,
        "ambiguous_text_evidence": 1,
        "unanswerable_annotations": 0,
        "empty_annotations": 0,
    }


def test_alignment_does_not_credit_ambiguous_or_float_only_text() -> None:
    """Repeated text and float-only support are not paragraph retrieval targets."""
    ambiguous = qasper.align_annotations(
        ["same", "same"], [{"unanswerable": False, "evidence": ["same"]}]
    )
    floats = qasper.align_annotations(
        ["body"], [{"unanswerable": False, "evidence": ["FLOAT SELECTED: Figure 2"]}]
    )

    assert ambiguous["category"] == "ambiguous_only"
    assert ambiguous["reference_paragraph_ids"] == []
    assert floats["category"] == "float_only"
    assert floats["counts"]["float_evidence"] == 1


def test_best_reference_scores_do_not_fabricate_a_merged_annotation() -> None:
    """Keep annotators separate and report conservative union coverage too."""
    scores = qasper.score_ranked_paragraphs(
        ranked_ids=[1, 9],
        reference_ids=[[1, 2], [3]],
        top_k=2,
    )

    assert scores["best_reference_recall"] == pytest.approx(0.5)
    assert scores["best_reference_f1"] == pytest.approx(0.5)
    assert scores["best_reference_mrr"] == pytest.approx(1.0)
    assert scores["union_hit"] is True
    assert scores["union_recall"] == pytest.approx(1 / 3)


def test_rankings_are_built_inside_each_paper_scope() -> None:
    """A passage from a second paper cannot leak into the first paper's index."""
    question = [{"question_id": "q1", "question": "foreignneedle"}]
    first, _, _, _ = qasper.rank_paper_questions(
        "paper-a", [("local passage", "Methods")], question, with_section=False
    )
    second, _, _, _ = qasper.rank_paper_questions(
        "paper-b", [("foreignneedle target passage", "Methods")], question, with_section=False
    )

    assert list(first.values()) == [[]]
    assert list(second.values()) == [[0]]


def test_snapshot_validator_rejects_injected_question_text() -> None:
    """A synthetic privacy negative control fails before a text field can be accepted."""
    snapshot = qasper.load_snapshot()
    snapshot["cases"][0]["question"] = "privacy-control fixture"

    with pytest.raises(ValueError, match="raw QASPER text"):
        qasper.validate_snapshot(snapshot)


def test_snapshot_validator_accepts_absent_attempt_history() -> None:
    """A future run can omit earlier attempts instead of inheriting this run's history."""
    snapshot = qasper.load_snapshot()
    snapshot.pop("execution_attempts", None)

    qasper.validate_snapshot(snapshot)


def test_snapshot_validator_rejects_fabricated_attempt_history() -> None:
    """A saved historical recovery log cannot claim that an aborted run emitted scores."""
    snapshot = qasper.load_snapshot()
    snapshot["execution_attempts"][0]["scores_saved_or_emitted"] = True

    with pytest.raises(ValueError, match="unverified QASPER execution history"):
        qasper.validate_snapshot(snapshot)
