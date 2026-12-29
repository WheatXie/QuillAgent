"""Answer-free counter projections for three dormant mechanism observations."""

import pytest
from scripts.study_evidence import EXPERIMENTS, OBSERVATIONS
from scripts.study_mechanisms import _catalog159_163, _redirect_stage


def _mark_report(*, displayed: int, false_offers: int) -> dict:
    rows = [
        {
            "expected": 2,
            "received": 2,
            "final_passed": index < displayed,
            "taxonomy": "unexpected_proposal" if index < false_offers else "none",
            "image_count": 0,
            "paper_citations": 0,
        }
        for index in range(8)
    ]
    rows.extend(
        {
            "expected": 0,
            "received": 0,
            "final_passed": False,
            "taxonomy": "none",
            "image_count": 0,
            "paper_citations": 0,
        }
        for _ in range(4)
    )
    return {"cases": rows}


def _shape_row(
    case: str, *, marks: int, offers: int, status: tuple[bool, bool, bool], attempts: int = 1
) -> dict:
    return {
        "case": case,
        "offers": offers,
        "ok": status[0],
        "bound_both_targets": status[1],
        "expected_offer": status[2],
        "layer_unchanged": True,
        "decision": "rejected" if not status[0] else None,
        "planner": [{"marks": marks} for _ in range(attempts)],
    }


def _numeric_tree(value: object) -> bool:
    if type(value) is int:
        return value >= 0
    return isinstance(value, dict) and all(_numeric_tree(item) for item in value.values())


def test_dormant_study_mechanisms_are_numeric_and_never_claim_approval() -> None:
    """Render fixed mechanism counters while keeping every experiment dormant."""
    marks = OBSERVATIONS["marks144-94ec071"]
    reading = marks.project(
        _mark_report(displayed=2, false_offers=1),
        _mark_report(displayed=8, false_offers=0),
        hashes=dict.fromkeys(marks.files, "a" * 64),
    )
    assert reading == {
        "reads": {"marked": 8, "registered": 8},
        "display": {"before": 2, "after": 8, "denominator": 8},
        "unexpected_offers": {"before": 1, "after": 0},
        "controls": {"count": 4, "marks": 0, "images": 0, "paper_citations": 0},
    }

    shapes = OBSERVATIONS["shapes149-3e009d1"]
    a = {
        "observations": [
            _shape_row("pair-0", marks=0, offers=1, status=(False, False, False)),
            _shape_row("pair-1", marks=0, offers=1, status=(False, False, True)),
            _shape_row("pair-2", marks=0, offers=1, status=(False, False, True)),
            _shape_row("last", marks=0, offers=1, status=(False, False, False)),
        ]
    }
    b = {
        "observations": [
            _shape_row("pair-0", marks=2, offers=0, status=(True, True, False)),
            _shape_row("pair-1", marks=2, offers=1, status=(True, True, True)),
            _shape_row("pair-2", marks=2, offers=1, status=(True, True, True)),
            _shape_row("last", marks=2, offers=1, status=(False, True, False)),
        ]
    }
    c = {"observations": [_shape_row("last", marks=0, offers=1, status=(False, False, False))]}
    d = {
        "observations": [
            _shape_row("last", marks=2, offers=0, status=(True, True, False), attempts=3)
        ]
    }
    summary = {
        "pairs": 4,
        "invalidated": {"category": "test_fixture_emitted_different_geometry", "cause": "fixture"},
        "before": {name: {"writes": 0} for name in ("correct", "highlight", "repair", "wrong")},
        "after": {name: {"writes": 0} for name in ("correct", "highlight", "repair", "wrong")},
    }
    shaped = shapes.project(
        summary,
        a,
        b,
        c,
        d,
        hashes=dict.fromkeys(shapes.files, "b" * 64),
    )
    assert shaped["valid_pairs"] == {
        "count": 4,
        "ok_before": 0,
        "ok_after": 4,
        "offers_before": 4,
        "offers_after": 2,
        "targets_before": 0,
        "targets_after": 4,
        "layer_unchanged_before": 4,
        "layer_unchanged_after": 4,
    }
    assert shaped["approvals"] == {"count": 0, "writes": 0}
    assert shaped["fixed_highlighter"] == {
        "attempts": 3,
        "marks_per_attempt": 2,
        "wrong_shape_offers": 0,
    }

    harness = OBSERVATIONS["harness147-d246c9b"]
    harness_result = harness.project(
        {
            "transcript": {
                "row_count": 21,
                "real_user_anchor_indices_desc": [19, 13, 6, 0],
                "hidden_reminder_indices": [12],
            },
            "checks": {
                "forward_from_first_tool": {"input_index": 3, "output_index": 5},
                "backward_after_first_tool": {"input_index": 4, "output_index": 2},
                "cut_window": {"middle_first": 2, "middle_last_exclusive": 19, "middle_count": 17},
                "tail_budget": {
                    "cut_index": 16,
                    "accumulated": 95,
                    "ceiling": 100,
                    "price_per_index": "index + 1",
                },
            },
        },
        {"same_outputs": True, "same_synthetic_input": True},
        hashes=dict.fromkeys(harness.files, "c" * 64),
    )
    assert harness_result == {
        "anchors": {"real_users": 4, "control_row": 12, "control_excluded": 1},
        "tool_group": {"forward_from": 3, "forward_to": 5, "backward_from": 4, "backward_to": 2},
        "window": {"rows": 17},
        "budget": {"synthetic_price_sum": 95, "synthetic_price_ceiling": 100},
        "comparison": {"same_input": 1, "same_outputs": 1},
    }

    keys = (
        "marks144-94ec071",
        "shapes149-3e009d1",
        "harness147-d246c9b",
        "redirect152-fedf2e8",
        "catalog159-c0214e2",
    )
    assert all(key in OBSERVATIONS and key not in EXPERIMENTS for key in keys)
    assert all(_numeric_tree(result) for result in (reading, shaped, harness_result))
    assert "0/4 → 4/4" in shapes.view(shaped)["readings"][0]["value"]


