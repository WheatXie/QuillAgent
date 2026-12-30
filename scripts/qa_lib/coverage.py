"""逐题能力清单。登记来源描述该命令运行的对象，未跑不代表已获得任何证据。"""

from qa_lib.attribution import CHECKS, Row
from qa_lib.case_registry import ADAPTERS
from qa_lib.catalog import EVAL_BY_ID, PAID_BY_ID, RESEARCH_GOAL

_FROZEN = {
    "industry",
    "agent-reliability",
    "rag-scifact",
    "rag-transfer",
    "compression-paired",
    "rank-replay",
}
_SCRIPTED = {"research-goal", "agent-state", "team-contrast", "annotation"}


def _source(name: str) -> str:
    if name in _FROZEN:
        return "frozen_replay"
    if name in _SCRIPTED:
        return "synthetic"
    return "local_execution"


def _entry(name: str, step: Row) -> Row:
    if name in ADAPTERS:
        adapter = ADAPTERS[name]
        index = step.get("case_summary", {})
        groups = index.get("groups", [])
        graders = {g["grading_source"] for g in groups}
        return {
            "status": step.get("status", "not_run"),
            "execution_source": adapter.source,
            "grading_source": next(iter(graders)) if len(graders) == 1 else None,
            "per_case_capable": adapter.capable,
            "per_case_available": bool(groups),
            "reason": index.get("reason", "not_run"),
        }
    source = _source(name)
    capable = name == RESEARCH_GOAL.id
    status = step.get("status", "not_run")
    goal = step.get("attribution", {})
    available = capable and goal.get("summary", {}).get("eligible") == len(CHECKS)
    reason = "snapshot_only" if source == "frozen_replay" else "aggregate_projection_only"
    if capable:
        reason = goal.get("reason", "incomplete_trials" if goal else "not_run")
    return {
        "status": status,
        "execution_source": source,
        "grading_source": "local_execution" if capable else None,
        "per_case_capable": capable,
        "per_case_available": available,
        "reason": None if available else reason,
    }


def inventory(steps: list[Row]) -> Row:
    """所有白名单目标逐项登记，未执行、聚合、冻结、付费预览分别标识。"""
    by_name = {step["name"]: step for step in steps}
    return {name: _entry(name, by_name.get(f"eval:{name}", {})) for name in EVAL_BY_ID} | {
        name: {
            "status": "not_run",
            "execution_source": "live_model",
            "grading_source": None,
            "per_case_capable": False,
            "per_case_available": False,
            "reason": "preview_only",
        }
        for name in PAID_BY_ID
    }


def evidence_lines(summary: Row) -> list[str]:
    """只对逐题目标列分母。归档和执行状态无法替代候选准入。"""
    lines = [
        "",
        "## 证据来源与逐题覆盖",
        "冻结复算仅核对历史结果，不证明新版本提升。脚本演练不代表线上表现。",
    ]
    for name, item in summary["coverage"].items():
        if item["status"] != "not_run":
            reason = item["reason"] or "逐题可查"
            lines.append(f"- {name} · {item['execution_source']} · {item['status']} · {reason}")
    absent = [name for name, item in summary["coverage"].items() if item["status"] == "not_run"]
    lines.append("未运行（含仅预算预览）：" + "、".join(absent))
    for step in summary["steps"]:
        if "case_summary" in step:
            index = step["case_summary"]
            lines.append(f"- {index['suite']} 本次逐题账 `{index['path']}`")
            if "history" in index:
                lines.append(f"  - 历史 {index['history']['baseline_id']} 仅有汇总，无逐题明细。")
            for group in index["groups"]:
                s = group["summary"]
                lines.append(
                    f"  - {group['run']['variant']} 独立题 {s['unique_cases']}，题次 {s['total_trials']}，有效 {s['eligible']}。常规通过 {s['regular']['passed']}/{s['regular']['eligible']}，负控拦截 {s['negative_controls']['passed']}/{s['negative_controls']['eligible']}。"
                )
        if "attribution" in step:
            goal = step["attribution"]
            s = goal["summary"]
            lines.extend(
                [
                    "",
                    "### 脚本演练与本地判分",
                    f"独立题 {s['unique_cases']}，题次 {s['total_trials']}，有效 {s['eligible']}。常规题通过 {s['trials_passed']}/{s['trials_total']}，负控拦截 {s['negative_controls_caught']}/{s['negative_controls_total']}。",
                    " · ".join(f"{key}={count}" for key, count in goal["ledger"]["counts"].items()),
                ]
            )
    return lines
