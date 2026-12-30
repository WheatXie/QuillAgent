"""学习证据的输入校验与脱敏投影。只处理已绑定的原件，不依赖实验目录和显示模板。"""

from collections import Counter
from typing import Any

Record = dict[str, Any]


def _check(ok: bool) -> None:
    if not ok:
        raise ValueError("binding")


def _pick(data: Record, fields: str) -> Record:
    return {key: data[key] for key in fields.split()}


def _total(counts: Record) -> int:
    _check(all(type(n) is int and n >= 0 for n in counts.values()))
    return sum(counts.values())


def _counts(row: Record, fields: str) -> Record:
    values = _pick(row, fields)
    _total(values)
    return values


# 已归档的父块检索、公开事件、准入与试跑。


def _check_pairs(audit: Record) -> None:
    metrics = audit["metrics"]
    pairs = metrics["paired"]
    causes = audit["by_pair_eligible_only"]
    cells = audit["eligible_transitions"]
    states = ("outside", "window", "strict")
    _check(cells.keys() == {f"{a}->{b}" for a in states for b in states})
    wins = cells["outside->strict"] + cells["window->strict"]
    losses = cells["strict->outside"] + cells["strict->window"]
    ties = audit["eligible"] - wins - losses
    _check(
        causes.keys() == {"win", "tie", "loss"}
        and pairs.keys() == {"wins_1800", "ties", "losses_1800"}
    )
    _check(wins == pairs["wins_1800"] == _total(causes["win"]))
    _check(losses == pairs["losses_1800"] == _total(causes["loss"]))
    _check(ties == pairs["ties"] == _total(causes["tie"]))
    if "paired_cause_counts" in metrics:
        totals: Counter[str] = Counter()
        for group in causes.values():
            totals.update(group)
        _check(
            _total(metrics["paired_cause_counts"]) == audit["eligible"]
            and dict(totals) == metrics["paired_cause_counts"]
        )


def _check_margins(audit: Record, name: str, row: Record) -> None:
    cells = audit["eligible_transitions"]
    parts = audit["by_arm_eligible_only"][name]
    _check(_total(parts) == audit["eligible"])
    _total(row)
    for state, field in (
        ("strict", "retained_in_strict_window"),
        ("window", "stopped_before_complete_set"),
    ):
        margin = sum(
            cells[f"{state}->{other}" if name == "parent_1000" else f"{other}->{state}"]
            for other in ("outside", "window", "strict")
        )
        _check(margin == parts[field])
    _check(row["strict_complete"] == parts["retained_in_strict_window"])
    _check(row["top50_complete"] == row["strict_complete"] + parts["stopped_before_complete_set"])


def _parent(audit: Record, replay: Record, *, hashes: Record) -> Record:
    _check(audit["schema"] == "folio.review.parent.v1" and replay["status"] == "completed")
    _counts(audit, "eligible excluded trials_paired groups")
    count = audit["eligible"]
    pairs = audit["metrics"]["paired"]
    _check(
        len(hashes) == 2
        and audit["trials_paired"] == replay["completed_pairs"] == count + audit["excluded"]
        and count == replay["completed_eligible_rows"] == replay["eligible_denominator"]
        and count == _total(pairs) == _total(audit["eligible_transitions"])
        and audit["groups"] == _total(audit["diagnostic_group_delta"])
    )
    _check_pairs(audit)
    # 比对归档区间，不从聚合数模拟论文组抽样。
    interval = audit["recomputed_ci95"]
    if "cluster_bootstrap" in audit["metrics"]:
        bounds = audit["metrics"]["cluster_bootstrap"]
        _check(interval == [bounds["lower_95"], bounds["upper_95"]])
    _check(replay.get("recomputed_ci95", interval) == interval)
    arms = {}
    for name in ("parent_1000", "parent_1800"):
        row = audit["arms"][name]
        _check(
            row["strict_denominator"] == count == replay["arms"][name]["denominator"]
            and row["strict_complete"] == replay["arms"][name]["successes"]
        )
        arms[name] = _pick(
            row, "strict_complete strict_partial strict_denominator top50_complete overflow_first"
        )
        _check_margins(audit, name, arms[name])
    _check(
        arms["parent_1800"]["strict_complete"] - arms["parent_1000"]["strict_complete"]
        == pairs["wins_1800"] - pairs["losses_1800"]
    )
    return {
        **_pick(
            audit,
            "trials_paired eligible excluded groups diagnostic_group_delta eligible_transitions by_arm_eligible_only by_pair_eligible_only recomputed_ci95",
        ),
        "arms": arms,
        "paired": pairs,
        "cost_caps_pass": audit["registered_decision"]["cost_caps_pass"],
        "protocol_sha256": replay["protocol_sha256"],
    }


