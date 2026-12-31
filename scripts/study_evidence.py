"""学习手册脱敏投影与读数。相同协议复测只在 EXPERIMENTS 追加一条登记。

study_history.py --append 重算新登记并输出完整快照。核对后替换
study_history.json 并在此更新 DIGEST，旧条目不从本地重写。
"""

from collections.abc import Callable
from typing import NamedTuple

if __package__:
    from scripts import (
        study_luna,
        study_mechanisms,
        study_observations,
        study_projections,
        study_runtime,
    )
else:
    import study_luna
    import study_mechanisms
    import study_observations
    import study_projections
    import study_runtime

DIGEST = "1047a5bc34cdb4a832a0a518703fbb705aca241a044dd4e45ed897d07da60530"

# 保留旧脚本和定向测试的投影入口。新登记可直接引用所属模块的函数。
Record = study_projections.Record
_check = study_projections._check
_pick = study_projections._pick
_total = study_projections._total
_counts = study_projections._counts
_check_pairs = study_projections._check_pairs
_check_margins = study_projections._check_margins
_parent = study_projections._parent
_stream = study_projections._stream
_route = study_projections._route
_acceptance = study_projections._acceptance
PILOT_METRICS = study_projections.PILOT_METRICS
_pilot = study_projections._pilot
_memory57 = study_projections._memory57
_steer106 = study_projections._steer106
_FEEDBACK133_CHECKPOINTS = study_projections._FEEDBACK133_CHECKPOINTS
_advice134 = study_projections._advice134
_sandbox92 = study_projections._sandbox92
_parse_recovery_metrics = study_projections._parse_recovery_metrics
_parse = study_projections._parse
_parse_recovery179 = study_projections._parse_recovery179
MEMORY_ARMS = study_projections.MEMORY_ARMS
_memory = study_projections._memory
_loop = study_projections._loop
_selection = study_projections._selection
_intent = study_projections._intent
_steering = study_projections._steering
_team175 = study_projections._team175
_preamble169 = study_projections._preamble169
_catalog159_163 = study_mechanisms._catalog159_163
_harness147 = study_mechanisms._harness147
_marks144 = study_mechanisms._marks144
_redirect152 = study_mechanisms._redirect152
_shapes149 = study_mechanisms._shapes149
_catalog165 = _catalog165_counts = study_observations.catalog165
_focus162 = _focus162_counts = study_observations.focus162
_runtime_counts = study_runtime.project


def _feedback133(report: Record, *, hashes: Record) -> Record:
    """Project the synthetic lifecycle after history verifies the report hash."""
    experiment = OBSERVATIONS["feedback133-99c1abf"]
    source = f"eval/runs/{experiment.batch}/{experiment.files[0]}"
    return study_projections._feedback133(report, hashes=hashes, source=source)


def _view(label: str, scope: str, readings: list[Record], series: list[Record]) -> Record:
    return {"label": label, "scope": scope, "readings": readings, "series": series}


def _row(label: str, value: object, note: str) -> Record:
    return {"label": label, "value": str(value), "note": note}


def _point(label: str, value: int, unit: str) -> Record:
    return {"label": label, "value": value, "unit": unit}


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


