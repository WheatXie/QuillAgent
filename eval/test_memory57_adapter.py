"""Synthetic seam checks for the ticket 57 product adapter."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from eval.memory57_adapter import ProductSignal, Snapshot, prepare_arms

from quill_agent.agent import agreements, governance, procedure_review


def _fact_view() -> agreements.View:
    return agreements.View(
        enabled=True,
        global_enabled=True,
        version="a" * 64,
        items=[
            agreements.Item(
                id="fact-1",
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
            )
        ],
    )


def _signal(session_id: str, at: int, message_id: str) -> ProductSignal:
    source = procedure_review.Source(
        session_id=session_id,
        message_id=message_id,
        signal="correction",
        tool="read_file",
        evidence_id=f"ev-{message_id}",
        file_id="file-1",
        file_revision=3,
        block_id=f"block-{message_id}",
    )
    observation = procedure_review.Observation(
        message_id=message_id,
        at=at,
        behavior="source_before_claim",
        signal="correction",
    )
    return ProductSignal(project_id="project-1", observation=observation, source=source)


def _decision(
    signals: tuple[ProductSignal, ...], status: str = "approved"
) -> procedure_review.Consent:
    newest_first = sorted(signals, key=lambda row: row.observation.at, reverse=True)
    item = procedure_review.Item(
        behavior="source_before_claim",
        action="check_source",
        label="下结论前核对原文出处",
        status="pending",
        sources=[signal.source for signal in newest_first],
    )
    return procedure_review.Consent(status=status, stamp=procedure_review._stamp(item))


def test_uses_product_cutoff_approval_and_applicability_with_equal_facts() -> None:
    """Exercise product cutoff, stamp, query filtering, and identical facts."""
    signals = (_signal("s-1", 10, "m-1"), _signal("s-2", 11, "m-2"))
    snapshot = Snapshot(
        case_id="case-1",
        project_id="project-1",
        cutoff=11,
        question="比较这两项研究的结论",
        file_id="file-1",
        session_memory_enabled=True,
        agreements=_fact_view(),
        signals=signals,
        approvals={"source_before_claim": _decision(signals)},
    )

    prepared = prepare_arms(snapshot)

    assert prepared.step_codes["A"] == ()
    assert prepared.step_codes["B"] == ()
    assert prepared.step_codes["C"] == ("check_source",)
    assert "压力单位=kPa" in prepared.memory_text["B"]
    assert prepared.memory_text["B"] in prepared.memory_text["C"]
    assert prepared.memory_text["A"] == ""
    assert prepared.budget_signature == (5, 5, 5)


def test_adapter_matches_the_real_product_item_builder() -> None:
    """Compare the adapter's item with the actual product _item result."""
    signals = (_signal("s-1", 10, "m-1"), _signal("s-2", 11, "m-2"))
    snapshot = Snapshot(
        case_id="case-product-parity",
        project_id="project-1",
        cutoff=11,
        question="比较这两项研究的结论",
        file_id="file-1",
        session_memory_enabled=True,
        agreements=_fact_view(),
        signals=signals,
        approvals={"source_before_claim": _decision(signals)},
    )
    newest_first = sorted(signals, key=lambda signal: signal.observation.at, reverse=True)
    ledger = procedure_review.Ledger(
        generation="synthetic",
        signals=[signal.observation for signal in newest_first],
        decisions=dict(snapshot.approvals),
    )
    product_item = procedure_review._item(
        SimpleNamespace(id=snapshot.project_id, memory_version=snapshot.cutoff),
        "source_before_claim",
        ledger,
        [signal.source for signal in newest_first],
    )

    prepared = prepare_arms(snapshot)

    assert product_item.status == "approved"
    assert prepared.step_codes["C"] == (product_item.action,)
    assert prepared.final_prompt_mismatch_count == 0


