"""Offline adapter for the real, pure procedure and preference prompt mechanisms.

This module accepts a frozen, already project-scoped product snapshot. It does
not read a database, perform research actions, or claim model/user outcomes.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Literal

from quill_agent.agent import agreements, governance, procedure_review, procedures

Arm = Literal["A", "B", "C"]
ARMS: tuple[Arm, ...] = ("A", "B", "C")


@dataclass(frozen=True, slots=True)
class ProductSignal:
    """A project-scoped product observation paired with its validated source."""

    project_id: str
    observation: procedure_review.Observation
    source: procedure_review.Source | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Inputs captured at one product version, before any holdout scoring."""

    case_id: str
    project_id: str
    cutoff: int
    question: str
    file_id: str | None
    session_memory_enabled: bool
    agreements: agreements.View
    signals: tuple[ProductSignal, ...]
    approvals: Mapping[str, procedure_review.Consent]
    session_epoch: int = 0


@dataclass(frozen=True, slots=True)
class PreparedArms:
    """Rendered product memory additions plus anonymous input identity data."""

    case_id: str
    memory_text: Mapping[Arm, str]
    step_codes: Mapping[Arm, tuple[str, ...]]
    preference_keys: Mapping[Arm, tuple[str, ...]]
    step_source_counts: Mapping[str, int]
    step_source_sha256: Mapping[str, str]
    rejected_source_count: int
    approval_mismatch_count: int
    excluded_project_count: int
    excluded_future_count: int
    budget_signature: tuple[int, int, int]
    input_sha256: str
    arm_sha256: Mapping[Arm, str]


def _source_matches(signal: ProductSignal) -> bool:
    observation, source = signal.observation, signal.source
    if source is None:
        return False
    return (
        observation.message_id == source.message_id
        and observation.signal == source.signal
        and observation.at >= 0
    )


def preference_key_code(key: str) -> str | None:
    """Expose only the product's fixed preference vocabulary in score artifacts."""
    return key if key in agreements.VALUES else None


def _visible_signals(
    snapshot: Snapshot,
) -> tuple[tuple[ProductSignal, ...], int, int, int]:
    """Keep the inclusive frozen prefix and reject mismatched source pairs."""
    if snapshot.cutoff < 0:
        raise ValueError("cutoff must be non-negative")
    if len(snapshot.signals) > procedures.MAX_SOURCES:
        raise ValueError("snapshot exceeds the product's five-source ledger")
    seen: set[str] = set()
    visible: list[ProductSignal] = []
    rejected = 0
    excluded_project = 0
    excluded_future = 0
    for signal in snapshot.signals:
        observation = signal.observation
        if signal.project_id != snapshot.project_id:
            excluded_project += 1
            continue
        if observation.at > snapshot.cutoff:
            excluded_future += 1
            continue
        if observation.message_id in seen:
            raise ValueError("source ids must be unique in the frozen snapshot")
        seen.add(observation.message_id)
        if not _source_matches(signal):
            rejected += 1
        visible.append(signal)
    visible.sort(
        key=lambda row: (row.observation.at, row.observation.message_id), reverse=True
    )
    return tuple(visible), rejected, excluded_project, excluded_future


def _review_items(
    snapshot: Snapshot, signals: Sequence[ProductSignal]
) -> tuple[tuple[procedure_review.Item, ...], dict[str, int], dict[str, str], int]:
    by_behavior: dict[str, list[ProductSignal]] = defaultdict(list)
    for signal in signals:
        by_behavior[signal.observation.behavior].append(signal)

    ledger = procedure_review.Ledger(
        generation="memory57-snapshot",
        signals=[
            procedure_review.Observation(
                at=row.observation.at,
                message_id=row.observation.message_id,
                signal=row.observation.signal,
                behavior=row.observation.behavior,
            )
            for row in signals
        ],
        decisions=dict(snapshot.approvals),
    )
    project = SimpleNamespace(
        id=snapshot.project_id,
        # procedure_review._item passes project.memory_version + 1 to derive.
        memory_version=snapshot.cutoff,
    )
    items: list[procedure_review.Item] = []
    step_source_counts: dict[str, int] = {}
    step_source_hashes: dict[str, str] = {}
    approval_mismatches = 0
    for behavior, group in by_behavior.items():
        if behavior not in procedures.ACTIONS:
            raise ValueError("snapshot contains an unknown product behavior")
        sources = [
            row.source for row in group if row.source is not None and _source_matches(row)
        ]
        item = procedure_review._item(project, behavior, ledger, sources)
        if item.status in ("pending", "approved", "rejected", "revoked"):
            step_source_counts[behavior] = len(item.sources)
            step_source_hashes[behavior] = hashlib.sha256(
                "\n".join(sorted(source.message_id for source in item.sources)).encode("utf-8")
            ).hexdigest()
            decision = snapshot.approvals.get(behavior)
            if decision is not None and item.status == "pending":
                approval_mismatches += 1
        items.append(item)
    return tuple(items), step_source_counts, step_source_hashes, approval_mismatches