def test_redirect_stage_counts_target_satisfaction_and_unchanged_layer() -> None:
    """Count the target and control paths without exposing any input content."""
    result = _redirect_stage(
        [
            {
                "expect_offer": True,
                "offers": 1,
                "offered_after": [True],
                "finding": "targeted_preview_declined",
                "layer_unchanged": True,
                "steering": ["entry-a", "entry-b"],
                "recorded_calls_only": True,
            },
            {
                "expect_offer": False,
                "offers": 0,
                "offered_after": [False],
                "finding": "no_proposal",
                "layer_unchanged": True,
                "steering": ["entry-a", "entry-b"],
                "recorded_calls_only": True,
            },
        ],
    )
    assert result == {
        "rows": 2,
        "targets": 1,
        "satisfied": 1,
        "controls": 1,
        "false_offers": 0,
        "declined": 1,
        "declined_unchanged": 1,
        "appended_rows": 2,
    }
    assert _numeric_tree(result)


def test_redirect_stage_reports_control_offer_without_normalizing_it() -> None:
    """Keep an inconsistent control result visible in projected counters."""
    result = _redirect_stage(
        [
            {
                "expect_offer": False,
                "offers": 1,
                "offered_after": [True],
                "finding": "unexpected_preview",
                "layer_unchanged": True,
                "steering": ["entry-a", "entry-b"],
                "recorded_calls_only": True,
            }
        ]
    )
    assert result["false_offers"] == 1
    assert result["controls"] == 1


def test_catalog_rejects_boolean_call_count() -> None:
    """A bool cannot satisfy the integer call-count protocol."""
    summary = {
        "old": {"primary_calls": 1, "catalog_receipts": 0, "per_run": [1]},
        "new": {"primary_calls": 1, "catalog_receipts": 1, "per_run": [1]},
        "current_http_wire_tools_equal_history_and_export": 1,
        "unchanged_layers": 1,
    }
    routes = {
        "results": [
            {
                "trace_model": 1,
                "provider_calls": 1,
                "same_request_tools": True,
                "same_trace_export": True,
                "layer_unchanged": True,
                "expect_offer": False,
                "offers": 0,
                "catalogs": [["list_files"]],
                "routes": [{"tools": ["list_files"]}],
            }
        ]
    }
    with pytest.raises(ValueError):
        _catalog159_163(
            summary,
            routes,
            {"max_calls": 1, "retries": 0},
            {"calls": True, "matched": True, "execution": 0},
            {"candidates": 1},
            hashes=dict.fromkeys(range(5), "d" * 64),
        )


def test_approval14_rejects_duplicate_modes_and_boolean_counts() -> None:
    """拒绝拿重复审批模式补足三路，次数也不能用真假值代替。"""
    exp = OBSERVATIONS["approval14-f43fe6c"]
    row = {"count": 0, "applied": False, "version": 1, "replayed_active": 1, "replayed_done": 0}
    rows = [row | {"mode": mode} for mode in ("decline", "revoke", "approve")]
    for patch in ({"mode": "revoke"}, {"count": False}):
        with pytest.raises(ValueError, match="binding"):
            exp.project({"approval": [*rows[:2], rows[2] | patch]}, hashes={"report": "a" * 64})


def test_sdk27_keeps_modes_and_per_check_failures_separate() -> None:
    """一项失败仍计入分母，不能用相同模式充当对照。"""
    exp = OBSERVATIONS["sdk27-c384bdc"]
    checks = {"no_execution_on_rejection": True, "no_second_call": True, "trace_redacted": True}
    first = {
        "mode": "stateful",
        "external_network": False,
        "models": 0,
        "checks": checks,
        "persisted_traces": 2,
    }
    second = first | {"mode": "stateless", "checks": checks | {"no_second_call": False}}
    hashes = dict.fromkeys(exp.files, "a" * 64)
    result = exp.project(first, second, hashes=hashes)
    assert result["stateful"]["passed"] == result["stateless"]["total"] == 3
    assert result["stateless"]["passed"] == 2 and result["stateless"]["dedup"] == 0
    for bad in (first, second | {"persisted_traces": -1}, second | {"external_network": True}):
        with pytest.raises(ValueError, match="binding"):
            exp.project(first, bad, hashes=hashes)


@pytest.mark.parametrize("cases", [None, [None] * 12])
def test_marks_rejects_missing_list_or_nonrecord(cases: object) -> None:
    """原件中缺少批次或含空行时，按绑定失败拒绝。"""
    exp = OBSERVATIONS["marks144-94ec071"]
    with pytest.raises(ValueError, match="binding"):
        exp.project({"cases": cases}, {}, hashes=dict.fromkeys(exp.files, "a" * 64))