def _stream(report: Record) -> Record:
    cases = report["cases"]
    _check(report["schema"] == "route-privacy.v2" and bool(cases))
    for total, key in (
        ("leak_sse", "sse"),
        ("leak_store", "store"),
        ("public", "public"),
        ("terminal", "terminal"),
    ):
        _check(report[total] == sum(row[key] for row in cases))
    return {**_pick(report, "code leak_sse leak_store public terminal"), "cases": len(cases)}


def _route(before: Record, after: Record, approval: Record, *, hashes: Record) -> Record:
    for key, report in zip(hashes, (before, after, approval), strict=True):
        _check(key.endswith(f"-{(report.get('code') or report['commit'])[:7]}.json"))
    fields = "scope show_reasoning trace"
    _check(
        [_pick(row, fields) for row in before["cases"]]
        == [_pick(row, fields) for row in after["cases"]]
    )
    _check(approval["schema"] == "folio.approval-close.v1")
    total = len(approval["cases"])
    cleared = sum(
        row["errors"] == 1
        and not any(
            _pick(row, "done approvals pending locked messages files marker_exposed").values()
        )
        for row in approval["cases"]
    )
    _check(total > 0 and approval["failed"] == total - cleared)
    return {
        "before": _stream(before),
        "after": _stream(after),
        "approval": {**_pick(approval, "commit failed"), "cases": total, "cleared": cleared},
    }


def _acceptance(report: Record, *, hashes: Record) -> Record:
    runs = report["history"]
    _check(next(iter(hashes)).endswith(f"-{report['code'][:7]}.json"))
    _check(bool(runs) and [r["run_id"] for r in runs] == sorted(report["hashes"]))
    return {
        "history": [
            _pick(
                run,
                "run_id execution coverage quality product verified issues regressed failures controls",
            )
            for run in runs
        ],
        "transitions": _pick(report["transitions"], "frozen_replay still_failed"),
        "partial": report["partial"],
        "tests": report["tests"],
    }


PILOT_METRICS = {
    "requests": "请求完成",
    "valid": "结构有效",
    "action": "建议动作",
    "numeric": "数值、单位与方向",
    "locator": "证据编号",
    "citation": "完整引用",
    "refusal": "拒断言",
    "terminal": "本地终态",
    "zero_write": "未准写零落盘",
    "controls": "合成故障拦截",
}


def _pilot(seal: Record, call: Record, obs: Record, review: Record, *, hashes: Record) -> Record:
    _, request, observation, _ = hashes.values()
    _check(
        seal["locked"] is True
        and seal["code"] == call["code"]
        and next(iter(hashes)).endswith(f"-{seal['code'][:7]}/sealed.json")
        and seal["request_sha256"] == request
        and seal["observation_sha256"] == review["observation_sha256"] == observation
        and obs["freeze"] == call["freeze"]
        and call["model"] == obs["model"]
        and call["attempt"] == obs["attempt"]
        and review["observed"] == obs["outcome"]
        and obs["execution_source"] == "isolated_cli"
        and obs["grading_source"] == "local_execution"
        and obs["provider"] is False
    )
    metrics = obs["metrics"]
    _check(
        review["verified_metrics"] == len(metrics)
        and metrics.keys() == PILOT_METRICS.keys()
        and obs["unique_cases"]
        == obs["freeze"]["cases"]
        == len({r["position"] for r in obs["cases"]})
        and obs["trials"] == len(obs["cases"])
        and review["valid_local"] == metrics["valid"]["hits"]
        and metrics["controls"]["eligible"] == len(obs["controls"]) == len(review["faults"])
        and metrics["controls"]["hits"] == sum(r["caught"] for r in obs["controls"])
        and review["redlines"] == obs["redlines"]
    )
    return {
        **_pick(
            obs,
            "model provider usage cost invalid missing unique_cases trials eligible attempt outcome",
        ),
        **_pick(call, "retries elapsed_ms"),
        **_pick(review, "groups writes decisions causes verified_metrics"),
        "judgment_elapsed_ms": seal["judgment_elapsed_ms"],
        "redlines": len(obs["redlines"]),
        "metrics": {name: _pick(metrics[name], "hits eligible") for name in PILOT_METRICS},
    }


