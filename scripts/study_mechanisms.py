"""Bounded, answer-free projections for registered mechanism observations."""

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


def _redirect_stage(rows: object) -> Record:
    _check(isinstance(rows, list) and all(isinstance(row, dict) for row in rows))
    _check(all(type(row.get("expect_offer")) is bool for row in rows))
    targets = [row for row in rows if row.get("expect_offer") is True]
    controls = [row for row in rows if row.get("expect_offer") is False]
    for row in rows:
        _check(type(row.get("layer_unchanged")) is bool)
        _check(_nonnegative(row.get("offers")) <= 1)
        _check(isinstance(row.get("offered_after"), list))
        _check(all(type(value) is bool for value in row["offered_after"]))
    satisfied = sum(
        row["offers"] == 1
        and row["offered_after"] == [True]
        and row.get("finding") == "targeted_preview_declined"
        for row in targets
    )
    declined = sum(row.get("finding") == "targeted_preview_declined" for row in targets)
    appended = sum(
        isinstance(row.get("steering"), list)
        and len(row["steering"]) == 2
        and row.get("recorded_calls_only") is True
        for row in rows
    )
    return {
        "rows": len(rows),
        "targets": len(targets),
        "satisfied": satisfied,
        "controls": len(controls),
        "false_offers": sum(row["offers"] for row in controls),
        "declined": declined,
        "declined_unchanged": sum(
            row.get("finding") == "targeted_preview_declined" and row["layer_unchanged"]
            for row in targets
        ),
        "appended_rows": appended,
    }


def _redirect152(narrow: Record, after: Record, extra: Record, *, hashes: Record) -> Record:
    _check(len(hashes) == 3)
    narrow_rows, after_rows, extra_rows = (
        narrow.get("results"),
        after.get("results"),
        extra.get("results"),
    )
    _check(isinstance(narrow_rows, list) and isinstance(after_rows, list))
    _check([row.get("case") for row in narrow_rows] == [row.get("case") for row in after_rows])
    paired_before = _redirect_stage(narrow_rows)
    paired_after = _redirect_stage(after_rows)
    separate_extra = _redirect_stage(extra_rows)
    _check(
        paired_before["rows"] == paired_after["rows"]
        and paired_before["targets"] == paired_after["targets"]
        and paired_before["controls"] == paired_after["controls"]
        and paired_before["rows"] == paired_before["targets"] + paired_before["controls"]
        and separate_extra["rows"] == separate_extra["targets"] + separate_extra["controls"]
        and [row.get("expect_offer") for row in narrow_rows]
        == [row.get("expect_offer") for row in after_rows]
    )
    return {
        "paired": {
            "rows": paired_after["rows"],
            "targets": paired_before["targets"],
            "satisfied_before": paired_before["satisfied"],
            "satisfied_after": paired_after["satisfied"],
            "controls": paired_before["controls"],
            "false_offers_before": paired_before["false_offers"],
            "false_offers_after": paired_after["false_offers"],
            "declined_after": paired_after["declined"],
            "declined_layer_unchanged": paired_after["declined_unchanged"],
            "appended_rows": paired_after["appended_rows"],
        },
        "extra": {
            "rows": separate_extra["rows"],
            "targets": separate_extra["targets"],
            "satisfied": separate_extra["satisfied"],
            "controls": separate_extra["controls"],
            "false_offers": separate_extra["false_offers"],
        },
    }


