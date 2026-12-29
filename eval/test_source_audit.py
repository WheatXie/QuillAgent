"""Synthetic tests for source graph and rights auditing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from eval.source_audit import audit_source_catalog, main


def _paper(paper_id: str, doi: str, title: str, split: str) -> dict[str, object]:
    """Return one isolated source-only paper fixture."""
    return {
        "paper_group_id": paper_id,
        "doi": doi,
        "title": title,
        "split": split,
        "source_pdf": {"sha256": hashlib.sha256(paper_id.encode()).hexdigest()},
        "source_license": {
            "spdx_id": "CC-BY-4.0",
            "url": "https://creativecommons.org/licenses/by/4.0/",
            "evidence_status": "verified",
        },
        "annotation_license": {"status": "not_separately_licensed"},
    }


def test_source_graph_is_derived_from_ids_and_rejects_cross_split_citation() -> None:
    """A source citation across frozen splits is a hard stop."""
    papers = [
        _paper("EV4-P1", "10.1000/a", "Paper Alpha", "dev"),
        _paper("EV4-P2", "10.1000/b", "Paper Beta", "dev"),
        _paper("EV4-P3", "10.1000/c", "Paper Gamma", "holdout"),
    ]
    cases = [
        {"split": "dev", "paper_group_ids": ["EV4-P1", "EV4-P2"]},
        {"split": "holdout", "paper_group_ids": ["EV4-P3"]},
    ]
    citations = [
        {
            "citing_paper_group_id": "EV4-P2",
            "cited_doi": "https://doi.org/10.1000/c",
            "evidence_source": "synthetic-negative-control",
        }
    ]

    report = audit_source_catalog(papers, [], cases, citations)

    assert report["graph"]["edges"] == [
        {
            "from_paper_group_id": "EV4-P1",
            "to_paper_group_id": "EV4-P2",
            "kind": "shared_case_source",
            "case_count": 1,
        },
        {
            "from_paper_group_id": "EV4-P2",
            "to_paper_group_id": "EV4-P3",
            "kind": "batch_citation",
            "case_count": 0,
        },
    ]
    assert report["graph"]["split_conflicts"] == [
        {"from_paper_group_id": "EV4-P2", "to_paper_group_id": "EV4-P3", "kind": "batch_citation"}
    ]
    assert report["confirmation_status"] == "rejected"
    assert report["negative_control"]["observed"] == "rejected"


def test_known_preprint_alias_matches_history_and_annotation_rights_stay_unknown() -> None:
    """Known aliases match history while annotation permissions stay unknown."""
    paper = _paper("EV4-P1", "10.1000/current", "Current Paper", "dev")
    paper["known_preprint_aliases"] = [
        {"doi": "10.2000/preprint", "title": "Preprint Paper", "relationship": "has-preprint"}
    ]
    legacy = [
        {
            "source_id": "OLD-1",
            "doi": "10.2000/preprint",
            "title": "Other Paper",
            "url": "https://doi.org/10.2000/preprint",
        }
    ]
    report = audit_source_catalog([paper], legacy, [], [])

    assert report["historical_identity_overlaps"] == [
        {"paper_group_id": "EV4-P1", "historical_source_id": "OLD-1", "matched_key_types": ["doi"]}
    ]
    assert report["papers"][0]["source_license"]["status"] == "verified_license"
    assert report["papers"][0]["annotation_license"]["status"] == "not_separately_licensed"
    assert (
        report["papers"][0]["annotation_license"]["redistribution"]
        == "unknown_without_separate_license"
    )
    assert report["confirmation_status"] == "rejected"


def test_complete_metadata_claim_cannot_skip_required_counts() -> None:
    """A claimed complete review without cohort counts fails closed."""
    paper = _paper("EV4-P1", "10.1000/current", "Current Paper", "dev")
    report = audit_source_catalog(
        [paper],
        [],
        [],
        [],
        metadata_coverage={"alias_review_complete": True, "historical_metadata_complete": True},
    )

    assert report["confirmation_status"] == "rejected"
    assert {reason["kind"] for reason in report["hard_stop_reasons"]} >= {
        "unsubstantiated_complete_metadata_claim"
    }


def test_complete_metadata_claim_cannot_shrink_registered_cohort() -> None:
    """A small sample cannot replace the registered 24-by-96 review."""
    paper = _paper("EV4-P1", "10.1000/current", "Current Paper", "dev")
    legacy = [
        {
            "source_id": "OLD-1",
            "doi": "10.2000/old",
            "title": "Old Paper",
            "url": "https://doi.org/10.2000/old",
        }
    ]
    report = audit_source_catalog(
        [paper],
        legacy,
        [],
        [],
        metadata_coverage={
            "alias_review_complete": True,
            "historical_metadata_complete": True,
            "expected_selected_source_count": 1,
            "selected_metadata_checked_count": 1,
            "expected_historical_source_count": 1,
            "historical_metadata_checked_count": 1,
        },
    )

    assert report["confirmation_status"] == "rejected"
    assert {reason["kind"] for reason in report["hard_stop_reasons"]} >= {
        "selected_source_count_mismatch",
        "historical_source_count_mismatch",
        "unsubstantiated_complete_metadata_claim",
    }


def test_full_size_claim_with_missing_per_row_metadata_is_rejected() -> None:
    """A complete flag cannot substitute for per-source identity evidence."""
    papers = [
        _paper(f"EV4-P{index:03d}", f"10.1000/p{index}", f"Paper {index}", "dev")
        for index in range(1, 25)
    ]
    legacy = [
        {
            "source_id": f"OLD-{index:03d}",
            "doi": f"10.2000/old{index}",
            "title": f"Old Paper {index}",
            "url": f"https://doi.org/10.2000/old{index}",
        }
        for index in range(1, 97)
    ]
    report = audit_source_catalog(
        papers,
        legacy,
        [],
        [],
        metadata_coverage={
            "alias_review_complete": True,
            "historical_metadata_complete": True,
            "expected_selected_source_count": 24,
            "selected_metadata_checked_count": 24,
            "expected_historical_source_count": 96,
            "historical_metadata_checked_count": 96,
        },
    )

    assert report["confirmation_status"] == "rejected"
    assert {reason["kind"] for reason in report["hard_stop_reasons"]} >= {
        "unsubstantiated_complete_metadata_claim"
    }


def test_invalid_coverage_boolean_and_integer_types_are_rejected() -> None:
    """String booleans and booleans-as-counts cannot bypass coverage gates."""
    paper = _paper("EV4-P1", "10.1000/current", "Current Paper", "dev")
    report = audit_source_catalog(
        [paper],
        [],
        [],
        [],
        metadata_coverage={
            "alias_review_complete": "false",
            "historical_metadata_complete": 1,
            "expected_selected_source_count": "24",
            "selected_metadata_checked_count": True,
            "expected_historical_source_count": 96,
            "historical_metadata_checked_count": 96,
        },
    )

    assert report["confirmation_status"] == "rejected"
    assert {reason["kind"] for reason in report["hard_stop_reasons"]} >= {
        "invalid_metadata_coverage_type"
    }


def test_duplicate_pdf_bytes_with_different_identity_is_rejected() -> None:
    """Different source IDs cannot reuse the same locked PDF bytes."""
    first = _paper("EV4-P1", "10.1000/first", "Paper First", "dev")
    second = _paper("EV4-P2", "10.1000/second", "Paper Second", "dev")
    first_source_pdf = first.get("source_pdf")
    second_source_pdf = second.get("source_pdf")
    assert isinstance(first_source_pdf, dict)
    assert isinstance(second_source_pdf, dict)
    first_digest = first_source_pdf.get("sha256")
    assert isinstance(first_digest, str)
    second_source_pdf["sha256"] = first_digest
    report = audit_source_catalog([first, second], [], [], [])

    assert report["confirmation_status"] == "rejected"
    assert report["pdf_digest_collisions"] == [
        {
            "sha256": first_digest,
            "paper_group_ids": ["EV4-P1", "EV4-P2"],
        }
    ]


def test_historical_internal_alias_overlap_is_reported_separately() -> None:
    """A legacy-to-legacy alias does not masquerade as a selected-source collision."""
    paper = _paper("EV4-P1", "10.1000/current", "Current Paper", "dev")
    legacy = [
        {
            "source_id": "OLD-1",
            "doi": "10.2000/old",
            "title": "Old Paper",
            "url": "https://doi.org/10.2000/old",
        },
        {
            "source_id": "OLD-2",
            "doi": "10.3000/other",
            "title": "Other Paper",
            "url": "https://doi.org/10.3000/other",
            "known_preprint_aliases": [{"doi": "10.2000/old", "title": "Old Paper"}],
        },
    ]

    report = audit_source_catalog([paper], legacy, [], [])

    assert report["historical_identity_overlaps"] == []
    assert report["historical_alias_overlaps"] == [
        {
            "left_source_id": "OLD-1",
            "right_source_id": "OLD-2",
            "matched_key_types": ["doi", "title"],
        }
    ]
    assert report["confirmation_status"] == "exploratory"


def test_cli_emits_source_keys_but_not_case_text(tmp_path: object) -> None:
    """The CLI projects source keys and never serializes case text."""
    temp_root = Path(str(tmp_path))
    data_dir = temp_root / "data"
    data_dir.mkdir()
    papers = [
        _paper("EV4-P1", "10.1000/a", "Paper Alpha", "dev"),
        _paper("EV4-P2", "10.1000/b", "Paper Beta", "holdout"),
    ]
    manifest = {
        "papers": papers,
        "batch_citation_records": [],
        "source_audit_coverage": {
            "alias_review_complete": False,
            "historical_metadata_complete": False,
        },
    }
    (data_dir / "papers.json").write_text(json.dumps(manifest), encoding="utf-8")
    synthetic_case = {
        "split": "dev",
        "paper_group_ids": ["EV4-P1"],
        "question_zh": "synthetic-question-token",
        "gold_answer_en": "synthetic-answer-token",
    }
    for split in ("dev", "holdout"):
        paper_id = "EV4-P1" if split == "dev" else "EV4-P2"
        row = {**synthetic_case, "split": split, "paper_group_ids": [paper_id]}
        (data_dir / f"{split}.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    legacy_path = temp_root / "legacy.json"
    legacy_path.write_text(
        json.dumps(
            {
                "papers": [
                    {
                        "id": "OLD-1",
                        "doi": "10.2000/old",
                        "title": "Old Paper",
                        "url": "https://doi.org/10.2000/old",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    output_path = temp_root / "audit.json"

    exit_code = main(
        [
            "--data-dir",
            str(data_dir),
            "--legacy-manifest",
            str(legacy_path),
            "--output",
            str(output_path),
        ]
    )

    rendered = output_path.read_text(encoding="utf-8")
    assert exit_code == 0
    assert "synthetic-question-token" not in rendered
    assert "synthetic-answer-token" not in rendered
    assert "EV4-P1" in rendered
