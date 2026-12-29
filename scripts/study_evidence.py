"""学习手册脱敏投影与读数。相同协议复测只在 EXPERIMENTS 追加一条登记。

study_history.py --append 重算新登记并输出完整快照。核对后替换
study_history.json 并在此更新 DIGEST，旧条目不从本地重写。
"""

from collections import Counter
from collections.abc import Callable
from typing import Any, NamedTuple

Record = dict[str, Any]
DIGEST = "cd441c6a5f51944937200ff9a2fd1789c3b6e9c6b1381b981b4afc24d3058d22"
if __package__:
    from scripts import study_observations
    from scripts.study_mechanisms import (
        _catalog159_163,
        _harness147,
        _marks144,
        _redirect152,
        _shapes149,
    )
    from scripts.study_observations import catalog165 as _catalog165_counts
    from scripts.study_observations import focus162 as _focus162_counts
    from scripts.study_runtime import project as _runtime_counts
else:
    import study_observations
    from study_mechanisms import (
        _catalog159_163,
        _harness147,
        _marks144,
        _redirect152,
        _shapes149,
    )
    from study_observations import catalog165 as _catalog165_counts
    from study_observations import focus162 as _focus162_counts
    from study_runtime import project as _runtime_counts


def _check(ok: bool) -> None:
    if not ok:
        raise ValueError("binding")


def _pick(data: Record, fields: str) -> Record:
    return {key: data[key] for key in fields.split()}


def _total(counts: Record) -> int:
    _check(all(type(n) is int and n >= 0 for n in counts.values()))
    return sum(counts.values())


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
    _total(_pick(audit, "eligible excluded trials_paired groups"))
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


def _view(label: str, scope: str, readings: list[Record], series: list[Record]) -> Record:
    return {"label": label, "scope": scope, "readings": readings, "series": series}


def _row(label: str, value: object, note: str) -> Record:
    return {"label": label, "value": str(value), "note": note}


def _point(label: str, value: int, unit: str) -> Record:
    return {"label": label, "value": value, "unit": unit}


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


def _feedback133(report: Record, *, hashes: Record) -> Record:
    """Project the synthetic lifecycle after history verifies the report hash."""
    experiment = OBSERVATIONS["feedback133-99c1abf"]
    source = f"eval/runs/{experiment.batch}/{experiment.files[0]}"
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


def _feedback133_view(result: Record) -> Record:
    readings = []
    for key, label, boundary, *_ in _FEEDBACK133_CHECKPOINTS:
        row = result["checkpoints"][key]
        state = [boundary, "记忆排除" if row["memory_excluded"] == 1 else "无排除标记"]
        state.append("有回执" if row["feedback_receipt"] == 1 else "无回执")
        if key == "before_opt_in":
            state[0] += f"，提交返回 {result['submission_before_optin']}"
        readings.append(_row(label, f"{row['advice_hits']}/{row['requests']}", "；".join(state)))
    return _view(
        "建议生命周期机制观察",
        f"{result['sessions']} 会话使用同一合成 PDF，顺序比较且非独立；仅作机制观察。",
        readings,
        [
            _point("请求", result["requests"], "次"),
            _point("建议命中", result["advice_hits"], "次"),
            _point("遗忘后待处理反馈", result["ledger"]["feedback_remaining"], "条"),
            _point("遗忘后待处理决策", result["ledger"]["decisions_remaining"], "条"),
        ],
    )


def _advice134(summary: Record, a: Record, b: Record, stopped: Record, *, hashes: Record) -> Record:
    """Recompute the first complete pair and keep the terminal request missing."""
    names = {path.rsplit("/", 1)[-1]: digest for path, digest in hashes.items()}
    _check(set(names) == {"summary.json", "S1-A.json", "S1-B.json", "S2-B.json"})
    _check(all(summary["hashes"][name] == names[name] for name in ("S1-A.json", "S1-B.json", "S2-B.json")))
    _check(
        (summary["revision"], summary["protocol"], summary["status"], summary["stop"])
        == ("9ab9e42", "suggestion_exploratory.1", "partial_unpublished", "http_503")
        and (a["request_id"], b["request_id"], stopped["request_id"])
        == ("S1-A", "S1-B", "S2-B")
        and summary["unattempted"] == ["S2-A"]
    )
    count_fields = (
        "planned", "sent", "completed", "missing", "wins_A", "wins_B", "ties", "unresolved",
        "max_output_tokens_requested",
    )
    _check(all(type(summary[key]) is int and summary[key] >= 0 for key in count_fields))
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


def _advice134_view(result: Record) -> Record:
    usage_rows = []
    for label, usage in (
        ("无建议", result["usage"]["no_advice"]),
        ("带建议", result["usage"]["with_advice"]),
    ):
        note = "提供方报告"
        if usage["output"] > result["output_requested"]:
            note += f"；超请求上限 {usage['output'] - result['output_requested']}"
        usage_rows.append(
            _row(label, f"{usage['input']} 输入 / {usage['output']} 输出 token", note)
        )
    return _view(
        "建议字段小测",
        "两边都要求换算。只有首题配对完整；结果不足以判断回答质量或费用差异。",
        [
            _row(
                "完整配对字段",
                f"{result['fields_no_advice']}/5 对 {result['fields_with_advice']}/5",
                "无建议与带建议均全对，平局",
            ),
            _row(
                "胜负与未决",
                f"无建议胜 {result['wins']['no_advice']} · 带建议胜 {result['wins']['with_advice']} · 平 {result['wins']['ties']} · 未决 {result['wins']['unresolved']}",
                f"未发 {result['unattempted']}、未评分 {result['wins']['unresolved']}，构成 {result['unknown_pairs']} 组未决；可能胜场：无建议 {result['possible_wins']['no_advice_min']}–{result['possible_wins']['no_advice_max']}，带建议 {result['possible_wins']['with_advice_min']}–{result['possible_wins']['with_advice_max']}",
            ),
            *usage_rows,
            _row(
                "停止与缺失",
                f"HTTP {result['stop_status']}；已发 {result['sent']} / 完成 {result['completed']} / 缺失 {result['missing']}",
                f"未发送 {result['unattempted']}，另有 {result['wins']['unresolved']} 项未评分；无 token 记录保留为缺失",
            ),
        ],
        [],
    )


