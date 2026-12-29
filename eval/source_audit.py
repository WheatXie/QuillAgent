"""Recompute the evidence-v4 source identity and citation graph without reading case text."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

_PREPRINT_RELATIONS = {"has-preprint", "is-preprint-of", "has-version", "is-version-of"}
_EVIDENCE_V4_EXPECTED_SELECTED_SOURCES = 24
_INDUSTRY_V1_EXPECTED_HISTORICAL_SOURCES = 96
_CC_BY_URLS = {
    "https://creativecommons.org/licenses/by/4.0/",
    "http://creativecommons.org/licenses/by/4.0/",
}
_CC0_URLS = {
    "https://creativecommons.org/publicdomain/zero/1.0/",
    "http://creativecommons.org/publicdomain/zero/1.0/",
}


def normalize_doi(value: str) -> str:
    """Normalize a DOI into its resolver-independent comparison key."""
    normalized = value.strip().casefold()
    normalized = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", normalized)
    normalized = re.sub(r"^doi:\s*", "", normalized)
    return normalized.rstrip("./ ,;:")


def normalize_title(value: str) -> str:
    """Normalize a bibliographic title for exact-key comparison."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", value))
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _persistent_key(scheme: str, value: str) -> tuple[str, str] | None:
    value = value.strip()
    if not value:
        return None
    scheme_key = scheme.strip().casefold().replace(" ", "_")
    if scheme_key in {"doi", "doi.org"}:
        normalized = normalize_doi(value)
        return ("doi", normalized) if normalized else None
    normalized = value.casefold().strip("/ ")
    if scheme_key in {"arxiv", "arxiv_id", "arxiv-id"}:
        normalized = re.sub(r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/", "", normalized)
        normalized = re.sub(r"v\d+$", "", normalized)
        return ("arxiv", normalized) if normalized else None
    return (scheme_key or "persistent_id", normalized)


def _url_identity_keys(value: str) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    url = value.strip()
    if not url:
        return keys
    parsed = urlparse(url)
    host = parsed.netloc.casefold()
    if host in {"doi.org", "dx.doi.org", "www.doi.org"}:
        key = _persistent_key("doi", unquote(parsed.path.lstrip("/")))
        if key:
            keys.add(key)
    if host in {"arxiv.org", "www.arxiv.org"}:
        path = unquote(parsed.path).strip("/")
        if path.startswith(("abs/", "pdf/")):
            key = _persistent_key("arxiv", path.split("/", 1)[1])
            if key:
                keys.add(key)
    return keys


def _record_keys(record: Mapping[str, Any]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()

    doi = record.get("doi") or record.get("DOI")
    if isinstance(doi, str) and doi.strip():
        key = _persistent_key("doi", doi)
        if key:
            keys.add(key)

    title = record.get("title") or record.get("Title")
    if isinstance(title, str) and normalize_title(title):
        keys.add(("title", normalize_title(title)))

    for url_key in ("url", "URL", "article_url", "article_uri", "source_url"):
        value = record.get(url_key)
        if isinstance(value, str):
            keys.update(_url_identity_keys(value))

    persistent_ids = record.get("persistent_ids") or record.get("other_persistent_ids") or []
    if isinstance(persistent_ids, list):
        for item in persistent_ids:
            if isinstance(item, str):
                match = re.match(r"^([a-z][a-z0-9_-]*):\s*(.+)$", item, re.I)
                key = (
                    _persistent_key(match.group(1), match.group(2))
                    if match
                    else _persistent_key("persistent_id", item)
                )
                if key:
                    keys.add(key)
            elif isinstance(item, Mapping):
                scheme = str(item.get("scheme") or item.get("type") or "persistent_id")
                value = item.get("value") or item.get("id")
                if isinstance(value, str):
                    key = _persistent_key(scheme, value)
                    if key:
                        keys.add(key)

    aliases = record.get("known_preprint_aliases") or record.get("aliases") or []
    if isinstance(aliases, list):
        for alias in aliases:
            if isinstance(alias, Mapping):
                keys.update(_record_keys(alias))
            elif isinstance(alias, str):
                key = _persistent_key("persistent_id", alias)
                if key:
                    keys.add(key)

    relation_targets = record.get("relation_targets") or []
    if isinstance(relation_targets, list):
        for relation in relation_targets:
            if not isinstance(relation, Mapping):
                continue
            relation_type = str(
                relation.get("relation_type") or relation.get("type") or ""
            ).casefold()
            identifier = relation.get("identifier") or relation.get("id") or ""
            if relation_type in _PREPRINT_RELATIONS and isinstance(identifier, str):
                key = _persistent_key("doi", identifier)
                if key:
                    keys.add(key)

    return keys


def _license_rights(record: Mapping[str, Any], *, annotation: bool) -> dict[str, Any]:
    if annotation:
        return {
            "status": "not_separately_licensed",
            "evidence": record.get("status") or "unknown",
            "attribution": {
                "status": "unknown",
                "note": "No separate annotation license is recorded.",
            },
            "link": {"status": "unknown", "url": None},
            "local_use": "unknown_without_separate_license",
            "derivatives": "unknown_without_separate_license",
            "ingestion": "unknown_without_separate_license",
            "repository_storage": "unknown_without_separate_license",
            "redistribution": "unknown_without_separate_license",
            "conditions": ["Do not infer annotation rights from the original PDF license."],
        }

    spdx = str(record.get("spdx_id") or record.get("license_id") or "")
    url = str(record.get("url") or "")
    status = str(record.get("evidence_status") or record.get("status") or "")
    evidence = record.get("evidence")
    embedded_link_verified = (
        isinstance(evidence, Mapping)
        and str(evidence.get("observed_url") or "").rstrip("/") == url.rstrip("/")
        and bool(evidence.get("source"))
        and isinstance(evidence.get("pdf_page"), int)
    )
    verified = status in {
        "verified",
        "publisher_pdf_link_and_crossref_metadata",
        "verified_publisher_and_crossref",
    } or (embedded_link_verified and bool(record.get("verified_at")))
    by = spdx == "CC-BY-4.0" and url in _CC_BY_URLS
    cc0 = spdx == "CC0-1.0" and url in _CC0_URLS
    if not verified or not (by or cc0):
        return {
            "status": "unverified_or_unsupported",
            "spdx_id": spdx or None,
            "url": url or None,
            "attribution": "unknown",
            "link": "unknown",
            "local_use": "unknown",
            "derivatives": "unknown",
            "ingestion": "unknown",
            "repository_storage": "unknown",
            "redistribution": "unknown",
            "conditions": ["Unknown rights are treated conservatively."],
        }

    if by:
        attribution: Any = "required"
        link: Any = "required_license_and_source_link"
        conditions = [
            "Credit the creator and source, retain supplied notices, link the license, and indicate changes.",
            "Do not imply endorsement.",
            "Third-party content marked separately may have different rights.",
        ]
    else:
        attribution = "not_required_by_cc0; recommended_as_source_credit"
        link = "recommended"
        conditions = [
            "CC0 does not remove publicity, privacy, moral, patent, or trademark rights.",
            "Third-party content marked separately may have different rights.",
        ]
    return {
        "status": "verified_license",
        "spdx_id": spdx,
        "url": url,
        "attribution": attribution,
        "link": link,
        "local_use": "permitted_under_license",
        "derivatives": "permitted_under_license_with_conditions",
        "ingestion": "permitted_under_license_with_conditions",
        "repository_storage": "permitted_under_license_with_conditions",
        "redistribution": "permitted_under_license_with_conditions",
        "conditions": conditions,
    }


def _case_and_citation_graph(
    paper_splits: Mapping[str, str],
    case_sources: Sequence[Mapping[str, Any]],
    citation_records: Sequence[Mapping[str, Any]],
    paper_keys: Mapping[str, set[tuple[str, str]]],
) -> dict[str, Any]:
    edge_case_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    split_conflicts: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    known_papers = set(paper_splits)

    for row in case_sources:
        split = str(row.get("split") or "")
        paper_ids_raw = row.get("paper_group_ids")
        if split not in {"dev", "holdout"} or not isinstance(paper_ids_raw, list):
            unresolved.append({"kind": "invalid_case_source_projection"})
            continue
        paper_ids = sorted({str(item) for item in paper_ids_raw})
        if not paper_ids or any(paper_id not in known_papers for paper_id in paper_ids):
            unresolved.append({"kind": "unknown_case_source_id"})
            continue
        if any(paper_splits[paper_id] != split for paper_id in paper_ids):
            split_conflicts.append({"kind": "shared_case_source", "paper_group_ids": paper_ids})
        for left_index, left in enumerate(paper_ids):
            for right in paper_ids[left_index + 1 :]:
                edge_case_counts[(left, right, "shared_case_source")] += 1

    identity_to_paper: dict[tuple[str, str], set[str]] = defaultdict(set)
    for paper_id, keys in paper_keys.items():
        for key in keys:
            identity_to_paper[key].add(paper_id)

    for citation in citation_records:
        source_id = str(citation.get("citing_paper_group_id") or "")
        if source_id not in known_papers:
            unresolved.append(
                {"kind": "unknown_citing_source", "paper_group_id": source_id or None}
            )
            continue
        cited_keys: set[tuple[str, str]] = set()
        for field, scheme in (("cited_doi", "doi"), ("cited_title", "title")):
            value = citation.get(field)
            if isinstance(value, str) and value.strip():
                key = _persistent_key(scheme, value)
                if key:
                    cited_keys.add(key)
        identifiers = citation.get("cited_persistent_ids") or []
        if isinstance(identifiers, list):
            for item in identifiers:
                if isinstance(item, Mapping):
                    scheme = str(item.get("scheme") or item.get("type") or "persistent_id")
                    value = item.get("value") or item.get("id")
                    if isinstance(value, str):
                        key = _persistent_key(scheme, value)
                        if key:
                            cited_keys.add(key)
                elif isinstance(item, str):
                    key = _persistent_key("persistent_id", item)
                    if key:
                        cited_keys.add(key)
        target_matches = {
            paper_id for key in cited_keys for paper_id in identity_to_paper.get(key, set())
        }
        if len(target_matches) != 1:
            unresolved.append(
                {
                    "kind": "citation_target_unmatched_or_ambiguous",
                    "citing_paper_group_id": source_id,
                    "match_count": len(target_matches),
                    "evidence_source": citation.get("evidence_source"),
                }
            )
            continue
        target_id = next(iter(target_matches))
        if target_id == source_id:
            continue
        left, right = sorted((source_id, target_id))
        edge_case_counts[(left, right, "batch_citation")] += 1
        if paper_splits[source_id] != paper_splits[target_id]:
            split_conflicts.append(
                {"from_paper_group_id": left, "to_paper_group_id": right, "kind": "batch_citation"}
            )

    edges = []
    for (left, right, kind), case_count in sorted(edge_case_counts.items()):
        edges.append(
            {
                "from_paper_group_id": left,
                "to_paper_group_id": right,
                "kind": kind,
                "case_count": case_count if kind == "shared_case_source" else 0,
            }
        )

    adjacency: dict[str, set[str]] = {paper_id: set() for paper_id in paper_splits}
    for edge in edges:
        left = edge["from_paper_group_id"]
        right = edge["to_paper_group_id"]
        adjacency[left].add(right)
        adjacency[right].add(left)

    components: list[dict[str, Any]] = []
    visited: set[str] = set()
    for start in sorted(adjacency):
        if start in visited:
            continue
        pending = [start]
        members: set[str] = set()
        while pending:
            current = pending.pop()
            if current in members:
                continue
            members.add(current)
            pending.extend(adjacency[current] - members)
        visited.update(members)
        ordered = sorted(members)
        component_hash = hashlib.sha256("\n".join(ordered).encode("utf-8")).hexdigest()[:12]
        components.append(
            {
                "component_id": f"computed-{component_hash}",
                "paper_group_ids": ordered,
                "splits": sorted({paper_splits[paper_id] for paper_id in ordered}),
            }
        )

    return {
        "nodes": sorted(known_papers),
        "edges": edges,
        "components": components,
        "split_conflicts": sorted(
            split_conflicts,
            key=lambda item: (
                item.get("kind", ""),
                item.get("from_paper_group_id", ""),
                item.get("paper_group_ids", []),
            ),
        ),
        "unresolved": unresolved,
    }


def _identity_overlaps(
    papers: Sequence[Mapping[str, Any]], legacy_sources: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    selected_keys = [
        (str(paper.get("paper_group_id") or ""), _record_keys(paper)) for paper in papers
    ]
    legacy_keys = [
        (str(source.get("source_id") or source.get("id") or ""), _record_keys(source))
        for source in legacy_sources
    ]
    overlaps = []
    for paper_id, keys in selected_keys:
        for source_id, old_keys in legacy_keys:
            common = keys & old_keys
            if common:
                overlaps.append(
                    {
                        "paper_group_id": paper_id,
                        "historical_source_id": source_id,
                        "matched_key_types": sorted({kind for kind, _value in common}),
                    }
                )
    return sorted(overlaps, key=lambda row: (row["paper_group_id"], row["historical_source_id"]))


def _historical_alias_overlaps(legacy_sources: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    overlaps = []
    indexed = [
        (str(source.get("source_id") or source.get("id") or ""), _record_keys(source))
        for source in legacy_sources
    ]
    for left_index, (left_id, left_keys) in enumerate(indexed):
        for right_id, right_keys in indexed[left_index + 1 :]:
            common = left_keys & right_keys
            if left_id and right_id and left_id != right_id and common:
                overlaps.append(
                    {
                        "left_source_id": left_id,
                        "right_source_id": right_id,
                        "matched_key_types": sorted({kind for kind, _value in common}),
                    }
                )
    return sorted(overlaps, key=lambda row: (row["left_source_id"], row["right_source_id"]))


def _lock_fingerprint(papers: Sequence[Mapping[str, Any]]) -> str:
    tuples = []
    for paper in papers:
        paper_id = str(paper.get("paper_group_id") or "")
        doi = normalize_doi(str(paper.get("doi") or ""))
        source_pdf = paper.get("source_pdf")
        digest = str(source_pdf.get("sha256") or "") if isinstance(source_pdf, Mapping) else ""
        tuples.append("|".join((paper_id, doi, digest)))
    return hashlib.sha256("\n".join(tuples).encode("utf-8")).hexdigest()


def _negative_control() -> dict[str, str]:
    synthetic_splits = {"NEG-DEV": "dev", "NEG-HOLDOUT": "holdout"}
    synthetic_keys = {
        "NEG-DEV": {("doi", "10.9999/negative-control")},
        "NEG-HOLDOUT": {("doi", "10.9999/negative-control-target")},
    }
    graph = _case_and_citation_graph(
        synthetic_splits,
        [],
        [
            {
                "citing_paper_group_id": "NEG-DEV",
                "cited_doi": "10.9999/negative-control-target",
                "evidence_source": "synthetic-negative-control",
            }
        ],
        synthetic_keys,
    )
    observed = "rejected" if graph["split_conflicts"] else "accepted"
    return {
        "fixture": "synthetic_cross_split_citation",
        "expected": "rejected",
        "observed": observed,
    }


def audit_source_catalog(
    papers: Sequence[Mapping[str, Any]],
    legacy_sources: Sequence[Mapping[str, Any]],
    case_sources: Sequence[Mapping[str, Any]],
    citation_records: Sequence[Mapping[str, Any]],
    *,
    metadata_coverage: Mapping[str, Any] | None = None,
    citation_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a deterministic source-only audit. Case inputs must be projected source keys only."""
    paper_splits: dict[str, str] = {}
    paper_keys: dict[str, set[tuple[str, str]]] = {}
    paper_errors: list[dict[str, str]] = []
    source_records = []
    seen_ids: set[str] = set()
    pdf_digest_to_ids: dict[str, list[str]] = defaultdict(list)
    selected_metadata_checked_count = 0
    selected_alias_review_complete_count = 0

    for paper in papers:
        paper_id = str(paper.get("paper_group_id") or "")
        split = str(paper.get("split") or "")
        if not paper_id or paper_id in seen_ids:
            paper_errors.append(
                {"kind": "missing_or_duplicate_paper_id", "paper_group_id": paper_id}
            )
            continue
        seen_ids.add(paper_id)
        if split not in {"dev", "holdout"}:
            paper_errors.append({"kind": "invalid_paper_split", "paper_group_id": paper_id})
        paper_splits[paper_id] = split
        keys = _record_keys(paper)
        if not any(kind == "doi" for kind, _value in keys):
            paper_errors.append({"kind": "missing_doi", "paper_group_id": paper_id})
        if not any(kind == "title" for kind, _value in keys):
            paper_errors.append({"kind": "missing_title", "paper_group_id": paper_id})
        source_pdf = paper.get("source_pdf")
        digest = str(source_pdf.get("sha256") or "") if isinstance(source_pdf, Mapping) else ""
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            paper_errors.append({"kind": "invalid_source_pdf_sha256", "paper_group_id": paper_id})
        else:
            pdf_digest_to_ids[digest.casefold()].append(paper_id)
        paper_keys[paper_id] = keys
        identity_review = paper.get("identity_review")
        identity_review = identity_review if isinstance(identity_review, Mapping) else {}
        if (
            "metadata_checked" in identity_review
            and type(identity_review["metadata_checked"]) is not bool
        ):
            paper_errors.append(
                {"kind": "invalid_paper_metadata_status", "paper_group_id": paper_id}
            )
        if (
            "alias_review_complete" in identity_review
            and type(identity_review["alias_review_complete"]) is not bool
        ):
            paper_errors.append({"kind": "invalid_paper_alias_status", "paper_group_id": paper_id})
        selected_metadata_checked_count += identity_review.get("metadata_checked") is True
        selected_alias_review_complete_count += identity_review.get("alias_review_complete") is True
        source_license = paper.get("source_license")
        annotation_license = paper.get("annotation_license")
        source_records.append(
            {
                "paper_group_id": paper_id,
                "split": split,
                "identity_key_count": len(keys),
                "identifiers": {
                    "doi": paper.get("doi"),
                    "title": paper.get("title"),
                    "persistent_ids": paper.get("persistent_ids") or [],
                    "known_preprint_aliases": paper.get("known_preprint_aliases") or [],
                    "alias_review_status": paper.get("preprint_alias_review") or "not_recorded",
                },
                "identity_review": dict(identity_review),
                "source_license": _license_rights(
                    source_license if isinstance(source_license, Mapping) else {}, annotation=False
                ),
                "annotation_license": _license_rights(
                    annotation_license if isinstance(annotation_license, Mapping) else {},
                    annotation=True,
                ),
            }
        )

    graph = _case_and_citation_graph(paper_splits, case_sources, citation_records, paper_keys)
    overlaps = _identity_overlaps(papers, legacy_sources)
    historical_alias_overlaps = _historical_alias_overlaps(legacy_sources)
    pdf_digest_collisions = [
        {"sha256": digest, "paper_group_ids": sorted(paper_ids)}
        for digest, paper_ids in sorted(pdf_digest_to_ids.items())
        if len(paper_ids) > 1
    ]
    coverage = dict(metadata_coverage or {})
    hard_stop_reasons = list(paper_errors)
    boolean_coverage_fields = ("alias_review_complete", "historical_metadata_complete")
    integer_coverage_fields = (
        "expected_selected_source_count",
        "selected_metadata_checked_count",
        "expected_historical_source_count",
        "historical_metadata_checked_count",
    )
    if any(
        field in coverage and type(coverage[field]) is not bool for field in boolean_coverage_fields
    ) or any(
        field in coverage and type(coverage[field]) is not int for field in integer_coverage_fields
    ):
        hard_stop_reasons.append({"kind": "invalid_metadata_coverage_type"})
    historical_identity_gaps = []
    historical_ids: set[str] = set()
    historical_metadata_checked_count = 0
    historical_alias_review_complete_count = 0
    for source in legacy_sources:
        source_id = str(source.get("source_id") or source.get("id") or "")
        if not source_id or source_id in historical_ids:
            historical_identity_gaps.append(
                {
                    "kind": "missing_or_duplicate_historical_source_id",
                    "source_id": source_id or None,
                }
            )
            continue
        historical_ids.add(source_id)
        if "metadata_checked" in source and type(source["metadata_checked"]) is not bool:
            historical_identity_gaps.append(
                {"kind": "invalid_historical_metadata_status", "source_id": source_id}
            )
        if "alias_review_complete" in source and type(source["alias_review_complete"]) is not bool:
            historical_identity_gaps.append(
                {"kind": "invalid_historical_alias_status", "source_id": source_id}
            )
        historical_metadata_checked_count += source.get("metadata_checked") is True
        historical_alias_review_complete_count += source.get("alias_review_complete") is True
        keys = _record_keys(source)
        missing = [
            field
            for field, kind in (("doi", "doi"), ("title", "title"))
            if not any(k == kind for k, _v in keys)
        ]
        if not any(kind in {"doi", "arxiv", "persistent_id"} for kind, _value in keys):
            missing.append("persistent_id_or_url")
        if missing:
            historical_identity_gaps.append(
                {
                    "kind": "missing_historical_identity_fields",
                    "source_id": source_id,
                    "fields": missing,
                }
            )
    if historical_identity_gaps:
        hard_stop_reasons.append({"kind": "historical_identity_evidence_missing"})
    if overlaps:
        hard_stop_reasons.append({"kind": "selected_source_overlaps_historical_identity"})

    expected_selected_count = coverage.get("expected_selected_source_count")
    expected_historical_count = coverage.get("expected_historical_source_count")
    if type(expected_selected_count) is int and expected_selected_count != len(papers):
        hard_stop_reasons.append({"kind": "selected_source_count_mismatch"})
    if type(expected_historical_count) is int and expected_historical_count != len(legacy_sources):
        hard_stop_reasons.append({"kind": "historical_source_count_mismatch"})
    if (
        coverage.get("alias_review_complete") is True
        and coverage.get("historical_metadata_complete") is True
    ):
        selected_checked = coverage.get("selected_metadata_checked_count")
        historical_checked = coverage.get("historical_metadata_checked_count")
        counts_are_explicit = (
            type(expected_selected_count) is int
            and expected_selected_count > 0
            and type(expected_historical_count) is int
            and expected_historical_count > 0
            and type(selected_checked) is int
            and type(historical_checked) is int
        )
        records_are_complete = (
            counts_are_explicit
            and expected_selected_count == _EVIDENCE_V4_EXPECTED_SELECTED_SOURCES
            and expected_historical_count == _INDUSTRY_V1_EXPECTED_HISTORICAL_SOURCES
            and len(papers) == _EVIDENCE_V4_EXPECTED_SELECTED_SOURCES
            and len(legacy_sources) == _INDUSTRY_V1_EXPECTED_HISTORICAL_SOURCES
            and selected_checked == _EVIDENCE_V4_EXPECTED_SELECTED_SOURCES
            and historical_checked == _INDUSTRY_V1_EXPECTED_HISTORICAL_SOURCES
            and selected_metadata_checked_count == _EVIDENCE_V4_EXPECTED_SELECTED_SOURCES
            and historical_metadata_checked_count == _INDUSTRY_V1_EXPECTED_HISTORICAL_SOURCES
            and selected_alias_review_complete_count == _EVIDENCE_V4_EXPECTED_SELECTED_SOURCES
            and historical_alias_review_complete_count == _INDUSTRY_V1_EXPECTED_HISTORICAL_SOURCES
        )
        if expected_selected_count != _EVIDENCE_V4_EXPECTED_SELECTED_SOURCES:
            hard_stop_reasons.append({"kind": "selected_source_count_mismatch"})
        if expected_historical_count != _INDUSTRY_V1_EXPECTED_HISTORICAL_SOURCES:
            hard_stop_reasons.append({"kind": "historical_source_count_mismatch"})
        if not records_are_complete:
            hard_stop_reasons.append({"kind": "unsubstantiated_complete_metadata_claim"})
    if graph["split_conflicts"]:
        hard_stop_reasons.append({"kind": "cross_split_source_or_citation_edge"})
    if graph["unresolved"]:
        hard_stop_reasons.append({"kind": "unresolved_graph_identity"})

    identity_collisions = []
    key_to_ids: dict[tuple[str, str], set[str]] = defaultdict(set)
    for paper_id, keys in paper_keys.items():
        for key in keys:
            key_to_ids[key].add(paper_id)
    for (kind, _value), ids in key_to_ids.items():
        if len(ids) > 1:
            identity_collisions.append({"kind": kind, "paper_group_ids": sorted(ids)})
    if identity_collisions:
        hard_stop_reasons.append({"kind": "duplicate_selected_source_identity"})
    if pdf_digest_collisions:
        hard_stop_reasons.append({"kind": "duplicate_source_pdf_sha256"})

    if hard_stop_reasons:
        confirmation_status = "rejected"
    elif not (
        coverage.get("alias_review_complete") is True
        and coverage.get("historical_metadata_complete") is True
    ):
        confirmation_status = "exploratory"
    else:
        confirmation_status = "confirmable_within_checked_identifiers"

    return {
        "schema_version": 1,
        "paper_count": len(source_records),
        "historical_source_count": len(legacy_sources),
        "lock_fingerprint": _lock_fingerprint(papers),
        "papers": source_records,
        "historical_identity_overlaps": overlaps,
        "historical_alias_overlaps": historical_alias_overlaps,
        "historical_identity_gaps": historical_identity_gaps,
        "historical_sources": [
            {
                "source_id": source.get("source_id") or source.get("id"),
                "doi": source.get("doi"),
                "title": source.get("title"),
                "url": source.get("url"),
                "crossref_status": source.get("crossref_status") or "not_checked",
                "crossref_title_match": source.get("crossref_title_match"),
                "metadata_checked": source.get("metadata_checked"),
                "alias_review_complete": source.get("alias_review_complete"),
                "relation_targets": source.get("relation_targets") or [],
                "known_preprint_aliases": source.get("known_preprint_aliases") or [],
            }
            for source in legacy_sources
        ],
        "case_source_count_by_split": dict(
            sorted(Counter(str(row.get("split") or "unknown") for row in case_sources).items())
        ),
        "citation_record_count": len(citation_records),
        "coverage_counts": {
            "expected_selected_source_count": expected_selected_count,
            "actual_selected_source_count": len(papers),
            "selected_metadata_checked_count": coverage.get("selected_metadata_checked_count"),
            "expected_historical_source_count": expected_historical_count,
            "actual_historical_source_count": len(legacy_sources),
            "historical_metadata_checked_count": coverage.get("historical_metadata_checked_count"),
        },
        "per_row_evidence_counts": {
            "selected_primary_metadata_checked": selected_metadata_checked_count,
            "selected_alias_review_complete": selected_alias_review_complete_count,
            "historical_primary_metadata_checked": historical_metadata_checked_count,
            "historical_alias_review_complete": historical_alias_review_complete_count,
        },
        "identity_collisions": identity_collisions,
        "pdf_digest_collisions": pdf_digest_collisions,
        "graph": graph,
        "metadata_coverage": coverage,
        "citation_evidence": dict(citation_evidence or {}),
        "confirmation_status": confirmation_status,
        "hard_stop_reasons": hard_stop_reasons,
        "negative_control": _negative_control(),
        "offline_recomputable": True,
        "recompute_command": (
            "PYTHON_DOTENV_DISABLED=1 PYTHONPATH=backend/src:scripts "
            "backend/.venv/bin/python -B eval/source_audit.py --data-dir eval/datasets/evidence-v4 "
            "--legacy-manifest eval/datasets/industry.v1.json "
            "--legacy-metadata-evidence eval/datasets/evidence-v4/history-identity-review.v1.json "
            "--output eval/datasets/evidence-v4/source-audit.v1.json"
        ),
    }


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read JSON {path}: {exc}") from exc


def _load_legacy_sources(path: Path, evidence_path: Path | None) -> list[dict[str, Any]]:
    raw = _read_json(path)
    rows = (
        raw.get("papers") or raw.get("sources") or raw.get("records")
        if isinstance(raw, dict)
        else raw
    )
    if not isinstance(rows, list):
        raise ValueError("historical source manifest must contain a paper list")
    projected = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        projected.append(
            {
                "source_id": row.get("id") or row.get("source_id"),
                "doi": row.get("doi") or row.get("DOI"),
                "title": row.get("title") or row.get("Title"),
                "url": row.get("url") or row.get("URL"),
            }
        )
    if evidence_path is not None:
        evidence = _read_json(evidence_path)
        evidence_rows = evidence.get("records") if isinstance(evidence, Mapping) else None
        by_id = {
            str(row.get("source_id")): row
            for row in evidence_rows or []
            if isinstance(row, Mapping)
        }
        for row in projected:
            record = by_id.get(str(row.get("source_id")))
            if not record:
                continue
            row["crossref_status"] = record.get("crossref_status")
            row["crossref_title_match"] = record.get("crossref_title_match")
            row["metadata_checked"] = record.get("metadata_checked")
            row["alias_review_complete"] = record.get("alias_review_complete")
            row["relation_targets"] = record.get("relation_targets") or []
            row["known_preprint_aliases"] = record.get("known_preprint_aliases") or []
    return projected


def _load_case_sources(data_dir: Path) -> list[dict[str, Any]]:
    result = []
    for split in ("dev", "holdout"):
        path = data_dir / f"{split}.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise ValueError(f"cannot read source IDs from {path}: {exc}") from exc
        for line_number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL at {path}:{line_number}: {exc}") from exc
            if not isinstance(case, Mapping):
                raise ValueError(f"case source row is not an object at {path}:{line_number}")
            result.append(
                {
                    "split": case.get("split"),
                    "paper_group_ids": case.get("paper_group_ids"),
                }
            )
    return result


def main(argv: list[str] | None = None) -> int:
    """Run the offline source-catalog audit and write a JSON detail report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--legacy-manifest", type=Path, required=True)
    parser.add_argument("--legacy-metadata-evidence", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = _read_json(args.data_dir / "papers.json")
        if not isinstance(manifest, Mapping):
            raise ValueError("evidence-v4 papers.json must be an object")
        papers = manifest.get("papers")
        if not isinstance(papers, list):
            raise ValueError("evidence-v4 papers.json has no papers list")
        case_sources = _load_case_sources(args.data_dir)
        legacy_sources = _load_legacy_sources(args.legacy_manifest, args.legacy_metadata_evidence)
        citations = manifest.get("batch_citation_records") or []
        coverage = manifest.get("source_audit_coverage") or {}
        citation_evidence = manifest.get("citation_review") or {}
        if (
            not isinstance(citations, list)
            or not isinstance(coverage, Mapping)
            or not isinstance(citation_evidence, Mapping)
        ):
            raise ValueError("source citation records or coverage metadata has an invalid shape")
        report = audit_source_catalog(
            papers,
            legacy_sources,
            case_sources,
            citations,
            metadata_coverage=coverage,
            citation_evidence=citation_evidence,
        )
    except ValueError as exc:
        print(
            json.dumps({"status": "invalid", "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1

    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(
        json.dumps(
            {
                "status": report["confirmation_status"],
                "paper_count": report["paper_count"],
                "edge_count": len(report["graph"]["edges"]),
                "output": str(args.output) if args.output else None,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 1 if report["confirmation_status"] == "rejected" else 0


if __name__ == "__main__":
    raise SystemExit(main())
