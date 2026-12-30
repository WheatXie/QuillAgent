"""Source-only, same-domain content-hash supplement for ticket 89.

This module reads source metadata and historical PDFs only. It never loads case
records, emits source text, or writes to an input archive.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import pymupdf
from eval.evidence_corpus import CorpusValidationError, normalized_pdf_text
from eval.source_audit import normalize_doi

EXPECTED_NEW_SOURCES = 24
EXPECTED_HISTORICAL_SOURCES = 96
EXPECTED_HISTORICAL_PDF_COUNT = 85
EXPECTED_TITLE_MATCHED_PDF_COUNT = 81
EXPECTED_TITLE_SUSPECT_PDF_COUNT = 4
EXPECTED_DOWNLOAD_FAILURE_COUNT = 11
METADATA89_SHA256 = "5277d108474cf9944f599277aab7325b35d910d943253841879467af11524b60"
HISTORY_SHA256_REGISTRY_SHA256 = "b8fdb48ad1d6d8a83008df39679750ef960813490afc58e092e35e93a3e88010"

ABSTRACT_DOMAIN = "normalized_abstract_text"
PDF_TEXT_DOMAIN = "normalized_full_text"
PDF_BYTES_DOMAIN = "pdf_bytes"
ABSTRACT_ALGORITHM = "plos-solr-nfkc-no-soft-hyphen-casefold-collapse-ws-v1-unicode-15.1.0"
PDF_TEXT_ALGORITHM = "evidence-corpus-normalized-pdf-text-v1"
PDF_BYTES_ALGORITHM = "sha256-raw-pdf-bytes-v1"
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
_ALLOWED_SOURCE_ISSUES = {
    "new_manifest_binding_mismatch",
    "public_abstract_doi_unbound",
    "new_pdf_digest_missing",
    "new_full_text_digest_unavailable",
    "new_full_text_empty",
    "historical_doi_missing",
    "historical_doi_binding_mismatch",
    "historical_abstract_sha256_drift",
    "historical_abstract_empty_or_short",
    "historical_abstract_unverified",
    "historical_download_registry_unverified",
    "historical_download_status_unresolved",
    "historical_download_index_status_mismatch",
    "historical_pdf_registration_drift",
    "historical_pdf_path_unavailable",
    "historical_pdf_sha256_drift",
    "historical_pdf_text_unavailable",
    "historical_pdf_text_empty",
}
_HISTORY_SHA_KEYS = {
    "benchmarks/industry-v1/data/manifest.json": "history_source_manifest",
    "benchmarks/industry-v1/library/index.json": "history_pdf_index",
    "benchmarks/industry-v1/library/download_sources.json": "history_download_registry",
}


class SourceContentError(ValueError):
    """A fixed, safe failure category for source-only verification."""

    def __init__(self, category: str) -> None:
        super().__init__(category)
        self.category = category


class FingerprintComparisonError(ValueError):
    """Raised when two fingerprints do not share a comparable domain/version."""

    def __init__(self, category: str) -> None:
        super().__init__(category)
        self.category = category


@dataclass(frozen=True)
class Fingerprint:
    """SHA-256 digest tagged with a stable content domain and algorithm."""

    domain: str
    algorithm: str
    sha256: str

    def __post_init__(self) -> None:
        if not self.domain or not self.algorithm or not _HEX_DIGEST.fullmatch(self.sha256):
            raise FingerprintComparisonError("invalid_fingerprint")


@dataclass(frozen=True)
class SourceEvidence:
    """In-memory source evidence; ``source_token`` must already be opaque."""

    source_token: str
    qualification: str
    abstract: Fingerprint | None
    full_text: Fingerprint | None
    pdf_bytes: Fingerprint | None
    issues: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not _HEX_DIGEST.fullmatch(self.source_token):
            raise SourceContentError("invalid_source_token")
        if self.qualification not in {
            "registered_new_source",
            "title_matched",
            "title_suspect",
            "download_failed",
        }:
            raise SourceContentError("invalid_source_qualification")
        if any(issue not in _ALLOWED_SOURCE_ISSUES for issue in self.issues):
            raise SourceContentError("invalid_source_issue")


def normalize_plos_abstract(value: str) -> str:
    """Apply the metadata89 PLOS abstract normalization in its registered order."""
    if not isinstance(value, str):
        raise SourceContentError("invalid_abstract_type")
    text = unicodedata.normalize("NFKC", value).replace("\u00ad", "").casefold()
    return " ".join(text.split())


def _hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _hash_text(value: str) -> str:
    return _hash_bytes(value.encode("utf-8"))


def _source_token(value: str, domain: str) -> str:
    return _hash_text(f"{domain}\0{value}")


def compare_fingerprints(left: Fingerprint, right: Fingerprint) -> bool:
    """Compare only identical text domains created by the same algorithm version."""
    if left.domain != right.domain:
        raise FingerprintComparisonError("fingerprint_domain_mismatch")
    if left.algorithm != right.algorithm:
        raise FingerprintComparisonError("fingerprint_algorithm_mismatch")
    return left.sha256 == right.sha256


def expected_fingerprint_schema(dimension: str) -> tuple[str, str]:
    """Return the one permitted content domain and algorithm for a report dimension."""
    schemas = {
        "abstract": (ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM),
        "full_text": (PDF_TEXT_DOMAIN, _pdf_text_algorithm()),
        "pdf_bytes": (PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM),
    }
    try:
        return schemas[dimension]
    except KeyError:
        raise FingerprintComparisonError("unknown_fingerprint_dimension") from None


def _dimension(left: Fingerprint | None, right: Fingerprint | None, name: str) -> dict[str, Any]:
    expected_domain, expected_algorithm = expected_fingerprint_schema(name)
    result: dict[str, Any] = {
        "status": "pending",
        "new_sha256": left.sha256 if left else None,
        "historical_sha256": right.sha256 if right else None,
    }
    for side, fingerprint in (("new", left), ("historical", right)):
        if fingerprint is None:
            continue
        if fingerprint.domain != expected_domain:
            result["status"] = "incomparable"
            result["reason"] = f"{side}_fingerprint_domain_mismatch"
            return result
        if fingerprint.algorithm != expected_algorithm:
            result["status"] = "incomparable"
            result["reason"] = f"{side}_fingerprint_algorithm_mismatch"
            return result
    if left is None or right is None:
        return result
    try:
        matched = compare_fingerprints(left, right)
    except FingerprintComparisonError as exc:
        result["status"] = "incomparable"
        result["reason"] = exc.category
    else:
        result["status"] = "match" if matched else "distinct"
    return result


def _validate_cohort(new_sources: list[SourceEvidence], history: list[SourceEvidence]) -> None:
    if len(new_sources) != EXPECTED_NEW_SOURCES:
        raise SourceContentError("new_source_denominator_mismatch")
    if len(history) != EXPECTED_HISTORICAL_SOURCES:
        raise SourceContentError("historical_source_denominator_mismatch")
    if len({item.source_token for item in new_sources}) != len(new_sources):
        raise SourceContentError("duplicate_new_source_token")
    if len({item.source_token for item in history}) != len(history):
        raise SourceContentError("duplicate_historical_source_token")
    counts = Counter(item.qualification for item in history)
    if counts != Counter(
        {
            "title_matched": EXPECTED_TITLE_MATCHED_PDF_COUNT,
            "title_suspect": EXPECTED_TITLE_SUSPECT_PDF_COUNT,
            "download_failed": EXPECTED_DOWNLOAD_FAILURE_COUNT,
        }
    ):
        raise SourceContentError("historical_qualification_denominator_mismatch")
    if any(item.qualification != "registered_new_source" for item in new_sources):
        raise SourceContentError("new_source_qualification_mismatch")


def _source_rows(sources: list[SourceEvidence]) -> list[dict[str, Any]]:
    return [
        {
            "source_sha256": source.source_token,
            "qualification": source.qualification,
            "issues": list(source.issues),
        }
        for source in sources
    ]


def audit_pairs(new_sources: list[SourceEvidence], history: list[SourceEvidence]) -> dict[str, Any]:
    """Build an ordered 24x96 pair ledger and deduplicate overlap by pair."""
    _validate_cohort(new_sources, history)
    pairs: list[dict[str, Any]] = []
    dimension_counts: dict[str, Counter[str]] = {
        "abstract": Counter(),
        "full_text": Counter(),
        "pdf_bytes": Counter(),
    }
    overlaps: list[dict[str, Any]] = []

    for new_source in new_sources:
        for old_source in history:
            abstract = _dimension(new_source.abstract, old_source.abstract, "abstract")
            full_text = _dimension(new_source.full_text, old_source.full_text, "full_text")
            pdf_bytes = _dimension(new_source.pdf_bytes, old_source.pdf_bytes, "pdf_bytes")
            dimensions = {
                "abstract": abstract,
                "full_text": full_text,
                "pdf_bytes": pdf_bytes,
            }
            for name, row in dimensions.items():
                dimension_counts[name][row["status"]] += 1
            collision_domains = [
                name for name, row in dimensions.items() if row["status"] == "match"
            ]
            candidate_overlap = bool(collision_domains)
            pair = {
                "new_source_sha256": new_source.source_token,
                "historical_source_sha256": old_source.source_token,
                "historical_qualification": old_source.qualification,
                **dimensions,
                "candidate_overlap": candidate_overlap,
            }
            pairs.append(pair)
            if candidate_overlap:
                overlaps.append(
                    {
                        "new_source_sha256": new_source.source_token,
                        "historical_source_sha256": old_source.source_token,
                        "domains": collision_domains,
                        "historical_qualification": old_source.qualification,
                    }
                )

    historical_counts = Counter(item.qualification for item in history)
    source_issue_counts = {
        "new": dict(sorted(Counter(issue for row in new_sources for issue in row.issues).items())),
        "historical": dict(
            sorted(Counter(issue for row in history for issue in row.issues).items())
        ),
    }
    any_pending = any(
        count
        for dimension in dimension_counts.values()
        for status, count in dimension.items()
        if status in {"pending", "incomparable"}
    )
    any_issue = any(source_issue_counts[side] for side in source_issue_counts)
    return {
        "schema": "source-content-supplement.89.v1",
        "scope": "registered_source_content_hash_pairs_only",
        "fingerprint_schemas": {
            name: {
                "domain": expected_fingerprint_schema(name)[0],
                "algorithm": expected_fingerprint_schema(name)[1],
            }
            for name in ("abstract", "full_text", "pdf_bytes")
        },
        "comprehensive_independence": False,
        "limited_scope_finding": (
            "candidate_overlap_detected"
            if overlaps
            else "incomplete_or_unresolved"
            if any_pending or any_issue or historical_counts["title_suspect"]
            else "no_match_detected_in_registered_domains"
        ),
        "new_sources": _source_rows(new_sources),
        "historical_sources": _source_rows(history),
        "pairs": pairs,
        "deduplicated_overlaps": overlaps,
        "summary": {
            "full_pair_denominator": EXPECTED_NEW_SOURCES * EXPECTED_HISTORICAL_SOURCES,
            "source_counts": {
                "new": len(new_sources),
                "historical": len(history),
                "historical_pdf_indexed": historical_counts["title_matched"]
                + historical_counts["title_suspect"],
                "historical_title_matched": historical_counts["title_matched"],
                "historical_title_suspect": historical_counts["title_suspect"],
                "historical_download_failed": historical_counts["download_failed"],
            },
            "dimensions": {
                name: {
                    status: dimension_counts[name].get(status, 0)
                    for status in ("match", "distinct", "pending", "incomparable")
                }
                for name in ("abstract", "full_text", "pdf_bytes")
            },
            "deduplicated_overlap_pairs": len(overlaps),
            "source_issue_counts": source_issue_counts,
        },
    }


def render_report(report: dict[str, Any]) -> str:
    """Serialize only the sanitized pair ledger, hashes, fixed categories, and counts."""
    return json.dumps(report, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _skip_json_value(text: str, position: int) -> int:
    """Advance past one JSON value without constructing its Python object."""
    length = len(text)
    while position < length and text[position].isspace():
        position += 1
    if position >= length:
        raise SourceContentError("invalid_source_json")
    first = text[position]
    if first == '"':
        position += 1
        escaped = False
        while position < length:
            character = text[position]
            position += 1
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                return position
        raise SourceContentError("invalid_source_json")
    if first in "[{":
        closers = ["]" if first == "[" else "}"]
        position += 1
        in_string = False
        escaped = False
        while position < length and closers:
            character = text[position]
            position += 1
            if in_string:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == '"':
                    in_string = False
            elif character == '"':
                in_string = True
            elif character == "[":
                closers.append("]")
            elif character == "{":
                closers.append("}")
            elif character in "]}":
                if character != closers[-1]:
                    raise SourceContentError("invalid_source_json")
                closers.pop()
        if closers or in_string:
            raise SourceContentError("invalid_source_json")
        return position
    while position < length and text[position] not in ",}]":
        position += 1
    return position


def _selected_object_text(
    text: str, names: set[str], *, require_all: bool = True
) -> dict[str, Any]:
    """Decode selected top-level fields while lexically skipping all other values."""
    decoder = json.JSONDecoder()
    position = 0
    while position < len(text) and text[position].isspace():
        position += 1
    if position >= len(text) or text[position] != "{":
        raise SourceContentError("invalid_source_metadata_shape")
    position += 1
    selected: dict[str, Any] = {}
    while position < len(text):
        while position < len(text) and text[position].isspace():
            position += 1
        if position < len(text) and text[position] == "}":
            position += 1
            break
        try:
            key, position = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            raise SourceContentError("invalid_source_json") from None
        if not isinstance(key, str):
            raise SourceContentError("invalid_source_metadata_shape")
        while position < len(text) and text[position].isspace():
            position += 1
        if position >= len(text) or text[position] != ":":
            raise SourceContentError("invalid_source_json")
        position += 1
        while position < len(text) and text[position].isspace():
            position += 1
        if key in names:
            if key in selected:
                raise SourceContentError("duplicate_source_metadata_field")
            try:
                selected[key], position = decoder.raw_decode(text, position)
            except json.JSONDecodeError:
                raise SourceContentError("invalid_source_json") from None
        else:
            position = _skip_json_value(text, position)
        while position < len(text) and text[position].isspace():
            position += 1
        if position < len(text) and text[position] == ",":
            position += 1
            continue
        if position < len(text) and text[position] == "}":
            position += 1
            break
        raise SourceContentError("invalid_source_json")
    while position < len(text) and text[position].isspace():
        position += 1
    if position != len(text):
        raise SourceContentError("invalid_source_json")
    if require_all and not names.issubset(selected):
        raise SourceContentError("source_metadata_field_missing")
    return selected


def _selected_object_fields(
    path: Path, names: set[str], *, require_all: bool = True
) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise SourceContentError("source_metadata_unreadable") from None
    return _selected_object_text(text, names, require_all=require_all)


def _read_json(path: Path) -> Any:  # noqa: ANN401 - validated at this source boundary.
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise SourceContentError("source_metadata_unreadable") from None


def _source_list(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise SourceContentError("invalid_source_list")
    return value


def _hex(value: object) -> str | None:
    return (
        value.lower() if isinstance(value, str) and _HEX_DIGEST.fullmatch(value.lower()) else None
    )


def _row_key(row: dict[str, Any], field_name: str) -> str:
    value = row.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise SourceContentError("invalid_source_primary_key")
    return value.strip()


def _index_by_id(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    output: dict[str, dict[str, Any]] = {}
    for row in rows:
        identifier = _row_key(row, "id")
        if identifier in output:
            raise SourceContentError("duplicate_source_primary_key")
        output[identifier] = row
    return output


def _pdf_text_algorithm() -> str:
    return (
        f"{PDF_TEXT_ALGORITHM}/pymupdf-{pymupdf.__version__}/unicode-{unicodedata.unidata_version}"
    )


def _silent_normalized_pdf_text(path: Path) -> str:
    """Extract registered full text without allowing MuPDF diagnostics to reach output."""
    display_errors = getattr(pymupdf.TOOLS, "mupdf_display_errors", None)
    display_warnings = getattr(pymupdf.TOOLS, "mupdf_display_warnings", None)
    if callable(display_errors):
        display_errors(False)
    if callable(display_warnings):
        display_warnings(False)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return normalized_pdf_text(path)


def _empty_pdf_text_hashes() -> set[str]:
    """Return sentinels for empty extracted text through a generous page ceiling."""
    hashes = {_hash_text("")}
    page_separator = "\n\f\n"
    empty_pages = ""
    for _page_count in range(2, 2049):
        empty_pages += page_separator
        hashes.add(_hash_text(empty_pages))
    return hashes


_EMPTY_PDF_TEXT_HASHES = _empty_pdf_text_hashes()


def _looks_like_empty_pdf_text(digest: str) -> bool:
    """Reject registered digests that can only represent empty extracted pages."""
    return digest in _EMPTY_PDF_TEXT_HASHES


def _download_state(row: dict[str, Any] | None) -> str:
    """Classify only the safe success/failure state of one archived download row."""
    outcome = "ambiguous"
    if not isinstance(row, dict):
        return outcome
    status = row.get("status")
    byte_count = row.get("bytes")
    if row.get("errors"):
        outcome = "failed"
    else:
        if isinstance(status, bool):
            status = None
        if isinstance(status, int):
            if status >= 400 or status < 200:
                outcome = "failed"
            elif 200 <= status < 300 and isinstance(byte_count, int) and byte_count > 0:
                outcome = "success"
        elif isinstance(status, str):
            normalized = status.strip().casefold().replace("-", "_").replace(" ", "_")
            failure_markers = ("fail", "error", "missing", "unavailable", "not_found", "http_4")
            if any(marker in normalized for marker in failure_markers):
                outcome = "failed"
            elif normalized in {"success", "ok", "downloaded", "available", "complete", "http_200"}:
                outcome = (
                    "success" if isinstance(byte_count, int) and byte_count > 0 else "ambiguous"
                )
        if isinstance(byte_count, int) and byte_count <= 0:
            outcome = "failed"
    return outcome


def _manifest_text_spec_supported(spec: object) -> bool:
    return (
        isinstance(spec, dict)
        and spec.get("extractor") == "PyMuPDF"
        and spec.get("extractor_version") == pymupdf.__version__
        and spec.get("method") == 'page.get_text("text", sort=True)'
        and spec.get("normalization")
        == "Unicode NFKC; remove U+00AD; collapse Unicode whitespace per page"
        and spec.get("page_separator") == "\\n\\f\\n"
        and spec.get("encoding") == "UTF-8"
    )


def _safe_path(root: Path, relative: object) -> Path | None:
    if not isinstance(relative, str) or not relative:
        return None
    rel = PurePosixPath(relative)
    if rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
        return None
    root_resolved = root.resolve()
    candidate = root.joinpath(*rel.parts)
    try:
        candidate.resolve(strict=True).relative_to(root_resolved)
    except (OSError, ValueError):
        return None
    return candidate


def _normalized_library_relative(relative: object) -> str | None:
    if not isinstance(relative, str) or not relative:
        return None
    rel = PurePosixPath(relative)
    if rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
        return None
    parts = rel.parts
    if parts[:3] == ("benchmarks", "industry-v1", "library"):
        parts = parts[3:]
    elif parts[:1] == ("library",):
        parts = parts[1:]
    if not parts:
        return None
    return PurePosixPath(*parts).as_posix()


def _backup_sha_rows(
    backup_root: Path,
    pdf_relatives: set[str] | None = None,
    *,
    registry_pin: str = HISTORY_SHA256_REGISTRY_SHA256,
) -> tuple[dict[str, tuple[int, str]], str]:
    path = backup_root / "sha256.json"
    try:
        registry_bytes = path.read_bytes()
    except OSError:
        raise SourceContentError("historical_hash_registry_unreadable") from None
    registry_sha = _hash_bytes(registry_bytes)
    if registry_sha != registry_pin:
        raise SourceContentError("historical_hash_registry_pin_mismatch")
    try:
        registry_text = registry_bytes.decode("utf-8")
    except UnicodeError:
        raise SourceContentError("historical_hash_registry_invalid") from None
    pdf_relatives = pdf_relatives or set()
    wanted = set(_HISTORY_SHA_KEYS) | {
        f"benchmarks/industry-v1/library/{relative}" for relative in pdf_relatives
    }
    try:
        selected = _selected_object_text(registry_text, wanted)
    except SourceContentError as exc:
        if exc.category == "source_metadata_field_missing":
            raise SourceContentError("historical_hash_entry_missing") from None
        raise
    output: dict[str, tuple[int, str]] = {}
    for key, value in selected.items():
        output[key] = _registered_sha_pair(value)
    return output, registry_sha


def _registered_sha_pair(value: object) -> tuple[int, str]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or type(value[0]) is not int
        or value[0] < 0
        or not isinstance(value[1], str)
        or not _HEX_DIGEST.fullmatch(value[1])
    ):
        raise SourceContentError("historical_hash_entry_invalid")
    return value[0], value[1]


def _verify_registered_file(
    path: Path,
    expected: tuple[int, str] | list[object],
    label: str = "registered_source",
) -> bool:
    expected_pair = _registered_sha_pair(expected)
    safe_label = (
        label
        if label in {"historical_manifest", "historical_index", "historical_download_registry"}
        else "registered_source"
    )
    try:
        data = path.read_bytes()
    except OSError:
        raise SourceContentError(f"{safe_label}_unreadable") from None
    if len(data) != expected_pair[0]:
        raise SourceContentError(f"{safe_label}_size_mismatch")
    if _hash_bytes(data) != expected_pair[1]:
        raise SourceContentError(f"{safe_label}_sha256_mismatch")
    return True


def _metadata_digest_rows(metadata: dict[str, Any]) -> dict[str, str]:
    rows = metadata.get("digests")
    if not isinstance(rows, list):
        raise SourceContentError("invalid_public_abstract_registry")
    output: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise SourceContentError("invalid_public_abstract_registry")
        doi_token = _hex(row.get("doi_sha256"))
        digest = _hex(row.get("normalized_abstract_sha256"))
        if doi_token is None or digest is None or doi_token in output:
            raise SourceContentError("invalid_public_abstract_registry")
        output[doi_token] = digest
    return output


def _new_source_evidence(
    repo_root: Path, *, metadata_pin: str = METADATA89_SHA256
) -> tuple[list[SourceEvidence], dict[str, str]]:
    manifest_path = repo_root / "eval/datasets/evidence-v4/papers.json"
    try:
        manifest_bytes = manifest_path.read_bytes()
    except (OSError, UnicodeError):
        raise SourceContentError("new_source_manifest_unreadable") from None
    try:
        manifest_text = manifest_bytes.decode("utf-8")
    except UnicodeError:
        raise SourceContentError("new_source_manifest_unreadable") from None
    selected = _selected_object_text(manifest_text, {"papers", "text_extraction"})
    papers = _source_list(selected["papers"])
    if len(papers) != EXPECTED_NEW_SOURCES:
        raise SourceContentError("new_source_denominator_mismatch")
    metadata_path = repo_root / "eval/runs/folio-20261229/metadata89-plos.json"
    metadata_bytes: bytes
    try:
        metadata_bytes = metadata_path.read_bytes()
    except OSError:
        raise SourceContentError("public_abstract_registry_unreadable") from None
    metadata_file_sha = _hash_bytes(metadata_bytes)
    metadata = _read_json(metadata_path)
    if not isinstance(metadata, dict):
        raise SourceContentError("invalid_public_abstract_registry")
    if metadata_file_sha != metadata_pin:
        raise SourceContentError("public_abstract_registry_pin_mismatch")
    if (
        metadata.get("collection") != "source-only.89.v1"
        or metadata.get("status") != "complete"
        or metadata.get("http_code") != 200
        or metadata.get("requested") != EXPECTED_NEW_SOURCES
        or metadata.get("seen") != EXPECTED_NEW_SOURCES
        or metadata.get("method")
        != "utf8(NFKC; remove U+00AD; casefold; collapse Unicode whitespace to one ASCII space)"
        or metadata.get("unicode_version") != "15.1.0"
    ):
        raise SourceContentError("public_abstract_registry_not_complete")
    manifest_binding_ok = metadata.get("manifest_sha256") == _hash_bytes(manifest_bytes)
    public_digests = _metadata_digest_rows(metadata)
    if len(public_digests) != EXPECTED_NEW_SOURCES:
        raise SourceContentError("public_abstract_denominator_mismatch")
    text_spec_ok = _manifest_text_spec_supported(selected["text_extraction"])
    new_sources: list[SourceEvidence] = []
    seen_dois: set[str] = set()
    seen_doi_tokens: set[str] = set()
    for paper in papers:
        doi = paper.get("doi")
        paper_id = paper.get("paper_group_id")
        source_pdf = paper.get("source_pdf")
        if (
            not isinstance(doi, str)
            or not doi.strip()
            or not isinstance(paper_id, str)
            or not paper_id.strip()
            or not isinstance(source_pdf, dict)
        ):
            raise SourceContentError("invalid_new_source_metadata")
        doi_key = doi.strip().casefold()
        if doi_key in seen_dois:
            raise SourceContentError("duplicate_new_source_doi")
        seen_dois.add(doi_key)
        doi_token = _hash_text(doi_key)
        seen_doi_tokens.add(doi_token)
        public_abstract_sha = public_digests.get(doi_token)
        issues: list[str] = []
        abstract_fp = None
        if manifest_binding_ok and public_abstract_sha is not None:
            abstract_fp = Fingerprint(ABSTRACT_DOMAIN, ABSTRACT_ALGORITHM, public_abstract_sha)
        elif not manifest_binding_ok:
            issues.append("new_manifest_binding_mismatch")
        else:
            issues.append("public_abstract_doi_unbound")
        pdf_bytes_fp = None
        full_text_fp = None
        if manifest_binding_ok:
            registered_pdf_sha = _hex(source_pdf.get("sha256"))
            registered_text_sha = _hex(source_pdf.get("normalized_text_sha256"))
            if registered_pdf_sha is not None:
                pdf_bytes_fp = Fingerprint(
                    PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM, registered_pdf_sha
                )
            else:
                issues.append("new_pdf_digest_missing")
            if (
                text_spec_ok
                and registered_text_sha is not None
                and not _looks_like_empty_pdf_text(registered_text_sha)
            ):
                full_text_fp = Fingerprint(
                    PDF_TEXT_DOMAIN, _pdf_text_algorithm(), registered_text_sha
                )
            elif registered_text_sha is not None and _looks_like_empty_pdf_text(
                registered_text_sha
            ):
                issues.append("new_full_text_empty")
            else:
                issues.append("new_full_text_digest_unavailable")
        new_sources.append(
            SourceEvidence(
                source_token=doi_token,
                qualification="registered_new_source",
                abstract=abstract_fp,
                full_text=full_text_fp,
                pdf_bytes=pdf_bytes_fp,
                issues=tuple(issues),
            )
        )
    if set(public_digests) != seen_doi_tokens and manifest_binding_ok:
        raise SourceContentError("public_abstract_doi_binding_mismatch")
    return new_sources, {
        "metadata89_sha256": metadata_file_sha,
        "new_manifest_sha256": _hash_bytes(manifest_bytes),
        "new_manifest_binding": "verified" if manifest_binding_ok else "mismatch",
        "text_normalization_spec": "verified" if text_spec_ok else "unsupported",
        "abstract_algorithm": ABSTRACT_ALGORITHM,
        "full_text_algorithm": _pdf_text_algorithm(),
        "pdf_bytes_algorithm": PDF_BYTES_ALGORITHM,
        "unicode_version": unicodedata.unidata_version,
    }


def _history_source_evidence(
    repo_root: Path,
    backup_root: Path,
    *,
    registry_pin: str = HISTORY_SHA256_REGISTRY_SHA256,
) -> tuple[list[SourceEvidence], dict[str, Any]]:
    industry_fields = _selected_object_fields(
        repo_root / "eval/datasets/industry.v1.json", {"papers"}
    )
    industry = _source_list(industry_fields["papers"])
    if len(industry) != EXPECTED_HISTORICAL_SOURCES:
        raise SourceContentError("historical_source_denominator_mismatch")
    industry_by_id = _index_by_id(industry)

    backup_study = backup_root / "study/benchmarks/industry-v1"
    manifest_path = backup_study / "data/manifest.json"
    index_path = backup_study / "library/index.json"
    downloads_path = backup_study / "library/download_sources.json"
    sha_rows, sha_registry_file_sha = _backup_sha_rows(backup_root, registry_pin=registry_pin)
    _verify_registered_file(
        manifest_path,
        sha_rows["benchmarks/industry-v1/data/manifest.json"],
        "historical_manifest",
    )
    _verify_registered_file(
        index_path,
        sha_rows["benchmarks/industry-v1/library/index.json"],
        "historical_index",
    )
    _verify_registered_file(
        downloads_path,
        sha_rows["benchmarks/industry-v1/library/download_sources.json"],
        "historical_download_registry",
    )
    manifest_rows = _source_list(_read_json(manifest_path))
    index_rows = _source_list(_read_json(index_path))
    download_rows = _source_list(_read_json(downloads_path))
    if len(manifest_rows) != EXPECTED_HISTORICAL_SOURCES:
        raise SourceContentError("historical_manifest_denominator_mismatch")
    if len(index_rows) != EXPECTED_HISTORICAL_PDF_COUNT:
        raise SourceContentError("historical_pdf_index_denominator_mismatch")
    manifest_by_id = _index_by_id(manifest_rows)
    index_by_id = _index_by_id(index_rows)
    downloads_by_id = _index_by_id(download_rows)
    if set(manifest_by_id) != set(industry_by_id) or set(downloads_by_id) != set(industry_by_id):
        raise SourceContentError("historical_source_binding_mismatch")
    if not set(index_by_id).issubset(industry_by_id):
        raise SourceContentError("historical_pdf_index_binding_mismatch")

    indexed_pdf_relatives: dict[str, str] = {}
    for source_id, row in index_by_id.items():
        relative = _normalized_library_relative(row.get("path"))
        if relative is None:
            raise SourceContentError("historical_pdf_path_invalid")
        indexed_pdf_relatives[source_id] = relative
    if len(set(indexed_pdf_relatives.values())) != len(indexed_pdf_relatives):
        raise SourceContentError("duplicate_historical_pdf_path")
    pdf_sha_rows, sha_registry_file_sha_again = _backup_sha_rows(
        backup_root, set(indexed_pdf_relatives.values()), registry_pin=registry_pin
    )
    if sha_registry_file_sha_again != sha_registry_file_sha:
        raise SourceContentError("historical_hash_registry_changed")

    library_root = backup_study / "library"
    history: list[SourceEvidence] = []
    doi_binding_counts: Counter[str] = Counter()
    download_status_counts: Counter[str] = Counter()
    pdf_count_verified = 0
    for source_id, industry_row in industry_by_id.items():
        source_row = manifest_by_id[source_id]
        doi = industry_row.get("doi")
        history_doi = source_row.get("doi")
        abstract_hash = _hex(industry_row.get("abstract_sha256"))
        token = _source_token(source_id, "industry-v1-source-id")
        issues: list[str] = []
        if not isinstance(doi, str):
            doi = ""
        if not isinstance(history_doi, str):
            history_doi = ""
        doi_fields_present = bool(doi.strip() and history_doi.strip())
        binding_ok = bool(
            doi_fields_present
            and re.fullmatch(r"10\.[0-9]{4,9}/\S+", normalize_doi(doi))
            and re.fullmatch(r"10\.[0-9]{4,9}/\S+", normalize_doi(history_doi))
            and normalize_doi(doi) == normalize_doi(history_doi)
        )
        if binding_ok:
            doi_binding_counts["verified"] += 1
        elif not doi_fields_present:
            doi_binding_counts["missing"] += 1
            issues.append("historical_doi_missing")
        else:
            doi_binding_counts["mismatch"] += 1
            issues.append("historical_doi_binding_mismatch")

        abstract_fp = None
        abstract_text = source_row.get("abstract")
        if binding_ok and abstract_hash is not None and isinstance(abstract_text, str):
            normalized_abstract = normalize_plos_abstract(abstract_text)
            if _hash_text(abstract_text) == abstract_hash and len(normalized_abstract) >= 80:
                abstract_fp = Fingerprint(
                    ABSTRACT_DOMAIN,
                    ABSTRACT_ALGORITHM,
                    _hash_text(normalized_abstract),
                )
            elif _hash_text(abstract_text) != abstract_hash:
                issues.append("historical_abstract_sha256_drift")
            else:
                issues.append("historical_abstract_empty_or_short")
        else:
            issues.append("historical_abstract_unverified")

        index_row = index_by_id.get(source_id)
        full_text_fp = None
        pdf_bytes_fp = None
        if index_row is None:
            qualification = "download_failed"
            download_state = _download_state(downloads_by_id.get(source_id))
            download_status_counts[f"missing_{download_state}"] += 1
            if download_state != "failed":
                issues.append("historical_download_status_unresolved")
        else:
            qualification = (
                "title_matched" if index_row.get("titleMatch") is True else "title_suspect"
            )
            download_state = _download_state(downloads_by_id.get(source_id))
            download_status_counts[f"indexed_{download_state}"] += 1
            if download_state == "failed":
                issues.append("historical_download_index_status_mismatch")
            registered_pdf_sha = _hex(index_row.get("sha256"))
            relative = indexed_pdf_relatives.get(source_id)
            pdf_path = _safe_path(library_root, relative)
            backup_key = f"benchmarks/industry-v1/library/{relative}" if relative else None
            backup_pdf_record = pdf_sha_rows.get(backup_key) if backup_key else None
            if registered_pdf_sha is None or backup_pdf_record is None:
                raise SourceContentError("historical_pdf_hash_entry_missing")
            if backup_pdf_record[1] != registered_pdf_sha:
                raise SourceContentError("historical_pdf_index_sha256_mismatch")
            if pdf_path is None:
                raise SourceContentError("historical_pdf_path_unavailable")
            try:
                pdf_bytes = pdf_path.read_bytes()
            except OSError:
                raise SourceContentError("historical_pdf_unreadable") from None
            if len(pdf_bytes) != backup_pdf_record[0]:
                raise SourceContentError("historical_pdf_size_mismatch")
            actual_pdf_sha = _hash_bytes(pdf_bytes)
            if actual_pdf_sha != backup_pdf_record[1]:
                raise SourceContentError("historical_pdf_sha256_mismatch")
            pdf_bytes_fp = Fingerprint(PDF_BYTES_DOMAIN, PDF_BYTES_ALGORITHM, actual_pdf_sha)
            pdf_count_verified += 1
            try:
                normalized_text = _silent_normalized_pdf_text(pdf_path)
            except CorpusValidationError:
                issues.append("historical_pdf_text_unavailable")
            else:
                if normalized_text.strip():
                    full_text_fp = Fingerprint(
                        PDF_TEXT_DOMAIN,
                        _pdf_text_algorithm(),
                        _hash_text(normalized_text),
                    )
                else:
                    issues.append("historical_pdf_text_empty")
        history.append(
            SourceEvidence(
                source_token=token,
                qualification=qualification,
                abstract=abstract_fp,
                full_text=full_text_fp,
                pdf_bytes=pdf_bytes_fp,
                issues=tuple(issues),
            )
        )
    return history, {
        "industry_source_count": len(industry),
        "industry_source_projection_sha256": _hash_text(
            json.dumps(
                [
                    {
                        "id": row.get("id"),
                        "doi": row.get("doi"),
                        "abstract_sha256": row.get("abstract_sha256"),
                    }
                    for row in industry
                ],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        ),
        "historical_hash_registry_sha256": sha_registry_file_sha,
        "history_manifest_registration": "verified",
        "history_pdf_index_registration": "verified",
        "history_download_registry_registration": "verified",
        "historical_doi_binding_counts": {
            key: doi_binding_counts.get(key, 0) for key in ("verified", "mismatch", "missing")
        },
        "historical_download_status_counts": {
            key: download_status_counts.get(key, 0)
            for key in (
                "missing_failed",
                "missing_success",
                "missing_ambiguous",
                "indexed_failed",
                "indexed_success",
                "indexed_ambiguous",
            )
        },
        "historical_pdf_count_verified": pdf_count_verified,
    }


def run_source_audit(
    repo_root: Path,
    backup_root: Path,
    *,
    metadata_pin: str = METADATA89_SHA256,
    backup_sha_pin: str = HISTORY_SHA256_REGISTRY_SHA256,
) -> dict[str, Any]:
    """Read only the registered source metadata and indexed historical PDFs."""
    if sys.version_info[:2] != (3, 13) or unicodedata.unidata_version != "15.1.0":
        raise SourceContentError("unsupported_python_unicode_version")
    repo_root = Path(repo_root)
    backup_root = Path(backup_root)
    new_sources, new_inputs = _new_source_evidence(repo_root, metadata_pin=metadata_pin)
    history_sources, history_inputs = _history_source_evidence(
        repo_root, backup_root, registry_pin=backup_sha_pin
    )
    report = audit_pairs(new_sources, history_sources)
    report["input_fingerprints"] = {**new_inputs, **history_inputs}
    return report


def _write_report(output: Path, repo_root: Path, report: dict[str, Any]) -> None:
    allowed_root = (repo_root / "eval/runs/folio-20261229").resolve()
    candidate = output if output.is_absolute() else repo_root / output
    try:
        parent = candidate.parent.resolve(strict=True)
        parent.relative_to(allowed_root)
    except (OSError, ValueError):
        raise SourceContentError("output_path_outside_allowed_run_directory") from None
    if candidate.name != "content89.json" or candidate.exists():
        raise SourceContentError("output_path_not_new_content89_artifact")
    try:
        with candidate.open("x", encoding="utf-8") as handle:
            handle.write(render_report(report))
            handle.write("\n")
    except OSError:
        raise SourceContentError("output_artifact_write_failed") from None


def main(argv: list[str] | None = None) -> int:
    """Run the source-only audit and emit only the sanitized ledger or error category."""
    parser = argparse.ArgumentParser(description="Run source-only ticket 89 hash corroboration.")
    parser.add_argument("--backup-root", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    repo_root = Path(__file__).resolve().parents[1]
    try:
        authorized_backup_root = (
            Path.home() / ".local/share/folio/backups/20261229-study-6e4ca82"
        ).resolve()
        if args.backup_root.expanduser().resolve() != authorized_backup_root:
            raise SourceContentError("backup_root_not_authorized")
        report = run_source_audit(repo_root, args.backup_root)
        if args.output:
            _write_report(args.output, repo_root, report)
            print(
                json.dumps(
                    {"status": "completed", "summary": report["summary"]},
                    ensure_ascii=True,
                    sort_keys=True,
                )
            )
        else:
            print(render_report(report))
    except SourceContentError as exc:
        print(
            json.dumps(
                {"status": "rejected", "category": exc.category},
                ensure_ascii=True,
                sort_keys=True,
            )
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
