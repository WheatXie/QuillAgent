"""离线验收的只读投影。只传登记身份、判据、计数与受控诊断，不透传报告。"""

from collections import Counter

from qa_lib.attribution import Row, require
from qa_lib.catalog import EVAL_BY_ID
from qa_lib.metric_registry import REGISTRY


def modules(matrix: Row) -> Row:
    """一套可支撑多个模块。保留静态分母和实际逐组分母的引用，禁止加总。"""
    result = {}
    for row in matrix["modules"]:
        registered = row["denominators"]
        suites = row["local_run"]["eval_ids"]
        result[row["id"]] = {
            "inventory_status": row["actual_status"],
            "threshold_state": row["quality"]["threshold_state"],
            "suites": suites,
            "module_admission": "not_assessed",
            "evidence": "see_run_suites" if suites else "no_registered_suite",
            "denominator_status": registered["status"],
            "registered_denominators": [
                {k: item[k] for k in ("dataset", "unit", "unique_cases", "trials", "eligible")}
                for item in registered["items"]
            ],
        }
    require(
        len(result) == 21 and {s for m in result.values() for s in m["suites"]} == REGISTRY.keys()
    )
    return result


def _group(plan: Row, detail: Row) -> Row:
    actual = next(
        g
        for g in detail.get("groups", [detail])
        if g["ledger"]["run"]["dataset"] == plan["dataset"]
        and g["ledger"]["run"]["variant"] == plan["variant"]
    )
    fields = (
        "dataset",
        "variant",
        "source",
        "grading_source",
        "version",
        "unique_cases",
        "total_trials",
        "eligible",
        "negative_controls",
        "human_review",
        "excluded",
        "missing_result",
        "unknown_judgment",
        "measurement_only",
    )
    return {k: plan[k] for k in fields} | {
        "local_fallback": plan["dataset"] == "memory.blind_40.v1.fallback",
        "counts": actual["ledger"]["counts"],
    }


def suites(summary: Row, details: Row, coverage: Row) -> Row:
    """缺失与未跑的组仅标出计划身份，不把预期分母当实测。"""
    steps = {s["name"]: s for s in summary["steps"]}
    result = {}
    for name, spec in EVAL_BY_ID.items():
        step = steps.get("eval:" + name, {})
        plan = coverage["suites"][name]
        status = summary["coverage"][name]
        resources = set(step.get("missing_prerequisites", []))
        result[name] = {
            "baseline_id": spec.baseline_id,
            "status": status["status"],
            "reason": status["reason"],
            "diagnostic": step.get("diagnostics", {}).get("category"),
            "early_stop": step.get("diagnostics", {}).get("early_stop"),
            "missing_resources": sorted(
                {
                    {
                        "本机缺少公开 PDF 样本": "pdf",
                        "Docker 或沙箱镜像不可用": "docker",
                        "本机前提不可用": "local_prerequisite",
                    }.get(r, "required_file")
                    for r in resources
                }
            ),
            "complete": plan["complete"],
            "issues": plan["issues"],
            "history": plan["history"],
            "groups": [_group(p, details[name]) for p in plan["groups"] if p["matches"]],
            "unmatched": [[p["dataset"], p["variant"]] for p in plan["groups"] if not p["matches"]]
            if step
            else [],
        }
    return result


def metrics(comparison: Row, evidence: Row) -> Row:
    """严格门禁按声明比较，复算层级和是否核实单列；不展示自由文本失败消息。"""
    archive = {item["baseline_id"]: item for item in comparison["comparisons"]}
    result: Row = {}
    for name, expected in REGISTRY.items():
        base = archive.get(EVAL_BY_ID[name].baseline_id, {})
        actual = {m["key"]: m for m in base.get("metrics", [])}
        result[name] = {}
        for key, spec in expected.items():
            check = evidence["suites"][name]["metrics"][key]
            match = actual.get(key, {})
            row = check | {"unit": spec.unit, "timing": spec.unit == "ms"}
            if match.get("comparable") is True:
                row["comparison_only"] = match["direction"] == "neutral" and key != "variance_ratio"
                row.update(
                    {k: match[k] for k in ("baseline", "current", "delta", "direction", "verdict")}
                )
            else:
                row["verdict"] = "incomparable" if base else "no_comparison"
            result[name][key] = row
    return result