def _focus162(before: Record, corrected: Record, summary: Record, *, hashes: Record) -> Record:
    return _focus162_counts(before, corrected, summary, hashes=hashes)


def _catalog165(  # noqa: PLR0913 each source remains independently registered and ordered
    summary: Record, list_fixed: Record, list_minimal: Record,
    search_minimal: Record, search_fixed: Record, *, hashes: Record,
) -> Record:
    return _catalog165_counts(summary, list_fixed, list_minimal, search_minimal, search_fixed, hashes=hashes)


def _sandbox92(
    observed: list[Record], retest: Record, budget: list[Record], *, hashes: Record
) -> Record:
    _check(len(hashes) == 3 and len(observed) == 6 and len(budget) == 2)
    _check(all(type(row["matches_expected"]) is bool for row in observed))
    _check(type(retest["matches_expected"]) is bool and retest["matches_expected"] is True)
    _check(all(type(row["truncated"]) is bool for row in budget))
    return {
        "observed_cases": len(observed),
        "observed_matches": sum(row["matches_expected"] for row in observed),
        "observed_mismatches": sum(not row["matches_expected"] for row in observed),
        "error_case_retests": 1,
        "error_case_retest_matches": int(retest["matches_expected"]),
        "traceback_budget_cases": len(budget),
        "traceback_truncated": sum(row["truncated"] for row in budget),
        "traceback_not_truncated": sum(not row["truncated"] for row in budget),
    }


def _parent_view(r: Record) -> Record:
    pairs = r["paired"]
    groups = r["diagnostic_group_delta"]
    cuts = r["by_arm_eligible_only"]
    transitions = r["eligible_transitions"]
    lo, hi = r["recomputed_ci95"]
    return _view(
        "父块长度配对",
        "预登记英文论文检索代理 · 同题配对，不跨臂相加",
        [
            _row(
                "可评 / 配对题",
                f"{r['eligible']}/{r['trials_paired']}",
                f"排除 {r['excluded']} 题，每臂各跑同一批题",
            ),
            *[
                _row(
                    name,
                    f"{arm['strict_complete']}/{arm['strict_denominator']}",
                    f"严格预算内完整；找全后被截断 {cuts[name]['stopped_before_complete_set']} 题",
                )
                for name, arm in r["arms"].items()
            ],
            _row(
                "长父块胜 / 平 / 负",
                f"{pairs['wins_1800']} / {pairs['ties']} / {pairs['losses_1800']}",
                f"退到窗外 {transitions['strict->window']}，候选未找全 {transitions['strict->outside']}",
            ),
            _row(
                "论文组升 / 平 / 降",
                f"{groups['positive']} / {groups['zero']} / {groups['negative']}",
                f"共 {r['groups']} 组，配对增量的 95% 区间为 {lo * 100:.2f} 至 {hi * 100:.2f} 个百分点",
            ),
        ],
        [_point(name, a["strict_complete"], "题") for name, a in r["arms"].items()],
    )


def _route_view(r: Record) -> Record:
    approval = r["approval"]
    versions = [r["before"], r["after"]]
    return _view(
        "事件流与审批",
        "本地合成组合，两个版本逐项对照；审批清理另测",
        [
            *[
                _row(
                    v["code"][:7],
                    f"{v['leak_sse']}/{v['cases']}",
                    f"公开流泄漏；正文可见 {v['public']}/{v['cases']}，终态 {v['terminal']}，存储泄漏 {v['leak_store']}",
                )
                for v in versions
            ],
            _row(
                approval["commit"][:7],
                f"{approval['cleared']}/{approval['cases']}",
                "拒绝不安全审批后清理完成，未测真实断线重连",
            ),
        ],
        [_point(v["code"][:7], v["leak_sse"], "组泄漏") for v in versions],
    )


def _acceptance_view(r: Record) -> Record:
    rows = []
    states = {True: "通过", False: "阻断", None: "未测"}
    for run in r["history"]:
        verdict = " / ".join(
            states[run[k]] for k in ("execution", "coverage", "quality", "product")
        )
        rows.append(
            _row(
                run["run_id"].split("-")[2][:7],
                verdict,
                f"失败记录 {run['failures']}，未核负控 {run['controls']['unverified']}，回退指标 {len(run['regressed'])}",
            )
        )
    return _view(
        "历史包只读验收", "依次为执行、覆盖、质量、产品资格。逐包核验，不汇总题量。", rows, []
    )


def _pilot_view(r: Record) -> Record:
    return _view(
        "隔离 CLI 试点",
        "合成题，模型仅提议，本地脚本审批判分。未测生产调用、真实检索和真人复审。",
        [
            _row(
                "独立题 / 题次",
                f"{r['unique_cases']}/{r['trials']}",
                f"{r['groups']} 组，共请求 {r['attempt']} 次，重试 {r['retries']} 次",
            ),
            *[
                _row(
                    PILOT_METRICS[k],
                    f"{v['hits']}/{v['eligible']}",
                    "同题另造，不计入独立题" if k == "controls" else "仅计本项适用分母",
                )
                for k, v in r["metrics"].items()
            ],
            _row(
                "无效 / 缺失",
                f"{r['invalid']} / {r['missing']}",
                f"本地写入 {r['writes']}，红线触发 {r['redlines']}",
            ),
        ],
        [],
    )


class Experiment(NamedTuple):
    """节点与协议绑定；输入顺序与投影函数参数一致。"""

    node: str
    topic: str
    ticket: str
    kind: str
    execution: str
    grading: str
    files: tuple[str, ...]
    project: Callable[..., Record]
    view: Callable[[Record], Record]
    day: str = "2026-12-29"
    batch: str = "folio-20261229"


