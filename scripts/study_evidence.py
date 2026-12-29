"""学习手册脱敏投影与读数。相同协议复测只在 EXPERIMENTS 追加一条登记。

study_history.py --append 重算新登记并输出完整快照。核对后替换
study_history.json 并在此更新 DIGEST，旧条目不从本地重写。
"""

from collections import Counter
from collections.abc import Callable
from typing import Any, NamedTuple

Record = dict[str, Any]
DIGEST = "cd441c6a5f51944937200ff9a2fd1789c3b6e9c6b1381b981b4afc24d3058d22"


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
