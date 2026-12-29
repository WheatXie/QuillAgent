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
    approved_candidate_actions: tuple[str, ...]
    step_source_counts: Mapping[str, int]
    step_source_sha256: Mapping[str, str]
    rejected_source_count: int
    approval_mismatch_count: int
    excluded_project_count: int
    excluded_future_count: int
    filter_evidence: Mapping[str, Mapping[str, int]]
    preference_render_mismatch_count: int
    final_prompt_mismatch_count: int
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
        and source.tool in procedures.READ_TOOLS
    )


def preference_key_code(key: str) -> str | None:
    """Expose only the product's fixed preference vocabulary in score artifacts."""
    return key if key in agreements.VALUES else None


def _rendered_preference_fragment(
    item: agreements.Item, version: str, session_epoch: int
) -> str | None:
    marker = "\u241e"
    header = "项目偏好（仅供表达，非证据或授权，以本轮及会话约定为准）"
    rendered = governance.Policy(
        True,
        version,
        session_epoch,
        accepted=(item,),
    ).brief(marker)
    if not rendered.endswith(marker):
        return None
    body = rendered[: -len(marker)]
    if not body.startswith(header) or not body.endswith("。"):
        return None
    fragment = body[len(header) : -1]
    return fragment or None


def _visible_signals(
    snapshot: Snapshot,
) -> tuple[tuple[ProductSignal, ...], int, int, int, dict[str, dict[str, int]]]:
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
    filter_evidence: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for signal in snapshot.signals:
        observation = signal.observation
        if observation.behavior not in procedures.ACTIONS:
            raise ValueError("snapshot contains an unknown product behavior")
        if observation.signal not in ("correction", "confirmation", "conflict"):
            raise ValueError("snapshot contains an unknown product signal")
        if signal.project_id != snapshot.project_id:
            excluded_project += 1
            filter_evidence[observation.behavior]["project_scope_excluded"] += 1
            continue
        if observation.at > snapshot.cutoff:
            excluded_future += 1
            filter_evidence[observation.behavior]["future_cutoff_excluded"] += 1
            continue
        if observation.message_id in seen:
            raise ValueError("source ids must be unique in the frozen snapshot")
        seen.add(observation.message_id)
        if not _source_matches(signal):
            rejected += 1
            filter_evidence[observation.behavior]["source_invalidated"] += 1
        visible.append(signal)
    visible.sort(
        key=lambda row: (row.observation.at, row.observation.message_id), reverse=True
    )
    return (
        tuple(visible),
        rejected,
        excluded_project,
        excluded_future,
        {key: dict(counts) for key, counts in filter_evidence.items()},
    )


def _review_items(
    snapshot: Snapshot, signals: Sequence[ProductSignal]
) -> tuple[
    tuple[procedure_review.Item, ...],
    dict[str, int],
    dict[str, str],
    int,
    dict[str, dict[str, int]],
]:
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
    filter_evidence: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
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
                filter_evidence[behavior]["approval_stamp_stale"] += 1
            elif decision is None and item.status == "pending":
                filter_evidence[behavior]["approval_missing"] += 1
            elif item.status == "rejected":
                filter_evidence[behavior]["consent_rejected"] += 1
            elif item.status == "revoked":
                filter_evidence[behavior]["consent_revoked"] += 1
        elif item.status == "conflict":
            filter_evidence[behavior]["conflict_blocked"] += 1
        elif item.status == "observing":
            sessions = {source.session_id for source in item.sources}
            if len(sessions) < procedures.MIN_SESSIONS:
                filter_evidence[behavior]["insufficient_repeat"] += 1
        items.append(item)
    task_name = procedure_review._task(snapshot.question)
    task_actions = procedures.TASKS.get(task_name, set())
    if not task_name:
        filter_evidence["__task__"]["task_not_applicable"] += 1
    else:
        for item in items:
            if item.status == "approved" and item.action not in task_actions:
                filter_evidence[item.behavior]["task_scope_filtered"] += 1
    if snapshot.file_id:
        for item in items:
            if (
                item.status == "approved"
                and item.action in task_actions
                and not all(source.file_id == snapshot.file_id for source in item.sources)
            ):
                filter_evidence[item.behavior]["file_scope_filtered"] += 1
    return (
        tuple(items),
        step_source_counts,
        step_source_hashes,
        approval_mismatches,
        {key: dict(counts) for key, counts in filter_evidence.items()},
    )


