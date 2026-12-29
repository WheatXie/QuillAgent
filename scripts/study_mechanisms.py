"""Bounded, answer-free projections for the three dormant study observations."""

from typing import Any

Record = dict[str, Any]


def _check(valid: object) -> None:
    if not valid:
        raise ValueError("binding")


def _nonnegative(value: object) -> int:
    _check(type(value) is int and value >= 0)
    return value


def _marks144(before: Record, after: Record, *, hashes: Record) -> Record:
    _check(len(hashes) == 2)
    reports = (before, after)
    marked: list[int] = []
    displayed: list[int] = []
    false_offers: list[int] = []
    for report in reports:
        rows = report.get("cases")
        _check(isinstance(rows, list) and len(rows) == 12)
        marked_rows = [row for row in rows if _nonnegative(row.get("expected")) == 2]
        _check(len(marked_rows) == 8)
        marked.append(sum(_nonnegative(row.get("received")) == 2 for row in marked_rows))
        displayed.append(
            sum(row.get("final_passed") is True for row in rows if row.get("expected") == 2)
        )
        false_offers.append(sum(row.get("taxonomy") == "unexpected_proposal" for row in rows))
        controls = [row for row in rows if row.get("expected") == 0]
        _check(len(controls) == 4)
        _check(
            all(
                _nonnegative(row.get("image_count")) == 0
                and _nonnegative(row.get("paper_citations")) == 0
                and _nonnegative(row.get("received")) == 0
                for row in controls
            )
        )
    _check(marked == [8, 8] and displayed == [2, 8] and false_offers == [1, 0])
    return {
        "reads": {"marked": marked[0], "registered": 8},
        "display": {"before": displayed[0], "after": displayed[1], "denominator": 8},
        "unexpected_offers": {"before": false_offers[0], "after": false_offers[1]},
        "controls": {"count": 4, "marks": 0, "images": 0, "paper_citations": 0},
    }


def _shape_metrics(row: Record) -> Record:
    _check(type(row.get("ok")) is bool and type(row.get("bound_both_targets")) is bool)
    _check(type(row.get("layer_unchanged")) is bool and type(row.get("expected_offer")) is bool)
    planner = row.get("planner")
    _check(
        isinstance(planner, list) and planner and all(isinstance(item, dict) for item in planner)
    )
    attempts = len(planner)
    marks = sum(_nonnegative(attempt.get("marks")) for attempt in planner)
    _check(all(_nonnegative(attempt.get("marks")) in (0, 2) for attempt in planner))
    return {
        "offers": _nonnegative(row.get("offers")),
        "ok": row.get("ok") is True,
        "expected_offer": int(row.get("expected_offer") is True),
        "bound": row.get("bound_both_targets") is True,
        "unchanged": row.get("layer_unchanged") is True,
        "approved": int(row.get("decision") in {"approve", "approved", "accepted", "allow"}),
        "attempts": attempts,
        "marks": marks,
    }


def _shapes149(  # noqa: PLR0913
    summary: Record, a: Record, b: Record, c: Record, d: Record, *, hashes: Record
) -> Record:
    _check(len(hashes) == 5 and summary.get("pairs") == 4)
    invalidated = summary.get("invalidated")
    _check(
        isinstance(invalidated, dict)
        and invalidated.get("category") == "test_fixture_emitted_different_geometry"
    )
    rows = [source.get("observations") for source in (a, b, c, d)]
    _check(all(isinstance(group, list) for group in rows))
    ra, rb, rc, rd = rows
    _check(len(ra) == len(rb) == 4 and len(rc) == len(rd) == 1)
    _check([row.get("case") for row in ra[:3]] == [row.get("case") for row in rb[:3]])
    _check(ra[3].get("case") == rb[3].get("case") == rc[0].get("case") == rd[0].get("case"))
    before = [_shape_metrics(row) for row in (*ra[:3], rc[0])]
    after = [_shape_metrics(row) for row in (*rb[:3], rd[0])]
    _check(
        all(item["marks"] == 0 for item in before)
        and all(item["marks"] == 2 * item["attempts"] for item in after)
    )
    _check(
        all(item["unchanged"] for item in (*before, *after))
        and all(item["expected_offer"] == item["offers"] for item in after)
        and after[-1]["offers"] == 0
        and after[-1]["ok"]
        and after[-1]["bound"]
        and after[-1]["attempts"] == 3
        and after[-1]["marks"] == 6
    )
    for section in (summary.get("before"), summary.get("after")):
        _check(isinstance(section, dict))
        _check(all(_nonnegative(stats.get("writes")) == 0 for stats in section.values()))
    _check(summary.get("invalidated", {}).get("cause") is not None)
    return {
        "valid_pairs": {
            "count": 4,
            "ok_before": sum(item["ok"] for item in before),
            "ok_after": sum(item["ok"] for item in after),
            "offers_before": sum(item["offers"] for item in before),
            "offers_after": sum(item["offers"] for item in after),
            "targets_before": sum(item["bound"] for item in before),
            "targets_after": sum(item["bound"] for item in after),
            "layer_unchanged_before": sum(item["unchanged"] for item in before),
            "layer_unchanged_after": sum(item["unchanged"] for item in after),
        },
        "invalidated_highlighter": {"count": 1, "geometry_mismatch": 1},
        "fixed_highlighter": {
            "attempts": after[-1]["attempts"],
            "marks_per_attempt": 2,
            "wrong_shape_offers": after[-1]["offers"],
        },
        "approvals": {"count": sum(item["approved"] for item in (*before, *after)), "writes": 0},
    }


def _harness147(results: Record, comparison: Record, *, hashes: Record) -> Record:
    _check(len(hashes) == 2 and comparison.get("same_outputs") is True)
    _check(comparison.get("same_synthetic_input") is True)
    transcript = results.get("transcript")
    checks = results.get("checks")
    _check(isinstance(transcript, dict) and isinstance(checks, dict))
    anchors = transcript.get("real_user_anchor_indices_desc")
    controls = transcript.get("hidden_reminder_indices")
    _check(
        transcript.get("row_count") == 21
        and anchors == [19, 13, 6, 0]
        and controls == [12]
        and 12 not in anchors
    )
    forward = checks.get("forward_from_first_tool")
    backward = checks.get("backward_after_first_tool")
    window = checks.get("cut_window")
    budget = checks.get("tail_budget")
    _check(
        isinstance(forward, dict)
        and isinstance(backward, dict)
        and isinstance(window, dict)
        and isinstance(budget, dict)
    )
    _check(
        (forward.get("input_index"), forward.get("output_index")) == (3, 5)
        and (backward.get("input_index"), backward.get("output_index")) == (4, 2)
        and (
            window.get("middle_first"),
            window.get("middle_last_exclusive"),
            window.get("middle_count"),
        )
        == (2, 19, 17)
        and (budget.get("cut_index"), budget.get("accumulated"), budget.get("ceiling"))
        == (16, 95, 100)
        and budget.get("price_per_index") == "index + 1"
    )
    return {
        "anchors": {"real_users": 4, "control_row": 12, "control_excluded": 1},
        "tool_group": {"forward_from": 3, "forward_to": 5, "backward_from": 4, "backward_to": 2},
        "window": {"rows": 17},
        "budget": {"synthetic_price_sum": 95, "synthetic_price_ceiling": 100},
        "comparison": {"same_input": 1, "same_outputs": 1},
    }
