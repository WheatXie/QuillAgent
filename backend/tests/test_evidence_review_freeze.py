"""Offline tests for evidence-v4 independent-review freeze validation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from test_evidence_corpus import _valid_fixture, corpus


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _record_sha256(record: dict[str, Any]) -> str:
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_freeze(data_dir: Path, manifest: dict[str, Any]) -> Path:
    papers = {paper["paper_group_id"]: paper for paper in manifest["papers"]}
    cases: list[dict[str, Any]] = []
    for split in ("dev", "holdout"):
        path = data_dir / f"{split}.jsonl"
        cases.extend(
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line
        )
    rows = []
    for case in cases:
        paper_ids = case["paper_group_ids"]
        rows.append(
            {
                "case_id": case["case_id"],
                "split": case["split"],
                "source_paper_ids": paper_ids,
                "source_pdf_sha256": {
                    paper_id: papers[paper_id]["source_pdf"]["sha256"] for paper_id in paper_ids
                },
                "initial_case_sha256": _record_sha256(case),
                "final_case_sha256": _record_sha256(case),
                "assessment": "pass",
                "disposition": "retained",
                "dispute_codes": [],
                "dispute_note": "",
            }
        )
    review = {
        "schema_version": 1,
        "dataset_id": "evidence-v4",
        "review_id": "evidence-v4-34",
        "reviewer_kind": "model",
        "review_method": "answer-first-then-annotation-comparison",
        "review_scope": {
            "answer_first_before_annotation_comparison": True,
            "candidate_model_results_seen_in_phase_one": False,
            "retrieval_results_viewed_or_run": False,
            "human_review_claimed": False,
            "freeze_identity_fields": [
                "case_id",
                "split",
                "paper_group_ids",
                "source_pdf_sha256",
                "final_case_sha256",
            ],
        },
        "initial_review_sha256": "1" * 64,
        "baseline_annotation_sha256": {
            name: _sha256(data_dir / name) for name in ("dev.jsonl", "holdout.jsonl")
        },
        "final_annotation_sha256": {
            name: _sha256(data_dir / name) for name in ("dev.jsonl", "holdout.jsonl")
        },
        "case_count": len(cases),
        "assessment_counts": {"pass": len(cases)},
        "disposition_counts": {"retained": len(cases)},
        "open_dispute_count": 0,
        "items": rows,
    }
    review_path = data_dir / "review34.json"
    review_path.write_text(
        json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return review_path


def test_review_freeze_accepts_complete_locked_cases_and_ignores_unbound_manifest_metadata(
    tmp_path: Path,
) -> None:
    """Accept a complete review freeze when only unbound audit metadata changes."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    review_path = _write_freeze(data_dir, manifest)

    manifest["papers"][0]["source_license"]["supplemental_audit_note"] = "added by source audit"
    (data_dir / "papers.json").write_text(json.dumps(manifest), encoding="utf-8")

    report = corpus.validate_review_freeze(
        data_dir, library, review_path, expected_review_sha256=_sha256(review_path)
    )

    assert report["status"] == "valid"
    assert report["case_count"] == 3
    assert report["reviewer_kind"] == "model"
    assert report["open_dispute_count"] == 0


def test_review_freeze_rejects_a_source_digest_mismatch(tmp_path: Path) -> None:
    """Reject a review item that names a different source PDF digest."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    review_path = _write_freeze(data_dir, manifest)
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["items"][0]["source_pdf_sha256"]["EV4-P001"] = "0" * 64
    review_path.write_text(json.dumps(review), encoding="utf-8")

    with pytest.raises(corpus.CorpusValidationError, match="source PDF digest lock mismatch"):
        corpus.validate_review_freeze(
            data_dir, library, review_path, expected_review_sha256=_sha256(review_path)
        )


def test_review_freeze_rejects_missing_review_items(tmp_path: Path) -> None:
    """Reject a review registry that omits a current case."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    review_path = _write_freeze(data_dir, manifest)
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["items"].pop()
    review_path.write_text(json.dumps(review), encoding="utf-8")

    with pytest.raises(corpus.CorpusValidationError, match="review items do not cover every case"):
        corpus.validate_review_freeze(
            data_dir, library, review_path, expected_review_sha256=_sha256(review_path)
        )


def test_review_freeze_rejects_case_changes_after_freeze(tmp_path: Path) -> None:
    """Reject annotation bytes that change after the review freeze."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    review_path = _write_freeze(data_dir, manifest)
    path = data_dir / "dev.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    rows[0]["gold_answer_en"] = "Changed after freeze."
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    with pytest.raises(corpus.CorpusValidationError, match="final annotation file digest mismatch"):
        corpus.validate_review_freeze(
            data_dir, library, review_path, expected_review_sha256=_sha256(review_path)
        )


def test_review_freeze_requires_an_external_registry_digest_pin(tmp_path: Path) -> None:
    """Require the caller to pin the review registry bytes independently."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    review_path = _write_freeze(data_dir, manifest)

    with pytest.raises(
        corpus.CorpusValidationError, match="expected review freeze SHA-256 pin is required"
    ):
        corpus.validate_review_freeze(data_dir, library, review_path)


def test_review_freeze_preserves_and_counts_explicit_open_disputes(tmp_path: Path) -> None:
    """Keep a scoped unresolved dispute visible in a valid frozen review."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    review_path = _write_freeze(data_dir, manifest)
    review = json.loads(review_path.read_text(encoding="utf-8"))
    item = review["items"][0]
    item["assessment"] = "ambiguous"
    item["disposition"] = "retained_with_note"
    item["dispute_codes"] = ["source_text_direction"]
    item["dispute_note"] = "Two sections state different predictor directions."
    review["assessment_counts"] = {"ambiguous": 1, "pass": 2}
    review["disposition_counts"] = {"retained": 2, "retained_with_note": 1}
    review["open_dispute_count"] = 1
    review_path.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")

    report = corpus.validate_review_freeze(
        data_dir, library, review_path, expected_review_sha256=_sha256(review_path)
    )

    assert report["open_dispute_count"] == 1
    assert report["assessment_counts"] == {"ambiguous": 1, "pass": 2}


def test_review_freeze_rejects_a_review_scope_that_claims_retrieval_was_run(
    tmp_path: Path,
) -> None:
    """Reject a freeze that contradicts the answer-first no-retrieval boundary."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    review_path = _write_freeze(data_dir, manifest)
    review = json.loads(review_path.read_text(encoding="utf-8"))
    review["review_scope"]["retrieval_results_viewed_or_run"] = True
    review_path.write_text(json.dumps(review, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(
        corpus.CorpusValidationError, match="review scope violates the independent-review boundary"
    ):
        corpus.validate_review_freeze(
            data_dir, library, review_path, expected_review_sha256=_sha256(review_path)
        )
