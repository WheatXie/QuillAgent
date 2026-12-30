"""盘面摘要和指标的封闭协议，不从报告加载文件路径、命令或外部配置。"""

import json
import math
import re
from datetime import datetime
from pathlib import Path

from qa_lib.archive_gate import _ABSOLUTE
from qa_lib.attribution import Row, digest, require, unique_fields
from qa_lib.budget import evaluate_budget
from qa_lib.candidate_gate import candidate_gate
from qa_lib.catalog import (
    BASELINE_PATH,
    EVAL_BY_ID,
    MODULE_BY_NAME,
    OfflineEvalSpec,
    registered_test_files,
)
from qa_lib.coverage import inventory
from qa_lib.env_guard import PgCheckResult
from qa_lib.projection import fingerprint
from qa_lib.runner import _overall_status, _pg_reason

# isort: split
from eval.early_stop import validate

_COUNTS = {"passed", "failed", "skipped", "errors"}
_BASIC = {
    "name",
    "kind",
    "title",
    "status",
    "exit_code",
    "duration_ms",
    "counts",
    "missing_prerequisites",
    "log_path",
    "metrics",
    "error",
    "comparability_key",
    "baseline_id",
    "diagnostics",
}
_LOGIC = {
    "backend:pytest": "logic_backend",
    "frontend:node": "logic_frontend",
    "static:check": "static_check",
    "frontend:build": "frontend_build",
}
_STATES = {
    "ok": ("passed", "complete", None),
    "nonzero_exit": ("failed", "execute", "子进程非零退出，请按步骤与退出码在隔离环境复测"),
    "missing_prerequisite": ("skipped", "prerequisites", None),
    "launch_error": ("failed", "launch", "子进程未正常启动，请核对本机依赖与工作目录"),
    "report_missing": ("failed", "collect", "未采集到有效质量指标，请检查登记的报告来源和指标类型"),
    "invalid_metrics": ("failed", "collect", "未采集到有效质量指标，请核对报告格式与编码"),
}
_PURPOSE = (
    "字节数和 SHA-256 仅供复测核对；null 表示未采集或不适用。按步骤与退出码定位，原文未保留。"
)


def _uint(n: object) -> bool:
    return type(n) is int and n >= 0


def check_metric_domain(metric: Row, spec: OfflineEvalSpec) -> None:
    """汇总和逐题复算共用的数值域。"""
    key, unit = metric["key"], metric["unit"]
    absolute = (spec.baseline_id, spec.comparability_key, key, unit) in _ABSOLUTE
    n, value = metric["denominator"], metric["value"]
    require(n is None if absolute else _uint(n) and n > 0)
    require(type(value) in (float, int) and math.isfinite(value))
    if unit in {"条", "行", "次", "题", "标记"}:
        require(_uint(value) and (n is None or value <= n))
    if unit == "标记":
        require(value in (0, 1))
    if unit == "score":
        require((-1 if key.endswith("delta") else 0) <= value <= 1)
    elif unit == "%":
        require(0 <= value <= 100)
    else:
        require(value >= 0)


def _check_metrics(metrics: list[Row], spec: OfflineEvalSpec) -> None:
    # 只取历史登记的指标词表。若解析器另有指标，明确补充；不引入历史分数和门槛。
    entries = json.loads(BASELINE_PATH.read_bytes(), object_pairs_hook=unique_fields)["entries"]
    names = {e["id"]: {m["key"]: (m["label"], m["unit"]) for m in e["metrics"]} for e in entries}
    expected = names[spec.baseline_id]
    if spec.id == "annotation-papers":
        expected.update(names["annotation-synthetic"])
    if spec.id == "memory-arena-blind":
        expected["gated_semantic_exact_sets"] = names["memory-arena-dev"][
            "gated_semantic_exact_sets"
        ]
    if spec.id == "reproduction":
        expected["variance_ratio"] = ("未缩放/缩放方差比", "ratio")
    for metric in metrics:
        require(metric.keys() == {"key", "label", "unit", "value", "denominator"})
        require(expected.pop(metric["key"]) == (metric["label"], metric["unit"]))
        check_metric_domain(metric, spec)
    require(not expected)


