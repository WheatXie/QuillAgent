"""Offline contract tests for evidence-v4 corpus validation."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pymupdf
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_FILE = REPO_ROOT / "eval" / "evidence_corpus.py"
SPEC = importlib.util.spec_from_file_location("evidence_corpus", EVAL_FILE)
assert SPEC is not None and SPEC.loader is not None
corpus = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = corpus
SPEC.loader.exec_module(corpus)

LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"


def _write_pdf(path: Path, text: str) -> tuple[str, int]:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    page.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(72, 100, 220, 120),
            "uri": LICENSE_URL,
        }
    )
    doc.save(path)
    doc.close()
    raw = path.read_bytes()
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _paper(
    paper_id: str,
    title: str,
    doi: str,
    filename: str,
    digest: str,
) -> dict[str, Any]:
    return {
        "paper_group_id": paper_id,
        "evidence_component_id": "component-a",
        "study_family_id": paper_id,
        "split": "dev",
        "title": title,
        "doi": doi,
        "published_at": "2024-01-01T00:00:00Z",
        "article_url": f"https://example.org/article/{doi}",
        "metadata_source_url": "https://example.org/metadata",
        "source_version": "publisher version of record",
        "source_license": {
            "spdx_id": "CC-BY-4.0",
            "url": LICENSE_URL,
            "evidence": {
                "source": "publisher PDF front matter hyperlink",
                "pdf_page": 1,
                "observed_url": LICENSE_URL,
            },
            "verified_at": "2026-12-29",
        },
        "source_pdf": {
            "local_filename": filename,
            "source_url": f"https://example.org/{filename}",
            "sha256": digest,
            "normalized_text_sha256": "0" * 64,
            "bytes": 1,
            "pdf_pages": 1,
        },
    }


def _case(spec: dict[str, Any]) -> dict[str, Any]:
    case_id = spec["case_id"]
    paper_ids = spec["paper_ids"]
    case_type = spec.get("case_type", "single_paper")
    split = spec.get("split", "dev")
    answerability = spec.get("answerability", "answerable")
    return {
        "case_id": case_id,
        "split": split,
        "case_type": case_type,
        "paper_group_ids": paper_ids,
        "question_zh": "论文报告了什么？",
        "answerability": answerability,
        "gold_answer_en": "The paper reports the condition in the source text.",
        "atomic_claims": [
            {"claim_id": f"c{index}", "text_en": "The reported condition."}
            for index, _paper_id in enumerate(paper_ids, 1)
        ]
        if answerability == "answerable"
        else [],
        "evidence": spec.get("evidence", []),
        "absence_check": spec.get("absence_check", []),
        "numeric_assertions": spec.get("numeric_assertions", []),
        "negative_control": case_type == "abstain",
    }


def _valid_fixture(tmp_path: Path) -> tuple[Path, Path, dict[str, Any]]:
    data_dir = tmp_path / "data"
    library = tmp_path / "library"
    data_dir.mkdir()
    library.mkdir()
    papers = []
    for paper_id, title, doi, filename, text in [
        (
            "EV4-P001",
            "First paper title",
            "10.5555/first",
            "first.pdf",
            "Fifteen samples were collected at four sites.",
        ),
        (
            "EV4-P002",
            "Second paper title",
            "10.5555/second",
            "second.pdf",
            "The second paper reports a separate result.",
        ),
    ]:
        digest, size = _write_pdf(library / filename, text)
        p = _paper(paper_id, title, doi, filename, digest)
        p["source_pdf"]["bytes"] = size
        p["source_pdf"]["normalized_text_sha256"] = corpus.normalized_text_sha256(
            library / filename
        )
        papers.append(p)

    claim = {
        "claim_id": "c1",
        "paper_group_id": "EV4-P001",
        "pdf_page": 1,
        "printed_page": "1",
        "section": "Abstract",
        "locator_quote": "Fifteen samples were collected",
    }
    rows = [
        _case({"case_id": "EV4-D-001", "paper_ids": ["EV4-P001"], "evidence": [claim]}),
        _case(
            {
                "case_id": "EV4-D-002",
                "paper_ids": ["EV4-P001", "EV4-P002"],
                "case_type": "cross_paper",
                "evidence": [
                    claim,
                    {
                        "claim_id": "c2",
                        "paper_group_id": "EV4-P002",
                        "pdf_page": 1,
                        "printed_page": "1",
                        "section": "Abstract",
                        "locator_quote": "The second paper reports a separate result",
                    },
                ],
            }
        ),
        _case(
            {
                "case_id": "EV4-D-003",
                "paper_ids": ["EV4-P002"],
                "case_type": "abstain",
                "answerability": "abstain",
                "absence_check": [
                    {
                        "paper_group_id": "EV4-P002",
                        "pdf_page": 1,
                        "section": "Abstract",
                        "review_scope": "Abstract and Methods",
                        "basis": "The requested intervention was not studied.",
                        "locator_quote": "The second paper reports a separate result",
                    }
                ],
            }
        ),
    ]
    manifest = {
        "dataset_id": "evidence-v4",
        "version": 1,
        "human_review": {
            "status": "needs_independent_review",
            "independent_passes_recorded": 0,
            "candidate_model_scored": False,
            "online_retrieval_run": False,
        },
        "papers": papers,
        "text_extraction": {
            "extractor": "PyMuPDF",
            "extractor_version": pymupdf.__version__,
            "method": 'page.get_text("text", sort=True)',
            "normalization": "Unicode NFKC; remove U+00AD; collapse Unicode whitespace per page",
            "page_separator": r"\n\f\n",
            "encoding": "UTF-8",
            "hash_algorithm": "SHA-256",
        },
        "sources": {"annotations": {"status": "not_separately_licensed", "license_id": None}},
    }
    (data_dir / "papers.json").write_text(json.dumps(manifest), encoding="utf-8")
    (data_dir / "dev.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    (data_dir / "holdout.jsonl").write_text("", encoding="utf-8")
    (data_dir / "missing.json").write_text("[]\n", encoding="utf-8")
    return data_dir, library, manifest


def test_offline_validation_checks_pdfs_cases_and_redacted_model_projection(
    tmp_path: Path,
) -> None:
    """Check PDF bytes, case evidence, and the redacted model projection."""
    data_dir, library, manifest = _valid_fixture(tmp_path)

    report = corpus.validate_dataset(data_dir, library)

    assert report["paper_count"] == 2
    assert report["pdf_present_count"] == 2
    assert report["case_count"] == 3
    assert report["case_type_counts"] == {"single_paper": 1, "cross_paper": 1, "abstain": 1}
    request = corpus.project_for_model(
        json.loads((data_dir / "dev.jsonl").read_text().splitlines()[0]),
        {paper["paper_group_id"]: paper for paper in manifest["papers"]},
    )
    assert request == {
        "question_zh": "论文报告了什么？",
        "attachments": ["first.pdf"],
    }
    assert "EV4-D-001" not in json.dumps(request, ensure_ascii=False)
    assert "gold_answer_en" not in json.dumps(request, ensure_ascii=False)

    blind = corpus.blind_review_projection(
        json.loads((data_dir / "dev.jsonl").read_text().splitlines()[0]),
        {paper["paper_group_id"]: paper for paper in manifest["papers"]},
        library,
    )
    assert blind["case_id"] == "EV4-D-001"
    assert blind["question_zh"] == "论文报告了什么？"
    assert blind["source_pdfs"] == [str((library / "first.pdf").resolve())]
    assert set(blind) == {"case_id", "question_zh", "source_pdfs"}


def test_legacy_manifest_doi_or_normalized_title_overlap_is_rejected(tmp_path: Path) -> None:
    """Reject historical DOI and normalized-title overlap."""
    data_dir, library, _manifest = _valid_fixture(tmp_path)
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(
        json.dumps([{"doi": "https://doi.org/10.5555/FIRST", "title": "An unrelated title"}]),
        encoding="utf-8",
    )

    with pytest.raises(corpus.CorpusValidationError, match="historical DOI duplicate"):
        corpus.validate_dataset(data_dir, library, legacy_manifest_path=legacy_path)


def test_normalized_text_hash_is_separate_and_mismatch_is_rejected(tmp_path: Path) -> None:
    """Reject a normalized-text digest mismatch separately from PDF bytes."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    assert corpus.validate_dataset(data_dir, library)["pdf_present_count"] == 2

    manifest["papers"][0]["source_pdf"]["normalized_text_sha256"] = "0" * 64
    (data_dir / "papers.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(corpus.CorpusValidationError, match="normalized text SHA-256 mismatch"):
        corpus.validate_dataset(data_dir, library)


def test_cross_split_component_and_unresolvable_locator_are_rejected(tmp_path: Path) -> None:
    """Reject cross-split evidence components and invalid page locators."""
    data_dir, library, manifest = _valid_fixture(tmp_path)
    manifest["papers"][1]["split"] = "holdout"
    manifest["papers"][1]["evidence_component_id"] = manifest["papers"][0]["evidence_component_id"]
    (data_dir / "papers.json").write_text(json.dumps(manifest), encoding="utf-8")
    (data_dir / "dev.jsonl").write_text("", encoding="utf-8")
    (data_dir / "holdout.jsonl").write_text("", encoding="utf-8")

    with pytest.raises(corpus.CorpusValidationError, match="component crosses splits"):
        corpus.validate_dataset(data_dir, library)

    manifest["papers"][1]["evidence_component_id"] = "component-b"
    (data_dir / "papers.json").write_text(json.dumps(manifest), encoding="utf-8")
    bad_case = _case(
        {
            "case_id": "EV4-D-004",
            "paper_ids": ["EV4-P001"],
            "evidence": [
                {
                    "claim_id": "c1",
                    "paper_group_id": "EV4-P001",
                    "pdf_page": 1,
                    "printed_page": "1",
                    "section": "Abstract",
                    "locator_quote": "phrase that is not on the page",
                }
            ],
        }
    )
    (data_dir / "dev.jsonl").write_text(json.dumps(bad_case) + "\n", encoding="utf-8")
    with pytest.raises(corpus.CorpusValidationError, match="locator quote not found"):
        corpus.validate_dataset(data_dir, library)


def test_target_size_policy_is_enforced_when_requested(tmp_path: Path) -> None:
    """Enforce the candidate minimum only when target-size validation is enabled."""
    data_dir, library, _manifest = _valid_fixture(tmp_path)

    with pytest.raises(corpus.CorpusValidationError, match="requires at least 24 papers"):
        corpus.validate_dataset(data_dir, library, require_target_size=True)


def test_answerable_case_requires_evidence_for_every_atomic_claim(tmp_path: Path) -> None:
    """Require evidence coverage for every atomic claim in an answer."""
    data_dir, library, _manifest = _valid_fixture(tmp_path)
    rows = [json.loads(line) for line in (data_dir / "dev.jsonl").read_text().splitlines()]
    rows[0]["atomic_claims"].append({"claim_id": "c2", "text_en": "An ungrounded extra claim."})
    (data_dir / "dev.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )

    with pytest.raises(corpus.CorpusValidationError, match="does not cover every atomic claim"):
        corpus.validate_dataset(data_dir, library)
