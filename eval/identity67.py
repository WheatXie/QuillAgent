"""Recompute ticket 67 identity evidence from public metadata projections only."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    from eval.source_audit import (
        _load_case_sources,
        _load_legacy_sources,
        audit_source_catalog,
        normalize_doi,
    )
except ModuleNotFoundError:  # Direct `python eval/identity67.py` execution.
    from source_audit import (
        _load_case_sources,
        _load_legacy_sources,
        audit_source_catalog,
        normalize_doi,
    )

_OBSERVATIONS_SHA256 = "4bf2f32b1cc9fb5212c9ed5276d00dfbda6b3b9fdcfca3f8073ccba1c4f7556e"
_JOURNALS_SHA256 = "6a741e1ddb887daaba24f9ff06a55801540d619a4ab3411a9f6fdf95f7b70b0a"
_EXPECTED_SELECTED = 24
_EXPECTED_HISTORICAL = 96
_EXPECTED_DATACITE = 64
_EXPECTED_CROSSREF_TITLE_DIFFERENCES = 4
_EXPECTED_HISTORY_KEYSET_SHA256 = "49ac30157e4584755b0449c24fa807fc568e537873a42b445ba6194dce92c0a3"
_EXPECTED_SOURCE_PROJECTION_SHA256 = (
    "5d76c36cec1530ecc44f3148bfc6b0613d763336799dc9b83c156887283fb09c"
)
_EXPECTED_SELECTED_KEYSET_SHA256 = (
    "33fcfdc8998904bbe80a898a8f2b62e1d834ebe6db2a6ffcddb249735776927c"
)
_EXPECTED_DERIVED_EVIDENCE_SHA256 = (
    "08456c14454e68afddde4f43831d78770346d5170d46b8bcebb6598b4950fc13"
)
_EXPECTED_AUDIT_SHA256 = "08414fd77c2b0a7df91bcb23780bcb3e1c6bb276ff3e9756bad68059eaa5d00c"
_IDENTITY_RELATIONS = {
    "has-preprint",
    "is-preprint-of",
    "has-version",
    "is-version-of",
    "is-identical-to",
    "is-part-of",
    "has-part",
}


class IdentityEvidenceError(ValueError):
    """Raised when source evidence is incomplete, inconsistent, or ambiguous."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise IdentityEvidenceError("metadata input is missing or unreadable") from exc
    return digest.hexdigest()


def _json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IdentityEvidenceError(f"cannot read metadata projection: {path.name}") from exc


def _jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise IdentityEvidenceError(f"cannot read metadata projection: {path.name}") from exc
    rows = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise IdentityEvidenceError(
                f"invalid JSONL in metadata projection: {path.name}"
            ) from exc
        if not isinstance(row, dict):
            raise IdentityEvidenceError(f"invalid metadata row in {path.name}")
        rows.append(row)
    return rows


def _canonical_title(value: str) -> str:
    """Normalize bibliographic text for exact comparison, including fullwidth text."""
    unescaped = html.unescape(re.sub(r"<[^>]*>", " ", value))
    normalized = unicodedata.normalize("NFKC", unescaped).casefold()
    tokens = []
    token = []
    for character in normalized:
        if unicodedata.category(character)[0] in {"L", "N"}:
            token.append(character)
        elif token:
            tokens.append("".join(token))
            token = []
    if token:
        tokens.append("".join(token))
    return " ".join(tokens)


def _combined_title(title: str, subtitle: str | None) -> str:
    """Compare the complete registered title while keeping subtitle differences visible."""
    return _canonical_title(f"{title} — {subtitle}" if subtitle else title)


