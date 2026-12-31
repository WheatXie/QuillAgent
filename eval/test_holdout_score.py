"""Boundary and registration checks for the independent Luna holdout scorer."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

from eval.holdout_score import score

_EVAL = Path(__file__).resolve().parent


def test_public_dataset_has_disjoint_dev_and_holdout_corpora() -> None:
    """Keep dev materials and holdout materials in separate document sets."""
    dataset = json.loads((_EVAL / "datasets/luna-holdout.v1.json").read_text(encoding="utf-8"))
    tasks = dataset["tasks"]
    holdout = [task for task in tasks if task["split"] == "holdout"]
    dev = [task for task in tasks if task["split"] == "dev"]
    assert len(holdout) == 12
    assert len(dev) == 2
    assert {doc_id for task in holdout for doc_id in task["doc_ids"]}.isdisjoint(
        {doc_id for task in dev for doc_id in task["doc_ids"]}
    )
    assert all(len(page) <= 400 for doc in dataset["documents"] for page in doc["pages"])


def test_registered_topic_groups_are_independent_and_cover_every_holdout() -> None:
    """Ensure each holdout item belongs to exactly one independent topic group."""
    registration = json.loads(
        (_EVAL / "registrations/luna-holdout.v1.json").read_text(encoding="utf-8")
    )
    groups = registration["independent_topic_groups"]
    assert len(groups) >= 4
    grouped = [task_id for group in groups for task_id in group["task_ids"]]
    assert len(grouped) == len(set(grouped)) == 12
    assert set(grouped) == set(registration["split_protocol"]["holdout_tasks"])


def test_registration_task_splits_and_content_digests_match_public_material() -> None:
    """Tie the pre-registration task split and file digests to the visible corpus."""
    dataset = json.loads((_EVAL / "datasets/luna-holdout.v1.json").read_text(encoding="utf-8"))
    registration = json.loads(
        (_EVAL / "registrations/luna-holdout.v1.json").read_text(encoding="utf-8")
    )
    digests = {}
    for document in dataset["documents"]:
        canonical_pages = [
            " ".join(unicodedata.normalize("NFKC", page).lower().split())
            for page in document["pages"]
        ]
        digests[document["id"]] = hashlib.sha256("\n".join(canonical_pages).encode()).hexdigest()
    assert digests == registration["duplicate_audit"]["full_document_sha256"]
    assert {task["id"] for task in dataset["tasks"] if task["split"] == "holdout"} == set(
        registration["split_protocol"]["holdout_tasks"]
    )
    assert {task["id"] for task in dataset["tasks"] if task["split"] == "dev"} == set(
        registration["split_protocol"]["dev_tasks"]
    )
    for rubric in registration["tasks"].values():
        for claim in rubric.get("required_claims", []):
            re.compile(claim["pattern"])


def test_unlocatable_ref_cannot_support_a_claim() -> None:
    """Reject a citation that the graph marks as unlocatable."""
    result = score(
        "H01",
        "一个无根据的断言 [E1]。",
        [
            {
                "kind": "evidence",
                "file_id": "R7",
                "page": 1,
                "locatable": False,
                "evidence_ids": ["E1"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False
    assert result["reason"]


def test_missing_marker_reference_is_not_accepted_as_a_citation() -> None:
    """Require each local answer marker to resolve to a real final ref."""
    result = score(
        "H01",
        "无关内容 [E1]。",
        [
            {
                "kind": "evidence",
                "file_id": "S1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E2"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_unanswerable_item_requires_an_explicit_refusal_and_no_refs() -> None:
    """Reject an empty answer even when the graph sets its insufficient flag."""
    result = score("H11", "", [], insufficient=True)

    assert result["passed"] is False
    assert result["refusal"] is False


def test_references_to_documents_outside_the_visible_corpus_are_invalid() -> None:
    """Prevent citation refs from silently reaching outside a task's visible files."""
    result = score(
        "D01",
        "Unrelated response [E1].",
        [
            {
                "kind": "evidence",
                "file_id": "S1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E1"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False


def test_extra_legal_visible_reference_does_not_invalidate_a_supported_claim() -> None:
    """Allow an unused valid ref while keeping the cited claim tied to its source."""
    result = score(
        "D01",
        "North Loop adult fare was 2.40 credits, with service every 20 minutes [E1].",
        [
            {
                "kind": "evidence",
                "file_id": "T1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E1"],
            },
            {
                "kind": "evidence",
                "file_id": "T2",
                "page": 2,
                "locatable": True,
                "evidence_ids": ["E2"],
            },
        ],
        insufficient=False,
    )

    assert result["passed"] is True


def test_file_level_ref_cannot_support_a_precise_page_claim() -> None:
    """Require an evidence-level ref rather than a file-only source pointer."""
    result = score(
        "D01",
        "North Loop adult fare was 2.40 credits, with service every 20 minutes [E1].",
        [
            {
                "kind": "file",
                "file_id": "T1",
                "page": 1,
                "locatable": True,
                "evidence_ids": ["E1"],
            }
        ],
        insufficient=False,
    )

    assert result["passed"] is False
    assert result["evidence_positions"] is False