def controls(review: Row, coverage: Row) -> Row:
    """负控逐条判据由 #78 提供。此处按用途与对照归类，保留原标签。"""
    records = review["records"]
    fields = (
        "suite",
        "comparison",
        "source",
        "grading_source",
        "purpose",
        "defect_type",
        "finding",
        "evidence",
    )
    counts = Counter(tuple(row[k] for k in fields) for row in records)
    expected = sum(
        g["negative_controls"] for suite in coverage["suites"].values() for g in suite["groups"]
    )
    findings = Counter(r["finding"] for r in records)
    by_comparison_source: dict[tuple[str, str], Counter[str]] = {}
    for row in records:
        key = (row["comparison"], row["source"])
        by_comparison_source.setdefault(key, Counter())[row["finding"]] += 1
    issues = set(review["issues"])
    if not expected or len(records) != expected:
        issues.add("incomplete_controls")
    if not findings.keys() <= {"satisfied", "detected", "excluded"}:
        issues.add("control_blocked")

    def risk(comparison: str, counts: Counter[str]) -> str:
        if comparison == "current":
            return (
                f"当前对比样本：符合 {counts['satisfied']}，检出 {counts['detected']}，"
                f"失败 {counts['failed']}，缺返 {counts['missing_result']}，排除 {counts['excluded']}"
            )
        if comparison == "alternative":
            return (
                f"备选对照：失败 {counts['failed']}，不能归为当前产品失败；"
                f"符合 {counts['satisfied']}，排除 {counts['excluded']}"
            )
        return (
            f"历史对照：失败 {counts['failed']}、未核 {counts['unverified']}、"
            f"缺返 {counts['missing_result']}；不代表当前产品表现"
        )

    return {
        "blocked": review["blocked"] or bool(issues),
        "issues": sorted(issues),
        "expected": expected,
        "observed": len(records),
        "findings": dict(findings),
        "denominator": {
            "expected": expected,
            "observed": len(records),
            "reconciled": expected == len(records),
        },
        "comparison_source": [
            {
                "comparison": comparison,
                "source": source,
                "trials": sum(counts.values()),
                "findings": dict(sorted(counts.items())),
                "risk": risk(comparison, counts),
            }
            for (comparison, source), counts in sorted(by_comparison_source.items())
        ],
        "breakdown": [
            dict(zip(fields, key, strict=True)) | {"trials": n} for key, n in counts.items()
        ],
    }


def failure_attribution(details: dict[str, Row]) -> Row:
    """按原始 suite/source/阶段计数待核失败；阶段名是台账标签，不是因果结论。"""
    counts: dict[tuple[str, str, str, str], Counter[str]] = {}
    total = 0
    for suite, detail in details.items():
        for group in detail.get("groups", []):
            run = group["ledger"]["run"]
            source = run["source"]
            comparison = (
                "historical"
                if source == "frozen_replay" or suite == "memory-paired"
                else "alternative"
                if (suite.startswith("memory-") and run["variant"] != "memory")
                or suite == "team-contrast"
                else "current"
            )
            for row in group["ledger"]["rows"]:
                failure = row.get("failure")
                if not failure or failure.get("category") != "UNKNOWN_PENDING":
                    continue
                stage = failure.get("earliest_stage") or "UNKNOWN"
                key = (suite, comparison, source, stage)
                bucket = counts.setdefault(key, Counter())
                bucket["trials"] += 1
                for item in failure.get("unknown_items", []):
                    bucket["unknown_items:" + item] += 1
                total += 1
    return {
        "category": "UNKNOWN_PENDING",
        "total": total,
        "stage_is_causal": False,
        "by_suite_source_stage": [
            {
                "suite": suite,
                "comparison": comparison,
                "source": source,
                "earliest_stage": stage,
                "unknown_items": {
                    key.removeprefix("unknown_items:"): value
                    for key, value in sorted(
                        counts[(suite, comparison, source, stage)].items()
                    )
                    if key.startswith("unknown_items:")
                },
                "trials": counts[(suite, comparison, source, stage)]["trials"],
            }
            for suite, comparison, source, stage in sorted(counts)
        ],
    }