def _fingerprint(
    snapshot: Snapshot,
    visible: Sequence[ProductSignal],
    *,
    rejected_source_count: int,
    excluded_project_count: int,
    excluded_future_count: int,
) -> str:
    payload = {
        "case_id": snapshot.case_id,
        "project_id": snapshot.project_id,
        "cutoff": snapshot.cutoff,
        "question": snapshot.question,
        "file_id": snapshot.file_id,
        "session_memory_enabled": snapshot.session_memory_enabled,
        "session_epoch": snapshot.session_epoch,
        "agreement_view": snapshot.agreements.model_dump(mode="json"),
        "signals": [
            {
                "project_id": row.project_id,
                "observation": row.observation.model_dump(mode="json"),
                "source": row.source.model_dump(mode="json") if row.source else None,
            }
            for row in visible
        ],
        "approvals": {
            behavior: decision.model_dump(mode="json")
            for behavior, decision in sorted(snapshot.approvals.items())
        },
        "boundary_counts": {
            "rejected_source_count": rejected_source_count,
            "excluded_project_count": excluded_project_count,
            "excluded_future_count": excluded_future_count,
        },
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def prepare_arms(snapshot: Snapshot) -> PreparedArms:
    """Build A/B/C through product prompt mechanisms, with equal input budgets.

    C calls the product review item builder (which calls procedures.derive),
    validates the product consent stamp, and calls the applicability filter.
    This function only prepares prompt additions; it never generates or grades
    a model answer.
    """
    visible, rejected, excluded_project, excluded_future = _visible_signals(snapshot)
    active = snapshot.agreements.active and snapshot.session_memory_enabled
    accepted: tuple[agreements.Item, ...] = ()
    if active:
        request = governance.declaration(snapshot.question)
        accepted = tuple(
            item
            for item in snapshot.agreements.items
            if item.status == "confirmed" and (not request or item.key != request.key)
        )

    checklist = ""
    step_codes: tuple[str, ...] = ()
    source_counts: dict[str, int] = {}
    source_hashes: dict[str, str] = {}
    approval_mismatches = 0
    if active:
        items, source_counts, source_hashes, approval_mismatches = _review_items(
            snapshot, visible
        )
        product_view = procedure_review.View(
            version=snapshot.agreements.version,
            enabled=True,
            items=list(items),
        )
        checklist = procedure_review.checklist(
            product_view, snapshot.question, snapshot.file_id
        )
        if checklist:
            step_codes = tuple(
                item.action
                for item in items
                if item.status == "approved" and item.label in checklist
            )

    policies = {
        "A": governance.Policy(False, snapshot.agreements.version, snapshot.session_epoch),
        "B": governance.Policy(
            active,
            snapshot.agreements.version,
            snapshot.session_epoch,
            accepted=accepted,
        ),
        "C": governance.Policy(
            active,
            snapshot.agreements.version,
            snapshot.session_epoch,
            accepted=accepted,
            checklist=checklist,
        ),
    }
    memory_text = {arm: policies[arm].brief("") for arm in ARMS}
    step_codes_by_arm: Mapping[Arm, tuple[str, ...]] = {
        "A": (),
        "B": (),
        "C": step_codes,
    }
    arm_hashes = {
        arm: hashlib.sha256(memory_text[arm].encode("utf-8")).hexdigest()
        for arm in ARMS
    }
    preference_keys = tuple(
        code for item in accepted if (code := preference_key_code(item.key)) is not None
    )
    return PreparedArms(
        case_id=snapshot.case_id,
        memory_text=memory_text,
        step_codes=step_codes_by_arm,
        preference_keys={
            "A": (),
            "B": preference_keys,
            "C": preference_keys,
        },
        step_source_counts=source_counts,
        step_source_sha256=source_hashes,
        rejected_source_count=rejected,
        approval_mismatch_count=approval_mismatches,
        excluded_project_count=excluded_project,
        excluded_future_count=excluded_future,
        budget_signature=(procedures.MAX_SOURCES, procedures.MAX_SOURCES, procedures.MAX_SOURCES),
        input_sha256=_fingerprint(
            snapshot,
            visible,
            rejected_source_count=rejected,
            excluded_project_count=excluded_project,
            excluded_future_count=excluded_future,
        ),
        arm_sha256=arm_hashes,
    )
