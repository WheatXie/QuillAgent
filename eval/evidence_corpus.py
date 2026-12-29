"""Offline source, PDF, split, locator, and model-projection checks for evidence-v4."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pymupdf

_DOI_PATTERN = re.compile(r"10\.[0-9]{4,9}/\S+")
_ALLOWED_LICENSES = {
    "CC-BY-4.0": {
        "http://creativecommons.org/licenses/by/4.0/",
        "https://creativecommons.org/licenses/by/4.0/",
    },
    "CC0-1.0": {
        "http://creativecommons.org/publicdomain/zero/1.0/",
        "https://creativecommons.org/publicdomain/zero/1.0/",
    },
}
_ALLOWED_CASE_TYPES = {"single_paper", "cross_paper", "numeric_condition", "abstain"}


class CorpusValidationError(ValueError):
    """Raised when an offline evidence-corpus invariant is not satisfied."""


class _IdentityError(CorpusValidationError):
    """A fixed identity failure reason safe for CLI output."""


def _read_json(path: Path) -> Any:  # noqa: ANN401 - JSON is validated at its boundary.
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CorpusValidationError(f"cannot read JSON {path}: {exc}") from exc


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CorpusValidationError(f"cannot read JSONL {path}: {exc}") from exc
    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CorpusValidationError(f"invalid JSONL at {path}:{line_no}: {exc}") from exc
        if not isinstance(item, dict):
            raise CorpusValidationError(f"JSONL row must be an object at {path}:{line_no}")
        rows.append(item)
    return rows


def normalize_doi(value: str) -> str:
    """Normalize DOI URLs and case for identity comparisons."""
    normalized = value.strip().casefold()
    normalized = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", normalized)
    return normalized.rstrip("./ ")


def normalize_title(value: str) -> str:
    """Normalize a paper title for conservative duplicate detection."""
    text = unicodedata.normalize("NFKD", value).casefold()
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _normalized_locator_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).replace("\u00ad", "")
    text = " ".join(text.split())
    # PDF line wrapping may insert a hyphen and newline inside a word.
    text = re.sub(r"(?<=[A-Za-z0-9])[-‐‑]\s+(?=[A-Za-z0-9])", "", text)
    return text.casefold()


def _words(value: str) -> int:
    return len(value.split())


def _identity_keys(record: dict[str, Any], kind: str) -> tuple[str, str]:
    raw_doi, raw_title = record.get("doi"), record.get("title")
    if not isinstance(raw_doi, str) or not isinstance(raw_title, str):
        raise _IdentityError(f"invalid {kind}")
    doi, title = normalize_doi(raw_doi), normalize_title(raw_title)
    if not _DOI_PATTERN.fullmatch(doi) or not title:
        raise _IdentityError(f"invalid {kind}")
    return doi, title


def _registered_pair(paper: dict[str, Any], alias: dict[str, Any], doi: str) -> bool:
    identifiers = paper.get("persistent_ids")
    version = alias.get("version")
    source = alias.get("metadata_source_url")
    prefix = "https://api.crossref.org/works/"
    if (
        not isinstance(identifiers, list)
        or not isinstance(version, str)
        or not version.strip()
        or alias.get("relationship") != "Crossref has-preprint"
        or not isinstance(source, str)
        or not source.startswith(prefix)
        or unquote(source.removeprefix(prefix)).casefold() != doi
    ):
        return False

    def registered(role: str) -> list[str]:
        return [
            normalize_doi(item["value"])
            for item in identifiers
            if isinstance(item, dict)
            and item.get("scheme") == "doi"
            and item.get("role") == role
            and isinstance(item.get("value"), str)
        ]

    return registered("publisher_version_of_record") == [normalize_doi(paper["doi"])] and (
        registered(f"known_preprint_{version}") == [doi]
    )


def _all_source_identities(rows: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    dois: set[str] = set()
    titles: set[str] = set()
    for row in rows:
        raw_doi = row.get("doi") or row.get("DOI") or ""
        raw_url = row.get("url") or row.get("URL") or ""
        raw_title = row.get("title") or row.get("Title") or ""
        if not isinstance(raw_doi or raw_url, str) or not isinstance(raw_title, str):
            raise _IdentityError("invalid historical manifest")
        doi = normalize_doi(raw_doi or raw_url)
        title = normalize_title(raw_title)
        if _DOI_PATTERN.fullmatch(doi):
            dois.add(doi)
        elif raw_doi or not title:
            raise _IdentityError("invalid historical manifest")
        if title:
            titles.add(title)
    return dois, titles


def _load_legacy_manifest(path: Path) -> tuple[set[str], set[str]]:
    try:
        raw = _read_json(path)
    except (CorpusValidationError, UnicodeError):
        raise _IdentityError("invalid historical manifest") from None
    if isinstance(raw, dict):
        rows = raw.get("papers") or raw.get("sources") or raw.get("records")
    else:
        rows = raw
    if not isinstance(rows, list):
        raise _IdentityError("invalid historical manifest")
    identities = []
    for row in rows:
        if not isinstance(row, dict):
            raise _IdentityError("invalid historical manifest")
        identities.append(row)
        for field in ("known_preprint_aliases", "aliases"):
            aliases = row.get(field, [])
            if not isinstance(aliases, list) or not all(isinstance(a, dict) for a in aliases):
                raise _IdentityError("invalid historical manifest")
            identities.extend(aliases)
    return _all_source_identities(identities)


def _license_link_present(pdf_path: Path, page_no: int, license_url: str) -> bool:
    try:
        with pymupdf.open(pdf_path) as document:
            if page_no < 1 or page_no > len(document):
                return False
            links = document[page_no - 1].get_links()
    except Exception as exc:  # PyMuPDF reports several malformed-document exception types.
        raise CorpusValidationError(
            f"cannot inspect PDF license link {pdf_path.name}: {exc}"
        ) from exc
    expected = license_url.removeprefix("http://").removeprefix("https://").rstrip("/").casefold()
    return any(
        str(link.get("uri") or "")
        .removeprefix("http://")
        .removeprefix("https://")
        .rstrip("/")
        .casefold()
        == expected
        for link in links
    )


def _extract_page_text(pdf_path: Path, page_no: int) -> tuple[str, int]:
    try:
        with pymupdf.open(pdf_path) as document:
            if page_no < 1 or page_no > len(document):
                raise CorpusValidationError(
                    f"PDF page out of range for {pdf_path.name}: {page_no} not in 1..{len(document)}"
                )
            raw_text = document[page_no - 1].get_text("text")
            if not isinstance(raw_text, str):
                raise CorpusValidationError(
                    f"PDF text extraction returned a non-text value: {pdf_path.name}"
                )
            return raw_text, len(document)
    except CorpusValidationError:
        raise
    except Exception as exc:
        raise CorpusValidationError(f"cannot read PDF {pdf_path.name}: {exc}") from exc


def normalized_pdf_text(pdf_path: Path) -> str:
    """Extract stable page-ordered UTF-8 input for the separate text fingerprint."""
    try:
        with pymupdf.open(pdf_path) as document:
            pages = []
            for page in document:
                raw_text = page.get_text("text", sort=True)
                if not isinstance(raw_text, str):
                    raise CorpusValidationError(
                        f"normalized PDF text extraction returned a non-text value: {pdf_path.name}"
                    )
                normalized = unicodedata.normalize("NFKC", raw_text).replace("\u00ad", "")
                pages.append(" ".join(normalized.split()))
            return "\n\f\n".join(pages)
    except Exception as exc:
        raise CorpusValidationError(
            f"cannot extract normalized text from {pdf_path.name}: {exc}"
        ) from exc


def normalized_text_sha256(pdf_path: Path) -> str:
    """Return the configured normalized-text digest for one source PDF."""
    return hashlib.sha256(normalized_pdf_text(pdf_path).encode("utf-8")).hexdigest()


def _check_short_locator(
    *, paper_id: str, pdf_path: Path, page_no: int, quote: str, label: str
) -> None:
    if not isinstance(quote, str) or not quote.strip():
        raise CorpusValidationError(f"{label} has an empty locator quote")
    if _words(quote) > 20:
        raise CorpusValidationError(f"{label} locator quote exceeds 20 words")
    page_text, _page_count = _extract_page_text(pdf_path, page_no)
    if _normalized_locator_text(quote) not in _normalized_locator_text(page_text):
        raise CorpusValidationError(
            f"locator quote not found for {paper_id} PDF page {page_no} ({label})"
        )


def _required_text(record: dict[str, Any], key: str, context: str) -> str:
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CorpusValidationError(f"{context} missing {key}")
    return value.strip()


def _load_cases(data_dir: Path) -> dict[str, list[dict[str, Any]]]:
    return {
        "dev": _read_jsonl(data_dir / "dev.jsonl"),
        "holdout": _read_jsonl(data_dir / "holdout.jsonl"),
    }


def _canonical_record_sha256(record: dict[str, Any]) -> str:
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise CorpusValidationError(f"cannot read locked source PDF {path.name}: {exc}") from exc


def validate_review_freeze(
    data_dir: Path,
    library_dir: Path,
    review_path: Path | None = None,
    *,
    expected_review_sha256: str | None = None,
) -> dict[str, Any]:
    """Fail closed unless a model-review registry locks every case and source PDF.

    The freeze binds case records to paper IDs and raw PDF SHA-256 values. It intentionally
    does not bind the whole papers.json document, so supplemental source-audit metadata can
    change without invalidating a review when the case, paper ID, and PDF bytes stay fixed.
    Call ``validate_dataset`` separately to check evidence locators and corpus provenance.
    """
    data_dir = Path(data_dir)
    library_dir = Path(library_dir)
    review_path = Path(review_path) if review_path is not None else data_dir / "review34.json"
    if not isinstance(expected_review_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", expected_review_sha256
    ):
        raise CorpusValidationError("expected review freeze SHA-256 pin is required")
    review_file_digest = _sha256_file(review_path)
    if review_file_digest != expected_review_sha256:
        raise CorpusValidationError("review freeze file digest mismatch")
    review = _read_json(review_path)
    if not isinstance(review, dict):
        raise CorpusValidationError("review freeze must be a JSON object")
    if review.get("schema_version") != 1 or review.get("dataset_id") != "evidence-v4":
        raise CorpusValidationError("unsupported review freeze schema or dataset")
    if review.get("review_id") != "evidence-v4-34":
        raise CorpusValidationError("unexpected review freeze ID")
    if review.get("reviewer_kind") != "model":
        raise CorpusValidationError("review freeze must identify a model reviewer")
    if review.get("review_method") != "answer-first-then-annotation-comparison":
        raise CorpusValidationError("review freeze method is missing or unsupported")
    review_scope = review.get("review_scope")
    expected_identity_fields = [
        "case_id",
        "split",
        "paper_group_ids",
        "source_pdf_sha256",
        "final_case_sha256",
    ]
    if (
        not isinstance(review_scope, dict)
        or review_scope.get("answer_first_before_annotation_comparison") is not True
        or review_scope.get("candidate_model_results_seen_in_phase_one") is not False
        or review_scope.get("retrieval_results_viewed_or_run") is not False
        or review_scope.get("human_review_claimed") is not False
        or review_scope.get("freeze_identity_fields") != expected_identity_fields
    ):
        raise CorpusValidationError("review scope violates the independent-review boundary")

    hex_digest = re.compile(r"[0-9a-f]{64}")
    initial_review_digest = review.get("initial_review_sha256")
    if not isinstance(initial_review_digest, str) or not hex_digest.fullmatch(
        initial_review_digest
    ):
        raise CorpusValidationError("review freeze has an invalid initial review SHA-256")
    for field in ("baseline_annotation_sha256", "final_annotation_sha256"):
        digests = review.get(field)
        if not isinstance(digests, dict) or set(digests) != {"dev.jsonl", "holdout.jsonl"}:
            raise CorpusValidationError(f"review freeze has incomplete {field}")
        if any(
            not isinstance(value, str) or not hex_digest.fullmatch(value)
            for value in digests.values()
        ):
            raise CorpusValidationError(f"review freeze has an invalid digest in {field}")
    for filename, expected_digest in review["final_annotation_sha256"].items():
        if _sha256_file(data_dir / filename) != expected_digest:
            raise CorpusValidationError(f"final annotation file digest mismatch: {filename}")

    manifest = _read_json(data_dir / "papers.json")
    if not isinstance(manifest, dict) or manifest.get("dataset_id") != "evidence-v4":
        raise CorpusValidationError("review freeze source manifest must identify evidence-v4")
    paper_rows = manifest.get("papers")
    if not isinstance(paper_rows, list):
        raise CorpusValidationError("review freeze source manifest has no papers list")
    paper_by_id: dict[str, dict[str, Any]] = {}
    for paper in paper_rows:
        if not isinstance(paper, dict):
            raise CorpusValidationError("review freeze source rows must be objects")
        paper_id = _required_text(paper, "paper_group_id", "review freeze paper")
        if paper_id in paper_by_id:
            raise CorpusValidationError(f"duplicate source paper ID in review freeze: {paper_id}")
        paper_by_id[paper_id] = paper

    cases_by_split = _load_cases(data_dir)
    case_by_id: dict[str, dict[str, Any]] = {}
    for split, rows in cases_by_split.items():
        for case in rows:
            case_id = _required_text(case, "case_id", f"{split} review freeze case")
            if case_id in case_by_id:
                raise CorpusValidationError(f"duplicate case ID in review freeze: {case_id}")
            if case.get("split") != split:
                raise CorpusValidationError(f"review freeze case split mismatch: {case_id}")
            case_by_id[case_id] = case

    items = review.get("items")
    review_case_count = review.get("case_count")
    if (
        not isinstance(items, list)
        or isinstance(review_case_count, bool)
        or not isinstance(review_case_count, int)
        or review_case_count != len(case_by_id)
    ):
        raise CorpusValidationError("review freeze case count does not match annotation files")
    item_by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise CorpusValidationError("review freeze items must be objects")
        case_id = _required_text(item, "case_id", "review freeze item")
        if case_id in item_by_id:
            raise CorpusValidationError(f"duplicate review freeze item: {case_id}")
        item_by_id[case_id] = item
    if set(item_by_id) != set(case_by_id):
        raise CorpusValidationError("review items do not cover every case")

    assessment_counts: Counter[str] = Counter()
    disposition_counts: Counter[str] = Counter()
    open_dispute_count = 0
    allowed_assessments = {"pass", "ambiguous", "fail"}
    allowed_dispositions = {"retained", "corrected", "retained_with_note", "excluded", "unresolved"}
    for case_id, case in case_by_id.items():
        item = item_by_id[case_id]
        paper_ids = case.get("paper_group_ids")
        if (
            not isinstance(paper_ids, list)
            or not paper_ids
            or any(not isinstance(paper_id, str) or not paper_id for paper_id in paper_ids)
            or len(set(paper_ids)) != len(paper_ids)
        ):
            raise CorpusValidationError(f"review freeze case has no source paper IDs: {case_id}")
        if item.get("split") != case.get("split") or item.get("source_paper_ids") != paper_ids:
            raise CorpusValidationError(f"review freeze case identity mismatch: {case_id}")
        expected_sources: dict[str, str] = {}
        for paper_id in paper_ids:
            paper = paper_by_id.get(paper_id)
            if paper is None:
                raise CorpusValidationError(
                    f"review freeze references unknown source paper: {paper_id}"
                )
            source_pdf = paper.get("source_pdf")
            if not isinstance(source_pdf, dict):
                raise CorpusValidationError(f"review freeze source PDF missing: {paper_id}")
            filename = _required_text(source_pdf, "local_filename", paper_id)
            if Path(filename).name != filename:
                raise CorpusValidationError(f"unsafe review freeze PDF filename: {filename}")
            digest = _required_text(source_pdf, "sha256", paper_id).casefold()
            if not hex_digest.fullmatch(digest):
                raise CorpusValidationError(f"invalid review freeze source PDF SHA-256: {paper_id}")
            expected_sources[paper_id] = digest
            pdf_path = library_dir / filename
            if not pdf_path.is_file() or _sha256_file(pdf_path) != digest:
                raise CorpusValidationError(f"locked source PDF bytes mismatch: {paper_id}")
        locked_sources = item.get("source_pdf_sha256")
        if not isinstance(locked_sources, dict) or locked_sources != expected_sources:
            raise CorpusValidationError(f"source PDF digest lock mismatch: {case_id}")
        initial_case_digest = item.get("initial_case_sha256")
        final_case_digest = item.get("final_case_sha256")
        if not isinstance(initial_case_digest, str) or not hex_digest.fullmatch(
            initial_case_digest
        ):
            raise CorpusValidationError(f"invalid initial case SHA-256: {case_id}")
        if final_case_digest != _canonical_record_sha256(case):
            raise CorpusValidationError(f"final case digest mismatch: {case_id}")
        assessment = item.get("assessment")
        disposition = item.get("disposition")
        if (
            not isinstance(assessment, str)
            or assessment not in allowed_assessments
            or not isinstance(disposition, str)
            or disposition not in allowed_dispositions
        ):
            raise CorpusValidationError(f"invalid review assessment or disposition: {case_id}")
        dispute_codes = item.get("dispute_codes")
        if (
            not isinstance(dispute_codes, list)
            or any(not isinstance(code, str) or not code for code in dispute_codes)
            or len(set(dispute_codes)) != len(dispute_codes)
        ):
            raise CorpusValidationError(f"invalid dispute codes: {case_id}")
        dispute_note = item.get("dispute_note")
        if not isinstance(dispute_note, str):
            raise CorpusValidationError(f"review note must be a string: {case_id}")
        if (dispute_codes or assessment != "pass") and not dispute_note.strip():
            raise CorpusValidationError(f"review note is required: {case_id}")
        assessment_counts[assessment] += 1
        disposition_counts[disposition] += 1
        if dispute_codes:
            open_dispute_count += len(dispute_codes)

    if review.get("assessment_counts") != dict(sorted(assessment_counts.items())):
        raise CorpusValidationError("review assessment counts are inconsistent")
    if review.get("disposition_counts") != dict(sorted(disposition_counts.items())):
        raise CorpusValidationError("review disposition counts are inconsistent")
    recorded_open_dispute_count = review.get("open_dispute_count")
    if (
        isinstance(recorded_open_dispute_count, bool)
        or not isinstance(recorded_open_dispute_count, int)
        or recorded_open_dispute_count != open_dispute_count
    ):
        raise CorpusValidationError("review open-dispute count is inconsistent")
    return {
        "status": "valid",
        "dataset_id": "evidence-v4",
        "review_id": review["review_id"],
        "review_sha256": review_file_digest,
        "reviewer_kind": "model",
        "case_count": len(case_by_id),
        "source_count": len(
            {paper_id for case in case_by_id.values() for paper_id in case["paper_group_ids"]}
        ),
        "assessment_counts": dict(sorted(assessment_counts.items())),
        "disposition_counts": dict(sorted(disposition_counts.items())),
        "open_dispute_count": open_dispute_count,
        "final_annotation_sha256": review["final_annotation_sha256"],
    }


def validate_dataset(
    data_dir: Path,
    library_dir: Path,
    *,
    legacy_manifest_path: Path | None = None,
    require_target_size: bool = False,
) -> dict[str, Any]:
    """Validate the source manifest, local PDFs, case annotations, and split graph."""
    data_dir = Path(data_dir)
    library_dir = Path(library_dir)
    manifest = _read_json(data_dir / "papers.json")
    if not isinstance(manifest, dict) or manifest.get("dataset_id") != "evidence-v4":
        raise CorpusValidationError("papers.json must identify dataset_id=evidence-v4")
    if manifest.get("version") != 1:
        raise CorpusValidationError("unsupported evidence-v4 manifest version")
    review_state = manifest.get("human_review")
    if not isinstance(review_state, dict) or not review_state.get("status"):
        raise CorpusValidationError("human_review status must be recorded")
    if review_state.get("candidate_model_scored") is not False:
        raise CorpusValidationError("candidate model scoring must remain false for evidence-v4")
    if review_state.get("online_retrieval_run") is not False:
        raise CorpusValidationError("online retrieval must remain false for evidence-v4")
    if (
        not isinstance(review_state.get("independent_passes_recorded"), int)
        or review_state["independent_passes_recorded"] < 0
    ):
        raise CorpusValidationError(
            "human_review independent_passes_recorded must be a non-negative integer"
        )
    papers = manifest.get("papers")
    if not isinstance(papers, list) or not papers:
        raise CorpusValidationError("papers.json must contain a non-empty papers list")

    annotation_license = manifest.get("sources", {}).get("annotations", {})
    if not isinstance(annotation_license, dict) or not annotation_license.get("status"):
        raise CorpusValidationError("annotation license status must be recorded separately")
    text_spec = manifest.get("text_extraction")
    if not isinstance(text_spec, dict):
        raise CorpusValidationError("text_extraction specification is missing")
    if (
        text_spec.get("extractor") != "PyMuPDF"
        or text_spec.get("extractor_version") != pymupdf.__version__
    ):
        raise CorpusValidationError("text_extraction must identify the current PyMuPDF version")
    if text_spec.get("method") != 'page.get_text("text", sort=True)':
        raise CorpusValidationError("unsupported normalized text extraction method")
    if (
        text_spec.get("normalization")
        != "Unicode NFKC; remove U+00AD; collapse Unicode whitespace per page"
    ):
        raise CorpusValidationError("unsupported normalized text normalization")
    if text_spec.get("page_separator") != "\\n\\f\\n" or text_spec.get("encoding") != "UTF-8":
        raise CorpusValidationError("unsupported normalized text page separator or encoding")

    paper_by_id: dict[str, dict[str, Any]] = {}
    doi_to_id: dict[str, str] = {}
    title_to_id: dict[str, str] = {}
    digest_to_id: dict[str, str] = {}
    component_split: dict[str, str] = {}
    license_counts: Counter[str] = Counter()
    for paper in papers:
        if not isinstance(paper, dict):
            raise CorpusValidationError("each paper record must be an object")
        paper_id = _required_text(paper, "paper_group_id", "paper")
        if paper_id in paper_by_id:
            raise CorpusValidationError(f"duplicate paper_group_id: {paper_id}")
        doi, title = _identity_keys(paper, "paper identity")
        if doi in doi_to_id:
            raise _IdentityError("duplicate DOI within corpus")
        if title in title_to_id:
            raise _IdentityError("duplicate normalized title within corpus")
        doi_to_id[doi] = paper_id
        title_to_id[title] = paper_id

        split = _required_text(paper, "split", paper_id)
        if split not in {"dev", "holdout"}:
            raise CorpusValidationError(f"invalid split for {paper_id}: {split}")
        component = _required_text(paper, "evidence_component_id", paper_id)
        if component in component_split and component_split[component] != split:
            raise CorpusValidationError(f"component crosses splits: {component}")
        component_split[component] = split

        license_row = paper.get("source_license")
        if not isinstance(license_row, dict):
            raise CorpusValidationError(f"{paper_id} missing source license")
        license_id = _required_text(license_row, "spdx_id", paper_id)
        license_url = _required_text(license_row, "url", paper_id)
        if license_id not in _ALLOWED_LICENSES or license_url.rstrip("/") not in {
            value.rstrip("/") for value in _ALLOWED_LICENSES[license_id]
        }:
            raise CorpusValidationError(f"unsupported source license for {paper_id}: {license_id}")
        license_evidence = license_row.get("evidence")
        if not isinstance(license_evidence, dict):
            raise CorpusValidationError(f"{paper_id} missing license evidence")
        if license_evidence.get("observed_url") != license_url:
            raise CorpusValidationError(f"{paper_id} license evidence URL does not match license")
        license_page = license_evidence.get("pdf_page")
        if not isinstance(license_page, int) or license_page < 1:
            raise CorpusValidationError(f"{paper_id} license evidence has invalid PDF page")

        source_pdf = paper.get("source_pdf")
        if not isinstance(source_pdf, dict):
            raise CorpusValidationError(f"{paper_id} missing source_pdf")
        filename = _required_text(source_pdf, "local_filename", paper_id)
        if Path(filename).name != filename:
            raise CorpusValidationError(f"unsafe PDF filename for {paper_id}: {filename}")
        pdf_path = library_dir / filename
        if not pdf_path.is_file():
            raise CorpusValidationError(f"PDF missing from offline library: {filename}")
        digest = _required_text(source_pdf, "sha256", paper_id).casefold()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise CorpusValidationError(f"invalid SHA-256 for {paper_id}")
        actual_digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if actual_digest != digest:
            raise CorpusValidationError(f"PDF SHA-256 mismatch for {paper_id}")
        text_digest = _required_text(source_pdf, "normalized_text_sha256", paper_id).casefold()
        if not re.fullmatch(r"[0-9a-f]{64}", text_digest):
            raise CorpusValidationError(f"invalid normalized text SHA-256 for {paper_id}")
        if normalized_text_sha256(pdf_path) != text_digest:
            raise CorpusValidationError(f"normalized text SHA-256 mismatch for {paper_id}")
        if digest in digest_to_id:
            raise CorpusValidationError(
                f"duplicate PDF digest within corpus: {paper_id} and {digest_to_id[digest]}"
            )
        digest_to_id[digest] = paper_id
        page_count = source_pdf.get("pdf_pages")
        if not isinstance(page_count, int) or page_count < 1:
            raise CorpusValidationError(f"invalid PDF page count for {paper_id}")
        _first_page_text, actual_pages = _extract_page_text(pdf_path, 1)
        if actual_pages != page_count:
            raise CorpusValidationError(f"PDF page count mismatch for {paper_id}")
        if not _license_link_present(pdf_path, license_page, license_url):
            raise CorpusValidationError(f"source PDF license link missing for {paper_id}")

        paper_by_id[paper_id] = paper
        license_counts[license_id] += 1

    # Reserve every primary before any alias, including primaries later in the manifest.
    for paper_id, paper in paper_by_id.items():
        title = normalize_title(paper["title"])
        aliases = paper.get("known_preprint_aliases", [])
        if not isinstance(aliases, list):
            raise _IdentityError("invalid version alias")
        for alias in aliases:
            if not isinstance(alias, dict):
                raise _IdentityError("invalid version alias")
            alias_doi, alias_title = _identity_keys(alias, "version alias")
            if alias_doi in doi_to_id:
                raise _IdentityError("duplicate version alias DOI within corpus")
            if alias_title in title_to_id and (
                title_to_id[alias_title] != paper_id or alias_title != title
            ):
                raise _IdentityError("duplicate version alias title within corpus")
            if alias.get("industry_v1_match", False) is not False or (
                alias_title == title and not _registered_pair(paper, alias, alias_doi)
            ):
                raise _IdentityError("invalid version alias registration")
            doi_to_id[alias_doi] = paper_id
            title_to_id[alias_title] = paper_id

    # A second owner's registration contradicts the nested alias even without a title.
    for paper_id, paper in paper_by_id.items():
        identifiers = paper.get("persistent_ids", [])
        if not isinstance(identifiers, list):
            raise _IdentityError("invalid persistent identifiers")
        for identifier in identifiers:
            if not isinstance(identifier, dict):
                raise _IdentityError("invalid persistent identifiers")
            if identifier.get("scheme") != "doi":
                continue
            value = _required_text(identifier, "value", "registered DOI")
            key = normalize_doi(value)
            if not _DOI_PATTERN.fullmatch(key):
                raise _IdentityError("invalid persistent identifiers")
            if doi_to_id.setdefault(key, paper_id) != paper_id:
                raise _IdentityError("ambiguous DOI registration")

    if legacy_manifest_path is not None:
        legacy_dois, legacy_titles = _load_legacy_manifest(Path(legacy_manifest_path))
        if not legacy_dois.isdisjoint(doi_to_id):
            raise _IdentityError("historical DOI duplicate")
        if not legacy_titles.isdisjoint(title_to_id):
            raise _IdentityError("historical title duplicate")

    cases_by_split = _load_cases(data_dir)
    case_ids: set[str] = set()
    case_types: Counter[str] = Counter()
    for split, rows in cases_by_split.items():
        for case in rows:
            case_id = _required_text(case, "case_id", f"{split} case")
            if case_id in case_ids:
                raise CorpusValidationError(f"duplicate case_id: {case_id}")
            case_ids.add(case_id)
            if case.get("split") != split:
                raise CorpusValidationError(f"case split does not match {split}.jsonl: {case_id}")
            case_type = case.get("case_type")
            if case_type not in _ALLOWED_CASE_TYPES:
                raise CorpusValidationError(f"invalid case_type for {case_id}: {case_type}")
            case_types[case_type] += 1
            question = _required_text(case, "question_zh", case_id)
            _ = question
            _required_text(case, "gold_answer_en", case_id)
            paper_ids = case.get("paper_group_ids")
            if not isinstance(paper_ids, list) or not paper_ids:
                raise CorpusValidationError(f"{case_id} has no paper_group_ids")
            if len(set(paper_ids)) != len(paper_ids):
                raise CorpusValidationError(f"{case_id} repeats a paper_group_id")
            if any(paper_id not in paper_by_id for paper_id in paper_ids):
                raise CorpusValidationError(f"{case_id} references an unknown paper_group_id")
            if any(paper_by_id[paper_id]["split"] != split for paper_id in paper_ids):
                raise CorpusValidationError(f"{case_id} crosses paper splits")
            components = {paper_by_id[paper_id]["evidence_component_id"] for paper_id in paper_ids}
            if len(components) != 1:
                raise CorpusValidationError(f"{case_id} crosses evidence components")
            if case_type == "cross_paper" and len(paper_ids) < 2:
                raise CorpusValidationError(
                    f"cross-paper case needs at least two papers: {case_id}"
                )
            if (
                case_type in {"single_paper", "numeric_condition", "abstain"}
                and len(paper_ids) != 1
            ):
                raise CorpusValidationError(
                    f"{case_type} case must name exactly one paper: {case_id}"
                )
            atomic_claims = case.get("atomic_claims")
            if not isinstance(atomic_claims, list):
                raise CorpusValidationError(f"{case_id} atomic_claims must be a list")
            claim_ids: set[str] = set()
            for claim in atomic_claims:
                if not isinstance(claim, dict):
                    raise CorpusValidationError(f"invalid atomic claim in {case_id}")
                claim_id = _required_text(claim, "claim_id", case_id)
                _required_text(claim, "text_en", case_id)
                if claim_id in claim_ids:
                    raise CorpusValidationError(
                        f"duplicate atomic claim_id in {case_id}: {claim_id}"
                    )
                claim_ids.add(claim_id)
            if case_type == "numeric_condition":
                numeric = case.get("numeric_assertions")
                if not isinstance(numeric, list) or not numeric:
                    raise CorpusValidationError(
                        f"numeric case has no numeric_assertions: {case_id}"
                    )
                for item in numeric:
                    if (
                        not isinstance(item, dict)
                        or not isinstance(item.get("unit"), str)
                        or not item["unit"].strip()
                        or item.get("claim_id") not in claim_ids
                    ):
                        raise CorpusValidationError(f"invalid numeric assertion in {case_id}")
                    if isinstance(item.get("value"), bool) or not isinstance(
                        item.get("value"), (int, float)
                    ):
                        raise CorpusValidationError(
                            f"numeric assertion has no numeric value in {case_id}"
                        )

            answerability = case.get("answerability")
            evidence = case.get("evidence")
            if not isinstance(evidence, list):
                raise CorpusValidationError(f"{case_id} evidence must be a list")
            if case_type == "abstain":
                if answerability != "abstain" or evidence or claim_ids:
                    raise CorpusValidationError(
                        f"abstention case must have no answer evidence: {case_id}"
                    )
                absence_checks = case.get("absence_check")
                if not isinstance(absence_checks, list) or not absence_checks:
                    raise CorpusValidationError(f"abstention case needs checked scope: {case_id}")
                for check in absence_checks:
                    if not isinstance(check, dict):
                        raise CorpusValidationError(f"invalid absence check in {case_id}")
                    paper_id = check.get("paper_group_id")
                    if not isinstance(paper_id, str) or paper_id not in paper_ids:
                        raise CorpusValidationError(
                            f"absence check uses a non-participating paper: {case_id}"
                        )
                    page_no = check.get("pdf_page")
                    if not isinstance(page_no, int):
                        raise CorpusValidationError(f"absence check has invalid page: {case_id}")
                    pdf_path = library_dir / paper_by_id[paper_id]["source_pdf"]["local_filename"]
                    _check_short_locator(
                        paper_id=paper_id,
                        pdf_path=pdf_path,
                        page_no=page_no,
                        quote=str(check.get("locator_quote") or ""),
                        label=case_id,
                    )
            else:
                if answerability != "answerable" or not evidence:
                    raise CorpusValidationError(
                        f"answerable case needs supporting evidence: {case_id}"
                    )
                covered_papers: set[str] = set()
                covered_claim_ids: set[str] = set()
                for evidence_row in evidence:
                    if not isinstance(evidence_row, dict):
                        raise CorpusValidationError(f"invalid evidence row in {case_id}")
                    paper_id = evidence_row.get("paper_group_id")
                    if not isinstance(paper_id, str) or paper_id not in paper_ids:
                        raise CorpusValidationError(
                            f"evidence uses a non-participating paper: {case_id}"
                        )
                    claim_id = evidence_row.get("claim_id")
                    if not isinstance(claim_id, str) or claim_id not in claim_ids:
                        raise CorpusValidationError(f"evidence has an unknown claim_id: {case_id}")
                    page_no = evidence_row.get("pdf_page")
                    if not isinstance(page_no, int):
                        raise CorpusValidationError(f"evidence has invalid page: {case_id}")
                    pdf_path = library_dir / paper_by_id[paper_id]["source_pdf"]["local_filename"]
                    _check_short_locator(
                        paper_id=paper_id,
                        pdf_path=pdf_path,
                        page_no=page_no,
                        quote=str(evidence_row.get("locator_quote") or ""),
                        label=case_id,
                    )
                    covered_papers.add(paper_id)
                    covered_claim_ids.add(claim_id)
                if covered_claim_ids != claim_ids:
                    raise CorpusValidationError(
                        f"evidence does not cover every atomic claim in {case_id}"
                    )
                if case_type == "cross_paper" and covered_papers != set(paper_ids):
                    raise CorpusValidationError(
                        f"cross-paper evidence does not cover every paper: {case_id}"
                    )

    missing = _read_json(data_dir / "missing.json")
    if not isinstance(missing, list):
        raise CorpusValidationError("missing.json must be a list")
    paper_count = len(papers)
    case_count = len(case_ids)
    if require_target_size and paper_count < 24:
        raise CorpusValidationError("evidence-v4 requires at least 24 papers")
    if require_target_size and not 48 <= case_count <= 80:
        raise CorpusValidationError("evidence-v4 requires 48 to 80 cases")

    return {
        "dataset_id": manifest["dataset_id"],
        "paper_count": paper_count,
        "pdf_present_count": paper_count,
        "normalized_text_hash_count": paper_count,
        "text_extractor": f"PyMuPDF {pymupdf.__version__}",
        "case_count": case_count,
        "case_count_by_split": {split: len(rows) for split, rows in cases_by_split.items()},
        "case_type_counts": dict(sorted(case_types.items())),
        "license_counts": dict(sorted(license_counts.items())),
        "missing_count": len(missing),
        "history_check": "recomputed"
        if legacy_manifest_path is not None
        else "manifest_recorded_only",
        "offline_only": True,
    }


def project_for_model(case: dict[str, Any], papers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Return only user query text and file attachments, omitting all grading fields."""
    paper_ids = case.get("paper_group_ids")
    if not isinstance(paper_ids, list) or not paper_ids:
        raise CorpusValidationError("cannot project a case without source papers")
    attachments: list[str] = []
    for paper_id in paper_ids:
        paper = papers.get(paper_id)
        if not isinstance(paper, dict):
            raise CorpusValidationError(f"cannot project unknown paper: {paper_id}")
        source_pdf = paper.get("source_pdf")
        if not isinstance(source_pdf, dict):
            raise CorpusValidationError(f"paper has no PDF attachment: {paper_id}")
        attachments.append(_required_text(source_pdf, "local_filename", paper_id))
    return {"question_zh": _required_text(case, "question_zh", "case"), "attachments": attachments}