def _format_diagnostics(run: Row) -> list[str]:
    lines = [
        f"负控题次 {run['controls']['findings']} · 分母 {run['controls']['denominator']} · {run['controls']['issues']}",
        "逐组分母依次为独立题、题次、有效题次。冻结复算仅作历史核验。",
    ]
    for bucket in run["controls"]["comparison_source"]:
        lines.append(
            f"  负控 {bucket['comparison']}/{bucket['source']} {bucket['trials']} "
            f"{bucket['findings']} · {bucket['risk']}"
        )
    attribution = run.get("failure_attribution", {})
    if attribution:
        lines.append(
            f"未归因 UNKNOWN_PENDING {attribution['total']} 条；earliest_stage 为台账标签，不代表因果"
        )
        for bucket in attribution["by_suite_source_stage"]:
            lines.append(
                f"  {bucket['suite']}/{bucket['source']} 阶段 {bucket['earliest_stage']} "
                f"{bucket['trials']}，其余未知 {bucket['unknown_items']}"
            )
    return lines


def _format_run(run: Row) -> list[str]:
    lines = [
        f"{run.get('run_id', '缺证')} · 执行完成 {run['execution_complete']} · 覆盖完整 {run['coverage_complete']} · 质量通过 {run['quality_passed']} · 上线资格 False",
        "阻断项 " + ", ".join(run["issues"] or ["无"]),
    ]
    if "suites" not in run:
        return lines
    lines.append(
        f"归档严格对比 {run['archive_status']} · research-goal 合成候选通过 {run['candidate']['candidate_passed']}"
    )
    lines.extend(_format_diagnostics(run))
    for name, suite in run["suites"].items():
        cases = (run["badcases"] or {}).get(name, [])
        lines.append(
            f"{name} · {suite['status']} · {suite['reason'] or suite['diagnostic']} · {suite['missing_resources']} · {suite['issues']}"
        )
        if cases:
            lines.append(f"  坏例索引 {len(cases)} 条，首条 {cases[0]}，--json 查看全部")
        for g in suite["groups"]:
            lines.append(
                f"  {g['dataset']}/{g['variant']} {g['source']} 判分 {g['grading_source']} "
                f"{g['unique_cases']}/{g['total_trials']}/{g['eligible']} "
                f"缺测 {g['missing_result']} 未判 {g['unknown_judgment']} 排除 {g['excluded']} 纯测量 {g['measurement_only']}"
            )
        for key, m in run["metrics"].get(name, {}).items():
            if m["verdict"] == "regressed":
                lines.append(
                    f"  退化 {key} {m['baseline']} → {m['current']} {m['unit']} 分母 {m['denominator']} 核实 {m['verified']}"
                )
    return lines


def format_text(result: Row) -> str:
    """显示四轴、范围、逐组分母与首个追踪键。"""
    lines = [
        f"全套离线验收 {result['offline_passed']} · 退出 0 仅表示离线通过 · 不授予产品资格",
        "线上模型未运行，独立人审未执行。以下专项不在范围内",
        " / ".join(f"{k} {v}" for k, v in result["out_of_scope"].items()),
        "模块与套件对应关系（无登记套件的模块未验收）",
    ]
    for name, module in result.get("modules", {}).items():
        lines.append(f"{name} · {', '.join(module['suites']) or module['evidence']}")
    for run in result["runs"]:
        lines.extend(_format_run(run))
    if result["trace_issue"] or result.get("issues"):
        lines.append(str(result["trace_issue"] or result["issues"]))
    lines.extend(result["commands"].values())
    return "\n".join(lines)
