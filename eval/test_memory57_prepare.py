"""Synthetic pack-preparation and blind-scorer round-trip checks."""

from __future__ import annotations

import json

import pytest
from eval.memory57_adapter import ProductSignal, Snapshot
from eval.memory57_prepare import INPUT_SCHEMA, load_fresh_snapshots, prepared_payload
from eval.memory57_score import anonymous_report, load_goals, load_prepared

from quill_agent.agent import agreements, procedure_review


def _snapshot(case_id: str, project_id: str) -> Snapshot:
    signals: list[ProductSignal] = []
    for index, session_id in enumerate(("session-a", "session-b"), start=1):
        message_id = f"{case_id}-m{index}"
        source = procedure_review.Source(
            session_id=f"{case_id}-{session_id}",
            message_id=message_id,
            signal="correction",
            tool="read_file",
            evidence_id=f"evidence-{message_id}",
            file_id="file-current",
            file_revision=2,
            block_id=f"block-{message_id}",
        )
        observation = procedure_review.Observation(
            message_id=message_id,
            at=index,
            behavior="source_before_claim",
            signal="correction",
        )
        signals.append(
            ProductSignal(project_id=project_id, observation=observation, source=source)
        )
    sources_newest_first = [signal.source for signal in reversed(signals)]
    item = procedure_review.Item(
        behavior="source_before_claim",
        action="check_source",
        label=procedure_review.LABELS["check_source"],
        status="pending",
        sources=sources_newest_first,
    )
    view = agreements.View(
        enabled=True,
        global_enabled=True,
        version="a" * 64,
        items=[
            agreements.Item(
                id=f"{case_id}-pref",
                key="pressure_unit",
                value="kPa",
                confirmed=True,
                origin="manual",
                status="confirmed",
                session_id=None,
                message_id=None,
                file_id=None,
                file_revision=None,
                created_at="2026-12-01T00:00:00Z",
            ),
        ],
    )
    return Snapshot(
        case_id=case_id,
        project_id=project_id,
        cutoff=2,
        question="比较两项研究的结论",
        file_id="file-current",
        session_memory_enabled=True,
        agreements=view,
        signals=tuple(signals),
        approvals={
            "source_before_claim": procedure_review.Consent(
                status="approved", stamp=procedure_review._stamp(item)
            )
        },
    )


def _input_row(snapshot: Snapshot) -> dict[str, object]:
    return {
        "case_id": snapshot.case_id,
        "project_id": snapshot.project_id,
        "cutoff": snapshot.cutoff,
        "question": snapshot.question,
        "file_id": snapshot.file_id,
        "session_memory_enabled": snapshot.session_memory_enabled,
        "session_epoch": snapshot.session_epoch,
        "agreements": snapshot.agreements.model_dump(mode="json"),
        "signals": [
            {
                "project_id": signal.project_id,
                "observation": signal.observation.model_dump(mode="json"),
                "source": signal.source.model_dump(mode="json") if signal.source else None,
            }
            for signal in snapshot.signals
        ],
        "approvals": {
            behavior: decision.model_dump(mode="json")
            for behavior, decision in snapshot.approvals.items()
        },
    }


def test_fresh_input_loader_rejects_scorer_only_fields(tmp_path) -> None:
    """Keep scorer labels out of the input-only preparation schema."""
    payload = {
        "schema": INPUT_SCHEMA,
        "collection_code": "f57-00000001",
        "cases": [_input_row(_snapshot("c57-00000001", "project-1"))],
    }
    input_path = tmp_path / "fresh.json"
    input_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    loaded = load_fresh_snapshots(input_path)

    assert len(loaded) == 1
    payload["scorer_goals"] = []
    input_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="scorer-only"):
        load_fresh_snapshots(input_path)


def test_eight_synthetic_contexts_round_trip_through_frozen_scorer(tmp_path) -> None:
    """Round-trip a small synthetic batch through hashes and static scoring."""
    snapshots = tuple(
        _snapshot(f"c57-{index:08x}", f"project-{index}") for index in range(8)
    )
    payload, _ = prepared_payload(snapshots)
    serialized_payload = json.dumps(payload, ensure_ascii=False)
    assert "memory_addition" not in serialized_payload
    assert "比较两项研究的结论" not in serialized_payload
    assert "kPa" not in serialized_payload
    assert "session-a" not in serialized_payload
    assert "evidence-c57-00000000-m1" not in serialized_payload
    assert "block-c57-00000000-m1" not in serialized_payload
    assert "file-current" not in serialized_payload
    prepared_path = tmp_path / "prepared.json"
    prepared_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    goal_path = tmp_path / "synthetic-goals.json"
    goal_path.write_text(
        json.dumps(
            {
                "schema": "quill.memory57.scorer-goals.v2",
                "cases": [
                    {
                        "case_id": snapshot.case_id,
                        "strata": (
                            [
                                "repeat_correction_with_current_successful_read_receipts",
                                "approved_step_with_applicable_question",
                                "confirmed_preference_scope_and_current_status",
                            ]
                            if index == 0
                            else [
                                "approved_step_with_applicable_question",
                                "confirmed_preference_scope_and_current_status",
                            ]
                        ),
                        "required_preference_keys": ["pressure_unit"],
                        "required_step_behaviors": ["source_before_claim"],
                        "repeated_correction_behaviors": (
                            ["source_before_claim"] if index == 0 else []
                        ),
                        "memory_procedure_applicable": True,
                        "expected_filter_conditions": {},
                    }
                    for index, snapshot in enumerate(snapshots)
                ],
            }
        ),
        encoding="utf-8",
    )

    prepared, manifest = load_prepared(prepared_path)
    goals = load_goals(goal_path)
    report = anonymous_report(prepared, goals, manifest)

    assert report["status"] == "static_prompt_coverage_only"
    assert report["behavioral_repeat_reminder_outcome"] == "not_measured"
    assert report["gate"]["eligible_for_independent_review"] is False
    assert "required_stratum_missing_or_unknown" in report["gate"]["reasons"]
    assert len(report["per_case"]) == 8
    assert report["arms"]["A"]["preferences_covered"] == 0
    assert report["arms"]["B"]["preferences_covered"] == 8
    assert report["arms"]["C"]["preferences_covered"] == 8
    assert "kPa" not in json.dumps(report, ensure_ascii=False)
    assert "session-a" not in json.dumps(report, ensure_ascii=False)
