"""Prepare a fresh product-snapshot pack; this command never reads gold labels."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eval.memory57_adapter import PreparedArms, ProductSignal, Snapshot, prepare_arms
from eval.memory57_protocol import EXPECTED_HOLDOUTS, freeze_prompt_manifest

from quill_agent.agent import agreements, procedure_review

INPUT_SCHEMA = "quill.memory57.fresh-input.v1"
PREPARED_SCHEMA = "quill.memory57.prepared-contexts.v2"


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be an object")
    return value


def _observation(value: object) -> procedure_review.Observation:
    row = _mapping(value, "observation")
    if set(row) != {"at", "message_id", "signal", "behavior"}:
        raise ValueError("observation fields do not match the product schema")
    return procedure_review.Observation.model_validate(row, strict=True)


def _snapshot(value: object) -> Snapshot:
    row = _mapping(value, "case")
    expected = {
        "case_id",
        "project_id",
        "cutoff",
        "question",
        "file_id",
        "session_memory_enabled",
        "session_epoch",
        "agreements",
        "signals",
        "approvals",
    }
    if set(row) != expected:
        raise ValueError("case fields do not match the frozen input schema")
    for key in ("case_id", "project_id", "question"):
        if not isinstance(row[key], str):
            raise ValueError(f"{key} must be a string")
    if not isinstance(row["cutoff"], int) or isinstance(row["cutoff"], bool):
        raise ValueError("cutoff must be an integer")
    if not isinstance(row["session_memory_enabled"], bool):
        raise ValueError("session_memory_enabled must be a boolean")
    if not isinstance(row["session_epoch"], int) or isinstance(row["session_epoch"], bool):
        raise ValueError("session_epoch must be an integer")
    if row["file_id"] is not None and not isinstance(row["file_id"], str):
        raise ValueError("file_id must be a string or null")
    raw_signals = row["signals"]
    if not isinstance(raw_signals, list):
        raise ValueError("signals must be a list")
    signals: list[ProductSignal] = []
    for raw_signal in raw_signals:
        signal = _mapping(raw_signal, "signal")
        if set(signal) != {"project_id", "observation", "source"}:
            raise ValueError("signal must contain only project scope, product observation, and source")
        if not isinstance(signal["project_id"], str):
            raise ValueError("signal project_id must be a string")
        signals.append(
            ProductSignal(
                project_id=signal["project_id"],
                observation=_observation(signal["observation"]),
                source=(
                    procedure_review.Source.model_validate(signal["source"], strict=True)
                    if signal["source"] is not None
                    else None
                ),
            )
        )
    raw_approvals = _mapping(row["approvals"], "approvals")
    approvals = {
        key: procedure_review.Consent.model_validate(value, strict=True)
        for key, value in raw_approvals.items()
        if isinstance(key, str)
    }
    if len(approvals) != len(raw_approvals):
        raise ValueError("approval keys must be behavior names")
    return Snapshot(
        case_id=row["case_id"],
        project_id=row["project_id"],
        cutoff=row["cutoff"],
        question=row["question"],
        file_id=row["file_id"],
        session_memory_enabled=row["session_memory_enabled"],
        agreements=agreements.View.model_validate(row["agreements"], strict=True),
        signals=tuple(signals),
        approvals=approvals,
        session_epoch=row["session_epoch"],
    )


def load_fresh_snapshots(path: Path) -> tuple[Snapshot, ...]:
    """Load only the new input schema; there is no gold path in this module."""
    payload = _mapping(json.loads(path.read_text(encoding="utf-8")), "input pack")
    if payload.get("schema") != INPUT_SCHEMA:
        raise ValueError("input pack does not use the frozen fresh-input schema")
    if set(payload) != {"schema", "collection_code", "cases"}:
        raise ValueError("input pack must not include scorer-only or unregistered fields")
    collection_code = payload.get("collection_code")
    if not isinstance(collection_code, str) or not re.fullmatch(r"f57-[0-9a-f]{8}", collection_code):
        raise ValueError("collection_code must be a short pseudonymous code")
    raw_cases = payload.get("cases")
    if not isinstance(raw_cases, list):
        raise ValueError("cases must be a list")
    cases = tuple(_snapshot(raw) for raw in raw_cases)
    case_ids = [case.case_id for case in cases]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("case ids must be unique")
    if any(not re.fullmatch(r"c57-[0-9a-f]{8}", case.case_id) for case in cases):
        raise ValueError("case ids must be short pseudonymous codes")
    return cases


def prepared_payload(
    cases: tuple[Snapshot, ...],
) -> tuple[dict[str, object], tuple[PreparedArms, ...]]:
    """Render and hash the registered A/B/C context additions for eight cases."""
    if len(cases) != EXPECTED_HOLDOUTS:
        raise ValueError(f"the frozen protocol requires {EXPECTED_HOLDOUTS} fresh holdouts")
    prepared = tuple(prepare_arms(case) for case in cases)
    manifest = freeze_prompt_manifest(prepared)
    payload: dict[str, object] = {
        "schema": PREPARED_SCHEMA,
        "status": "contexts_frozen_not_scored",
        "manifest_sha256": manifest,
        "budget_signature": prepared[0].budget_signature,
        "cases": [
            {
                "case_id": row.case_id,
                "input_sha256": row.input_sha256,
                "arms": {
                    arm: {
                        "step_codes": row.step_codes[arm],
                        "preference_keys": row.preference_keys[arm],
                        "context_sha256": row.arm_sha256[arm],
                    }
                    for arm in ("A", "B", "C")
                },
                "approved_candidate_actions": row.approved_candidate_actions,
                "step_source_counts": row.step_source_counts,
                "step_source_sha256": row.step_source_sha256,
                "filter_evidence": row.filter_evidence,
                "rejected_source_count": row.rejected_source_count,
                "approval_mismatch_count": row.approval_mismatch_count,
                "preference_render_mismatch_count": row.preference_render_mismatch_count,
                "final_prompt_mismatch_count": row.final_prompt_mismatch_count,
                "excluded_project_count": row.excluded_project_count,
                "excluded_future_count": row.excluded_future_count,
            }
            for row in prepared
        ],
    }
    return payload, prepared


def main() -> int:
    """Run the input-only preparation command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="fresh, redacted product snapshots")
    parser.add_argument("--output", type=Path, required=True, help="local prepared-context artifact")
    args = parser.parse_args()
    cases = load_fresh_snapshots(args.input)
    payload, _ = prepared_payload(cases)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"prepared={len(cases)} manifest_sha256={payload['manifest_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