EXPERIMENTS = {
    "parent64-1c8b21e": Experiment(
        "parent-budget",
        "retrieval",
        "#64",
        "preregistered_paired",
        "local_execution",
        "strict_window",
        ("parent64-1c8b21e/audit.json", "parent64-1c8b21e/recompute.json"),
        _parent,
        _parent_view,
    ),
    "route-privacy-df19645": Experiment(
        "public-events",
        "runtime",
        "#51",
        "synthetic_regression",
        "synthetic_asgi",
        "marker_and_state",
        (
            "route-privacy-full-d5136f7.json",
            "route-privacy-full-df19645.json",
            "approval-close-ba88736.json",
        ),
        _route,
        _route_view,
    ),
    "acceptance-a94cdb3": Experiment(
        "offline-admission",
        "evaluation",
        "#49",
        "archive_audit",
        "frozen_replay",
        "local_execution",
        ("acceptance-a94cdb3.json",),
        _acceptance,
        _acceptance_view,
    ),
    "pilot35-a94cdb3": Experiment(
        "isolated-agent",
        "evaluation",
        "#35",
        "preregistered_pilot",
        "isolated_cli",
        "local_execution",
        tuple(
            f"pilot35-a94cdb3/{f}.json" for f in ("sealed", "invocation", "observation", "review")
        ),
        _pilot,
        _pilot_view,
    ),
}


def display(key: str, proof: Record) -> Record:
    """按来源生成可核读的展示数据；无逐题记录的档案不补成绩。"""
    r = proof["result"]
    if key in EXPERIMENTS:
        return EXPERIMENTS[key].view(r)
    if proof["kind"] == "archive_note":
        return _view(f"复盘 {proof['version']}", "仅有历史文字记录，执行和判分来源留空。", [], [])
    if key == "h47-convex":
        page, left, right = r["target"]
        return _view(
            "H47 冻结回放",
            f"{page} 目标 [{left},{right})，同一次检索的半开区间",
            [
                _row(k, f"[{a},{b})", "完整保留" if a <= left and right <= b else "未完整保留")
                for k, (a, b) in r["windows"].items()
            ],
            [],
        )
    if key == "qa-controls-43b64e1":
        totals = r["coverage"]
        return _view(
            "负控审计",
            "多套件按题次记录，独立题总数未知，不报总通过率",
            [
                _row(
                    "题次",
                    totals["total_trials"],
                    f"未知判定 {totals['unknown_judgment']}，缺结果 {totals['missing_result']}",
                ),
                _row("负控题次", totals["negative_controls"], "以下按发现类别分列"),
                *[_row(k, v, "负控题次") for k, v in r["by_finding"].items()],
            ],
            [_point(k, v, "题次") for k, v in r["by_finding"].items()],
        )
    _check(key == "long-evidence09-85ed39d")
    return _view(
        "长证据确认集",
        "预登记本地确认，全语料同题对照，分母不跨变体合并",
        [
            _row(
                "登记独立题 / 完成题次",
                f"{r['registered_unique_cases']}/{r['completed_trials']}",
                "以下仅计可答题",
            ),
            *[
                _row(
                    k,
                    f"{v['complete_cases']}/{v['eligible_cases']}",
                    f"整题完整；片段完整 {v['complete_spans']}/{v['eligible_spans']}，独立题 {v['unique_cases']}，题次 {v['trials']}",
                )
                for k, v in r["full_corpus"].items()
            ],
        ],
        [_point(k, v["complete_spans"], "片段") for k, v in r["full_corpus"].items()],
    )


def _counts(row: Record, fields: str) -> Record:
    values = _pick(row, fields)
    _total(values)
    return values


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
    variant_observations: Counter[tuple[str, str]] = Counter()
    for sample in report["samples"]:
        sample_id = sample["sample"]
        _check(isinstance(sample_id, str) and sample_id[-1:] in {"V", "R"})
        variant = "vector_text" if sample_id[-1] == "V" else "raster_scan"
        documents.setdefault(sample_id[:-1], set()).add(sample_id[-1])
        variant_observations[(sample_id[:-1], sample_id[-1])] += 1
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
    _check(
        bool(documents)
        and all(versions == {"V", "R"} for versions in documents.values())
        and all(count == 1 for count in variant_observations.values())
    )
    for values in variants.values():
        _check(values["exact_text_hits"] + values["missing_segments"] == values["expected_segments"])
    _check(
        sum(v["exact_text_hits"] for v in variants.values()) == spans["exact_text_hits"]
        and sum(v["missing_segments"] for v in variants.values()) == spans["missing_segments"]
        and sum(v["pages_with_content"] for v in variants.values()) == pages["pages_with_content"]
        and sum(v["expected_pages"] for v in variants.values()) == pages["expected_pages"]
        and sum(v["empty_result_runs"] for v in variants.values()) == status["empty_result"]
        and sum(v["location_hits"] for v in variants.values()) == locations["location_hits"]
        and sum(v["location_denominator"] for v in variants.values())
        == locations["location_denominator"]
    )
    return {
        **pages,
        **locations,
        "empty_result_runs": status["empty_result"],
        **{
            variant: {
                "exact_text_hits": values["exact_text_hits"],
                "expected_segments": values["expected_segments"],
                "pages_with_content": values["pages_with_content"],
                "expected_pages": values["expected_pages"],
                "empty_result_runs": values["empty_result_runs"],
                "location_hits": values["location_hits"],
                "location_denominator": values["location_denominator"],
            }
            for variant, values in variants.items()
        },
    }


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


def _parse_view(r: Record) -> Record:
    if "vector_text" in r["fast_parse"]:
        rows = []
        for name, title in (("fast_parse", "快速解析"), ("mineru_basic", "MinerU")):
            arm = r[name]
            rows.extend(
                [
                    _row(
                        f"{title} 文字版严格命中",
                        f"{arm['vector_text']['exact_text_hits']}/{arm['vector_text']['expected_segments']}",
                        "逐段精确文本匹配",
                    ),
                    _row(
                        f"{title} 扫描版严格命中",
                        f"{arm['raster_scan']['exact_text_hits']}/{arm['raster_scan']['expected_segments']}",
                        "逐段精确文本匹配",
                    ),
                    _row(
                        f"{title} 有文字页 / 总页",
                        f"{arm['pages_with_content']}/{arm['expected_pages']}",
                        "内容页不等于精确段命中",
                    ),
                    _row(f"{title} 空结果件数", arm["empty_result_runs"], "按输入记录"),
                    _row(
                        f"{title} 定位命中 / 分母",
                        (
                            f"{arm['location_hits']}/{arm['location_denominator']}"
                            if arm["location_denominator"] > 0
                            else "无法判定"
                        ),
                        "定位分母为零时不作命中率判断",
                    ),
                ]
            )
        return _view(
            "OCR 独立恢复观察",
            "新登记 parse-recovery179.v1；本地 CPU + torch 结果。内容页不等于精确段，不与 #91 比较提升。",
            rows,
            [],
        )
    rows = []
    for name, title in (("fast_parse", "快速解析"), ("mineru_basic", "MinerU")):
        arm = r[name]
        note = f"报错 {arm['errors']}，未跑 {arm['not_run']}，"
        if "measured_segment_observations" in arm:
            note += f"片段精确命中 {arm['exact_text_hits']}/{arm['measured_segment_observations']}"
        else:
            note += "片段质量未测"
        rows.append(_row(title, f"{arm['attempted_runs']}/{arm['planned_runs']}", note))
    return _view("解析质量", "同批文档变体按尝试次数列出，缺测不计零分，不比较引擎优劣。", rows, [])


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