def _parse_view(r: Record) -> Record:
    engines = (("fast_parse", "快速解析"), ("mineru_basic", "MinerU"))
    rows = []
    if "vector_text" in r["fast_parse"]:
        for name, title in engines:
            arm = r[name]
            for key, label in (("vector_text", "文字版"), ("raster_scan", "扫描版")):
                text = arm[key]
                hits = f"{text['exact_text_hits']}/{text['expected_segments']}"
                rows.append(_row(f"{title} {label}严格命中", hits, "逐段精确文本匹配"))
            pages = f"{arm['pages_with_content']}/{arm['expected_pages']}"
            denominator = arm["location_denominator"]
            locations = f"{arm['location_hits']}/{denominator}" if denominator > 0 else "无法判定"
            rows.append(_row(f"{title} 有文字页 / 总页", pages, "内容页不等于精确段命中"))
            rows.append(_row(f"{title} 空结果件数", arm["empty_result_runs"], "按输入记录"))
            rows.append(_row(f"{title} 定位命中 / 分母", locations, "定位分母为零时不作命中率判断"))
        return _view(
            "OCR 独立恢复观察",
            "新登记 parse-recovery179.v1；本地 CPU + torch 结果。内容页不等于精确段，不与 #91 比较提升。",
            rows,
            [],
        )
    for name, title in engines:
        arm = r[name]
        note = f"报错 {arm['errors']}，未跑 {arm['not_run']}，"
        if "measured_segment_observations" in arm:
            note += f"片段精确命中 {arm['exact_text_hits']}/{arm['measured_segment_observations']}"
        else:
            note += "片段质量未测"
        rows.append(_row(title, f"{arm['attempted_runs']}/{arm['planned_runs']}", note))
    return _view("解析质量", "同批文档变体按尝试次数列出，缺测不计零分，不比较引擎优劣。", rows, [])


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


_Batches = tuple[tuple[str, tuple[str, ...]], ...]


def _runtime_projection(bindings: _Batches) -> Callable[..., Record]:
    def project(*sources: Record, hashes: Record) -> Record:
        return _runtime_counts(*sources, hashes=hashes, expected=bindings)

    return project


def _runtime_view(
    label: str,
    scope: str,
    batches: _Batches,
) -> Callable[[Record], Record]:
    def render(result: Record) -> Record:
        readings = []
        for batch_index, (version, arms) in enumerate(batches):
            batch = result[f"batch_{batch_index}"]
            for arm_index, arm in enumerate(arms):
                counts = batch[f"arm_{arm_index}"]
                row_label = f"{version} · {arm}"
                if counts.get("adapter_errors") == counts["total"]:
                    readings.append(
                        _row(
                            row_label,
                            f"适配器错误 {counts['adapter_errors']} 次",
                            "未评分，消耗未知",
                        )
                    )
                    continue
                note = (
                    f"通过 {counts['passed']}，失败 {counts['failed']}，缺失 {counts['missing']}，"
                    f"总数 {counts['total']}；机制不符 {counts['mechanism_mismatches']}，"
                    f"负控错误 {counts['negative_control_errors']}"
                )
                chars = [
                    f"{title}字符 {counts[field]}"
                    for field, title in (("input_chars", "输入"), ("context_chars", "上下文"))
                    if field in counts
                ]
                if chars:
                    note += "；" + "，".join(chars)
                value = (
                    f"通过 {counts['passed']} · 失败 {counts['failed']} · "
                    f"缺失 {counts['missing']} / {counts['total']}"
                )
                readings.append(_row(row_label, value, note))
                if "skill_attached" in counts or "scope_delta" in counts:
                    attached = (
                        f"{counts['skill_attached']}/{counts['total']}"
                        if "skill_attached" in counts
                        else "缺测"
                    )
                    readings.append(
                        _row(
                            f"{row_label} · 实际附加",
                            attached,
                            f"权限增量 {counts.get('scope_delta', '缺测')}",
                        )
                    )
        return _view(label, scope, readings, [])

    return render


