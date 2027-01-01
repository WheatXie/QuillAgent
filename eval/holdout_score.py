"""Deterministic scorer for the separately registered Luna synthetic holdout."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent
_DATASET_PATH = _ROOT / "datasets" / "luna-holdout.v1.json"
_REGISTRATION_PATH = _ROOT / "registrations" / "luna-holdout.v1.json"
_EVIDENCE_MARKER = re.compile(r"\[\s*(E[1-9][0-9]{0,5})\s*\]", re.IGNORECASE)


def _load(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError(f"invalid evaluation file: {path.name}")
    return value


def _sentences(answer: str) -> list[str]:
    # Move trailing markers just before punctuation internally so each stays
    # attached to the sentence it follows, then split adjacent claims.
    answer = re.sub(
        r"([。！？!?;；.])\s*((?:\s*\[E[1-9][0-9]{0,5}\])+)",
        lambda match: match.group(2).strip() + match.group(1),
        answer,
    )
    parts = re.split(r"(?<=[。！？!?;；])\s*|(?<=\.)\s+|(?<=\|)\s*|\n+", answer)
    return [part.strip() for part in parts if part.strip()]


def _reference_index(refs: list[dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], bool]:
    by_evidence_id: dict[str, list[dict[str, Any]]] = {}
    integrity = True
    seen: set[tuple[Any, ...]] = set()
    for ref in refs:
        if not isinstance(ref, dict):
            integrity = False
            continue
        ids = ref.get("evidence_ids", [])
        if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
            integrity = False
            continue
        for evidence_id in ids:
            if not re.fullmatch(r"E[1-9][0-9]{0,5}", evidence_id):
                integrity = False
                continue
            by_evidence_id.setdefault(evidence_id, []).append(ref)
        key = (
            ref.get("kind"),
            ref.get("file_id"),
            ref.get("page"),
            ref.get("block_id"),
            tuple(ids),
        )
        if key in seen:
            # Duplicate refs are harmless; keep only one copy for checking.
            continue
        seen.add(key)
    return by_evidence_id, integrity


def score(task_id: str, answer: str, refs: list[dict], *, insufficient: bool) -> dict:
    """Return objective rubric flags without returning any registered answer text."""
    dataset = _load(_DATASET_PATH)
    registration = _load(_REGISTRATION_PATH)
    task_map = {task.get("id"): task for task in dataset.get("tasks", [])}
    task = task_map.get(task_id)
    rubric = registration.get("tasks", {}).get(task_id)
    if task is None or rubric is None:
        raise KeyError(f"unknown Luna evaluation task: {task_id}")
    if (
        not isinstance(answer, str)
        or not isinstance(refs, list)
        or not isinstance(insufficient, bool)
    ):
        raise TypeError("answer, refs, and insufficient do not match the score interface")

    visible_docs = set(task.get("doc_ids", []))
    document_pages = {doc["id"]: len(doc.get("pages", [])) for doc in dataset.get("documents", [])}
    by_id, integrity = _reference_index(refs)
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        kind = ref.get("kind")
        file_id = ref.get("file_id")
        page = ref.get("page")
        if (
            kind not in {"evidence", "file"}
            or file_id not in visible_docs
            or (
                kind == "evidence"
                and (
                    ref.get("locatable") is not True
                    or not isinstance(page, int)
                    or isinstance(page, bool)
                    or not 1 <= page <= document_pages.get(file_id, 0)
                )
            )
        ):
            integrity = False

    want_insufficient = rubric.get("insufficient", False) is True
    refusal_ok = insufficient is want_insufficient
    answer_correct = True
    positions_ok = True
    units_ok = True
    claim_count = 0

    if want_insufficient:
        refusal_pattern = rubric.get("refusal_pattern", "")
        forbidden_pattern = rubric.get("forbidden_answer_pattern", "")
        refusal_ok = (
            insufficient is True
            and re.search(refusal_pattern, answer, re.IGNORECASE) is not None
            and re.search(forbidden_pattern, answer, re.IGNORECASE) is None
            and len(refs) == 0
        )
        answer_correct = refusal_ok
        positions_ok = len(refs) == 0
    else:
        if insufficient:
            answer_correct = False
        answer_pattern = rubric.get("answer_pattern")
        if answer_pattern and re.search(answer_pattern, answer, re.IGNORECASE | re.DOTALL) is None:
            answer_correct = False
        if any(
            re.search(pattern, answer, re.IGNORECASE | re.DOTALL)
            for pattern in rubric.get("forbidden_answer_patterns", [])
        ):
            answer_correct = False
        sentences = _sentences(answer)
        cited_ids = {
            marker.upper()
            for sentence in sentences
            for marker in _EVIDENCE_MARKER.findall(sentence)
        }
        if not cited_ids.issubset(by_id):
            integrity = False
        for required in rubric.get("required_claims", []):
            claim_count += 1
            pattern = required["pattern"]
            matched_sentences = [
                s for s in sentences if re.search(pattern, s, re.IGNORECASE | re.DOTALL)
            ]
            if not matched_sentences:
                answer_correct = False
                positions_ok = False
                continue
            allowed_groups = [
                {(item[0], page) for page in item[1:]} for item in required["positions"]
            ]
            claim_has_citation = False
            for sentence in matched_sentences:
                markers = _EVIDENCE_MARKER.findall(sentence)
                supported_positions = set()
                for marker in markers:
                    for ref in by_id.get(marker.upper(), []):
                        if (
                            ref.get("kind") == "evidence"
                            and ref.get("locatable") is True
                        ):
                            supported_positions.add((ref.get("file_id"), ref.get("page")))
                if any(group <= supported_positions for group in allowed_groups):
                    claim_has_citation = True
                    break
            if not claim_has_citation:
                positions_ok = False
        units_ok = all(re.search(pattern, answer, re.IGNORECASE) for pattern in rubric.get("units", []))
        units_ok = units_ok and all(
            any(re.search(pattern, answer, re.IGNORECASE) for pattern in group)
            for group in rubric.get("unit_groups", [])
        )
        refusal_ok = insufficient is False
        if not integrity:
            positions_ok = False

    if not integrity:
        positions_ok = False
    passed = answer_correct and positions_ok and units_ok and refusal_ok
    reasons = []
    if not answer_correct:
        reasons.append("required_answer_claim_missing_or_incorrect")
    if not positions_ok:
        reasons.append("claim_citation_missing_or_wrong_location")
    if not units_ok:
        reasons.append("required_value_or_unit_missing")
    if not refusal_ok:
        reasons.append("refusal_state_or_refusal_evidence_incorrect")
    review_reasons = []
    if want_insufficient and insufficient and not refusal_ok:
        review_reasons.append("natural_refusal_language_may_need_human_review")
    return {
        "passed": passed,
        "reason": "passed" if passed else ";".join(reasons),
        "answer_correct": answer_correct,
        "evidence_positions": positions_ok,
        "numeric_units": units_ok,
        "refusal": refusal_ok,
        "required_claim_count": claim_count,
        "manual_review": {
            "status": "not_performed",
            "score": None,
            "boundaries": ["unregistered_extra_prose_not_assessed"],
            "reasons": review_reasons,
        },
    }