def _pytest_index(index: Row, run_id: str) -> None:
    # 只核对批号、位置和登记字段。迁移后测试文件可能已变，不从当前文件读取旧行号。
    counts = {"collected", "missing", "collect_skipped", "teardown_skipped"}
    require(index.keys() == counts | {"run_id", "issue", "locations", "interrupted"})
    require(type(index["issue"]) is int and index["issue"] == 66 and index["run_id"] == run_id)
    require(type(index["interrupted"]) is bool and isinstance(index["locations"], list))
    require(all(index[k] is None or _uint(index[k]) for k in counts))
    stems = {Path(s).stem for s in registered_test_files()[0]}
    for row in index["locations"]:
        require(row.keys() == {"file", "line", "phase", "count"} and row["file"] in stems)
        require(row["phase"] in {"call", "setup", "teardown", "collect"})
        require(row["line"] is None or (_uint(row["line"]) and row["line"] > 0))
        require(_uint(row["count"]) and row["count"] > 0)


def _diagnostic_state(step: Row, run_id: str) -> tuple[str, str, str | None]:
    diag = step["diagnostics"]
    fields = {"stage", "category", "purpose", "stdout", "stderr", "machine_report"}
    category = diag["category"]
    if "early_stop" in diag:
        fields.add("early_stop")
        require(category == "nonzero_exit" and step["exit_code"] == 1)
        raw = validate(step["name"].removeprefix("eval:"), diag["early_stop"])
        require(fingerprint(raw) == diag["machine_report"])
    if step["name"] == "backend:pytest" and "pytest" in diag:
        fields.add("pytest")
        _pytest_index(diag["pytest"], run_id)
        require(diag.keys() == fields)
        if (
            category in ("invalid_pytest_index", "pytest_interrupted")
            and diag["stage"] == "collect"
        ):
            return "failed", "collect", "未取得可信的 pytest 索引，框架测试结果缺测"
        if diag["stage"] == "execute":
            errors = {
                "pytest_failed": "框架回归有失败或错误，请核对失败索引",
                "pytest_interrupted": "pytest 中断，未完成项不计入失败",
                "pytest_no_tests": "未采集到可执行测试",
                "pytest_error": "pytest 运行异常，请核对退出码",
            }
            return "failed", "execute", errors[category]
    require(diag.keys() == fields)
    return _STATES[category]


def _diagnostics(step: Row, run_id: str) -> None:
    diag = step["diagnostics"]
    require(diag["purpose"] == _PURPOSE)
    category = diag["category"]
    status, stage, error = _diagnostic_state(step, run_id)
    require(step["status"] == status and diag["stage"] == stage)
    if category == "invalid_metrics":
        require(step["error"] in (error, _STATES["report_missing"][2]))
    else:
        require(step["error"] == error)
    started = category not in ("missing_prerequisite", "launch_error")
    require(bool(step["missing_prerequisites"]) == (status == "skipped"))
    code = step["exit_code"]
    if started:
        require(_uint(step["duration_ms"]) and type(code) is int)
        require((code == 0) if status == "passed" else (code != 0 or stage == "collect"))
    else:
        require(step["duration_ms"] is None and code is None)
    for key in ("stdout", "stderr"):
        fp = diag[key]
        if started:
            require(fp.keys() == {"bytes", "sha256"} and _uint(fp["bytes"]))
            require(bool(re.fullmatch("[0-9a-f]{64}", fp["sha256"])))
        else:
            require(fp is None)
    require(digest(diag["machine_report"]) in (digest(None), digest(diag["stdout"])))


def check_step(step: Row, run_id: str, index: int) -> None:
    """步骤必须对应登记的执行类型、状态、标题、前提和相对日志位置。"""
    _diagnostics(step, run_id)
    require(step["log_path"] == f"{run_id}/logs/{index}.log")
    counts = step["counts"]
    require(counts.keys() == _COUNTS and all(_uint(n) for n in counts.values()))
    require(isinstance(step["metrics"], list) and isinstance(step["missing_prerequisites"], list))
    if step["name"] in _LOGIC:
        require(step.keys() == _BASIC and _LOGIC[step["name"]] == step["kind"] == step["title"])
        require(step["baseline_id"] is None and step["comparability_key"] is None)
        require(not step["metrics"] and not step["missing_prerequisites"])
        return
    spec = EVAL_BY_ID[step["name"].removeprefix("eval:")]
    goal = spec.id == "research-goal"
    require(step.keys() == _BASIC | ({"attribution", "registry"} if goal else {"case_summary"}))
    require(step["name"] == f"eval:{spec.id}" and step["title"] == spec.title)
    require(step["kind"] == ("candidate_eval" if goal else "offline_eval"))
    require(
        step["baseline_id"] == spec.baseline_id
        and step["comparability_key"] == spec.comparability_key
    )
    require(
        set(step["missing_prerequisites"])
        <= {
            *spec.required_files,
            "本机缺少公开 PDF 样本",
            "Docker 或沙箱镜像不可用",
            "本机前提不可用",
        }
    )
    outcome = "errors" if step["diagnostics"]["category"] == "launch_error" else step["status"]
    require(counts == dict.fromkeys(_COUNTS, 0) | {outcome: 1})
    require(bool(step["metrics"]) == (not goal and step["status"] == "passed"))
    if step["status"] == "passed":
        require(step["diagnostics"]["machine_report"]["bytes"] > 0)
    if step["metrics"]:
        _check_metrics(step["metrics"], spec)