def blind_review_projection(
    case: dict[str, Any], papers: dict[str, dict[str, Any]], library_dir: Path
) -> dict[str, Any]:
    """Expose a case ID, query, and source PDFs while withholding all grading metadata."""
    model_projection = project_for_model(case, papers)
    library_dir = Path(library_dir).resolve()
    source_paths = [
        str((library_dir / filename).resolve()) for filename in model_projection["attachments"]
    ]
    if any(Path(source_path).parent != library_dir for source_path in source_paths):
        raise CorpusValidationError("review projection source escapes the approved library")
    return {
        "case_id": _required_text(case, "case_id", "case"),
        "question_zh": model_projection["question_zh"],
        "source_pdfs": source_paths,
    }


def main(argv: list[str] | None = None) -> int:
    """Run offline evidence-corpus validation and review projections."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate_parser = subparsers.add_parser(
        "validate", help="validate the public source corpus offline"
    )
    validate_parser.add_argument("--data-dir", type=Path, required=True)
    validate_parser.add_argument("--library-dir", type=Path, required=True)
    validate_parser.add_argument("--legacy-manifest", type=Path)
    freeze_parser = subparsers.add_parser(
        "validate-review-freeze", help="validate an independent model-review freeze offline"
    )
    freeze_parser.add_argument("--data-dir", type=Path, required=True)
    freeze_parser.add_argument("--library-dir", type=Path, required=True)
    freeze_parser.add_argument("--review-file", type=Path)
    freeze_parser.add_argument("--expected-review-sha256", required=True)
    blind_parser = subparsers.add_parser(
        "blind-case", help="project a case for answer-first independent review"
    )
    blind_parser.add_argument("--data-dir", type=Path, required=True)
    blind_parser.add_argument("--library-dir", type=Path, required=True)
    blind_parser.add_argument("--split", choices=("dev", "holdout"), required=True)
    blind_parser.add_argument("--case-id", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-review-freeze":
            report = validate_review_freeze(
                args.data_dir,
                args.library_dir,
                args.review_file,
                expected_review_sha256=args.expected_review_sha256,
            )
            print(json.dumps(report, ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "blind-case":
            validate_dataset(args.data_dir, args.library_dir, require_target_size=True)
            manifest = _read_json(args.data_dir / "papers.json")
            papers = {paper["paper_group_id"]: paper for paper in manifest["papers"]}
            cases = _read_jsonl(args.data_dir / f"{args.split}.jsonl")
            matches = [case for case in cases if case.get("case_id") == args.case_id]
            if len(matches) != 1:
                raise CorpusValidationError(f"expected one case {args.case_id} in {args.split}")
            result = blind_review_projection(matches[0], papers, args.library_dir)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        report = validate_dataset(
            args.data_dir,
            args.library_dir,
            legacy_manifest_path=args.legacy_manifest,
            require_target_size=True,
        )
    except CorpusValidationError as exc:
        reason = str(exc)
        if args.command == "validate" and not isinstance(exc, _IdentityError):
            reason = "corpus validation failed"
        print(
            json.dumps({"status": "invalid", "error": reason}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"status": "valid", **report}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