# 记忆与追加指令、建议审核、沙箱执行。


def _memory57(obs: Record, preflight: Record, freeze: Record, *, hashes: Record) -> Record:
    static = obs["static_prompt_assessment"]
    paired = static["paired_C_vs_B"]
    arms = static["arms"]
    _check(
        len(hashes) == 3
        and obs["static_only"] is True
        and obs["formal_collection"] is False
        and obs["independent_review_eligible"] is False
        and preflight["formal_collection"] is False
        and preflight["independent_review_eligible"] is False
        and preflight["eligible_for_product_launch"] is False
        and bool(freeze["frozen"])
        and freeze["eligible_for_independent_review"] is False
        and freeze["cases"] == 8
    )
    _check(all(arms[name]["episodes"] == 8 for name in ("A", "B", "C")))
    _check(all(arms[name]["expected_steps"] == 4 for name in ("A", "B", "C")))
    _check(all(arms[name]["expected_preferences"] == 4 for name in ("A", "B", "C")))
    _check(all(arms[name]["repeated_correction_opportunities"] == 1 for name in ("A", "B", "C")))
    _check(paired["pairs"] == 8 and paired["wins"] + paired["ties"] + paired["losses"] == 8)
    return {
        "cases": freeze["cases"],
        "steps_expected": arms["C"]["expected_steps"],
        "steps_covered": {name: arms[name]["steps_covered"] for name in ("A", "B", "C")},
        "preferences_expected": arms["C"]["expected_preferences"],
        "preferences_covered": {
            name: arms[name]["preferences_covered"] for name in ("A", "B", "C")
        },
        "paired": _pick(paired, "pairs wins ties losses"),
        "repeat_opportunities": arms["C"]["repeated_correction_opportunities"],
        "repeat_misses": {
            name: arms[name]["repeated_correction_static_misses"] for name in ("A", "B", "C")
        },
    }


def _steer106(obs: Record, *, hashes: Record) -> Record:
    rounds = obs["cases"]["resume_order"]["rounds"]
    model_views = obs["cases"]["resume_order"]["model_sequence_views"]
    gap = obs["cases"]["gap_block"]
    _check(
        len(hashes) == 1
        and obs["status"] == "observed"
        and len(rounds) == len(model_views) == 2
        and model_views[1]["provider_ordinal"] == 2
    )
    _check(all(row["accepted_input_sequences"] == [2, 1, 2] for row in rounds))
    _check(all(row["received_sequences"] == [2, 1] for row in rounds))
    _check(all(row["applied_sequences"] == [1, 2] for row in rounds))
    _check(gap["predecessor_gap_blocked"] is True and gap["applied_sequences"] == [])
    resumed_requests = model_views[1]["requests"]
    _check(len(resumed_requests) == 3)
    resumed_view = resumed_requests[0]["sequence_view"]
    last_view = resumed_requests[-1]["sequence_view"]
    _check(resumed_view == rounds[1]["applied_sequences"])
    _check(last_view == [1, 2, 1, 2])
    return {
        "rounds": len(rounds),
        "accepted_input_orders": [row["accepted_input_sequences"] for row in rounds],
        "received_orders": [row["received_sequences"] for row in rounds],
        "applied_orders": [row["applied_sequences"] for row in rounds],
        "resumed_model_visible_order": resumed_view,
        "last_model_visible_order": last_view,
        "gap_received": gap["received_sequences"],
        "gap_applied_count": len(gap["applied_sequences"]),
        "gap_blocked": int(gap["predecessor_gap_blocked"]),
    }


_FEEDBACK133_CHECKPOINTS = (
    ("before_opt_in", "启用前", "提交被拒", 0, False, False),
    ("source_session_a", "来源会话 A", "不回灌建议", 0, False, True),
    ("source_session_b", "来源会话 B", "不回灌建议", 0, False, True),
    ("pending", "待审核", "未命中", 0, False, True),
    ("approved_match", "已批准且同意图", "命中", 4, True, False),
    ("approved_different_intent", "已批准但不同意图", "未命中", 0, False, True),
    ("revoked", "撤销后", "未命中", 0, False, True),
    ("forgotten", "遗忘后", "未命中", 0, False, True),
)