def _runtime_observation(  # noqa: PLR0913, PLR0917
    node: str,
    ticket: str,
    files: tuple[str, ...],
    group: str,
    batches: _Batches,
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


def _reviewed_counts(arms: str, fields: str) -> Callable[..., Record]:
    _check(isinstance(arms, str) and isinstance(fields, str))
    arm_names, field_names = tuple(arms.split()), tuple(fields.split())
    arm_set, field_set = set(arm_names), set(field_names)
    _check(len(arm_set) == len(arm_names) > 0 and len(field_set) == len(field_names) > 0)

    def project(review: Record, *sources: Record, hashes: Record) -> Record:
        _check(isinstance(hashes, dict) and bool(sources) and len(hashes) == len(sources) + 1)
        _check(all(bool(s) for s in sources))
        items = list(hashes.items())
        _check(all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in items))
        _check(items[0][0].endswith("/readings.json"))
        _check(isinstance(review, dict) and set(review) == {"sources", "counts"})
        _check(isinstance(review["sources"], dict) and review["sources"] == dict(items[1:]))
        raw = review["counts"]
        _check(isinstance(raw, dict) and set(raw) == arm_set)
        counts: Record = {}
        for arm in arm_names:
            row = raw[arm]
            _check(isinstance(row, dict) and set(row) == field_set)
            _check(all(type(row[f]) is int and row[f] >= 0 for f in field_names))
            counts[arm] = {f: row[f] for f in field_names}
        return counts

    return project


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