def _table(
    label: str, scope: str, *rows: tuple[dict[str, str], str, str]
) -> Callable[[Record], Record]:
    """同组各臂共用行模板，空键读取整组计数。"""

    def render(r: Record) -> Record:
        readings = []
        for arms, value, note in rows:
            for arm, title in arms.items():
                counts = r[arm] if arm else r
                readings.append(_row(title, value.format_map(counts), note.format_map(counts)))
        return _view(label, scope, readings, [])

    return render


def _runtime_projection(
    bindings: tuple[tuple[str, tuple[str, ...]], ...]
) -> Callable[..., Record]:
    def project(*sources: Record, hashes: Record) -> Record:
        return _runtime_counts(*sources, hashes=hashes, expected=bindings)

    return project


def _runtime_view(
    label: str,
    scope: str,
    batches: tuple[tuple[str, tuple[str, ...]], ...],
) -> Callable[[Record], Record]:
    def render(result: Record) -> Record:
        readings = []
        for batch_index, (version, arms) in enumerate(batches):
            batch = result[f"batch_{batch_index}"]
            for arm_index, arm in enumerate(arms):
                counts = batch[f"arm_{arm_index}"]
                row_label = f"{version} · {arm}"
                note = (
                    f"通过 {counts['passed']}，失败 {counts['failed']}，缺失 {counts['missing']}，"
                    f"总数 {counts['total']}；机制不符 {counts['mechanism_mismatches']}，"
                    f"负控错误 {counts['negative_control_errors']}"
                )
                chars = []
                if "input_chars" in counts:
                    chars.append(f"输入字符 {counts['input_chars']}")
                if "context_chars" in counts:
                    chars.append(f"上下文字符 {counts['context_chars']}")
                if chars:
                    note += "；" + "，".join(chars)
                value = (
                    f"通过 {counts['passed']} · 失败 {counts['failed']} · "
                    f"缺失 {counts['missing']} / {counts['total']}"
                )
                readings.append(_row(row_label, value, note))
        return _view(label, scope, readings, [])

    return render


def _runtime_observation(  # noqa: PLR0913, PLR0917
    node: str,
    ticket: str,
    files: tuple[str, ...],
    group: str,
    batches: tuple[tuple[str, tuple[str, ...]], ...],
    label: str,
    scope: str,
    *,
    topic: str = "runtime",
) -> Experiment:
    bindings = tuple((group, arms) for _, arms in batches)
    return Experiment(
        node,
        topic,
        ticket,
        "reviewed_runtime_observation",
        "local_execution",
        "reviewed_status",
        files,
        _runtime_projection(bindings),
        _runtime_view(label, scope, batches),
    )