def _feedback133(report: Record, *, hashes: Record, source: str) -> Record:
    """核对已登记的反馈来源及完整生命周期。"""
    _check(
        set(hashes) == {source}
        and report["revision"] == "99c1abf"
        and report["protocol"] == "procedure_lifecycle.1"
        and report["source"] == "local_http_sse_synthetic_model_sqlite"
        and report["inputs"] == "two_sessions_same_synthetic_pdf"
        and report["grade"] == "observed_mechanism_only"
        and type(report["sessions"]) is int
        and report["sessions"] == 2
        and report["comparisons"] == "sequential_not_randomized"
        and type(report["submission_before_optin"]) is int
        and report["submission_before_optin"] == 409
    )
    ledger, assay = report["ledger"], report["assay"]
    _check(
        ledger.keys() == {"feedback_remaining", "decisions_remaining"}
        and all(type(value) is int and value == 0 for value in ledger.values())
        and assay.keys() == {step[0] for step in _FEEDBACK133_CHECKPOINTS}
    )
    checkpoints = {}
    for name, _, _, hits, excluded, receipt in _FEEDBACK133_CHECKPOINTS:
        row = assay[name]
        _check(
            row.keys() == {"requests", "advice_hits", "memory_excluded", "feedback_receipt"}
            and type(row["requests"]) is int
            and row["requests"] == 4
            and type(row["advice_hits"]) is int
            and 0 <= row["advice_hits"] <= row["requests"]
            and row["advice_hits"] == hits
            and type(row["memory_excluded"]) is bool
            and row["memory_excluded"] is excluded
            and type(row["feedback_receipt"]) is bool
            and row["feedback_receipt"] is receipt
        )
        checkpoints[name] = {
            **row,
            "memory_excluded": int(row["memory_excluded"]),
            "feedback_receipt": int(row["feedback_receipt"]),
        }
    return {
        "sessions": report["sessions"],
        "requests": sum(row["requests"] for row in checkpoints.values()),
        "advice_hits": sum(row["advice_hits"] for row in checkpoints.values()),
        "checkpoints": checkpoints,
        "ledger": dict(ledger),
        "submission_before_optin": report["submission_before_optin"],
    }


