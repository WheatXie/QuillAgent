"""Synthetic tests for the source-only content-hash supplement."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pymupdf
import pytest
from eval.content89 import (
    ABSTRACT_ALGORITHM,
    ABSTRACT_DOMAIN,
    PDF_BYTES_ALGORITHM,
    PDF_BYTES_DOMAIN,
    PDF_TEXT_DOMAIN,
    Fingerprint,
    FingerprintComparisonError,
    SourceContentError,
    SourceEvidence,
    _selected_object_fields,
    _selected_object_text,
    _verify_registered_file,
    audit_pairs,
    compare_fingerprints,
    expected_fingerprint_schema,
    normalize_plos_abstract,
    render_report,
    run_source_audit,
)
from eval.evidence_corpus import normalized_pdf_text


def _fingerprint(domain: str, algorithm: str, value: str) -> Fingerprint:
    return Fingerprint(domain, algorithm, hashlib.sha256(value.encode("utf-8")).hexdigest())


def _cohort() -> tuple[list[SourceEvidence], list[SourceEvidence]]:
    full_text_algorithm = expected_fingerprint_schema("full_text")[1]
    new_sources = []
    old_sources = []
    for index in range(24):
        abstract = _fingerprint(ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM, f"new abstract {index}")
        text = _fingerprint(PDF_TEXT_DOMAIN, full_text_algorithm, f"new full text {index}")
        pdf = _fingerprint(PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM, f"new PDF bytes {index}")
        new_sources.append(
            SourceEvidence(
                source_token=hashlib.sha256(f"new DOI {index}".encode()).hexdigest(),
                qualification="registered_new_source",
                abstract=abstract,
                full_text=text,
                pdf_bytes=pdf,
            )
        )
    for index in range(96):
        abstract = _fingerprint(ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM, f"old abstract {index}")
        if index < 85:
            text = _fingerprint(PDF_TEXT_DOMAIN, full_text_algorithm, f"old full text {index}")
            pdf = _fingerprint(PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM, f"old PDF bytes {index}")
            qualification = "title_matched" if index < 81 else "title_suspect"
        else:
            text = None
            pdf = None
            qualification = "download_failed"
        old_sources.append(
            SourceEvidence(
                source_token=hashlib.sha256(f"old source {index}".encode()).hexdigest(),
                qualification=qualification,
                abstract=abstract,
                full_text=text,
                pdf_bytes=pdf,
            )
        )
    return new_sources, old_sources


def test_comparison_rejects_cross_domain_hashes() -> None:
    """A raw PDF digest cannot be compared to a normalized abstract digest."""
    pdf = _fingerprint(PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM, "same bytes")
    abstract = _fingerprint(ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM, "same bytes")

    with pytest.raises(FingerprintComparisonError) as exc_info:
        compare_fingerprints(pdf, abstract)

    assert exc_info.value.category == "fingerprint_domain_mismatch"


def test_comparison_rejects_same_domain_with_different_algorithm_versions() -> None:
    """Identical digest strings under different normalizers remain incomparable."""
    left = _fingerprint(ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM, "same normalized text")
    right = Fingerprint(ABSTRACT_DOMAIN, "plos-normalizer-v0", left.sha256)

    with pytest.raises(FingerprintComparisonError) as exc_info:
        compare_fingerprints(left, right)

    assert exc_info.value.category == "fingerprint_algorithm_mismatch"


def test_abstract_dimension_rejects_two_matching_pdf_byte_fingerprints() -> None:
    """Matching values are incomparable when both are mislabeled as PDF bytes."""
    new_sources, old_sources = _cohort()
    invalid_new = Fingerprint(PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM, "b" * 64)
    invalid_old = Fingerprint(PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM, "b" * 64)
    new_sources[0] = SourceEvidence(
        source_token=new_sources[0].source_token,
        qualification="registered_new_source",
        abstract=invalid_new,
        full_text=new_sources[0].full_text,
        pdf_bytes=new_sources[0].pdf_bytes,
    )
    old_sources[0] = SourceEvidence(
        source_token=old_sources[0].source_token,
        qualification=old_sources[0].qualification,
        abstract=invalid_old,
        full_text=old_sources[0].full_text,
        pdf_bytes=old_sources[0].pdf_bytes,
    )

    report = audit_pairs(new_sources, old_sources)

    pair = report["pairs"][0]
    assert pair["abstract"]["status"] == "incomparable"
    assert pair["abstract"]["reason"] == "new_fingerprint_domain_mismatch"
    assert pair["candidate_overlap"] is False


def test_abstract_dimension_rejects_a_shared_unknown_algorithm() -> None:
    """A same-domain digest under one unknown algorithm cannot be treated as a match."""
    new_sources, old_sources = _cohort()
    unknown_new = Fingerprint(ABSTRACT_DOMAIN, "unregistered-v99", "c" * 64)
    unknown_old = Fingerprint(ABSTRACT_DOMAIN, "unregistered-v99", "c" * 64)
    new_sources[0] = SourceEvidence(
        source_token=new_sources[0].source_token,
        qualification="registered_new_source",
        abstract=unknown_new,
        full_text=new_sources[0].full_text,
        pdf_bytes=new_sources[0].pdf_bytes,
    )
    old_sources[0] = SourceEvidence(
        source_token=old_sources[0].source_token,
        qualification=old_sources[0].qualification,
        abstract=unknown_old,
        full_text=old_sources[0].full_text,
        pdf_bytes=old_sources[0].pdf_bytes,
    )

    report = audit_pairs(new_sources, old_sources)

    assert report["pairs"][0]["abstract"]["status"] == "incomparable"
    assert report["pairs"][0]["candidate_overlap"] is False


def test_source_issues_are_allowlisted() -> None:
    """Arbitrary source fragments cannot enter the durable ledger as issue labels."""
    with pytest.raises(SourceContentError, match="invalid_source_issue"):
        SourceEvidence(
            source_token=hashlib.sha256(b"safe source identity").hexdigest(),
            qualification="registered_new_source",
            abstract=None,
            full_text=None,
            pdf_bytes=None,
            issues=("synthetic source text",),
        )


def test_changed_metadata_cannot_hide_same_domain_content_overlap() -> None:
    """Different source identifiers and descriptive metadata do not mask a digest match."""
    new_sources, old_sources = _cohort()
    # The fixture represents different title/author/DOI metadata; only content digests matter.
    new_sources[3] = SourceEvidence(
        source_token=hashlib.sha256(b"unrelated new identity").hexdigest(),
        qualification="registered_new_source",
        abstract=_fingerprint(ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM, "shared abstract"),
        full_text=new_sources[3].full_text,
        pdf_bytes=new_sources[3].pdf_bytes,
    )
    old_sources[42] = SourceEvidence(
        source_token=hashlib.sha256(b"unrelated historical identity").hexdigest(),
        qualification="title_matched",
        abstract=_fingerprint(ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM, "shared abstract"),
        full_text=old_sources[42].full_text,
        pdf_bytes=old_sources[42].pdf_bytes,
    )

    report = audit_pairs(new_sources, old_sources)

    pair = report["pairs"][3 * 96 + 42]
    assert pair["abstract"]["status"] == "match"
    assert pair["candidate_overlap"] is True
    assert report["summary"]["deduplicated_overlap_pairs"] == 1
    assert report["summary"]["full_pair_denominator"] == 24 * 96
    assert report["comprehensive_independence"] is False


def test_fixed_pair_denominator_retains_suspect_and_missing_sources() -> None:
    """Four suspect PDFs and eleven missing downloads remain separate in 24x96 pairs."""
    new_sources, old_sources = _cohort()

    report = audit_pairs(new_sources, old_sources)

    assert report["summary"]["source_counts"] == {
        "new": 24,
        "historical": 96,
        "historical_pdf_indexed": 85,
        "historical_title_matched": 81,
        "historical_title_suspect": 4,
        "historical_download_failed": 11,
    }
    assert report["summary"]["full_pair_denominator"] == len(report["pairs"]) == 2304
    assert report["summary"]["dimensions"]["full_text"]["pending"] == 24 * 11
    assert report["summary"]["dimensions"]["pdf_bytes"]["pending"] == 24 * 11
    assert report["summary"]["dimensions"]["abstract"]["pending"] == 0
    assert report["comprehensive_independence"] is False


def test_abstract_normalization_matches_registered_plos_algorithm() -> None:
    """PLOS abstract normalization removes soft hyphens and folds Unicode whitespace."""
    assert normalize_plos_abstract("  Ａ\u00adB\n  C  ") == "ab c"


def test_source_projection_skips_non_source_top_level_values(tmp_path: Path) -> None:
    """A question-shaped field is lexically skipped while the source list is selected."""
    path = tmp_path / "synthetic.json"
    path.write_text(
        '{"questions":[{"private":"synthetic question sentinel"}],'
        '"papers":[{"id":"source-1","abstract_sha256":"' + "a" * 64 + '"}]}',
        encoding="utf-8",
    )

    selected = _selected_object_fields(path, {"papers"})

    assert selected == {"papers": [{"id": "source-1", "abstract_sha256": "a" * 64}]}


def test_source_projection_accepts_json_whitespace_and_multiline_source_rows() -> None:
    """Selected JSON values may use standard spaces and line breaks."""
    selected = _selected_object_text(
        '{\n "questions": [ {"private": "sentinel"} ],\n'
        ' "papers" : [\n  {"id" : "source-1"}\n ]\n}',
        {"papers"},
    )

    assert selected == {"papers": [{"id": "source-1"}]}


def test_registered_file_verifier_accepts_size_sha_pair_and_returns_true(tmp_path: Path) -> None:
    """Metadata-only preflight callers can use registered ``[size, sha]`` rows."""
    path = tmp_path / "registered-source.json"
    payload = b"synthetic source registry"
    path.write_bytes(payload)

    assert _verify_registered_file(path, [len(payload), _digest(payload)]) is True


def test_rendered_pair_report_contains_no_source_text_or_identifiers() -> None:
    """The durable report contains only digest tokens, statuses, and counts."""
    new_sources, old_sources = _cohort()
    report = audit_pairs(new_sources, old_sources)
    encoded = render_report(report)

    assert "new source 0" not in encoded
    assert "old source 0" not in encoded
    assert "abstract 0" not in encoded
    decoded = json.loads(encoded)
    assert len(decoded["pairs"]) == 2304
    assert all(len(pair["new_source_sha256"]) == 64 for pair in decoded["pairs"])
    assert all(len(pair["historical_source_sha256"]) == 64 for pair in decoded["pairs"])


def _digest(value: str | bytes) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def _write_json(path: Path, value: object) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.write_bytes(data)
    return data


def _create_synthetic_pdf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    document.save(path)
    document.close()


def test_source_metadata_chain_builds_deduplicated_24_by_96_ledger(tmp_path: Path) -> None:
    """A complete synthetic manifest chain exercises binding, hash domains, and privacy."""
    repo_root = tmp_path / "synthetic-repo"
    backup_root = tmp_path / "synthetic-backup"
    run_dir = repo_root / "eval/runs/folio-20261229"
    papers_path = repo_root / "eval/datasets/evidence-v4/papers.json"
    industry_path = repo_root / "eval/datasets/industry.v1.json"
    history_data = backup_root / "study/benchmarks/industry-v1/data/manifest.json"
    history_library = backup_root / "study/benchmarks/industry-v1/library"

    history_abstracts = [
        f"Synthetic historical summary {index}. " + ("Methods and results. " * 8)
        for index in range(96)
    ]
    industry_papers = []
    history_manifest = []
    download_rows = []
    index_rows = []
    indexed_bytes: list[bytes] = []
    indexed_text_sha: list[str] = []
    for index, abstract in enumerate(history_abstracts):
        source_id = f"H{index:03}"
        doi = f"10.2000/history.{index:03}"
        industry_papers.append(
            {"id": source_id, "doi": doi, "abstract_sha256": _digest(abstract)}
        )
        history_manifest.append({"id": source_id, "doi": doi, "abstract": abstract})
        if index < 85:
            relative = f"pdfs/{source_id}.pdf"
            pdf_path = history_library / relative
            _create_synthetic_pdf(pdf_path, f"synthetic body token {index}")
            raw_pdf = pdf_path.read_bytes()
            indexed_bytes.append(raw_pdf)
            indexed_text_sha.append(_digest(normalized_pdf_text(pdf_path)))
            index_rows.append(
                {
                    "id": source_id,
                    "path": relative,
                    "sha256": _digest(raw_pdf),
                    "titleMatch": index < 81,
                    "pages": 1,
                }
            )
            download_rows.append(
                {"id": source_id, "status": "downloaded", "bytes": len(raw_pdf), "errors": []}
            )
        else:
            download_rows.append(
                {"id": source_id, "status": "failed", "bytes": 0, "errors": ["not_found"]}
            )

    new_dois = [f"10.1371/journal.pone.{index + 1:07}" for index in range(24)]
    new_abstracts = [
        history_abstracts[0]
        if index == 0
        else f"Synthetic public summary {index}. " + ("Data and methods. " * 8)
        for index in range(24)
    ]
    new_papers = []
    for index, doi in enumerate(new_dois):
        new_papers.append(
            {
                "paper_group_id": f"EV4-P{index + 1:02}",
                "doi": doi,
                "source_pdf": {
                    "sha256": _digest(indexed_bytes[0])
                    if index == 0
                    else _digest(f"new bytes {index}"),
                    "normalized_text_sha256": indexed_text_sha[0]
                    if index == 0
                    else _digest(f"new full text {index}"),
                },
            }
        )
    new_manifest = {
        "papers": new_papers,
        "text_extraction": {
            "extractor": "PyMuPDF",
            "extractor_version": pymupdf.__version__,
            "method": 'page.get_text("text", sort=True)',
            "normalization": "Unicode NFKC; remove U+00AD; collapse Unicode whitespace per page",
            "page_separator": "\\n\\f\\n",
            "encoding": "UTF-8",
        },
    }
    manifest_bytes = _write_json(papers_path, new_manifest)
    _write_json(industry_path, {"questions": ["synthetic-private-question"], "papers": industry_papers})
    public_metadata = {
        "collection": "source-only.89.v1",
        "status": "complete",
        "http_code": 200,
        "requested": 24,
        "seen": 24,
        "method": "utf8(NFKC; remove U+00AD; casefold; collapse Unicode whitespace to one ASCII space)",
        "unicode_version": "15.1.0",
        "manifest_sha256": _digest(manifest_bytes),
        "digests": [
            {
                "doi_sha256": _digest(doi),
                "normalized_abstract_sha256": _digest(normalize_plos_abstract(abstract)),
                "raw_abstract_sha256": _digest(abstract),
            }
            for doi, abstract in zip(new_dois, new_abstracts, strict=True)
        ],
    }
    metadata_bytes = _write_json(run_dir / "metadata89-plos.json", public_metadata)
    backup_manifest_bytes = _write_json(history_data, history_manifest)
    index_bytes = _write_json(history_library / "index.json", index_rows)
    download_bytes = _write_json(history_library / "download_sources.json", download_rows)
    sha_registry = {
        "benchmarks/industry-v1/data/manifest.json": [
            len(backup_manifest_bytes),
            _digest(backup_manifest_bytes),
        ],
        "benchmarks/industry-v1/library/index.json": [len(index_bytes), _digest(index_bytes)],
        "benchmarks/industry-v1/library/download_sources.json": [
            len(download_bytes),
            _digest(download_bytes),
        ],
    }
    for row in index_rows:
        pdf_path = history_library / row["path"]
        pdf_bytes = pdf_path.read_bytes()
        sha_registry[f"benchmarks/industry-v1/library/{row['path']}"] = [
            len(pdf_bytes),
            row["sha256"],
        ]
    sha_registry_bytes = _write_json(backup_root / "sha256.json", sha_registry)

    report = run_source_audit(
        repo_root,
        backup_root,
        metadata_pin=_digest(metadata_bytes),
        backup_sha_pin=_digest(sha_registry_bytes),
    )
    pair = next(
        item
        for item in report["pairs"]
        if item["new_source_sha256"] == _digest(new_dois[0])
        and item["historical_source_sha256"]
        == hashlib.sha256(b"industry-v1-source-id\0H000").hexdigest()
    )
    encoded = render_report(report)

    assert report["summary"]["full_pair_denominator"] == 2304
    assert report["summary"]["source_counts"]["historical_title_matched"] == 81
    assert report["summary"]["source_counts"]["historical_title_suspect"] == 4
    assert report["summary"]["source_counts"]["historical_download_failed"] == 11
    assert pair["abstract"]["status"] == "match"
    assert pair["full_text"]["status"] == "match"
    assert pair["pdf_bytes"]["status"] == "match"
    assert report["summary"]["deduplicated_overlap_pairs"] == 1
    assert report["comprehensive_independence"] is False
    assert "synthetic historical summary" not in encoded
    assert "synthetic body token" not in encoded
    assert "synthetic-private-question" not in encoded
    assert str(tmp_path) not in encoded

    with pytest.raises(SourceContentError, match="historical_hash_registry_pin_mismatch"):
        run_source_audit(
            repo_root,
            backup_root,
            metadata_pin=_digest(metadata_bytes),
            backup_sha_pin="f" * 64,
        )

    index_path = history_library / "index.json"
    index_path.write_bytes(index_bytes + b" ")
    with pytest.raises(SourceContentError, match="historical_index_size_mismatch"):
        run_source_audit(
            repo_root,
            backup_root,
            metadata_pin=_digest(metadata_bytes),
            backup_sha_pin=_digest(sha_registry_bytes),
        )

    altered_index = bytearray(index_bytes)
    altered_index[0] = ord(" ")
    index_path.write_bytes(altered_index)
    with pytest.raises(SourceContentError, match="historical_index_sha256_mismatch"):
        run_source_audit(
            repo_root,
            backup_root,
            metadata_pin=_digest(metadata_bytes),
            backup_sha_pin=_digest(sha_registry_bytes),
        )