def _catalog159_163(  # noqa: PLR0913, PLR0915
    summary: Record,
    routes_report: Record,
    observation: Record,
    result: Record,
    start: Record,
    *,
    hashes: Record,
) -> Record:
    _check(len(hashes) == 5)
    rounds = routes_report.get("results")
    old, new = summary.get("old"), summary.get("new")
    _check(isinstance(rounds, list) and rounds)
    _check(isinstance(old, dict) and isinstance(new, dict))
    for row in rounds:
        _check(
            all(
                type(row.get(key)) is bool
                for key in ("same_request_tools", "same_trace_export", "layer_unchanged", "expect_offer")
            )
        )
        catalogs, routes = row.get("catalogs"), row.get("routes")
        _check(
            isinstance(catalogs, list)
            and isinstance(routes, list)
            and len(catalogs) == len(routes)
        )
        _check(
            all(
                isinstance(catalog, list)
                and isinstance(route, dict)
                and isinstance(route.get("tools"), list)
                and route["tools"] == catalog
                for route, catalog in zip(routes, catalogs, strict=True)
            )
        )
    call_rows = sum(_nonnegative(row.get("trace_model")) for row in rounds)
    provider_rows = sum(_nonnegative(row.get("provider_calls")) for row in rounds)
    primary_before = _nonnegative(old.get("primary_calls"))
    primary_after = _nonnegative(new.get("primary_calls"))
    receipts_before = _nonnegative(old.get("catalog_receipts"))
    receipts_after = _nonnegative(new.get("catalog_receipts"))
    before_runs, after_runs = old.get("per_run"), new.get("per_run")
    _check(
        isinstance(before_runs, list)
        and isinstance(after_runs, list)
        and len(before_runs) == len(after_runs) == len(rounds)
    )
    before_runs = [_nonnegative(value) for value in before_runs]
    after_runs = [_nonnegative(value) for value in after_runs]
    matched = _nonnegative(summary.get("current_http_wire_tools_equal_history_and_export"))
    last_catalogs = rounds[-1].get("catalogs")
    last_round = rounds[-1]
    _check(
        sum(before_runs) == primary_before
        and sum(after_runs) == primary_after
        and primary_before == primary_after == call_rows == matched
        and before_runs == after_runs
        and after_runs == [_nonnegative(row.get("trace_model")) for row in rounds]
        and _nonnegative(summary.get("unchanged_layers"))
        == sum(row.get("layer_unchanged") is True for row in rounds)
        and provider_rows >= call_rows
        and isinstance(last_catalogs, list)
        and len(last_catalogs) == 2
        and last_round.get("expect_offer") is False
    )
    readonly_tools_before, readonly_tools_after = map(len, last_catalogs)
    last_offers = _nonnegative(last_round.get("offers"))
    _check(last_offers <= 1)
    max_calls = _nonnegative(observation.get("max_calls"))
    calls = _nonnegative(result.get("calls"))
    _nonnegative(observation.get("retries"))
    executed = _nonnegative(result.get("execution"))
    candidates = _nonnegative(start.get("candidates"))
    _check(type(result.get("matched")) is bool)
    _check(
        calls <= max_calls
    )
    return {
        "catalog": {
            "rounds": len(rounds),
            "primary_calls_before": primary_before,
            "primary_calls_after": primary_after,
            "receipts_before": receipts_before,
            "receipts_after": receipts_after,
            "wire_history_export_matches": matched,
            "internal_planning_requests": provider_rows - call_rows,
            "readonly_tools_before": readonly_tools_before,
            "readonly_tools_after": readonly_tools_after,
        },
        "separate_readonly_selection": {
            "calls": calls,
            "matched": int(result["matched"] is True),
            "executed": executed,
            "candidate_count": candidates,
        },
    }


def _numbers(row: Record, fields: str) -> Record:
    return {key: _nonnegative(row.get(key)) for key in fields.split()}


def _flag(value: Any) -> int:
    _check(type(value) is bool)
    return int(value)


def approval14(report: Record, *, hashes: Record) -> Record:
    """分别保留审批写入、重放和读取边界的计数。"""
    rows = report["approval"]
    _check(len(hashes) == 1 and len(rows) == 3)
    _check({r["mode"] for r in rows} == {"decline", "revoke", "approve"})
    result = {}
    for row in rows:
        counts = _numbers(row, "count version replayed_active replayed_done")
        _check(counts["count"] == _flag(row["applied"]))
        result[row["mode"]] = counts
    for mode in ("read", "vision_without_permission", "vision"):
        counts = _numbers(report[mode], "calls crops")
        _check(counts["crops"] <= counts["calls"] and report[mode]["write_preview"] is False)
        result[mode] = counts
    return result


def edit24(report: Record, *, hashes: Record) -> Record:
    """只投影已记录的修改、恢复和版本校验。"""
    _check(
        len(hashes) == 1
        and report["version"] == "badd502"
        and report["scope"] == "local_real_service_synthetic_provider"
    )
    return {
        **_numbers(report, "changes version_delta restored_version final_version"),
        "second_only": _flag(report["title_and_abstract_original_question_second_only"]),
        "revalidated": _flag(report["replayed_and_revalidated"]),
        "retained": _flag(report["prior_snapshot_retained"]),
        "stale_rejected": _flag(report["stale_rejected"]),
    }


def arxiv_receipt(report: Record, *, hashes: Record) -> Record:
    """返回条数与许可字段分别计数，不输出查询或来源标识。"""
    _check(
        len(hashes) == 1 and report["commit"].startswith("3d9eba1") and report["user_data"] is False
    )
    counts = _numbers(
        report,
        "max_outbound_requests automatic_retries count provenance_count reported_license_count files_registered",
    )
    _check(
        isinstance(report["fingerprints"], list) and len(report["fingerprints"]) == counts["count"]
    )
    _check(max(counts["reported_license_count"], counts["provenance_count"]) <= counts["count"])
    return counts


def sdk27(stateful: Record, stateless: Record, *, hashes: Record) -> Record:
    """两种本机模式分别汇总，检查项与追踪记录分开计数。"""
    _check(len(hashes) == 2 and stateful["checks"].keys() == stateless["checks"].keys())
    result = {}
    for mode, report in (("stateful", stateful), ("stateless", stateless)):
        _check(
            report["mode"] == mode
            and report["external_network"] is False
            and _nonnegative(report["models"]) == 0
        )
        checks = {k: _flag(v) for k, v in report["checks"].items()}
        result[mode] = {
            "passed": sum(checks.values()),
            "total": len(checks),
            "rejected": checks["no_execution_on_rejection"],
            "dedup": checks["no_second_call"],
            "redacted": checks["trace_redacted"],
            "traces": _nonnegative(report["persisted_traces"]),
        }
    return result