def _advice134(summary: Record, a: Record, b: Record, stopped: Record, *, hashes: Record) -> Record:
    """Recompute the first complete pair and keep the terminal request missing."""
    names = {path.rsplit("/", 1)[-1]: digest for path, digest in hashes.items()}
    _check(set(names) == {"summary.json", "S1-A.json", "S1-B.json", "S2-B.json"})
    _check(
        all(
            summary["hashes"][name] == names[name]
            for name in ("S1-A.json", "S1-B.json", "S2-B.json")
        )
    )
    _check(
        (summary["revision"], summary["protocol"], summary["status"], summary["stop"])
        == ("9ab9e42", "suggestion_exploratory.1", "partial_unpublished", "http_503")
        and (a["request_id"], b["request_id"], stopped["request_id"]) == ("S1-A", "S1-B", "S2-B")
        and summary["unattempted"] == ["S2-A"]
    )
    _counts(
        summary,
        "planned sent completed missing wins_A wins_B ties unresolved max_output_tokens_requested",
    )
    fields_a = a["judgement"]["field_pass"]
    fields_b = b["judgement"]["field_pass"]
    usage_a, usage_b = a["usage"], b["usage"]
    inputs = [usage_a["input_tokens"], usage_b["input_tokens"]]
    outputs = [usage_a["output_tokens"], usage_b["output_tokens"]]
    _check(
        all(row["status"] == 200 and row["judgement"]["result"] == "correct" for row in (a, b))
        and fields_a.keys() == fields_b.keys()
        and len(fields_a) == 5
        and all(type(v) is bool and v is True for v in (*fields_a.values(), *fields_b.values()))
        and all(type(v) is int for v in (*inputs, *outputs))
        and summary["matched_response_input_tokens"] == inputs
        and summary["matched_response_output_tokens_provider_reported"] == outputs
        and outputs[1] > summary["max_output_tokens_requested"]
        and stopped["status"] == 503
        and stopped["usage"] == {"input_tokens": None, "output_tokens": None, "total_tokens": None}
        and stopped["judgement"]["result"] == "unscorable"
        and stopped["judgement"]["field_pass"] == {}
    )
    sent = len((a, b, stopped))
    completed = sum(row["status"] == 200 for row in (a, b, stopped))
    unattempted, unresolved = len(summary["unattempted"]), int(stopped["status"] == 503)
    missing, ties = unattempted + unresolved, int(all(fields_a.values()))
    wins_a = wins_b = 0
    unknown_pairs = min(unattempted, unresolved)
    _check(
        (sent, completed, missing, ties, unresolved) == (3, 2, 2, 1, 1)
        and (summary["sent"], summary["completed"], summary["missing"])
        == (sent, completed, missing)
        and (summary["wins_A"], summary["wins_B"], summary["ties"], summary["unresolved"])
        == (wins_a, wins_b, ties, unresolved)
        and summary["planned"] == completed + missing
        and len(summary["pairs"]) == 2
        and summary["possible_A_wins"] == [wins_a, wins_a + unknown_pairs]
        and summary["possible_B_wins"] == [wins_b, wins_b + unknown_pairs]
        and summary["pairs"][0]["fields"] == len(fields_a)
        and summary["pairs"][0]["pair"] == "tie"
        and summary["pairs"][1]["pair"] == "unresolved"
    )
    return {
        "fields_no_advice": len(fields_a),
        "fields_with_advice": len(fields_b),
        "usage": {
            "no_advice": {"input": inputs[0], "output": outputs[0]},
            "with_advice": {"input": inputs[1], "output": outputs[1]},
        },
        "output_requested": summary["max_output_tokens_requested"],
        "stop_status": stopped["status"],
        "sent": sent,
        "completed": completed,
        "missing": missing,
        "unattempted": unattempted,
        "unknown_pairs": unknown_pairs,
        "wins": {
            "no_advice": wins_a,
            "with_advice": wins_b,
            "ties": ties,
            "unresolved": unresolved,
        },
        "possible_wins": {
            "no_advice_min": wins_a,
            "no_advice_max": wins_a + unknown_pairs,
            "with_advice_min": wins_b,
            "with_advice_max": wins_b + unknown_pairs,
        },
    }


def _sandbox92(
    observed: list[Record], retest: Record, budget: list[Record], *, hashes: Record
) -> Record:
    _check(len(hashes) == 3 and len(observed) == 6 and len(budget) == 2)
    _check(all(type(row["matches_expected"]) is bool for row in observed))
    _check(type(retest["matches_expected"]) is bool and retest["matches_expected"] is True)
    _check(all(type(row["truncated"]) is bool for row in budget))
    matches = sum(row["matches_expected"] for row in observed)
    truncated = sum(row["truncated"] for row in budget)
    return {
        "observed_cases": len(observed),
        "observed_matches": matches,
        "observed_mismatches": len(observed) - matches,
        "error_case_retests": 1,
        "error_case_retest_matches": int(retest["matches_expected"]),
        "traceback_budget_cases": len(budget),
        "traceback_truncated": truncated,
        "traceback_not_truncated": len(budget) - truncated,
    }


# 解析质量与恢复观察共用样本核对，恢复观察另核两种文档变体。


def _parse_recovery_metrics(report: Record, status: Counter, spans: Record) -> Record:
    pages = _counts(report["metrics"]["page"], "pages_with_content expected_pages")
    locations = _counts(report["metrics"]["segment"], "location_hits location_denominator")
    _check(
        pages["pages_with_content"] <= pages["expected_pages"]
        and locations["location_hits"] <= locations["location_denominator"]
        and status["empty_result"] == report["metrics"]["document"]["empty_result_runs"]
    )
    variants = {"vector_text": Counter(), "raster_scan": Counter()}
    documents: dict[str, set[str]] = {}
    for sample in report["samples"]:
        sample_id = sample["sample"]
        _check(isinstance(sample_id, str) and sample_id[-1:] in {"V", "R"})
        variant = "vector_text" if sample_id[-1] == "V" else "raster_scan"
        seen = documents.setdefault(sample_id[:-1], set())
        _check(sample_id[-1] not in seen)
        seen.add(sample_id[-1])
        sample_segments = _counts(
            sample["metrics"]["segment"],
            "exact_text_hits missing_segments expected_segments location_hits location_failures",
        )
        sample_segments["location_denominator"] = (
            sample_segments["location_hits"] + sample_segments["location_failures"]
        )
        sample_pages = _counts(sample["metrics"]["page"], "pages_with_content expected_pages")
        values = variants[variant]
        values.update(sample_segments)
        values.update(sample_pages)
        values["empty_result_runs"] += int(sample["status"] == "empty_result")
    _check(bool(documents) and all(versions == {"V", "R"} for versions in documents.values()))
    for values in variants.values():
        _check(
            values["exact_text_hits"] + values["missing_segments"] == values["expected_segments"]
        )
    totals = {**pages, **locations, "empty_result_runs": status["empty_result"]}
    for key, count in (_pick(spans, "exact_text_hits missing_segments") | totals).items():
        _check(sum(v[key] for v in variants.values()) == count)
    fields = (
        "exact_text_hits expected_segments pages_with_content expected_pages "
        "empty_result_runs location_hits location_denominator"
    )
    return totals | {variant: _pick(values, fields) for variant, values in variants.items()}