def _string(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _relation_key(value: str) -> str:
    """Normalize DataCite CamelCase and Crossref kebab relation labels alike."""
    separated = re.sub(r"(?<!^)(?=[A-Z])", "-", value.strip())
    return separated.casefold().replace("_", "-").replace(" ", "-")


def _is_arxiv(value: str) -> bool:
    lowered = value.casefold()
    return "arxiv.org/" in lowered or bool(re.search(r"10\.48550/arxiv\.[0-9.]+", lowered))


def _arxiv_key(value: str) -> str | None:
    lowered = value.casefold().strip()
    match = re.search(r"arxiv\.([0-9]{4}\.[0-9]{4,5}(?:v\d+)?)", lowered)
    if match:
        return re.sub(r"v\d+$", "", match.group(1))
    parsed = urlparse(lowered)
    if parsed.netloc in {"arxiv.org", "www.arxiv.org"}:
        candidate = parsed.path.strip("/").removeprefix("abs/").removeprefix("pdf/")
        return re.sub(r"v\d+$", "", candidate) if candidate else None
    return None


def _typed_identifier(kind: object, value: object) -> dict[str, str] | None:
    scheme = _string(kind) or ""
    identifier = _string(value)
    if not identifier:
        return None
    scheme_key = scheme.casefold()
    if "doi" in scheme_key or identifier.casefold().startswith(("10.", "https://doi.org/")):
        return {"scheme": "doi", "value": normalize_doi(identifier)}
    arxiv = _arxiv_key(identifier)
    if "arxiv" in scheme_key or arxiv:
        return {"scheme": "arxiv", "value": arxiv or identifier}
    return None


def _datacite_public_projection(raw: object, observation: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("data"), Mapping):
        raise IdentityEvidenceError("DataCite response has no data record")
    attributes = raw["data"].get("attributes")
    if not isinstance(attributes, Mapping):
        raise IdentityEvidenceError("DataCite response has no attributes")

    titles = []
    for item in attributes.get("titles") or []:
        if isinstance(item, Mapping) and (title := _string(item.get("title"))):
            titles.append({"title": title, "title_type": _string(item.get("titleType"))})

    identifiers = []
    for item in attributes.get("identifiers") or []:
        if isinstance(item, Mapping):
            projected = _typed_identifier(item.get("identifierType"), item.get("identifier"))
            if projected:
                identifiers.append(projected)

    alternate_identifiers = []
    for item in attributes.get("alternateIdentifiers") or []:
        if isinstance(item, Mapping):
            projected = _typed_identifier(
                item.get("alternateIdentifierType"), item.get("alternateIdentifier")
            )
            if projected:
                alternate_identifiers.append(projected)

    related_identifiers = []
    for item in attributes.get("relatedIdentifiers") or []:
        if not isinstance(item, Mapping):
            continue
        relation_type = _string(item.get("relationType")) or ""
        identifier = _typed_identifier(
            item.get("relatedIdentifierType"), item.get("relatedIdentifier")
        )
        if _relation_key(relation_type) not in _IDENTITY_RELATIONS or not identifier:
            continue
        related_identifiers.append(
            {
                "relation_type": relation_type,
                "scheme": identifier["scheme"],
                "identifier": identifier["value"],
                "related_metadata_scheme": _string(item.get("relatedMetadataScheme")),
            }
        )

    doi = _string(attributes.get("doi"))
    if not doi:
        raise IdentityEvidenceError("DataCite response lacks a DOI")
    return {
        "source_id": str(observation.get("source_id") or ""),
        "fetch_status": int(observation.get("status") or 0),
        "doi": normalize_doi(doi),
        "titles": titles,
        "version": _string(attributes.get("version")),
        "identifiers": sorted(identifiers, key=lambda item: (item["scheme"], item["value"])),
        "alternate_identifiers": sorted(
            alternate_identifiers, key=lambda item: (item["scheme"], item["value"])
        ),
        "related_identifiers": sorted(
            related_identifiers,
            key=lambda item: (item["relation_type"], item["scheme"], item["identifier"]),
        ),
        "url": _string(attributes.get("url")) or _string(observation.get("url")),
        "response_sha256": _string(observation.get("response_sha256")) or "",
    }


def _crossref_public_projection(raw: object, source_id: str, raw_sha256: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("message"), Mapping):
        raise IdentityEvidenceError("Crossref response has no message")
    message = raw["message"]
    titles = [_string(value) for value in message.get("title") or []]
    subtitles = [_string(value) for value in message.get("subtitle") or []]
    relations = []
    relation_map = message.get("relation") or {}
    if isinstance(relation_map, Mapping):
        for relation_type, values in relation_map.items():
            if _relation_key(str(relation_type)) not in _IDENTITY_RELATIONS:
                continue
            for item in values if isinstance(values, list) else [values]:
                if isinstance(item, Mapping):
                    identifier = _typed_identifier(
                        "doi", item.get("id") or item.get("doi") or item.get("identifier")
                    )
                    if identifier:
                        relations.append(
                            {
                                "relation_type": str(relation_type),
                                "scheme": identifier["scheme"],
                                "identifier": identifier["value"],
                            }
                        )
    doi = _string(message.get("DOI"))
    if not doi:
        raise IdentityEvidenceError("Crossref response lacks a DOI")
    return {
        "source_id": source_id,
        "doi": normalize_doi(doi),
        "titles": [value for value in titles if value],
        "subtitles": [value for value in subtitles if value],
        "relations": sorted(
            relations,
            key=lambda item: (item["relation_type"], item["scheme"], item["identifier"]),
        ),
        "url": _string(message.get("URL")),
        "response_sha256": raw_sha256,
    }


def _expected_datacite_ids(legacy_sources: Sequence[Mapping[str, Any]]) -> set[str]:
    result = set()
    for source in legacy_sources:
        source_id = str(source.get("source_id") or "")
        if (
            source.get("crossref_status") == "http_404"
            or _arxiv_key(str(source.get("url") or "")) is not None
        ):
            result.add(source_id)
    return result


def _expected_crossref_difference_ids(legacy_sources: Sequence[Mapping[str, Any]]) -> set[str]:
    return {
        str(source.get("source_id") or "")
        for source in legacy_sources
        if source.get("crossref_title_match") is False
    }


def _verify_observation_projection(
    observation: Mapping[str, Any], projection: Mapping[str, Any]
) -> None:
    if normalize_doi(str(observation.get("doi") or "")) != normalize_doi(
        str(projection.get("doi") or "")
    ):
        raise IdentityEvidenceError("DataCite observation DOI differs from response")
    observed_titles = {
        _canonical_title(value)
        for value in observation.get("titles") or []
        if isinstance(value, str) and value.strip()
    }
    projected_titles = {
        _canonical_title(str(item.get("title") or ""))
        for item in projection.get("titles") or []
        if isinstance(item, Mapping) and item.get("title")
    }
    if observed_titles != projected_titles:
        raise IdentityEvidenceError("DataCite observation title projection differs from response")

    observed_relations = set()
    for item in observation.get("relatedIdentifiers") or []:
        if not isinstance(item, Mapping):
            continue
        relation_type = _relation_key(str(item.get("relationType") or ""))
        identifier = _typed_identifier(
            item.get("relatedIdentifierType"), item.get("relatedIdentifier")
        )
        if relation_type in _IDENTITY_RELATIONS and identifier:
            observed_relations.add((relation_type, identifier["scheme"], identifier["value"]))
    projected_relations = {
        (
            _relation_key(str(item.get("relation_type") or "")),
            str(item.get("scheme") or ""),
            normalize_doi(str(item.get("identifier") or ""))
            if item.get("scheme") == "doi"
            else str(item.get("identifier") or ""),
        )
        for item in projection.get("related_identifiers") or []
        if isinstance(item, Mapping)
    }
    if observed_relations != projected_relations:
        raise IdentityEvidenceError(
            "DataCite observation relation projection differs from response"
        )


def _history_keyset_fingerprint(legacy_sources: Sequence[Mapping[str, Any]]) -> str:
    rows = []
    for source in legacy_sources:
        aliases = source.get("known_preprint_aliases") or []
        relations = source.get("relation_targets") or []
        rows.append(
            {
                "source_id": str(source.get("source_id") or ""),
                "doi": normalize_doi(str(source.get("doi") or "")),
                "doi_raw": str(source.get("doi") or ""),
                "title": _canonical_title(str(source.get("title") or "")),
                "title_raw": str(source.get("title") or ""),
                "url": str(source.get("url") or ""),
                "crossref_status": str(source.get("crossref_status") or ""),
                "crossref_title_match": source.get("crossref_title_match"),
                "known_preprint_aliases": aliases,
                "relation_targets": relations,
            }
        )
    rows.sort(key=lambda row: row["source_id"])
    rendered = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _selected_keyset_fingerprint(papers: Sequence[Mapping[str, Any]]) -> str:
    rows = []
    for paper in papers:
        source_pdf = paper.get("source_pdf")
        rows.append(
            {
                "paper_group_id": str(paper.get("paper_group_id") or ""),
                "split": str(paper.get("split") or ""),
                "doi": str(paper.get("doi") or ""),
                "title": str(paper.get("title") or ""),
                "persistent_ids": paper.get("persistent_ids") or [],
                "known_preprint_aliases": paper.get("known_preprint_aliases") or [],
                "preprint_alias_review": paper.get("preprint_alias_review"),
                "pdf_sha256": source_pdf.get("sha256") if isinstance(source_pdf, Mapping) else None,
            }
        )
    rows.sort(key=lambda row: row["paper_group_id"])
    rendered = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _source_projection_fingerprint(
    case_sources: Sequence[Mapping[str, Any]],
    citation_records: Sequence[Mapping[str, Any]],
) -> str:
    cases = [
        {
            "split": str(row.get("split") or ""),
            "paper_group_ids": sorted(str(value) for value in (row.get("paper_group_ids") or [])),
        }
        for row in case_sources
    ]
    cases.sort(key=lambda row: (row["split"], row["paper_group_ids"]))
    citations = []
    for row in citation_records:
        identifiers = row.get("cited_persistent_ids") or []
        projected_ids = []
        for item in identifiers:
            if isinstance(item, Mapping):
                projected_ids.append(
                    {
                        "scheme": str(item.get("scheme") or item.get("type") or ""),
                        "value": str(item.get("value") or item.get("id") or ""),
                    }
                )
            elif isinstance(item, str):
                projected_ids.append({"scheme": "", "value": item})
        citations.append(
            {
                "citing_paper_group_id": str(row.get("citing_paper_group_id") or ""),
                "cited_doi": normalize_doi(str(row.get("cited_doi") or "")),
                "cited_title": _canonical_title(str(row.get("cited_title") or "")),
                "cited_persistent_ids": sorted(
                    projected_ids, key=lambda item: (item["scheme"], item["value"])
                ),
                "evidence_source": str(row.get("evidence_source") or ""),
            }
        )
    citations.sort(
        key=lambda row: (
            row["citing_paper_group_id"],
            row["cited_doi"],
            row["cited_title"],
            json.dumps(row["cited_persistent_ids"], sort_keys=True),
            row["evidence_source"],
        )
    )
    rendered = json.dumps(
        {"case_source_keys": cases, "citation_keys": citations},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _direct_arxiv_doi_source(source: Mapping[str, Any]) -> bool:
    return source.get("crossref_status") == "http_404"


def _data_identity_checks(source: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    direct_doi = _direct_arxiv_doi_source(source)
    expected_arxiv = (
        _arxiv_key(str(source.get("doi") or ""))
        if direct_doi
        else _arxiv_key(str(source.get("url") or ""))
    )
    observed_arxiv = _arxiv_key(str(data.get("doi") or ""))
    history_title = _canonical_title(str(source.get("title") or ""))
    data_titles = [
        _canonical_title(str(item.get("title") or ""))
        for item in data.get("titles") or []
        if isinstance(item, Mapping)
    ]
    exact_title = bool(history_title and history_title in data_titles)
    doi_exact = normalize_doi(str(data.get("doi") or "")) == normalize_doi(
        str(source.get("doi") or "")
    )
    version_targets = [
        normalize_doi(str(item.get("identifier") or ""))
        for item in data.get("related_identifiers") or []
        if isinstance(item, Mapping)
        and _relation_key(str(item.get("relation_type") or "")) == "is-version-of"
        and item.get("scheme") == "doi"
    ]
    version_relation_to_history = len(version_targets) == 1 and version_targets[0] == normalize_doi(
        str(source.get("doi") or "")
    )
    same_arxiv_id = bool(expected_arxiv and expected_arxiv == observed_arxiv)
    if direct_doi:
        identity_verified = doi_exact and same_arxiv_id and exact_title
        cohort_kind = "direct_arxiv_doi"
    else:
        identity_verified = same_arxiv_id and exact_title and version_relation_to_history
        cohort_kind = "journal_doi_with_arxiv_url"
    return {
        "cohort_kind": cohort_kind,
        "expected_arxiv_id": expected_arxiv,
        "observed_arxiv_id": observed_arxiv,
        "arxiv_id_exact": same_arxiv_id,
        "historical_doi_exact": doi_exact,
        "historical_title_exact": exact_title,
        "is_version_of_historical_doi": version_relation_to_history,
        "version_relation_target_count": len(version_targets),
        "version_relation_targets": version_targets,
        "identity_verified": identity_verified,
    }


def _negative_control_report(
    evidence: Mapping[str, Any],
    legacy_sources: Sequence[Mapping[str, Any]],
    data_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    history_by_id = {str(row.get("source_id") or ""): row for row in legacy_sources}
    url_rows = [
        (source_id, history_by_id[source_id], data)
        for source_id, data in sorted(data_by_id.items())
        if not _direct_arxiv_doi_source(history_by_id[source_id])
    ]
    if not url_rows:
        raise IdentityEvidenceError("version-link negative control has no URL-backed fixture")
    source_id, history, data = url_rows[0]
    original = _data_identity_checks(history, data)
    removed = dict(data)
    removed["related_identifiers"] = [
        item
        for item in data.get("related_identifiers") or []
        if not (
            isinstance(item, Mapping)
            and _relation_key(str(item.get("relation_type") or "")) == "is-version-of"
            and normalize_doi(str(item.get("identifier") or ""))
            == normalize_doi(str(history.get("doi") or ""))
        )
    ]
    wrong_target = dict(data)
    wrong_target["related_identifiers"] = [
        {
            **dict(item),
            "identifier": "10.9999/identity67-negative-control",
        }
        if isinstance(item, Mapping)
        and _relation_key(str(item.get("relation_type") or "")) == "is-version-of"
        and normalize_doi(str(item.get("identifier") or ""))
        == normalize_doi(str(history.get("doi") or ""))
        else item
        for item in data.get("related_identifiers") or []
    ]
    deleted_evidence = dict(evidence)
    deleted_evidence["datacite_records"] = list(evidence.get("datacite_records") or [])[:-1]
    try:
        _check_record_cohort(deleted_evidence, legacy_sources)
    except IdentityEvidenceError:
        missing_source_rejected = True
    else:
        missing_source_rejected = False
    try:
        _check_record_cohort(evidence, list(legacy_sources)[:-1])
    except IdentityEvidenceError:
        missing_history_rejected = True
    else:
        missing_history_rejected = False

    return {
        "version_edge_deleted": {
            "source_id": source_id,
            "expected": False,
            "observed": _data_identity_checks(history, removed)["identity_verified"],
        },
        "version_edge_wrong_target": {
            "source_id": source_id,
            "expected": False,
            "observed": _data_identity_checks(history, wrong_target)["identity_verified"],
        },
        "missing_datacite_source_rejected": {
            "expected": True,
            "observed": missing_source_rejected,
        },
        "missing_historical_primary_key_rejected": {
            "expected": True,
            "observed": missing_history_rejected,
        },
        "title_subtitle_composite": {
            "expected": False,
            "observed": _combined_title("Same main", "Different subtitle")
            == _combined_title("Same main", "Expected subtitle"),
        },
        "untampered_url_version_pair": {
            "source_id": source_id,
            "expected": True,
            "observed": original["identity_verified"],
        },
    }


def build_archive_evidence(
    archive_dir: Path, legacy_sources: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Extract only DOI, title, identifier, relation, version and URL metadata from the archive."""
    observations_path = archive_dir / "observations.jsonl"
    journals_path = archive_dir / "journals" / "metadata.jsonl"
    if _sha256(observations_path) != _OBSERVATIONS_SHA256:
        raise IdentityEvidenceError("observations input fingerprint mismatch")
    if _sha256(journals_path) != _JOURNALS_SHA256:
        raise IdentityEvidenceError("Crossref metadata input fingerprint mismatch")

    observations = _jsonl(observations_path)
    expected_data_ids = _expected_datacite_ids(legacy_sources)
    observation_ids = [str(row.get("source_id") or "") for row in observations]
    if (
        len(observation_ids) != len(set(observation_ids))
        or set(observation_ids) != expected_data_ids
    ):
        raise IdentityEvidenceError("DataCite cohort is missing, duplicated, or expanded")
    if len(observations) != _EXPECTED_DATACITE:
        raise IdentityEvidenceError("DataCite cohort count mismatch")

    data_records = []
    for observation in observations:
        source_id = str(observation.get("source_id") or "")
        response_path = archive_dir / f"{source_id}.json"
        response_hash = _sha256(response_path)
        if response_hash != observation.get("response_sha256"):
            raise IdentityEvidenceError(f"DataCite response fingerprint mismatch: {source_id}")
        projection = _datacite_public_projection(_json(response_path), observation)
        _verify_observation_projection(observation, projection)
        if projection["fetch_status"] != 200:
            raise IdentityEvidenceError(f"DataCite response not available: {source_id}")
        data_records.append(projection)

    journal_rows = _jsonl(journals_path)
    expected_journal_ids = _expected_crossref_difference_ids(legacy_sources)
    journal_ids = [str(row.get("source_id") or "") for row in journal_rows]
    if len(journal_ids) != len(set(journal_ids)) or set(journal_ids) != expected_journal_ids:
        raise IdentityEvidenceError(
            "Crossref discrepancy cohort is missing, duplicated, or expanded"
        )
    if len(journal_rows) != _EXPECTED_CROSSREF_TITLE_DIFFERENCES:
        raise IdentityEvidenceError("Crossref discrepancy count mismatch")

    crossref_records = []
    for row in journal_rows:
        source_id = str(row.get("source_id") or "")
        raw_path = archive_dir / "journals" / f"{source_id}.json"
        response_hash = _sha256(raw_path)
        if response_hash != row.get("sha256"):
            raise IdentityEvidenceError(f"Crossref response fingerprint mismatch: {source_id}")
        projection = _crossref_public_projection(_json(raw_path), source_id, response_hash)
        metadata_titles = [str(value) for value in row.get("title") or [] if isinstance(value, str)]
        metadata_subtitles = [
            str(value) for value in row.get("subtitle") or [] if isinstance(value, str)
        ]
        if projection["titles"] != metadata_titles or projection["subtitles"] != metadata_subtitles:
            raise IdentityEvidenceError(f"Crossref metadata projection mismatch: {source_id}")
        crossref_records.append(projection)

    return {
        "schema_version": 1,
        "input_fingerprints": {
            "observations_sha256": _OBSERVATIONS_SHA256,
            "crossref_metadata_sha256": _JOURNALS_SHA256,
        },
        "datacite_records": sorted(data_records, key=lambda row: row["source_id"]),
        "crossref_title_discrepancy_records": sorted(
            crossref_records, key=lambda row: row["source_id"]
        ),
        "arxiv_atom_attempt": {
            "status": 429,
            "observed_at": "2026-12-29T06:23:34Z",
            "retried": False,
            "retry_after": None,
            "source": "ticket-55-contract",
        },
        "projection_boundary": [
            "DOI",
            "title",
            "subtitle",
            "URL",
            "typed identifier",
            "alternate identifier",
            "version",
            "identity relation",
            "response status and SHA-256",
        ],
    }


def _check_record_cohort(
    evidence: Mapping[str, Any], legacy_sources: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    historical_ids = [str(row.get("source_id") or "") for row in legacy_sources]
    if (
        len(legacy_sources) != _EXPECTED_HISTORICAL
        or len(historical_ids) != len(set(historical_ids))
        or any(not source_id for source_id in historical_ids)
    ):
        raise IdentityEvidenceError("historical primary-key cohort is incomplete or ambiguous")
    fingerprints = evidence.get("input_fingerprints")
    if fingerprints != {
        "observations_sha256": _OBSERVATIONS_SHA256,
        "crossref_metadata_sha256": _JOURNALS_SHA256,
    }:
        raise IdentityEvidenceError("derived evidence fingerprints mismatch")
    data_rows = evidence.get("datacite_records")
    crossref_rows = evidence.get("crossref_title_discrepancy_records")
    if not isinstance(data_rows, list) or not isinstance(crossref_rows, list):
        raise IdentityEvidenceError("derived evidence has no metadata records")
    data_ids = [str(row.get("source_id") or "") for row in data_rows if isinstance(row, Mapping)]
    crossref_ids = [
        str(row.get("source_id") or "") for row in crossref_rows if isinstance(row, Mapping)
    ]
    expected_data = _expected_datacite_ids(legacy_sources)
    expected_crossref = _expected_crossref_difference_ids(legacy_sources)
    if (
        len(data_rows) != _EXPECTED_DATACITE
        or len(data_ids) != len(data_rows)
        or len(data_ids) != len(set(data_ids))
        or set(data_ids) != expected_data
    ):
        raise IdentityEvidenceError("derived DataCite cohort is incomplete or ambiguous")
    if (
        len(crossref_rows) != _EXPECTED_CROSSREF_TITLE_DIFFERENCES
        or len(crossref_ids) != len(crossref_rows)
        or len(crossref_ids) != len(set(crossref_ids))
        or set(crossref_ids) != expected_crossref
    ):
        raise IdentityEvidenceError(
            "derived Crossref discrepancy cohort is incomplete or ambiguous"
        )
    data_by_id = {str(row["source_id"]): dict(row) for row in data_rows}
    crossref_by_id = {str(row["source_id"]): dict(row) for row in crossref_rows}
    history_by_id = {str(row.get("source_id") or ""): row for row in legacy_sources}
    for source_id, row in data_by_id.items():
        history = history_by_id[source_id]
        if row.get("fetch_status") != 200:
            raise IdentityEvidenceError(f"DataCite availability is not 200: {source_id}")
        if not _data_identity_checks(history, row)["arxiv_id_exact"]:
            raise IdentityEvidenceError(
                f"DataCite arXiv identifier does not match history: {source_id}"
            )
    for source_id, row in crossref_by_id.items():
        history = history_by_id[source_id]
        if normalize_doi(str(row.get("doi") or "")) != normalize_doi(str(history.get("doi") or "")):
            raise IdentityEvidenceError(f"Crossref DOI does not match history: {source_id}")
    return data_by_id, crossref_by_id


def _to_source_audit_legacy(
    legacy_sources: Sequence[Mapping[str, Any]], data_by_id: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    enriched = []
    for source in legacy_sources:
        row = dict(source)
        data = data_by_id.get(str(source.get("source_id") or ""))
        if data:
            persistent_ids = []
            for item in [
                *(data.get("identifiers") or []),
                *(data.get("alternate_identifiers") or []),
            ]:
                if isinstance(item, Mapping):
                    persistent_ids.append(f"{item.get('scheme')}:{item.get('value')}")
            for relation in data.get("related_identifiers") or []:
                if not isinstance(relation, Mapping):
                    continue
                persistent_ids.append(f"{relation.get('scheme')}:{relation.get('identifier')}")
            previous_ids = list(row.get("persistent_ids") or [])
            row["persistent_ids"] = sorted(
                {item for item in previous_ids if isinstance(item, str)} | set(persistent_ids)
            ) + [item for item in previous_ids if not isinstance(item, str)]
            row["relation_targets"] = [
                {
                    "relation_type": _relation_key(str(relation.get("relation_type") or "")),
                    "identifier": relation.get("identifier"),
                }
                for relation in data.get("related_identifiers") or []
                if isinstance(relation, Mapping)
            ]
        enriched.append(row)
    return enriched


def _crossref_disposition(
    source_id: str,
    history: Mapping[str, Any],
    crossref: Mapping[str, Any],
    datacite: Mapping[str, Any] | None,
    legacy_sources: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    titles = [str(value) for value in crossref.get("titles") or []]
    subtitles = [str(value) for value in crossref.get("subtitles") or []]
    if not subtitles:
        combinations = [_combined_title(title, None) for title in titles]
    elif len(subtitles) == len(titles):
        combinations = [
            _combined_title(title, subtitle)
            for title, subtitle in zip(titles, subtitles, strict=True)
        ]
    elif len(subtitles) == 1:
        combinations = [_combined_title(title, subtitles[0]) for title in titles]
    else:
        combinations = []
    historical_title = str(history.get("title") or "")
    history_key = _canonical_title(historical_title)
    composite_match = bool(history_key and history_key in combinations)
    datacite_titles = [
        str(item.get("title") or "")
        for item in (datacite or {}).get("titles") or []
        if isinstance(item, Mapping)
    ]
    datacite_history_match = any(
        _canonical_title(title) == history_key for title in datacite_titles
    )
    relations = list((datacite or {}).get("related_identifiers") or [])
    relation_ids = {
        normalize_doi(str(item.get("identifier") or ""))
        for item in relations
        if isinstance(item, Mapping) and item.get("scheme") == "doi"
    }
    related_history_matches = [
        str(row.get("source_id") or "")
        for row in legacy_sources
        if normalize_doi(str(row.get("doi") or "")) in relation_ids
    ]
    doi_exact = normalize_doi(str(crossref.get("doi") or "")) == normalize_doi(
        str(history.get("doi") or "")
    )

    if not doi_exact:
        category = "true_mismatch"
        explanation = "registered Crossref DOI differs from the historical DOI"
    elif composite_match:
        category = "composite_title_match"
        explanation = "the complete Crossref main title and subtitle match after normalization"
    elif datacite_history_match and related_history_matches:
        category = "version_pair"
        explanation = "DataCite title matches the historical name and IsVersionOf links a registered journal DOI"
    elif related_history_matches:
        category = "registered_overlap"
        explanation = "a registered relation target overlaps another historical DOI"
    else:
        category = "unresolved"
        explanation = (
            "the collected DOI, title, subtitle, alias, and version fields do not establish a cause"
        )

    return {
        "source_id": source_id,
        "category": category,
        "doi_exact": doi_exact,
        "crossref_composite_title_matches_history": composite_match,
        "datacite_title_matches_history": datacite_history_match,
        "registered_relation_target_source_ids": sorted(related_history_matches),
        "relation_types": sorted(
            {
                str(item.get("relation_type"))
                for item in relations
                if isinstance(item, Mapping) and item.get("relation_type")
            }
        ),
        "explanation": explanation,
    }


def recompute_identity67(
    evidence: Mapping[str, Any],
    papers: Sequence[Mapping[str, Any]],
    legacy_sources: Sequence[Mapping[str, Any]],
    case_sources: Sequence[Mapping[str, Any]],
    citation_records: Sequence[Mapping[str, Any]],
    *,
    metadata_coverage: Mapping[str, Any] | None = None,
    citation_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Recompute identities and the source-only citation projection."""
    data_by_id, crossref_by_id = _check_record_cohort(evidence, legacy_sources)
    if len(papers) != _EXPECTED_SELECTED or len(legacy_sources) != _EXPECTED_HISTORICAL:
        raise IdentityEvidenceError("selected or historical source cohort is incomplete")

    history_by_id = {str(row.get("source_id") or ""): row for row in legacy_sources}
    explicit_arxiv_count = 0
    exact_title_count = 0
    verified_identity_count = 0
    direct_doi_count = 0
    version_pair_count = 0
    data_relation_types = Counter()
    per_record = []
    for source_id, row in sorted(data_by_id.items()):
        history = history_by_id[source_id]
        identity_checks = _data_identity_checks(history, row)
        registered_values = [str(row.get("doi") or ""), str(row.get("url") or "")]
        for item in [*(row.get("identifiers") or []), *(row.get("alternate_identifiers") or [])]:
            if isinstance(item, Mapping):
                registered_values.append(str(item.get("value") or ""))
        for item in row.get("related_identifiers") or []:
            if isinstance(item, Mapping):
                registered_values.append(str(item.get("identifier") or ""))
                data_relation_types[str(item.get("relation_type"))] += 1
        explicit_arxiv = sorted({key for value in registered_values if (key := _arxiv_key(value))})
        title_match = bool(identity_checks["historical_title_exact"])
        explicit_arxiv_count += bool(explicit_arxiv)
        exact_title_count += title_match
        verified_identity_count += bool(identity_checks["identity_verified"])
        direct_doi_count += bool(identity_checks["historical_doi_exact"])
        version_pair_count += identity_checks[
            "cohort_kind"
        ] == "journal_doi_with_arxiv_url" and bool(identity_checks["is_version_of_historical_doi"])
        per_record.append(
            {
                "source_id": source_id,
                "fetch_status": row.get("fetch_status"),
                **identity_checks,
                "explicit_arxiv_ids": explicit_arxiv,
                "registered_relation_types": sorted(
                    {
                        str(item.get("relation_type"))
                        for item in row.get("related_identifiers") or []
                        if isinstance(item, Mapping)
                    }
                ),
            }
        )

    discrepancy_results = []
    for source_id, row in sorted(crossref_by_id.items()):
        discrepancy_results.append(
            _crossref_disposition(
                source_id,
                history_by_id[source_id],
                row,
                data_by_id.get(source_id),
                legacy_sources,
            )
        )

    enriched_legacy = _to_source_audit_legacy(legacy_sources, data_by_id)
    audit = audit_source_catalog(
        papers,
        enriched_legacy,
        case_sources,
        citation_records,
        metadata_coverage=metadata_coverage,
        citation_evidence=citation_evidence,
    )
    graph = audit["graph"]
    if len(graph.get("nodes") or []) != _EXPECTED_SELECTED or not graph.get("edges"):
        raise IdentityEvidenceError("source projection graph is empty or incomplete")
    if (
        audit.get("lock_fingerprint")
        != "2081e34c2d243f5b0201c73a90830ac74ced207625a6263ca06015031a6a225d"
    ):
        raise IdentityEvidenceError("ticket 34 source lock changed")

    overlap_rows = audit.get("historical_identity_overlaps") or []
    historical_internal = audit.get("historical_alias_overlaps") or []
    cross_split = graph.get("split_conflicts") or []
    unresolved = graph.get("unresolved") or []
    all_data_identities_verified = verified_identity_count == _EXPECTED_DATACITE
    all_discrepancy_dois_exact = all(item["doi_exact"] for item in discrepancy_results)
    all_discrepancies_resolved = all(
        item["category"] != "unresolved" for item in discrepancy_results
    )
    audit_hard_stops = audit.get("hard_stop_reasons") or []
    audit_gaps = audit.get("historical_identity_gaps") or []
    case_counts = audit.get("case_source_count_by_split") or {}
    projection_complete = (
        sum(int(value) for value in case_counts.values()) == 48
        and case_counts.get("dev") == 24
        and case_counts.get("holdout") == 24
        and len(graph.get("nodes") or []) == _EXPECTED_SELECTED
        and len(graph.get("edges") or []) == 8
        and len(graph.get("components") or []) == 16
        and not graph.get("split_conflicts")
        and not graph.get("unresolved")
    )
    fatal_source_audit = bool(audit_hard_stops or audit_gaps or overlap_rows or cross_split)
    history_fingerprint = _history_keyset_fingerprint(legacy_sources)
    selected_keyset_fingerprint = _selected_keyset_fingerprint(papers)
    source_projection_fingerprint = _source_projection_fingerprint(case_sources, citation_records)
    history_fingerprint_matches = (
        not _EXPECTED_HISTORY_KEYSET_SHA256
        or history_fingerprint == _EXPECTED_HISTORY_KEYSET_SHA256
    )
    source_projection_fingerprint_matches = (
        not _EXPECTED_SOURCE_PROJECTION_SHA256
        or source_projection_fingerprint == _EXPECTED_SOURCE_PROJECTION_SHA256
    )
    selected_keyset_fingerprint_matches = (
        not _EXPECTED_SELECTED_KEYSET_SHA256
        or selected_keyset_fingerprint == _EXPECTED_SELECTED_KEYSET_SHA256
    )
    negative_controls = _negative_control_report(evidence, legacy_sources, data_by_id)
    negative_controls_pass = all(
        item.get("expected") == item.get("observed") for item in negative_controls.values()
    )
    within_scope_confirmed = (
        len(per_record) == _EXPECTED_DATACITE
        and explicit_arxiv_count == _EXPECTED_DATACITE
        and all_data_identities_verified
        and all_discrepancy_dois_exact
        and all_discrepancies_resolved
        and not overlap_rows
        and not cross_split
        and not unresolved
        and projection_complete
        and not fatal_source_audit
        and history_fingerprint_matches
        and selected_keyset_fingerprint_matches
        and source_projection_fingerprint_matches
        and negative_controls_pass
    )
    wrong_version_target = any(
        item["cohort_kind"] == "journal_doi_with_arxiv_url"
        and item["arxiv_id_exact"]
        and item["historical_title_exact"]
        and not item["is_version_of_historical_doi"]
        and item["version_relation_target_count"] > 0
        for item in per_record
    )
    if wrong_version_target:
        fatal_source_audit = True
        within_scope_confirmed = False
    scope_status = (
        "rejected"
        if fatal_source_audit
        else (
            "confirmed_within_checked_public_registration_keys"
            if within_scope_confirmed
            else "exploratory"
        )
    )
    atom = evidence.get("arxiv_atom_attempt")
    if (
        not isinstance(atom, Mapping)
        or atom.get("status") != 429
        or atom.get("retried") is not False
    ):
        raise IdentityEvidenceError("historical arXiv Atom 429 fact is missing or changed")

    return {
        "schema_version": 1,
        "scope_status": scope_status,
        "holdout_permission": "allowed_within_checked_scope"
        if scope_status == "confirmed_within_checked_public_registration_keys"
        else "blocked",
        "evidence_layers": {
            "availability": {
                "datacite_rows": len(per_record),
                "http_200_rows": sum(item["fetch_status"] == 200 for item in per_record),
                "http_200_means_identity_verified": False,
                "meaning": "fetchability only; HTTP 200 is not identity verification",
            },
            "identity": {
                "expected_historical_rows": len(legacy_sources),
                "direct_arxiv_doi_exact_rows": direct_doi_count,
                "arxiv_url_id_exact_rows": sum(
                    item["cohort_kind"] == "journal_doi_with_arxiv_url" and item["arxiv_id_exact"]
                    for item in per_record
                ),
                "datacite_title_exact_rows": exact_title_count,
                "explicit_arxiv_rows": explicit_arxiv_count,
                "verified_identity_rows": verified_identity_count,
                "url_group_is_version_of_history_rows": version_pair_count,
                "registered_relation_type_counts": dict(sorted(data_relation_types.items())),
                "per_source_checks": per_record,
                "crossref_title_discrepancies": discrepancy_results,
            },
            "overlap": {
                "selected_source_count": len(papers),
                "historical_source_count": len(legacy_sources),
                "source_audit_hard_stops": audit_hard_stops,
                "historical_identity_gaps": audit_gaps,
                "selected_to_history_overlaps": overlap_rows,
                "historical_internal_overlaps": historical_internal,
                "alias_completeness": "not claimed beyond registered identifiers in evidence",
            },
            "citation_graph": {
                "node_count": len(graph.get("nodes") or []),
                "edge_count": len(graph.get("edges") or []),
                "batch_citation_edge_count": sum(
                    edge.get("kind") == "batch_citation" for edge in graph.get("edges") or []
                ),
                "shared_case_edge_count": sum(
                    edge.get("kind") == "shared_case_source" for edge in graph.get("edges") or []
                ),
                "component_count": len(graph.get("components") or []),
                "case_source_count_by_split": case_counts,
                "citation_record_count": audit.get("citation_record_count"),
                "graph_projection_complete": projection_complete,
                "edges": graph.get("edges") or [],
                "split_conflicts": cross_split,
                "unresolved": unresolved,
            },
            "arxiv_atom": dict(atom),
        },
        "source_lock_fingerprint": audit.get("lock_fingerprint"),
        "input_integrity": {
            "historical_primary_key_count": len(legacy_sources),
            "historical_primary_key_and_version_source_sha256": history_fingerprint,
            "historical_keyset_matches_lock": history_fingerprint_matches,
            "case_and_citation_key_projection_sha256": source_projection_fingerprint,
            "case_projection_matches_lock": source_projection_fingerprint_matches,
            "selected_identity_keyset_sha256": selected_keyset_fingerprint,
            "selected_identity_keyset_matches_lock": selected_keyset_fingerprint_matches,
            "case_source_rows": len(case_sources),
            "selected_source_lock_fingerprint": audit.get("lock_fingerprint"),
            "selected_source_lock_matches_ticket_55": audit.get("lock_fingerprint")
            == "2081e34c2d243f5b0201c73a90830ac74ced207625a6263ca06015031a6a225d",
        },
        "negative_controls": {
            **negative_controls,
            "source_audit_cross_split_citation": audit.get("negative_control"),
            "all_passed": negative_controls_pass
            and audit.get("negative_control", {}).get("observed")
            == audit.get("negative_control", {}).get("expected"),
        },
        "limits": [
            "Registered DOI, exact normalized title, DataCite identifier, version relation, and recorded arXiv URL fields were checked.",
            "Unregistered aliases and relations absent from captured agency metadata remain outside this confirmation boundary.",
            "The Crossref title comparison combines the complete main title and subtitle before exact normalization.",
        ],
    }


def _render_json(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _write_new_json(path: Path, rendered: bytes) -> None:
    if not path.is_absolute() or path.is_symlink() or not path.parent.is_dir():
        raise IdentityEvidenceError(
            "output must be a new absolute path under an existing directory"
        )
    try:
        with path.open("xb") as handle:
            handle.write(rendered)
    except FileExistsError as exc:
        raise IdentityEvidenceError("output path already exists") from exc
    except OSError as exc:
        raise IdentityEvidenceError("cannot create independent output") from exc


def main(argv: list[str] | None = None) -> int:
    """Verify frozen metadata and source projections without overwriting snapshots."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-dir", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    evidence_path = root / "eval/datasets/evidence-v4/identity67-evidence.v1.json"
    audit_path = root / "eval/datasets/evidence-v4/identity67-audit.v1.json"
    try:
        if not all(
            (
                _EXPECTED_DERIVED_EVIDENCE_SHA256,
                _EXPECTED_AUDIT_SHA256,
                _EXPECTED_HISTORY_KEYSET_SHA256,
                _EXPECTED_SOURCE_PROJECTION_SHA256,
                _EXPECTED_SELECTED_KEYSET_SHA256,
            )
        ):
            raise IdentityEvidenceError("identity audit locks are not configured")
        if args.output:
            output_resolved = args.output.resolve(strict=False)
            if not args.output.is_absolute() or output_resolved in {
                evidence_path.resolve(),
                audit_path.resolve(),
            }:
                raise IdentityEvidenceError("output must be a new independent absolute path")
            if args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir():
                raise IdentityEvidenceError("output must be a new path under an existing directory")

        frozen_evidence_before = _sha256(evidence_path)
        frozen_audit_before = _sha256(audit_path)
        if frozen_evidence_before != _EXPECTED_DERIVED_EVIDENCE_SHA256:
            raise IdentityEvidenceError("derived evidence content fingerprint mismatch")
        if frozen_audit_before != _EXPECTED_AUDIT_SHA256:
            raise IdentityEvidenceError("audit snapshot fingerprint mismatch")
        frozen_evidence_bytes = evidence_path.read_bytes()
        legacy = _load_legacy_sources(
            root / "eval/datasets/industry.v1.json",
            root / "eval/datasets/evidence-v4/history-identity-review.v1.json",
        )
        if args.archive_dir:
            evidence = build_archive_evidence(args.archive_dir, legacy)
            if _render_json(evidence) != frozen_evidence_bytes:
                raise IdentityEvidenceError("archive projection differs from frozen evidence")
        else:
            try:
                loaded = json.loads(frozen_evidence_bytes)
            except json.JSONDecodeError as exc:
                raise IdentityEvidenceError("derived evidence JSON is invalid") from exc
            if not isinstance(loaded, Mapping):
                raise IdentityEvidenceError("derived evidence must be an object")
            evidence = loaded
        papers_manifest = _json(root / "eval/datasets/evidence-v4/papers.json")
        if not isinstance(papers_manifest, Mapping) or not isinstance(
            papers_manifest.get("papers"), list
        ):
            raise IdentityEvidenceError("source manifest has no paper projection")
        case_sources = _load_case_sources(root / "eval/datasets/evidence-v4")
        report = recompute_identity67(
            evidence,
            papers_manifest["papers"],
            legacy,
            case_sources,
            papers_manifest.get("batch_citation_records") or [],
            metadata_coverage=papers_manifest.get("source_audit_coverage") or {},
            citation_evidence=papers_manifest.get("citation_review") or {},
        )
        report["input_integrity"]["derived_evidence_sha256"] = frozen_evidence_before
        frozen_evidence_after = _sha256(evidence_path)
        frozen_audit_after = _sha256(audit_path)
        frozen_inputs_unchanged = (
            frozen_evidence_before == frozen_evidence_after
            and frozen_audit_before == frozen_audit_after
        )
        report["negative_controls"]["frozen_inputs_unchanged"] = {
            "expected": True,
            "observed": frozen_inputs_unchanged,
        }
        controls_passed = all(
            item.get("expected") == item.get("observed")
            for item in report["negative_controls"].values()
            if isinstance(item, Mapping) and "expected" in item
        )
        report["negative_controls"]["all_passed"] = controls_passed
        if not frozen_inputs_unchanged:
            raise IdentityEvidenceError("a frozen input changed during read-only recomputation")
        rendered = _render_json(report)
        if args.output:
            _write_new_json(args.output, rendered)
        elif rendered != audit_path.read_bytes():
            raise IdentityEvidenceError(
                "read-only recomputation differs from frozen audit snapshot"
            )
    except IdentityEvidenceError as exc:
        print(json.dumps({"status": "invalid", "error": str(exc)}, ensure_ascii=False))
        return 1
    except (OSError, ValueError, TypeError):
        print(json.dumps({"status": "invalid", "error": "offline identity audit failed safely"}))
        return 1
    print(
        json.dumps(
            {
                "status": report["scope_status"],
                "datacite_rows": report["evidence_layers"]["availability"]["datacite_rows"],
                "selected_history_overlaps": len(
                    report["evidence_layers"]["overlap"]["selected_to_history_overlaps"]
                ),
                "graph_edges": report["evidence_layers"]["citation_graph"]["edge_count"],
                "output": "independent_new_copy" if args.output else "verified_frozen_snapshot",
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