# 同批发布的观测保留独立目录，供投影和逐项核对使用。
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
    "memory212-bc1f4c8": Experiment(
        "memory-source-lifecycle",
        "memory",
        "#212",
        "synthetic_mechanism_observation",
        "local_execution",
        "checkpoint_counts_and_mechanism_boundaries",
        ("memory212-bc1f4c8/register.json", "memory212-bc1f4c8/results.json"),
        study_observations.memory212,
        _table(
            "记忆来源版次与遗忘边界",
            "合成数据经业务入口检查，非 HTTP、非模型。别名只按同键规范化；未测同义语义或物理擦除。检查点属于两个分支，不代表独立问题数。",
            (
                {"": "预登记检查点"},
                "{checkpoints} 项",
                "版次 {revision_checkpoints}，软删除 {deletion_checkpoints}，全部逐项匹配",
            ),
            (
                {"": "冲突与失效"},
                "冲突不注入 {conflict_no_injection}，stale 后不注入 {current_source_stale_no_injection}",
                "换版或软删除后无可见记忆与历史",
            ),
            (
                {"": "遗忘与无关换版"},
                "清空 {explicit_forget_cleared}，无关源仍生效 {unrelated_revision_unaffected}",
                "计数来自两个分支各自观察",
            ),
            (
                {"": "项目隔离与别名"},
                "其他项目 {other_project_views}，跨项目拒绝 {cross_project_refused}，同键归一 {same_key_alias_normalized}",
                "拒绝值是业务状态，不是 HTTP 测试",
            ),
        ),
        day="2026-12-30",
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
        "人工风格评审缺失。实际附加、权限增量与累计输入字符来自运行记录，不代表回答质量。",
    ),
    "compression96-c48f7ff-b3d77cc": _runtime_observation(
        "compression-runtime",
        "#96",
        (
            "runtime96-c48f7ff/19-compression-01/batch.json",
            "runtime96-b0f0145/19-compression-02/batch.json",
            "runtime96-b3d77cc/19-compression-03/batch.json",
        ),
        "19.compression",
        (
            ("v1", ("rolling", "protected", "clear_only", "raw")),
            ("v2", ("rolling", "protected", "clear_only", "raw")),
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
            (
                {"": "错误用例复测"},
                "{error_case_retest_matches}/{error_case_retests}",
                "仅复测一个错误用例",
            ),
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
            (
                {"": "严格完整题数"},
                "A {A} · B {B} · C {C}",
                "每臂 {eligible} 题，按 {groups} 组核算",
            ),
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
    "approval14-f43fe6c": Experiment(
        "approval-write-replay",
        "backend",
        "#14",
        "mechanism_observation",
        "local_execution",
        "writes_replay_and_read_scope",
        ("approval14-f43fe6c/verification.json",),
        study_mechanisms.approval14,
        _table(
            "审批写入与读取范围",
            "三种审批结果分别计数。读取调用与发送的局部裁片分列，仅核对本次记录。",
            (
                {"decline": "拒绝", "revoke": "撤回", "approve": "同意"},
                "写入 {count} 条，版本 {version}",
                "进行中重放 {replayed_active} 次，完成后重放 {replayed_done} 次",
            ),
            (
                {
                    "read": "读取结构批注",
                    "vision_without_permission": "未授权读图",
                    "vision": "已授权读图",
                },
                "调用 {calls} 次",
                "发送裁片 {crops} 张",
            ),
        ),
    ),
    "edit24-badd502": Experiment(
        "selected-edit-version",
        "backend",
        "#24",
        "mechanism_observation",
        "local_execution",
        "selected_edit_and_version",
        ("edit24-badd502/summary.json",),
        study_mechanisms.edit24,
        _table(
            "分段修改与版本校验",
            "本机服务使用模拟模型。条件核对中 1 表示满足，0 表示未满足。",
            ({"": "只修改第二条"}, "{second_only}", "修改 {changes} 条，版本增加 {version_delta}"),
            (
                {"": "恢复后的版本"},
                "{restored_version}",
                "最终版本 {final_version}，重放后重新校验 {revalidated}",
            ),
            ({"": "保留先前快照"}, "{retained}", "拒绝过期版本 {stale_rejected}"),
        ),
    ),
    "arxiv-3d9eba1": Experiment(
        "arxiv-source-receipt",
        "retrieval",
        "#25",
        "mechanism_observation",
        "online_api",
        "source_receipt",
        ("arxiv-3d9eba1/receipt.json",),
        study_mechanisms.arxiv_receipt,
        _table(
            "arXiv 来源记录",
            "仅记录本次在线查询。许可字段缺失不能说明作品是否获准使用。",
            ({"": "外发请求上限"}, "{max_outbound_requests} 次", "自动重试 {automatic_retries} 次"),
            (
                {"": "返回条目"},
                "{count} 条",
                "来源记录 {provenance_count} 条，许可记录 {reported_license_count} 条，入库 {files_registered} 份",
            ),
        ),
    ),
    "sdk27-c384bdc": Experiment(
        "sdk-call-boundaries",
        "backend",
        "#27",
        "mechanism_observation",
        "local_execution",
        "sdk_checks_by_mode",
        ("sdk27-c384bdc/stateful.json", "sdk27-c384bdc/stateless.json"),
        study_mechanisms.sdk27,
        _table(
            "本机 SDK 调用边界",
            "两种模式分别核对，未连接外网或模型。单项检查中 1 表示通过，0 表示未通过。",
            (
                {"stateful": "有状态", "stateless": "无状态"},
                "通过 {passed}/{total} 项",
                "拒绝后不执行 {rejected}，不重复调用 {dedup}，追踪脱敏 {redacted}，留存追踪 {traces} 份",
            ),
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
            (
                {"": "来源配对"},
                "{new} × {historical} = {pairs}",
                "历史来源中有 {failed} 份下载失败",
            ),
            (
                {"abstract": "摘要", "full_text": "全文", "pdf_bytes": "PDF 字节"},
                "指纹不同 {distinct} 对",
                "待查 {pending} 对",
            ),
        ),
    ),
    "memory192-5f08aaf": Experiment(
        "memory-revision-invalidation",
        "memory",
        "#192",
        "mechanism_observation",
        "local_execution",
        "qualification_and_revision",
        ("memory192-5f08aaf/setup.json", "memory192-5f08aaf/results.json"),
        study_observations.memory192,
        _table(
            "记忆冲突与原文件换版",
            "首次运行在正控前导入观测器失败，不计分。复测仅核对本机合成记录，别名绑定未测。标记 1 表示发生，0 表示未发生。",
            (
                {"": "复测正控通过"},
                "{qualified}",
                "冲突条目 {conflicts}，冲突时隐藏 {hidden_during_conflict}",
            ),
            (
                {"": "纠正后新项可见"},
                "{corrected_visible}",
                "移除旧项 {old_removed_on_correction}，遗忘后移除 {forgotten_removed}",
            ),
            (
                {"": "派生步骤注入"},
                "{advice_injected}",
                "确认 {approved_status}，原文件换版后注入 {advice_after_revision}",
            ),
            (
                {"": "换版后过期"},
                "{stale_after_revision}",
                "失效传播 {propagation_invalidation}，直接删除 {direct_deletion}",
            ),
        ),
        day="2026-12-30",
    ),
    "diagnostic181-2c498cd": Experiment(
        "parse-row-differences",
        "backend",
        "#181",
        "mechanism_observation",
        "local_execution",
        "row_categories",
        ("diagnostic181-2c498cd/summary.json",),
        study_observations.diagnostic181,
        _table(
            "单页解析差异",
            "同一张新合成页的文字版和扫描版，每组各核对四行。仅诊断差异，不并入旧批次。",
            (
                {
                    "fast_parse_vector_text": "文字版 · 快速解析",
                    "mineru_basic_vector_text": "文字版 · MinerU",
                    "fast_parse_raster_scan": "扫描版 · 快速解析",
                    "mineru_basic_raster_scan": "扫描版 · MinerU",
                },
                "字面一致 {literal_exact} 行",
                "仅空格 {spacing_only}，空白与标点 {whitespace_and_punctuation}，其他差异 {other_difference}，未找到 {missing_row}",
            ),
        ),
        day="2026-12-30",
    ),
    "cancel215-9886ce8": Experiment(
        "studio-cancel-commit-boundary",
        "backend",
        "#211 / #215",
        "mechanism_observation",
        "local_synthetic_sqlite",
        "cancel_api_layer_stream",
        (
            "cancel215-9886ce8/baseline-211f.json",
            "cancel215-9886ce8/after.json",
            "cancel215-9886ce8/prior-start-failure.json",
            "cancel215-9886ce8/registration.json",
            "cancel215-9886ce8/v2-binding.json",
        ),
        study_observations.cancel215,
        _table(
            "工作台提交边界取消",
            "合成双页 PDF 与 SQLite；观测取消接口、图层及流事件，不外推完整引擎。",
            (
                {"preflight": "预检拒绝"},
                "HTTP {reject_http}",
                "图层 {version} · 条目 {items} · 回执 {tool_ok}/{tool_results} · 完成 {done} · 错误 {error}",
            ),
            (
                {"before": "提交前取消"},
                "HTTP {http} · 提交 {commits}",
                "图层 {version} · 条目 {items} · 回执事件 {tool_result} · 完成 {done} · 错误 {error}",
            ),
            (
                {"after": "提交后迟取消"},
                "HTTP {http} · 错误码 {code}",
                "提交 {commits} · 图层 {version} · 条目 {items} · 成功回执 {tool_ok} · 回执事件 {tool_result} · 完成 {done} · 错误 {error}",
            ),
            (
                {"baseline": "旧版取消"},
                "前 HTTP {before_http} · 后 HTTP {after_http}",
                "提交前后 {before_commits}/{after_commits} · 后图层 {after_version} · 条目 {after_items} · 回执事件 {after_tool_result} · 完成 {after_done} · 错误 {after_error} · 错误码未采集",
            ),
            (
                {"startup_failure": "启动技术故障"},
                "启动失败 {attempts} · 进入 {entered}",
                "外部调用 {external_calls} · 网络调用 {network_calls}",
            ),
        ),
        day="2026-12-30",
    ),
    "sandbox178-05e4a94": Experiment(
        "sandbox-missing-image",
        "runtime",
        "#178",
        "sandbox_diagnostic_observation",
        "local_execution",
        "missing_image_stop",
        ("sandbox178-05e4a94/review.json",),
        study_observations.sandbox178,
        _table(
            "沙箱缺镜像时的停止行为",
            "离线模拟镜像查找返回空，首项因环境不可用停止。仅核对控制流程，未执行项不计分，消耗未知。",
            (
                {"": "首项停止"},
                "计划 {planned} 项，未测 {skipped_after_first} 项",
                "镜像查找 {image_lookups} 次，切换备用进程 {subprocess_fallbacks} 次",
            ),
        ),
        day="2026-12-30",
    ),
    "compact203-5f08aaf": Experiment(
        "compact-window-rounds",
        "runtime",
        "#191 / #199 / #203",
        "mechanism_observation",
        "local_execution",
        "paired_window_visibility",
        (
            "compact203-5f08aaf/sources.json",
            *(
                f"compact203-5f08aaf/{probe}-{kind}.json"
                for probe in ("191", "199", "203")
                for kind in ("register", "results")
            ),
        ),
        study_observations.compact203,
        _table(
            "三轮请求中的压缩与可见标记",
            "后两批各用两例新合成输入。#199 短请求未触发折叠，#203 从第二轮开始折叠。每轮合计按同预算直投／生产路径（observe 和 model_view）列示。"
            "未调用模型，标记可见不代表答对。回读仅按指针从本机原消息恢复，另列 read_file 调用。",
            (
                {"stopped": "#191 · 首轮停止"},
                "对照协议错误 {protocol_errors} 例",
                "生产未执行 {not_run} 例，后续轮次不适用，消耗未知",
            ),
            (
                {
                    f"p{probe}_{i}": f"#{probe} · 第{turn}轮"
                    for probe in ("199", "203")
                    for i, turn in enumerate("一二三", 1)
                },
                "请求字符 {raw[request_chars]}／{production[request_chars]}，摘要 {raw[summary_count]}／{production[summary_count]}",
                (
                    "指针 {raw[pointer_count]}／{production[pointer_count]}，回读 {raw[restore_count]}／{production[restore_count]}，"
                    "必需标记可见 {raw[direct_count]}／{production[direct_count]}（各需 {raw[required]}），"
                    "干扰标记 {raw[interference]}／{production[interference]}，完整配对 {raw[closed_pair_count]}／{production[closed_pair_count]}，"
                    "read_file {raw[read_file_dispatch_count]}／{production[read_file_dispatch_count]} 次"
                ),
            ),
        ),
        day="2026-12-30",
    ),
    "limits208-9674587": Experiment(
        "compact-window-qualified-evidence",
        "runtime",
        "#208 / #214 / #221",
        "synthetic_mechanism_observation",
        "local_execution",
        "paired_marker_and_budget_counts",
        ("limits208-9674587/register.json", "limits208-9674587/baseline.json",
         "limits208-9674587/binding.json", "limits208-9674587/result.json"),
        study_observations.limits208,
        _table(
            "压缩窗口中的条件与数值可见性",
            "同一组 1600 字符预算下的合成前后读数。仅测片段可见，不代表语义理解；未做真实回读或模型评测。超限项未生成窗口。",
            (
                {"zh": "中文条件", "en": "英文适用条件", "numeric": "数值对照"},
                "字符 {before}→{after}，目标可见 {visible_before}→{visible_after}，指针 {pointer_before}→{pointer_after}",
                "基线→候选；目标可见和指针均按同一标记计。",
            ),
            (
                {"capacity": "容量超限"},
                "输入 {input} 字符，CONTEXT_FULL {context_full} 次",
                "超预算后未生成窗口。",
            ),
            (
                {"successful": "其余成功项"},
                "用户消息不变 {user_unchanged}/3，工具角色保留 {tool_role}/3，历史不变 {history_unchanged}/4",
                "前两项仅计成功窗口。",
            ),
        ),
        day="2026-12-30",
    ),
    "search257-e1f9afd": Experiment(
        "agentic-search",
        "retrieval",
        "#257",
        "preregistered_paired",
        "local_execution",
        "strict_window",
        (
            "search257-e1f9afd/readings.json",
            "search257-e1f9afd/matrix.json",
            "search257-e1f9afd/scope.json",
            "search257-e1f9afd/summary.json",
        ),
        _reviewed_counts(
            "original_en-H original_split-H original_split-plan original_zh-H pairs_en-H pairs_split-H pairs_split-plan pairs_zh-H single_en-H single_split-H single_split-plan single_zh-H triples_en-H triples_split-H triples_split-plan triples_zh-H",
            "all_papers calls complete coverage n targets",
        ),
        _table(
            "四套检索方案在各组题上的严格命中统计",
            "表中仅列示原问混搜、改写合问、拆问混搜与拆问预选四组方案，可判题数为各单元格的分母。位置不明的题目已从统计中排除，复用组合不视作独立样本，结果仅来自离线受控环境且不包含重排或作答环节。",
            (
                {
                    "original_zh-H": "原生跨篇 · 原问混合",
                    "original_en-H": "原生跨篇 · 英文合问",
                    "original_split-H": "原生跨篇 · 分问混合",
                    "original_split-plan": "原生跨篇 · 分问预选",
                    "pairs_zh-H": "组合双篇 · 原问混合",
                    "pairs_en-H": "组合双篇 · 英文合问",
                    "pairs_split-H": "组合双篇 · 分问混合",
                    "pairs_split-plan": "组合双篇 · 分问预选",
                    "triples_zh-H": "组合三篇 · 原问混合",
                    "triples_en-H": "组合三篇 · 英文合问",
                    "triples_split-H": "组合三篇 · 分问混合",
                    "triples_split-plan": "组合三篇 · 分问预选",
                    "single_zh-H": "单篇 · 原问混合",
                    "single_en-H": "单篇 · 英文合问",
                    "single_split-H": "单篇 · 分问混合",
                    "single_split-plan": "单篇 · 分问预选",
                },
                "文献齐全 {all_papers}/{n}，证据齐全 {complete}/{n}",
                "命中指定段落 {coverage}/{targets}，计划检索 {calls} 次",
            ),
        ),
        day="2026-12-30",
    ),
    "search258-36556d9": Experiment(
        "search-action",
        "retrieval",
        "#258",
        "paired_online_synthetic_observation",
        "online_api",
        "next_action",
        (
            "search258-36556d9/readings.json",
            "search258-36556d9/ID-A.json",
            "search258-36556d9/ID-B.json",
            "search258-36556d9/MEANING-A.json",
            "search258-36556d9/MEANING-B.json",
            "search258-36556d9/STOP-A.json",
            "search258-36556d9/STOP-B.json",
            "search258-36556d9/registration.json",
            "search269-36556d9/ID-C.json",
            "search269-36556d9/MEANING-C.json",
            "search269-36556d9/STOP-C.json",
            "search269-36556d9/registration.json",
            "search270-36556d9/ID-D.json",
            "search270-36556d9/MEANING-D.json",
            "search270-36556d9/STOP-D.json",
            "search270-36556d9/prompt.json",
            "search270-36556d9/registration.json",
        ),
        _reviewed_counts("A B C D", "calls executed explicit first recovered returned stop tokens"),
        _table(
            "四版工具在单步缺口试验中的行动与消耗",
            "依次列出规定动作内补齐题数、返回首位、立即作答、所提动作数及总消耗。四版共用同一批合成题且每格仅测一次，未执行的超预算动作未计作返回零条，不计算总通过率。",
            (
                {"A": "原工具", "B": "开放选路", "C": "强制填模式", "D": "提示词调整"},
                "补齐 {recovered}/2，排在首位 {first}/{executed}，直接作答 {stop}/1",
                "补搜执行 {executed} 次，取回 {returned} 段。三题共提出 {calls} 个动作，消耗 {tokens} token。",
            ),
        ),
        day="2026-12-30",
    ),
    "advice222-9a22e15": Experiment(
        "procedure-live",
        "memory",
        "#222",
        "paired_online_synthetic_observation",
        "online_api",
        "memory_exact_pair",
        (
            "advice222-9a22e15/readings.json",
            "advice222-9a22e15/T1-A.json",
            "advice222-9a22e15/frozen.json",
            "advice222-9a22e15/registration.json",
            "advice222-9a22e15/self_check.json",
        ),
        _reviewed_counts("A B C", "requested scheduled scored timeout unstarted"),
        _table(
            "三组记忆对照试验的计划与执行状态统计",
            "只列计划、已发、超时、未发与可判数量。首格超时触发停止且无状态码或用量反馈，余下五格均未启动，本轮没有任何可计分答复，不据此判断能力变化或启用记忆。",
            (
                {"A": "无记忆", "B": "项目偏好", "C": "偏好与步骤建议"},
                "已发 {requested}/{scheduled}，超时 {timeout}，未发 {unstarted}",
                "可评分 {scored} 项，缺测保留为空。",
            ),
        ),
        day="2026-12-30",
    ),
    "budget283-12efe09": Experiment(
        "long-project-budget",
        "retrieval",
        "#108",
        "registered_local_observation",
        "local_execution",
        "strict_window",
        (
            "budget283-12efe09/readings.json",
            "budget283-12efe09/matrix283.json",
            "budget283-12efe09/routes288.json",
        ),
        _reviewed_counts("balanced default old wide", "cross cross_n est full hits n targets"),
        _table(
            "四档独立子查询的检索预算与覆盖对照",
            "展示固定探索开发集上逐子查询独立重置预算后的目标命中、整题找齐与估算输入开销，观察对象是跨篇与整体检索覆盖，不可当作盲测结果或模型回答正确率。",
            (
                {
                    "old": "原有 · 1,800 / 6 条",
                    "default": "常规默认 · 6,000 / 10 条",
                    "balanced": "常规上限 · 6,000 / 20 条",
                    "wide": "深度上限 · 10,000 / 40 条",
                },
                "找齐 {full}/{n} 题，跨篇 {cross}/{cross_n} 题",
                "命中 {hits}/{targets} 处。共回传约 {est:,} 词元（含编号与来源）。",
            ),
        ),
        day="2026-12-30",
    ),
    "budget291-23cfcc3": Experiment(
        "research-context",
        "runtime",
        "#109",
        "registered_local_observation",
        "local_execution",
        "paired_window_visibility",
        (
            "budget291-23cfcc3/readings.json",
            "budget283-12efe09/graph-pre.json",
            "budget287-3151b0a/graph-post.json",
            "budget291-23cfcc3/graph291.json",
        ),
        _reviewed_counts(
            "core_after core_before detail_after detail_before short_after short_before",
            "executed last peak planned targets visible",
        ),
        _table(
            "三条固定清单在原文回填前后的峰值与可见变化",
            "展示离线固定脚本清单在扩大上下文上限后加入副本原文回填前后的容量峰值、累计可见与末次连续可见目标，仅反映证据留存与收窄权衡，不可当作在线模型容量或回答正确率。",
            (
                {
                    "short_before": "两次检索 · 只压缩",
                    "short_after": "两次检索 · 回填原文",
                    "core_before": "跨篇清单 · 只压缩",
                    "core_after": "跨篇清单 · 回填原文",
                    "detail_before": "远页清单 · 只压缩",
                    "detail_after": "远页清单 · 回填原文",
                },
                "全程见过 {visible}/{targets} 处，末轮保留 {last}/{targets} 处",
                "已执行 {executed}/{planned} 次。请求峰值为 {peak:,} 个序列化字符。",
            ),
        ),
        day="2026-12-30",
    ),
}

if EXPERIMENTS.keys() & OBSERVATIONS.keys():
    raise ValueError("binding")
EXPERIMENTS.update(OBSERVATIONS)
EXPERIMENTS.update(study_luna.experiments(Experiment))