def _parse(
    fast: Record,
    mineru: Record,
    *,
    hashes: Record,
    registration: str = "parse-quality91.v1",
) -> Record:
    _check(len(hashes) == 2 and fast["registration_short"] == mineru["registration_short"])
    _check(registration in {"parse-quality91.v1", "parse-recovery179.v1"})
    _check([s["sample"] for s in fast["samples"]] == [s["sample"] for s in mineru["samples"]])
    result = {}
    for engine, report in (("fast_parse", fast), ("mineru_basic", mineru)):
        _check(report["engine"] == engine and report["registration"] == registration)
        runs = _counts(report, "planned_runs attempted_runs not_run")
        status = Counter(s["status"] for s in report["samples"])
        errors = status["visible_error"]
        _check(runs["planned_runs"] == status.total() == runs["attempted_runs"] + runs["not_run"])
        _check(
            runs["not_run"] == status["not_run"]
            and errors == report["metrics"]["document"]["visible_error_runs"]
        )
        spans = _counts(
            report["metrics"]["segment"],
            "exact_text_hits missing_segments measured_segment_observations",
        )
        _check(
            spans["exact_text_hits"] + spans["missing_segments"]
            == spans["measured_segment_observations"]
        )
        result[engine] = runs | {"errors": errors}
        _check(
            bool(spans["measured_segment_observations"])
            == bool(status["scored"] or status["empty_result"])
        )
        if spans["measured_segment_observations"]:
            result[engine].update(spans)
        if registration == "parse-recovery179.v1":
            result[engine].update(_parse_recovery_metrics(report, status, spans))
    return result


def _parse_recovery179(fast: Record, mineru: Record, *, hashes: Record) -> Record:
    return _parse(fast, mineru, hashes=hashes, registration="parse-recovery179.v1")


# 记忆候选、工具路由与主图运行。

MEMORY_ARMS = ("folio_existing", "langmem_native", "mem0_native")


def _memory(report: Record, *, hashes: Record) -> Record:
    _check(
        len(hashes) == 1
        and report["equal_query_budget"] is True
        and report["model_extraction"] == "not_run"
    )
    result = {}
    for arm in MEMORY_ARMS:
        data = report["arms"][arm]
        exact = _counts(data["exact"], "found total")
        _check(exact["total"] == len(data["rows"]) == data["counters"]["query_calls"])
        _check(exact["found"] == sum(r["exact"] is True for r in data["rows"]))
        result[arm] = exact
    _check(len({v["total"] for v in result.values()}) == 1)
    return result


def _loop(report: Record, *, hashes: Record) -> Record:
    _check(
        len(hashes) == 1
        and report["outcomes_verified"] is True
        and report["model_quality"] == "not_measured"
    )
    names = {"codex-attempt1.json", "pi-attempt1.json", "hermes-attempt4.json"}
    _check(names <= report["digests"].keys() and isinstance(report["hermes_stage_gaps"], list))
    return {
        "probes": len(names & report["digests"].keys()),
        "hermes_gaps": len(report["hermes_stage_gaps"]),
    }