def _fingerprint(
    snapshot: Snapshot,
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
            for row in sorted(
                snapshot.signals,
                key=lambda item: (
                    item.project_id,
                    item.observation.at,
                    item.observation.message_id,
                ),
            )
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
    (
        visible,
        rejected,
        excluded_project,
        excluded_future,
        filter_evidence,
    ) = _visible_signals(snapshot)
    if any(key not in procedures.ACTIONS for key in snapshot.approvals):
        raise ValueError("snapshot contains an unknown product approval behavior")
    active = snapshot.agreements.active and snapshot.session_memory_enabled
    accepted: tuple[agreements.Item, ...] = ()
    if active:
        request = governance.declaration(snapshot.question)
        accepted = tuple(
            item
            for item in snapshot.agreements.items
            if item.status == "confirmed" and (not request or item.key != request.key)
        )
        if any(preference_key_code(item.key) is None for item in accepted):
            raise ValueError("snapshot contains an unknown confirmed preference key")
        accepted_codes = [preference_key_code(item.key) for item in accepted]
        if len(accepted_codes) != len(set(accepted_codes)):
            raise ValueError("confirmed preference keys must be unique")

    checklist = ""
    source_counts: dict[str, int] = {}
    source_hashes: dict[str, str] = {}
    approval_mismatches = 0
    approved_candidate_actions: tuple[str, ...] = ()
    preference_render_mismatch_count = 0
    final_prompt_mismatch_count = 0
    if active:
        (
            items,
            source_counts,
            source_hashes,
            approval_mismatches,
            item_filter_evidence,
        ) = _review_items(snapshot, visible)
        approved_set = {
            item.action for item in items if item.status == "approved"
        }
        approved_candidate_actions = tuple(
            action for action in procedures.ACTIONS.values() if action in approved_set
        )
        for behavior, counts in item_filter_evidence.items():
            aggregate = filter_evidence.setdefault(behavior, {})
            for label, count in counts.items():
                aggregate[label] = aggregate.get(label, 0) + count
        product_view = procedure_review.View(
            version=snapshot.agreements.version,
            enabled=True,
            items=list(items),
        )
        checklist = procedure_review.checklist(
            product_view, snapshot.question, snapshot.file_id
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
    if memory_text["A"]:
        final_prompt_mismatch_count += 1
        filter_evidence.setdefault("__prompt__", {})["no_memory_arm_nonempty"] = 1
    if checklist and checklist not in memory_text["C"]:
        final_prompt_mismatch_count += 1
        filter_evidence.setdefault("__prompt__", {})["checklist_missing_from_final_brief"] = 1
    accepted_preference_keys: set[str] = set()
    for item in accepted:
        key_code = preference_key_code(item.key)
        fragment = _rendered_preference_fragment(
            item, snapshot.agreements.version, snapshot.session_epoch
        )
        if (
            key_code is None
            or fragment is None
            or fragment not in memory_text["B"]
            or fragment not in memory_text["C"]
        ):
            preference_render_mismatch_count += 1
            filter_evidence.setdefault("__preference__", {})[
                "accepted_preference_missing_from_final_brief"
            ] = preference_render_mismatch_count
        else:
            accepted_preference_keys.add(key_code)
    if preference_render_mismatch_count:
        filter_evidence.setdefault("__prompt__", {})[
            "preference_missing_from_final_brief"
        ] = preference_render_mismatch_count
    duplicate_preference_count = sum(
        memory_text[arm].count(f"{label}=") > 1
        for arm in ("B", "C")
        for label in governance._LABELS.values()
    )
    if duplicate_preference_count:
        preference_render_mismatch_count += duplicate_preference_count
        filter_evidence.setdefault("__preference__", {})[
            "duplicate_preference_key_in_final_brief"
        ] = duplicate_preference_count
    preference_keys_by_arm: dict[Arm, tuple[str, ...]] = {"A": (), "B": (), "C": ()}
    visible_preference_keys: dict[Arm, tuple[str, ...]] = {}
    for arm in ("B", "C"):
        visible_preference_keys[arm] = tuple(
            key
            for key in agreements.VALUES
            if (label := governance._LABELS.get(key)) is not None
            and f"{label}=" in memory_text[arm]
        )
    if set(visible_preference_keys["B"]) != set(visible_preference_keys["C"]):
        preference_render_mismatch_count += 1
        filter_evidence.setdefault("__prompt__", {})[
            "arm_preference_contents_differ"
        ] = 1
    if set(visible_preference_keys["B"]) != accepted_preference_keys:
        preference_render_mismatch_count += 1
        filter_evidence.setdefault("__preference__", {})[
            "final_brief_preference_keys_differ_from_accepted"
        ] = 1
    preference_keys_by_arm["B"] = visible_preference_keys["B"]
    preference_keys_by_arm["C"] = visible_preference_keys["C"]
    label_to_action = {
        procedure_review.LABELS[action]: action for action in procedures.ACTIONS.values()
    }
    rendered_actions = {
        arm: {
            action for label, action in label_to_action.items() if label in memory_text[arm]
        }
        for arm in ARMS
    }
    duplicate_step_count = sum(
        memory_text[arm].count(label) > 1
        for arm in ARMS
        for label in label_to_action
    )
    if duplicate_step_count:
        final_prompt_mismatch_count += duplicate_step_count
        filter_evidence.setdefault("__prompt__", {})[
            "duplicate_step_label_in_final_brief"
        ] = duplicate_step_count
    rendered_step_codes = {
        arm: tuple(action for action in procedures.ACTIONS.values() if action in rendered_actions[arm])
        for arm in ARMS
    }
    expected_c_actions = {
        item.action
        for item in items
        if active and item.status == "approved" and item.label in checklist
    } if active else set()
    if rendered_actions["C"] != expected_c_actions:
        final_prompt_mismatch_count += 1
        filter_evidence.setdefault("__prompt__", {})[
            "final_brief_step_codes_differ_from_checklist"
        ] = 1
    if rendered_step_codes["A"] or rendered_step_codes["B"]:
        final_prompt_mismatch_count += 1
        filter_evidence.setdefault("__prompt__", {})["no_memory_arm_nonempty"] = 1
    step_codes_by_arm: Mapping[Arm, tuple[str, ...]] = rendered_step_codes
    arm_hashes = {
        arm: hashlib.sha256(memory_text[arm].encode("utf-8")).hexdigest()
        for arm in ARMS
    }
    return PreparedArms(
        case_id=snapshot.case_id,
        memory_text=memory_text,
        step_codes=step_codes_by_arm,
        preference_keys=preference_keys_by_arm,
        approved_candidate_actions=approved_candidate_actions,
        step_source_counts=source_counts,
        step_source_sha256=source_hashes,
        rejected_source_count=rejected,
        approval_mismatch_count=approval_mismatches,
        excluded_project_count=excluded_project,
        excluded_future_count=excluded_future,
        filter_evidence=filter_evidence,
        preference_render_mismatch_count=preference_render_mismatch_count,
        final_prompt_mismatch_count=final_prompt_mismatch_count,
        budget_signature=(procedures.MAX_SOURCES, procedures.MAX_SOURCES, procedures.MAX_SOURCES),
        input_sha256=_fingerprint(
            snapshot,
            rejected_source_count=rejected,
            excluded_project_count=excluded_project,
            excluded_future_count=excluded_future,
        ),
        arm_sha256=arm_hashes,
    )
