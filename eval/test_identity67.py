"""Public metadata identity checks for ticket 67."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from eval.identity67 import (
    IdentityEvidenceError,
    _canonical_title,
    _check_record_cohort,
    _combined_title,
    _crossref_disposition,
    _data_identity_checks,
    _negative_control_report,
    _verify_observation_projection,
    _write_new_json,
)


def _synthetic_identity_evidence() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    legacy: list[dict[str, Any]] = []
    data_records: list[dict[str, Any]] = []
    discrepancy_records: list[dict[str, Any]] = []

    for index in range(52):
        source_id = f"H{index:03}"
        arxiv_id = f"2401.{index + 1:05}"
        doi = f"10.48550/arxiv.{arxiv_id}"
        title = f"Direct historical title {index}"
        legacy.append(
            {
                "source_id": source_id,
                "doi": doi,
                "title": title,
                "url": f"https://publisher.invalid/{source_id}",
                "crossref_status": "http_404",
                "crossref_title_match": None,
            }
        )
        data_records.append(
            {
                "source_id": source_id,
                "fetch_status": 200,
                "doi": doi,
                "titles": [{"title": title, "title_type": None}],
                "related_identifiers": [],
                "identifiers": [],
                "alternate_identifiers": [],
            }
        )

    for index in range(12):
        source_id = f"H{index + 52:03}"
        arxiv_id = f"2402.{index + 1:05}"
        journal_doi = f"10.1000/journal.{index}"
        title = f"Journal historical title {index}"
        legacy.append(
            {
                "source_id": source_id,
                "doi": journal_doi,
                "title": title,
                "url": f"https://arxiv.org/abs/{arxiv_id}",
                "crossref_status": "returned",
                "crossref_title_match": True,
            }
        )
        data_records.append(
            {
                "source_id": source_id,
                "fetch_status": 200,
                "doi": f"10.48550/arxiv.{arxiv_id}",
                "titles": [{"title": title, "title_type": None}],
                "related_identifiers": [
                    {
                        "relation_type": "IsVersionOf",
                        "scheme": "doi",
                        "identifier": journal_doi,
                    }
                ],
                "identifiers": [],
                "alternate_identifiers": [],
            }
        )

    for index in range(32):
        source_id = f"H{index + 64:03}"
        title = f"Other historical title {index}"
        legacy.append(
            {
                "source_id": source_id,
                "doi": f"10.1000/other.{index}",
                "title": title,
                "url": f"https://publisher.invalid/other/{source_id}",
                "crossref_status": "returned",
                "crossref_title_match": index >= 4,
            }
        )
        if index < 4:
            discrepancy_records.append(
                {
                    "source_id": source_id,
                    "doi": f"10.1000/other.{index}",
                    "titles": ["Other historical"],
                    "subtitles": [f"title {index}"],
                    "relations": [],
                }
            )

    evidence = {
        "input_fingerprints": {
            "observations_sha256": "4bf2f32b1cc9fb5212c9ed5276d00dfbda6b3b9fdcfca3f8073ccba1c4f7556e",
            "crossref_metadata_sha256": "6a741e1ddb887daaba24f9ff06a55801540d619a4ab3411a9f6fdf95f7b70b0a",
        },
        "datacite_records": data_records,
        "crossref_title_discrepancy_records": discrepancy_records,
    }
    return evidence, legacy


def test_title_normalization_uses_complete_main_title_and_subtitle() -> None:
    """Markup and width variants normalize while subtitle differences remain visible."""
    assert _combined_title("A <i>Study</i>", "Full &amp; Ｗｉｄｅ") == _combined_title(
        "A Study", "Full & Wide"
    )
    assert _combined_title("Same main", "Different subtitle") != _combined_title(
        "Same main", "Expected subtitle"
    )
    assert _canonical_title("Same main") != _combined_title("Same main", "Expected subtitle")


def test_direct_arxiv_doi_requires_exact_doi_arxiv_id_and_title() -> None:
    """A direct DOI match must also retain the same arXiv identifier and title."""
    source = {
        "source_id": "H000",
        "doi": "10.48550/arxiv.2401.00001",
        "title": "Direct title",
        "crossref_status": "http_404",
    }
    data = {
        "doi": source["doi"],
        "titles": [{"title": "Direct title"}],
        "related_identifiers": [],
    }
    assert _data_identity_checks(source, data)["identity_verified"] is True

    changed_title = {**data, "titles": [{"title": "Different title"}]}
    assert _data_identity_checks(source, changed_title)["identity_verified"] is False

    changed_identifier = {**data, "doi": "10.48550/arxiv.2401.99999"}
    assert _data_identity_checks(source, changed_identifier)["identity_verified"] is False


def test_url_backed_journal_requires_one_exact_is_version_of_edge() -> None:
    """An arXiv URL is linked to a journal DOI only by one exact version edge."""
    source = {
        "source_id": "H052",
        "doi": "10.1000/journal.0",
        "url": "https://arxiv.org/abs/2402.00001",
        "title": "Journal title",
        "crossref_status": "returned",
    }
    data = {
        "doi": "10.48550/arxiv.2402.00001",
        "titles": [{"title": "Journal title"}],
        "related_identifiers": [
            {
                "relation_type": "IsVersionOf",
                "scheme": "doi",
                "identifier": "10.1000/journal.0",
            }
        ],
    }
    assert _data_identity_checks(source, data)["identity_verified"] is True

    no_edge = {**data, "related_identifiers": []}
    assert _data_identity_checks(source, no_edge)["identity_verified"] is False

    wrong_target = {
        **data,
        "related_identifiers": [
            {
                "relation_type": "IsVersionOf",
                "scheme": "doi",
                "identifier": "10.1000/other.0",
            }
        ],
    }
    assert _data_identity_checks(source, wrong_target)["identity_verified"] is False

    ambiguous_edges = {
        **data,
        "related_identifiers": [
            *data["related_identifiers"],
            {
                "relation_type": "IsVersionOf",
                "scheme": "doi",
                "identifier": "10.1000/other.0",
            },
        ],
    }
    assert _data_identity_checks(source, ambiguous_edges)["identity_verified"] is False


def test_datacite_camel_case_observation_relation_is_preserved() -> None:
    """The source projection keeps a CamelCase DataCite `IsVersionOf` edge."""
    observation = {
        "doi": "10.48550/arxiv.2402.00001",
        "titles": ["Journal title"],
        "relatedIdentifiers": [
            {
                "relationType": "IsVersionOf",
                "relatedIdentifierType": "DOI",
                "relatedIdentifier": "10.1000/journal.0",
            }
        ],
    }
    projection = {
        "doi": "10.48550/arxiv.2402.00001",
        "titles": [{"title": "Journal title"}],
        "related_identifiers": [
            {
                "relation_type": "IsVersionOf",
                "scheme": "doi",
                "identifier": "10.1000/journal.0",
            }
        ],
    }
    _verify_observation_projection(observation, projection)

    changed = {**projection, "related_identifiers": []}
    with pytest.raises(IdentityEvidenceError, match="relation projection differs"):
        _verify_observation_projection(observation, changed)


def test_crossref_title_discrepancy_resolves_only_with_complete_composite() -> None:
    """The full normalized title plus subtitle resolves a Crossref title discrepancy."""
    history = {"source_id": "H064", "doi": "10.1000/other.0", "title": "Other historical title 0"}
    crossref = {
        "doi": "10.1000/other.0",
        "titles": ["Other historical"],
        "subtitles": ["title 0"],
        "relations": [],
    }
    result = _crossref_disposition("H064", history, crossref, None, [history])
    assert result["category"] == "composite_title_match"
    assert result["crossref_composite_title_matches_history"] is True

    wrong_subtitle = {**crossref, "subtitles": ["different title"]}
    result = _crossref_disposition("H064", history, wrong_subtitle, None, [history])
    assert result["category"] == "unresolved"


def test_cohort_rejects_missing_data_or_historical_primary_keys() -> None:
    """Missing identity rows cannot satisfy registered cohort counts."""
    evidence, legacy = _synthetic_identity_evidence()
    _check_record_cohort(evidence, legacy)

    missing_source = {**evidence, "datacite_records": evidence["datacite_records"][:-1]}
    with pytest.raises(IdentityEvidenceError, match="cohort is incomplete"):
        _check_record_cohort(missing_source, legacy)

    with pytest.raises(IdentityEvidenceError, match="historical primary-key cohort"):
        _check_record_cohort(evidence, legacy[:-1])


def test_negative_controls_fail_closed_for_deleted_or_wrong_version_edge() -> None:
    """Deleted and misdirected version edges cannot pass the identity gate."""
    evidence, legacy = _synthetic_identity_evidence()
    data_by_id, _ = _check_record_cohort(evidence, legacy)
    controls = _negative_control_report(evidence, legacy, data_by_id)
    assert all(item["expected"] == item["observed"] for item in controls.values())
    assert controls["version_edge_deleted"]["observed"] is False
    assert controls["version_edge_wrong_target"]["observed"] is False
    assert controls["missing_datacite_source_rejected"]["observed"] is True
    assert controls["missing_historical_primary_key_rejected"]["observed"] is True


def test_output_writer_preserves_existing_snapshot_bytes(tmp_path: Path) -> None:
    """A failed output attempt cannot overwrite an existing file."""
    snapshot = tmp_path / "frozen.json"
    snapshot.write_bytes(b"frozen bytes\n")

    with pytest.raises(IdentityEvidenceError, match="already exists"):
        _write_new_json(snapshot, b"replacement\n")

    assert snapshot.read_bytes() == b"frozen bytes\n"