def _inventory(report: Row) -> None:
    expected = inventory(report["steps"])
    for name, row in expected.items():
        actual = report["coverage"][name]
        if row["status"] == "not_run" and name in EVAL_BY_ID and actual["reason"] != "not_run":
            # 旧版本未选择的套件可能尚无逐题适配器。
            reason = (
                "snapshot_only"
                if row["execution_source"] == "frozen_replay"
                else "aggregate_projection_only"
            )
            row.update(per_case_capable=False, reason=reason)
    require(digest(expected) == digest(report["coverage"]))


def _metadata(report: Row) -> None:
    git = report["git"]
    require(git.keys() == {"commit", "branch", "dirty"} and git["branch"] is None)
    require(git["dirty"] is None or type(git["dirty"]) is bool)
    require(bool(re.fullmatch("[0-9a-f]{12}|unknown", git["commit"])))
    run = report["run_id"]
    require(bool(re.fullmatch(r"[0-9]{8}-[0-9]{6}-" + git["commit"] + "-[0-9a-f]{6}", run)))
    require(report["report_dir"] == run and report["summary_json"] == f"{run}/summary.json")
    require(report["summary_md"] == f"{run}/summary.md")
    stamp = report["timestamp_utc"]
    require(datetime.fromisoformat(stamp).isoformat() == stamp and stamp.endswith("+00:00"))
    require(_uint(report["duration_ms"]) and report["mode"] in ("full", "targeted"))
    require(isinstance(report["modules"], list) and set(report["modules"]) <= MODULE_BY_NAME.keys())
    pg = report["pg"]
    require(pg.keys() == {"requested", "usable", "status", "reason"})
    require(type(pg["requested"]) is bool and type(pg["usable"]) is bool)
    require(pg["status"] == ("ready" if pg["usable"] else "skipped"))
    require(pg["reason"] == _pg_reason(PgCheckResult(**pg)))


def check_summary(report: Row, suites: set[str]) -> None:
    """重算汇总计数、覆盖与预算，仅核对内嵌候选记录是否一致。"""
    fields = {
        "schema_version",
        "run_id",
        "timestamp_utc",
        "git",
        "mode",
        "modules",
        "status",
        "duration_ms",
        "totals",
        "budget",
        "pg",
        "report_dir",
        "summary_json",
        "summary_md",
        "steps",
        "coverage",
    }
    require(fields <= report.keys() <= fields | {"candidate_gate"})
    require(type(report["schema_version"]) is int and report["schema_version"] == 1)
    _metadata(report)
    steps = report["steps"]
    require(len({s["name"] for s in steps}) == len(steps))
    require(report["status"] == _overall_status(steps))
    totals = {key: sum(s["counts"][key] for s in steps) for key in _COUNTS}
    require(digest(totals) == digest(report["totals"]))
    _inventory(report)
    tokens = report["budget"]["new_model_tokens"]
    limit = tokens["max_tokens_limit"]
    require((limit is None or _uint(limit)) and type(tokens["allow_paid"]) is bool)
    expected = evaluate_budget(
        [EVAL_BY_ID[s] for s in suites], [], allow_paid=tokens["allow_paid"], max_tokens=limit
    )
    require(digest(report["budget"]) == digest(expected.to_dict()))
    if "candidate_gate" in report or "research-goal" in suites:
        require(digest(report["candidate_gate"]) == digest(candidate_gate(report)))