def test_step_coverage_fails_when_the_final_policy_template_omits_it(monkeypatch) -> None:
    """Score the final brief content even when product checklist creation succeeded."""
    signals = (_signal("s-1", 10, "m-1"), _signal("s-2", 11, "m-2"))
    snapshot = Snapshot(
        case_id="case-template-omission",
        project_id="project-1",
        cutoff=11,
        question="比较这两项研究的结论",
        file_id="file-1",
        session_memory_enabled=True,
        agreements=_fact_view(),
        signals=signals,
        approvals={"source_before_claim": _decision(signals)},
    )
    product_brief = governance.Policy.brief

    def omit_checklist(policy, local: str) -> str:
        if policy.checklist:
            return product_brief(replace(policy, checklist=""), local)
        return product_brief(policy, local)

    monkeypatch.setattr(governance.Policy, "brief", omit_checklist)

    prepared = prepare_arms(snapshot)

    assert prepared.step_codes["C"] == ()
    assert prepared.final_prompt_mismatch_count > 0


def test_future_source_and_stale_approval_do_not_inject_a_step() -> None:
    """Exclude a future source and refuse a mismatched product approval stamp."""
    first = _signal("s-1", 10, "m-1")
    second = _signal("s-2", 11, "m-2")
    future = _signal("s-3", 12, "m-3")
    snapshot = Snapshot(
        case_id="case-2",
        project_id="project-1",
        cutoff=11,
        question="比较两项研究的结论",
        file_id="file-1",
        session_memory_enabled=True,
        agreements=_fact_view(),
        signals=(first, second, future),
        approvals={
            "source_before_claim": procedure_review.Consent(
                status="approved", stamp="0" * 64
            )
        },
    )

    prepared = prepare_arms(snapshot)

    assert prepared.step_codes["C"] == ()
    assert prepared.memory_text["C"] == prepared.memory_text["B"]
    assert prepared.approval_mismatch_count == 1
    assert prepared.excluded_future_count == 1


def test_product_query_filter_and_file_scope_are_preserved() -> None:
    """Keep product query and file applicability checks in the C arm."""
    signals = (_signal("s-1", 10, "m-1"), _signal("s-2", 11, "m-2"))
    snapshot = Snapshot(
        case_id="case-3",
        project_id="project-1",
        cutoff=11,
        question="不要再做比较",
        file_id="another-file",
        session_memory_enabled=True,
        agreements=_fact_view(),
        signals=signals,
        approvals={"source_before_claim": _decision(signals)},
    )

    prepared = prepare_arms(snapshot)

    assert prepared.step_codes["C"] == ()
    assert prepared.memory_text["C"] == prepared.memory_text["B"]


def test_rejected_and_revoked_product_decisions_stay_out_of_the_prompt() -> None:
    """Honor product decision status even when its source stamp still matches."""
    signals = (_signal("s-1", 10, "m-1"), _signal("s-2", 11, "m-2"))
    for status in ("rejected", "revoked"):
        snapshot = Snapshot(
            case_id=f"case-{status}",
            project_id="project-1",
            cutoff=11,
            question="比较两项研究的结论",
            file_id="file-1",
            session_memory_enabled=True,
            agreements=_fact_view(),
            signals=signals,
            approvals={"source_before_claim": _decision(signals, status)},
        )

        prepared = prepare_arms(snapshot)

        assert prepared.step_codes["C"] == ()
        assert prepared.memory_text["C"] == prepared.memory_text["B"]


def test_cross_project_and_mismatched_receipt_sources_are_excluded() -> None:
    """Drop other-project input and event/source mismatches before derivation."""
    first = _signal("s-1", 10, "m-1")
    second = _signal("s-2", 11, "m-2")
    other_project = _signal("s-x", 10, "m-x")
    other_project = replace(
        other_project,
        project_id="project-2",
    )
    mismatched_source = replace(
        second,
        source=second.source.model_copy(update={"message_id": "other-message"}),
    )
    valid = first
    snapshot = Snapshot(
        case_id="case-4",
        project_id="project-1",
        cutoff=11,
        question="比较两项研究的结论",
        file_id="file-1",
        session_memory_enabled=True,
        agreements=_fact_view(),
        signals=(valid, mismatched_source, other_project),
        approvals={},
    )

    prepared = prepare_arms(snapshot)

    assert prepared.step_codes["C"] == ()
    assert prepared.rejected_source_count == 1
    assert prepared.excluded_project_count == 1