def _selection(before: Record, after: Record, pairs: list[Record], *, hashes: Record) -> Record:
    _check(len(hashes) == 3 and len({p["id"] for p in pairs}) == len(pairs))
    result = {}
    for side, report in (("before", before), ("after", after)):
        cases = {
            c["id"]: None if c["ambiguous"] else c["top_set_exact"]
            for c in report["cases"]
            if c["status"] == "measured"
        }
        _check(len(cases) == report["measured_case_count"] == len(pairs))
        _check(all(v is None or type(v) is bool for v in cases.values()))
        _check(all(cases[p["id"]] is p[f"{side}_exact"] for p in pairs))
        exact = _counts(report["top_set_exact"], "numerator denominator")
        _check(exact["numerator"] == sum(v is True for v in cases.values()))
        _check(exact["denominator"] == sum(type(v) is bool for v in cases.values()))
        result[side] = exact | {
            "ambiguous": len(cases) - exact["denominator"],
            "not_run": _counts(report["slash_holdout_not_run"], "count")["count"],
            **_counts(report["caps"], "injected_prompt_limit_violations"),
        }
        _check(report["case_count"] == len(cases) + result[side]["not_run"] == len(report["cases"]))
    _check(all((p["before_exact"] is None) == (p["after_exact"] is None) for p in pairs))
    result["wins"] = sum(p["before_exact"] is False and p["after_exact"] is True for p in pairs)
    result["losses"] = sum(p["before_exact"] is True and p["after_exact"] is False for p in pairs)
    return result


def _intent(report: Record, *, hashes: Record) -> Record:
    _check(next(iter(hashes)).endswith(f"/intent104-{report['builds'][-1]}/diagnostics.json"))
    _check(
        report["inputs"] == "no_llm"
        and report["formal_gate"] is False
        and len(report["builds"]) == 3
    )
    result = {}
    for name, row in zip(
        ("routing_development", "second_reviewer_discovery"), report["slices"], strict=True
    ):
        _check(row["family"] == name)
        counts = _counts(row, "eligible ineligible")
        for field, limit in (("false_deny", "eligible"), ("false_offer", "ineligible")):
            values = row[field]
            _check(
                isinstance(values, list)
                and len(values) == 3
                and all(type(v) is int and 0 <= v <= counts[limit] for v in values)
            )
            counts[field] = values
        result[name] = counts
    return result


def _steering(report: Record, *, hashes: Record) -> Record:
    _check(
        next(iter(hashes)).endswith(f"/runtime98-{report['revision']}/21-steering-01-review.json")
    )
    pair = report["paired"]
    _check(pair["group_key"] == "21.steering" and pair["decision"] == "rollback_to_control")
    _check((pair["control_arm"], pair["candidate_arm"]) == ("busy", "queue"))
    row = _counts(
        pair,
        "control_success_count candidate_success_count paired_trial_count negative_control_count negative_control_misses",
    )
    _check(
        row["paired_trial_count"]
        == pair["candidate_trial_count"]
        == pair["control_trial_count"]
        == _total(pair["pair_outcomes"])
    )
    _check(row["negative_control_misses"] <= row["negative_control_count"])
    return row | _counts(report["candidate_detail"], "duplicate_count")


def _team175(report: Record, *, hashes: Record) -> Record:
    _check(
        len(hashes) == 1
        and report["revision"] == "05e4a94"
        and report["protocol"] == "team175-local-1"
        and report["engine_source"] == "local_graph_with_synthetic_tool_and_model"
        and report["scoring"] == "conditional_per_arm_registered_expectations"
        and report["recount"] == "local_calls_separate_identical_inputs"
        and set(report["arms"]) == {"single", "team"}
    )
    result = {}
    fields = "trials matched prompt_chars tool_calls recounted_model_calls unauthorized_writes provider_calls"
    for arm, raw in report["arms"].items():
        row = _counts(raw, fields)
        _check(row["matched"] <= row["trials"] and not row["provider_calls"])
        if arm == "team":
            row.update(
                _counts(raw, "timeout_recovered_conflict same_source_dedup write_intercepted")
            )
        result[arm] = row
    return result


def _preamble169(report: Record, *, hashes: Record) -> Record:
    _check(
        len(hashes) == 1 and report["head"] == "73ff2df" and report["baseline"] == "ui129a-ac6774f"
    )
    source = report["model_preamble"]
    pair = source["in_following_inputs_identical_3_tools"]
    _check(isinstance(pair, list) and len(pair) == 2)
    result = _pick(source, "host_progress_reinjected calls_first_comparison public")
    result.update(before=pair[0], after=pair[1])
    result.update(_pick(report["redaction"], "traces matches_in_traces"))
    _total(result)
    return result