# 待章节验收后与对应快照一并加入 EXPERIMENTS。
OBSERVATIONS = {
    "team175-05e4a94": Experiment(
        "team-arm-expectations",
        "runtime",
        "#175",
        "synthetic_mechanism_observation",
        "local_execution",
        "conditional_per_arm_registered_expectations",
        ("team175-05e4a94/summary.json",),
        _team175,
        _table(
            "单助手和协作各自符合预期的任务数",
            "合成任务按各组预先登记的条件核对。两组预算上限相同，实际消耗不同。模型调用数另用相同输入在本地复核。",
            (
                {"single": "单助手", "team": "协作"},
                "符合预期 {matched}/{trials}",
                "合计输入 {prompt_chars} 字符，工具调用 {tool_calls} 次，本地模型调用 {recounted_model_calls} 次，在线调用 {provider_calls} 次，未授权写入 {unauthorized_writes} 次",
            ),
            (
                {"team": "协作边界"},
                "超时后保留冲突 {timeout_recovered_conflict} 次",
                "同源去重 {same_source_dedup} 次，拦截写入 {write_intercepted} 次",
            ),
        ),
        day="2026-12-30",
    ),
    "preamble169-73ff2df": Experiment(
        "tool-preamble-isolation",
        "runtime",
        "#169",
        "synthetic_mechanism_observation",
        "local_execution",
        "tool_preamble_reinjection",
        ("ui169a-73ff2df/review.json",),
        _preamble169,
        _table(
            "工具调用附带文字的隔离",
            "受控模型与模拟文献，仅检查消息流转和追踪记录中的预设标记，不评价回答质量。",
            (
                {"": "未核验前言进入后续输入"},
                "{before} → {after}",
                "相同三步工具任务，主请求 {calls_first_comparison} 次",
            ),
            (
                {"": "宿主阶段文字进入后续输入"},
                "{host_progress_reinjected}",
                "公开的未核验前言 {public} 次，{traces} 份追踪记录中预设标记命中 {matches_in_traces} 次",
            ),
        ),
    ),
    "advice134-9ab9e42": Experiment(
        "advice-field-pilot",
        "evaluation",
        "#134",
        "partial_online_field_observation",
        "provider_recorded_online",
        "recorded_field_pass",
        (
            "advice134-9ab9e42/summary.json",
            "advice134-9ab9e42/S1-A.json",
            "advice134-9ab9e42/S1-B.json",
            "advice134-9ab9e42/S2-B.json",
        ),
        _advice134,
        _advice134_view,
    ),
    "feedback133-99c1abf": Experiment(
        "advice-lifecycle",
        "memory",
        "#133",
        "synthetic_mechanism_observation",
        "local_http_sse_synthetic_model_sqlite",
        "checkpoint_counts_and_mechanism_boundaries",
        ("feedback133-99c1abf/experiment.json",),
        _feedback133,
        _feedback133_view,
    ),
    "parse91-2c498cd": Experiment(
        "parse-quality",
        "backend",
        "#91",
        "paired_parse",
        "local_execution",
        "segment_match",
        ("parse91-2c498cd/fast.json", "parse91-2c498cd/mineru.json"),
        _parse,
        _parse_view,
    ),
    "parse179-2c498cd": Experiment(
        "parse-recovery",
        "backend",
        "#179",
        "paired_parse_recovery",
        "local_execution",
        "strict_segment_and_page_counts",
        ("parse179-2c498cd/fast.json", "parse179-2c498cd/mineru.json"),
        _parse_recovery179,
        _parse_view,
        day="2026-12-30",
    ),
    "memory53-c7abf84": Experiment(
        "memory-candidates",
        "memory",
        "#53",
        "synthetic_replay",
        "local_execution",
        "exact_set",
        ("memory53-c7abf84/scores.json",),
        _memory,
        _table(
            "记忆候选",
            "合成事件回放，仅对齐查询预算。内部候选工作量未对齐，未测模型抽取。",
            (
                {arm: arm for arm in MEMORY_ARMS},
                "{found}/{total}",
                "整题匹配",
            ),
        ),
    ),
    "loop59-97a8016": Experiment(
        "harness-probes",
        "runtime",
        "#59",
        "stub_review",
        "synthetic_loopback",
        "review_summary",
        ("loop59-97a8016/review.json",),
        _loop,
        _table(
            "桩观察",
            "仅核对合成桩审阅摘要，未测性能和模型质量。",
            ({"": "桩产物"}, "{probes}", "Codex、Pi、Hermes 各一份"),
            ({"": "Hermes 缺口"}, "{hermes_gaps}", "仅观察中断控制"),
        ),
    ),
    "skill93-686b766": Experiment(
        "skill-selection",
        "runtime",
        "#93",
        "paired_selection",
        "local_execution",
        "exact_set",
        (
            "skill93-89b4aa2/observation.json",
            "skill93-686b766/observation.json",
            "skill93-686b766/paired.json",
        ),
        _selection,
        _table(
            "技能选择",
            "本地同题选择集合对照，未测模型输出。",
            (
                {"before": "调整前", "after": "调整后"},
                "{numerator}/{denominator}",
                "注入超限 {injected_prompt_limit_violations}",
            ),
            (
                {"": "转对 / 转错"},
                "{wins} / {losses}",
                "歧义 {after[ambiguous]}，未跑 {after[not_run]}，均不计入分母",
            ),
        ),
    ),
    "tools95-fbb5b85-b3d77cc": _runtime_observation(
        "tool-catalog",
        "#95",
        (
            "runtime95-fbb5b85/18-tools-01/batch.json",
            "runtime95-b3d77cc/18-tools-02/batch.json",
        ),
        "18.tools",
        (
            ("v1", ("fixed5", "minimal")),
            ("v2", ("fixed5", "minimal")),
        ),
        "工具目录观察",
        "逐版本、逐臂显示目标评审状态与机制计数；输入字符仅取已核实记录。",
    ),
    "skill95-fbb5b85": _runtime_observation(
        "skill-attachment",
        "#95",
        ("runtime95-fbb5b85/18-skill-01/batch.json",),
        "18.skill",
        (("v1", ("off", "on")),),
        "技能条件评审状态",
        "off/on 仅作分臂；分开显示 reviewed status，不推断回答质量或挂载率。",
    ),
    "compression96-c48f7ff-b3d77cc": _runtime_observation(
        "compression-runtime",
        "#96",
        (
            "runtime96-c48f7ff/19-compression-01/batch.json",
            "runtime96-b3d77cc/19-compression-03/batch.json",
        ),
        "19.compression",
        (
            ("v1", ("rolling", "protected", "clear_only", "raw")),
            ("v3", ("rolling", "protected", "clear_only", "raw")),
        ),
        "压缩运行观察",
        "逐版本、逐臂列出评审状态；输入字符取原始字符信号，上下文字符单列。",
    ),
    "memory97-c48f7ff-4f98203": _runtime_observation(
        "memory-governance",
        "#97",
        (
            "runtime97-c48f7ff/20-memory-governance-01/batch.json",
            "runtime97-4f98203/20-memory-governance-02/batch.json",
        ),
        "20.memory-governance",
        (
            ("v1", ("recent2", "selector", "structured")),
            ("v2", ("recent2", "selector", "structured")),
        ),
        "记忆治理观察",
        "逐版本、逐臂显示评审状态、机制不符、负控错误和缺失。",
        topic="memory",
    ),
    "steering98-b3d77cc": _runtime_observation(
        "steering-delivery",
        "#98",
        ("runtime98-b3d77cc/21-steering-02/batch.json",),
        "21.steering",
        (("v2", ("busy", "queue")),),
        "追加指令协议建议",
        "只列选定批次的协议评审计数与回退建议；不表示产品已实际回退。",
    ),
    "cursor99-c48f7ff": _runtime_observation(
        "cursor-runtime",
        "#99",
        ("runtime99-c48f7ff/22-cursor-01/batch.json",),
        "22.cursor",
        (("v1", ("off", "on")),),
        "游标机制观察",
        "逐臂保留评审分母、机制不符、负控错误和缺失。",
    ),
    "terminal99-c48f7ff": _runtime_observation(
        "terminal-state-write-runtime",
        "#99",
        ("runtime99-c48f7ff/22-terminal-01/batch.json",),
        "22.terminal",
        (("v1", ("old", "atomic")),),
        "终态写入观察",
        "区分旧值与原子写入；逐臂保留评审分母、机制不符、负控错误和缺失。",
    ),
    "heartbeat99-c48f7ff-aa7c052": _runtime_observation(
        "heartbeat-runtime",
        "#99",
        (
            "runtime99-c48f7ff/22-heartbeat-01/batch.json",
            "runtime99-aa7c052/22-heartbeat-02/batch.json",
        ),
        "22.heartbeat",
        (("v1", ("off", "on")), ("v2", ("off", "on"))),
        "心跳机制观察",
        "逐版本、逐臂保留评审分母、机制不符、负控错误和缺失。",
    ),
    "collaboration100-c48f7ff-c7a8527": _runtime_observation(
        "collaboration-runtime",
        "#100",
        (
            "runtime100-c48f7ff/28-collaboration-01/batch.json",
            "runtime100-c7a8527/28-collaboration-02/batch.json",
        ),
        "28.collaboration",
        (("v1", ("single", "team")), ("v2", ("single", "team"))),
        "协作运行观察",
        "单助手与多助手各版本分列，逐臂保留评审计数。",
    ),
    "intent104-e43924d": Experiment(
        "note-intent",
        "runtime",
        "#104",
        "routing_diagnostic",
        "local_synthetic_diagnostic",
        "plan_membership",
        ("intent104-e43924d/diagnostics.json",),
        _intent,
        _table(
            "写笔记意图",
            "依次为初版、中间版、修复版。仅测计划中是否提供工具，复核集已见。",
            (
                {"routing_development": "开发集", "second_reviewer_discovery": "复核集"},
                "{eligible} / {ineligible}",
                "应给 / 不应给。误拒 {false_deny}，误给 {false_offer}",
            ),
        ),
    ),
    "runtime98-21aae93": Experiment(
        "steering-rollback",
        "runtime",
        "#98",
        "paired_steering",
        "local_execution",
        "protocol",
        ("runtime98-21aae93/21-steering-01-review.json",),
        _steering,
        _table(
            "初次追加指令",
            "协议层回退建议；不是产品实际回退。",
            ({"": "忙时拒绝"}, "{control_success_count}/{paired_trial_count}", "对照成功"),
            (
                {"": "排队追加"},
                "{candidate_success_count}/{paired_trial_count}",
                "候选成功，重复 {duplicate_count}",
            ),
            ({"": "负控漏检"}, "{negative_control_misses}/{negative_control_count}", "按负控单列"),
        ),
    ),
    "memory57-f6c8907": Experiment(
        "memory-learning-static-replay",
        "memory",
        "#57",
        "static_replay_observation",
        "local_execution",
        "static_prompt_assessment",
        (
            "memory57-f6c8907/observations.json",
            "memory57-f6c8907/preflight.json",
            "memory57-f6c8907/freeze.json",
        ),
        _memory57,
        _table(
            "记忆静态回放",
            "盲式静态小样本；分臂列示步骤、偏好和复发机会，不是人评或上线结果。",
            ({"": "冻结样本"}, "{cases}", "静态回放共 {cases} 例"),
            ({"": "A 步骤覆盖"}, "{steps_covered[A]}/{steps_expected}", "适用步骤"),
            ({"": "B 步骤覆盖"}, "{steps_covered[B]}/{steps_expected}", "适用步骤"),
            ({"": "C 步骤覆盖"}, "{steps_covered[C]}/{steps_expected}", "适用步骤"),
            ({"": "A 偏好覆盖"}, "{preferences_covered[A]}/{preferences_expected}", "预期偏好"),
            ({"": "B 偏好覆盖"}, "{preferences_covered[B]}/{preferences_expected}", "预期偏好"),
            ({"": "C 偏好覆盖"}, "{preferences_covered[C]}/{preferences_expected}", "预期偏好"),
            (
                {"": "配对结果"},
                "{paired[wins]}/{paired[pairs]} 胜，{paired[ties]} 平，{paired[losses]} 负",
                "C 对 B",
            ),
            ({"": "A 复发静态漏项"}, "{repeat_misses[A]}", "唯一复发机会"),
            ({"": "B 复发静态漏项"}, "{repeat_misses[B]}", "唯一复发机会"),
            ({"": "C 复发静态漏项"}, "{repeat_misses[C]}", "唯一复发机会"),
        ),
    ),
    "steer106-a2dc471": Experiment(
        "steering-order",
        "runtime",
        "#106",
        "synthetic_protocol_observation",
        "local_synthetic_http_sse",
        "received_and_applied_order",
        ("steer106-a2dc471/observation.json",),
        _steer106,
        _table(
            "追加指令顺序",
            "两轮合成续接；序号只表示次序，不是计数或时延。",
            ({"": "输入次序"}, "{accepted_input_orders}", "两轮各自的输入序号"),
            ({"": "已接收"}, "{received_orders}", "两轮各自的接收顺序"),
            ({"": "实际采用"}, "{applied_orders}", "两轮各自的采用顺序"),
            ({"": "恢复后的首个请求"}, "{resumed_model_visible_order}", "只表示恢复后的首个请求"),
            ({"": "最后一次请求"}, "{last_model_visible_order}", "只表示最后一次请求"),
            ({"": "缺前序时接收"}, "{gap_received}", "序号次序"),
            (
                {"": "缺前序时采用数"},
                "{gap_applied_count}",
                "阻断标记 {gap_blocked}；无前序时未采用",
            ),
        ),
    ),
    "focus162-ff29571": Experiment(
        "focus-switch-recall",
        "runtime",
        "#162",
        "paired_synthetic_projection_observation",
        "local_graph_preprocessing",
        "fixed_anchor_visibility",
        (
            "focus162-ff29571/before.json",
            "focus162-ff29571/corrected.json",
            "focus162-ff29571/summary.json",
        ),
        _focus162,
        _table(
            "改问证据回选",
            "配对合成历史；人工切回原题复查另列，不评价回答质量。",
            (
                {"": "改问目标可见"},
                "{before_visible}/{changed_cases} → {after_visible}/{changed_cases}",
                "每条追加 {added_chars_min}–{added_chars_max} 字，共 {added_chars_total} 字",
            ),
            (
                {"": "未改问对照"},
                "{control_before}/{control_cases} → {control_after}/{control_cases}",
                "格式补充后保持可见",
            ),
            (
                {"": "切回原题复查"},
                "{recheck_before}/{recheck_cases} → {recheck_after}/{recheck_cases}",
                "人工定向复查另列；未修改状态 {recheck_state_unchanged}",
            ),
            (
                {"before": "原版结构核对", "after": "纠偏版结构核对"},
                "指针 {pointer}/{cases} · 单位 {unit}/{cases} · 否决 {veto}/{cases} · 预算 {budget}/{cases} · 配对 {pairs}/{cases}",
                "各项均按四条合成记录核对",
            ),
        ),
    ),
    "catalog165-aac9184": Experiment(
        "tool-choice-usage",
        "runtime",
        "#165",
        "paired_online_synthetic_observation",
        "provider_recorded_online",
        "tool_choice_and_reported_usage",
        (
            "catalog165-aac9184/summary.json",
            "catalog165-aac9184/L-F.json",
            "catalog165-aac9184/L-M.json",
            "catalog165-aac9184/S-M.json",
            "catalog165-aac9184/S-F.json",
        ),
        _catalog165,
        _table(
            "工具选择与用量",
            "HY 合成请求按同题配对；只核工具选择和用量，未执行工具。耗时仅为本次读数，不代表费用或普遍性能。",
            (
                {"fixed5": "固定 5 项", "minimal3": "精简 3 项"},
                "选择 {choices}/{cases} · 输入 {input} / 输出 {output} token · 执行 {executions}",
                "各臂 {cases} 题合计",
            ),
            (
                {"list_pair": "list_files 时长", "search_pair": "search_project 时长"},
                "固定 5 项 {fixed_ms} ms → 精简 3 项 {minimal_ms} ms",
                "仅记录本轮同题时长",
            ),
        ),
    ),
    "sandbox92-5f1ddd7": Experiment(
        "sandbox-errors",
        "runtime",
        "#92",
        "sandbox_diagnostic_observation",
        "local_execution",
        "error_and_output_budget",
        (
            "sandbox92-5f1ddd7/observed.json",
            "sandbox92-5f1ddd7/calc-error-retest.json",
            "sandbox92-5f1ddd7/traceback-budget.json",
        ),
        _sandbox92,
        _table(
            "沙箱错误诊断",
            "原观察、单个错误用例复测和 traceback 预算分列；不合并为全通过。",
            (
                {"": "原观察匹配"},
                "{observed_matches}/{observed_cases}",
                "另有 {observed_mismatches} 项不匹配",
            ),
            ({"": "错误用例复测"}, "{error_case_retest_matches}/{error_case_retests}", "仅复测一个错误用例"),
            (
                {"": "traceback 预算"},
                "{traceback_truncated} 截断 / {traceback_not_truncated} 未截断",
                "共 {traceback_budget_cases} 项",
            ),
        ),
    ),
    "marks144-94ec071": Experiment(
        "mark-routing-review",
        "backend",
        "#144",
        "mechanism_observation",
        "local_execution",
        "marked_reads_and_display_gate",
        ("marks144-94ec071/before.json", "marks144-94ec071/after.json"),
        _marks144,
        _table(
            "读取标记与回答展示",
            "记录机制计数。负控未出现标记、图像或论文引用，不据此评价引用质量。",
            ({"": "已传标记读取"}, "{reads[marked]}/{reads[registered]}", "前后均逐项记录"),
            (
                {"": "允许展示回答"},
                "{display[before]} → {display[after]} / {display[denominator]}",
                "仅计八个已传标记读取",
            ),
            (
                {"": "误给预演分类"},
                "{unexpected_offers[before]} → {unexpected_offers[after]}",
                "按意外提案标记计",
            ),
            (
                {"": "负控标记 / 图片 / 论文引用"},
                "{controls[marks]} / {controls[images]} / {controls[paper_citations]}",
                "四个无标记负控",
            ),
        ),
    ),
    "shapes149-3e009d1": Experiment(
        "review-shape-gate",
        "backend",
        "#149",
        "mechanism_observation",
        "local_execution",
        "shape_binding_and_approval_gate",
        (
            "shapes149-3e009d1/summary.json",
            "shapes149-3e009d1/a.json",
            "shapes149-3e009d1/b.json",
            "shapes149-3e009d1/c.json",
            "shapes149-3e009d1/d.json",
        ),
        _shapes149,
        _table(
            "圈框预演与目标校验",
            "前三条复核前后配对，末条仅用修正后的固定高亮重测。属于机制观察，不代表模型质量。",
            (
                {"": "符合预期行为"},
                "{valid_pairs[ok_before]}/{valid_pairs[count]} → {valid_pairs[ok_after]}/{valid_pairs[count]}",
                "前三组加修正后的第四组",
            ),
            (
                {"": "预演提案"},
                "{valid_pairs[offers_before]} → {valid_pairs[offers_after]}",
                "四组有效输入的总提案数",
            ),
            (
                {"": "双目标绑定"},
                "{valid_pairs[targets_before]}/{valid_pairs[count]} → {valid_pairs[targets_after]}/{valid_pairs[count]}",
                "前后对照",
            ),
            (
                {"": "层级未变"},
                "{valid_pairs[layer_unchanged_before]}/{valid_pairs[count]} → {valid_pairs[layer_unchanged_after]}/{valid_pairs[count]}",
                "前后对照",
            ),
            (
                {"": "审批次数 / 写入次数"},
                "{approvals[count]} / {approvals[writes]}",
                "未记录审批或写入",
            ),
            (
                {"": "首版高亮刺激剔除"},
                "{invalidated_highlighter[count]}",
                "夹具几何不匹配",
            ),
            (
                {"": "修正高亮实传标记"},
                "{fixed_highlighter[marks_per_attempt]}",
                "重测 {fixed_highlighter[attempts]} 次，错误形状提案 {fixed_highlighter[wrong_shape_offers]}",
            ),
        ),
    ),
    "harness147-d246c9b": Experiment(
        "compaction-cut-boundaries",
        "backend",
        "#147",
        "pure_function_observation",
        "local_synthetic_execution",
        "boundary_and_anchor_indices",
        ("harness147-d246c9b/results.json", "harness147-d246c9b/comparison.json"),
        _harness147,
        _table(
            "压缩切分边界",
            "真实纯函数的合成消息序列。计量单位不等同于 token，未运行完整压缩器。",
            (
                {"": "真实用户轮次锚点"},
                "{anchors[real_users]}",
                "控制提醒下标 {anchors[control_row]} 未入锚点",
            ),
            (
                {"": "工具组边界前进 / 回退"},
                "{tool_group[forward_from]}→{tool_group[forward_to]} / {tool_group[backward_from]}→{tool_group[backward_to]}",
                "合成并行工具行",
            ),
            ({"": "可压缩窗口"}, "{window[rows]}", "合成消息行"),
            (
                {"": "自定义计量单位累计 / 上限"},
                "{budget[synthetic_price_sum]} / {budget[synthetic_price_ceiling]}",
                "合成消息序列，计量单位不等同于 token，未运行完整压缩器",
            ),
            (
                {"": "两次运行输入 / 输出一致"},
                "{comparison[same_input]} / {comparison[same_outputs]}",
                "同一合成输入",
            ),
        ),
    ),
    "redirect152-fedf2e8": Experiment(
        "steering-redirect-observation",
        "backend",
        "#152",
        "mechanism_observation",
        "local_execution",
        "append_scope_and_preview_counts",
        (
            "redirect152-fedf2e8/narrow.json",
            "redirect152-fedf2e8/after.json",
            "redirect152-fedf2e8/extra.json",
        ),
        _redirect152,
        _table(
            "追加指令范围与预演",
            "收到追加指令后核对预演是否按要求只预览另一处，补充记录单列。",
            (
                {"": "收到追加指令进入追踪"},
                "{paired[appended_rows]}/{paired[rows]}",
                "后续记录逐行核对",
            ),
            (
                {"": "按要求只预览另一处"},
                "{paired[satisfied_before]}/{paired[targets]} → {paired[satisfied_after]}/{paired[targets]}",
                "同一组六项目标",
            ),
            (
                {"": "不应改图却出现预览"},
                "{paired[false_offers_before]}/{paired[controls]} → {paired[false_offers_after]}/{paired[controls]}",
                "前后对照",
            ),
            (
                {"": "拒绝后保持原层"},
                "{paired[declined_layer_unchanged]}/{paired[declined_after]}",
                "后续六项目标",
            ),
            (
                {"": "补充目标按要求预演"},
                "{extra[satisfied]}/{extra[targets]}",
                "单列读数",
            ),
            (
                {"": "补充组不应改图却出现预览"},
                "{extra[false_offers]}/{extra[controls]}",
                "单列读数",
            ),
        ),
    ),
    "catalog159-c0214e2": Experiment(
        "tool-catalog-receipts-and-readonly-selection",
        "backend",
        "#159 / #163",
        "mechanism_observation",
        "local_execution",
        "catalog_receipts_and_readonly_selection",
        (
            "catalog159-c0214e2/summary.json",
            "catalog159-c0214e2/routes.json",
            "catalog163-aac9184/observation.json",
            "catalog163-aac9184/result.json",
            "catalog163-aac9184/start.json",
        ),
        _catalog159_163,
        _table(
            "工具目录回执与只读选择",
            "目录核对与独立只读选择分开列示。合成选择不代表答复质量。",
            (
                {"": "主请求次数"},
                "{catalog[primary_calls_before]} → {catalog[primary_calls_after]}",
                "四轮记录",
            ),
            (
                {"": "目录回执次数"},
                "{catalog[receipts_before]} → {catalog[receipts_after]}",
                "与主请求数分列",
            ),
            (
                {"": "主模型列表与历史导出一致"},
                "{catalog[wire_history_export_matches]}",
                "逐条一致的请求",
            ),
            (
                {"": "另有内部规划请求"},
                "{catalog[internal_planning_requests]}",
                "不并入主请求数",
            ),
            (
                {"": "只读追加后的工具项"},
                "{catalog[readonly_tools_before]} → {catalog[readonly_tools_after]}",
                "只读路由",
            ),
            (
                {"": "独立真实模型只读选择"},
                "{separate_readonly_selection[matched]}/{separate_readonly_selection[calls]}",
                "执行 {separate_readonly_selection[executed]}，候选 {separate_readonly_selection[candidate_count]}，不评价答复质量",
            ),
        ),
    ),
    "window84-0694e3a": Experiment(
        "retrieval-window-gates",
        "retrieval",
        "#84",
        "registered_local_observation",
        "local_execution",
        "strict_window",
        ("window84-0694e3a/snapshot.json", "window84-0694e3a/independent.json"),
        study_observations.window84,
        _table(
            "检索窗口内的严格证据覆盖",
            "同题配对，严格完整是代理指标，不能推断回答质量。差值与区间四舍五入到整数基点，100 基点等于 1 个百分点。CPU 比值以对照为 10000，门槛判定采用原始精度。",
            ({"": "严格完整题数"}, "A {A} · B {B} · C {C}", "每臂 {eligible} 题，按 {groups} 组核算"),
            (
                {"ab": "A → B", "bc": "B → C"},
                "增 {wins} · 平 {ties} · 退 {losses}",
                "差值 {point} 基点，区间 {lo} 至 {hi}，最低实用差值 {threshold} 基点",
            ),
            (
                {"ab": "B/A 查询 CPU", "bc": "C/B 窗口 CPU"},
                "{cpu_ratio}/10000",
                "成本与安全通过 {cost_pass}，代理任务有效 {effective}（1 为是，0 为否）",
            ),
            ({"": "A 到 B 的退化"}, "{ab[losses]} 题", "前 50 个候选可达，未完整纳入窗口"),
        ),
    ),
    "content89-2ea30f7": Experiment(
        "source-content-overlap",
        "evaluation",
        "#89",
        "archive_audit",
        "frozen_replay",
        "source_content_hash_pairs",
        ("content89.json", "content89-2ea30f7/independent.json"),
        study_observations.content89,
        _table(
            "来源内容指纹核对",
            "只比较已登记的来源指纹。摘要可全量核对，全文与文件字节仍有待查项，尚未证明两个集合相互独立。",
            ({"": "来源配对"}, "{new} × {historical} = {pairs}", "历史来源中有 {failed} 份下载失败"),
            (
                {"abstract": "摘要", "full_text": "全文", "pdf_bytes": "PDF 字节"},
                "指纹不同 {distinct} 对",
                "待查 {pending} 对",
            ),
        ),
    ),
}
