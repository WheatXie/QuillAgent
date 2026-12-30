"""计划构建（无副作用）、隔离执行、持久化报告写入与失败保留。"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
import uuid
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qa_lib.attribution import digest, missing_goal, project_goal, unique_fields
from qa_lib.budget import BudgetGateResult, evaluate_budget, preview_paid_item
from qa_lib.candidate_gate import PROTOCOL, candidate_gate, format_gate
from qa_lib.case_registry import ADAPTERS, project_cases, write_cases
from qa_lib.catalog import (
    DEFAULT_QA_OUT_ROOT,
    EVAL_BY_ID,
    MODULE_BY_NAME,
    PAID_BY_ID,
    REPO_ROOT,
    RESEARCH_GOAL,
    ModuleSpec,
    OfflineEvalSpec,
    PaidPreviewSpec,
    discover_test_files,
)
from qa_lib.coverage import evidence_lines, inventory
from qa_lib.env_guard import (
    PgCheckResult,
    build_isolated_env,
    check_docker_sandbox,
    check_local_pdfs,
    check_pg_url,
)
from qa_lib.parsers import (
    collect_pytest,
    format_denominator,
    parse_node_tap_counts,
)
from qa_lib.projection import fingerprint, project_metrics

# isort: split
from eval.early_stop import validate


@dataclass(frozen=True)
class SelectionRequest:
    """用户选择参数。"""

    modules: tuple[str, ...] = ()
    full: bool = False
    evals: tuple[str, ...] = ()
    all_evals: bool = False
    paid_previews: tuple[str, ...] = ()
    check: bool = False
    build: bool = False
    pg_url: str | None = None
    allow_paid: bool = False
    max_tokens: int | None = None
    out_root: Path = DEFAULT_QA_OUT_ROOT
    strict: bool = False


@dataclass(frozen=True)
class PlannedStep:
    """计划中的单个可执行或待跳过步骤。"""

    name: str
    kind: str
    title: str
    command: tuple[str, ...]
    cwd: str
    missing_prerequisites: tuple[str, ...] = ()
    coverage_files: tuple[str, ...] = ()
    eval_spec: OfflineEvalSpec | None = None
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """转为无副作用计划展示 JSON。"""
        return {
            "name": self.name,
            "kind": self.kind,
            "title": self.title,
            "command": list(self.command),
            "cwd": self.cwd,
            "executable_locally": not self.missing_prerequisites,
            "missing_prerequisites": list(self.missing_prerequisites),
            "coverage_files": list(self.coverage_files),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class ExecutionPlan:
    """完整执行计划（plan/dry-run 直接输出，不触盘、不启子进程）。"""

    modules: tuple[str, ...]
    full: bool
    steps: tuple[PlannedStep, ...]
    paid_previews: tuple[PaidPreviewSpec, ...]
    budget: BudgetGateResult
    pg_check: PgCheckResult
    isolation: dict[str, Any] = field(default_factory=dict)
    strict: bool = False

    def to_dict(self) -> dict[str, Any]:
        """序列化为机器可读 JSON。"""
        return {
            "mode": "full" if self.full else "targeted",
            "strict": self.strict,
            "modules": list(self.modules),
            "steps": [step.to_dict() for step in self.steps],
            "paid_previews": [preview_paid_item(item) for item in self.paid_previews],
            "budget": self.budget.to_dict(),
            "pg": {
                "requested": self.pg_check.requested,
                "usable": self.pg_check.usable,
                "status": self.pg_check.status,
                "reason": self.pg_check.reason,
                "sanitized_url": self.pg_check.sanitized_url,
            },
            "isolation": self.isolation,
        }


def _dedupe(items: tuple[str, ...]) -> list[str]:
    """按首次出现顺序去重，支持逗号分隔写法。"""
    seen: list[str] = []
    for raw in items:
        for piece in raw.split(","):
            name = piece.strip()
            if name and name not in seen:
                seen.append(name)
    return seen


def _resolve_module_tokens(
    tokens: list[str],
) -> tuple[list[ModuleSpec], list[str], list[str], list[str]]:
    modules: list[ModuleSpec] = []
    extra_evals: list[str] = []
    extra_paid: list[str] = []
    invalid: list[str] = []
    for name in tokens:
        if name in MODULE_BY_NAME:
            modules.append(MODULE_BY_NAME[name])
        elif name.startswith("eval:") and name.removeprefix("eval:") in EVAL_BY_ID:
            extra_evals.append(name.removeprefix("eval:"))
        elif name in PAID_BY_ID:
            extra_paid.append(name)
        else:
            invalid.append(name)
    return modules, extra_evals, extra_paid, invalid


def _resolve_eval_tokens(
    tokens: list[str],
) -> tuple[list[OfflineEvalSpec], list[str], list[str]]:
    evals: list[OfflineEvalSpec] = []
    extra_paid: list[str] = []
    invalid: list[str] = []
    for eid in tokens:
        clean_id = eid.removeprefix("eval:")
        if clean_id in EVAL_BY_ID:
            evals.append(EVAL_BY_ID[clean_id])
        elif eid in PAID_BY_ID:
            extra_paid.append(eid)
        else:
            invalid.append(eid)
    return evals, extra_paid, invalid


def resolve_selection(
    req: SelectionRequest,
) -> tuple[list[ModuleSpec], list[OfflineEvalSpec], list[PaidPreviewSpec]]:
    """校验并去重模块、离线评测与付费预览选择；无效名称抛 ValueError。"""
    modules, extra_evals, paid_from_mods, invalid = _resolve_module_tokens(_dedupe(req.modules))

    eval_tokens = (
        list(EVAL_BY_ID)
        if req.all_evals
        else list(dict.fromkeys([*_dedupe(req.evals), *extra_evals]))
    )
    offline_evals, paid_from_evals, bad_evals = _resolve_eval_tokens(eval_tokens)
    invalid.extend(bad_evals)

    paid_tokens = list(
        dict.fromkeys([*_dedupe(req.paid_previews), *paid_from_mods, *paid_from_evals])
    )
    paid_list: list[PaidPreviewSpec] = []
    for pid in paid_tokens:
        if pid in PAID_BY_ID:
            paid_list.append(PAID_BY_ID[pid])
        else:
            invalid.append(pid)

    if invalid:
        raise ValueError("无效目标名称，请核对 qa list 清单")
    return modules, offline_evals, paid_list


def _collect_logic_files(
    modules: list[ModuleSpec],
    *,
    full: bool,
    repo_root: Path,
) -> tuple[list[str], list[str], list[str]]:
    """合并去重选中的前后端测试文件；--full 动态覆盖磁盘全量测试。"""
    if full:
        be_all, fe_all = discover_test_files(repo_root)
        return be_all, fe_all, list(MODULE_BY_NAME.keys())
    be: list[str] = []
    fe: list[str] = []
    for mod in modules:
        for path in mod.backend_tests:
            if path not in be:
                be.append(path)
        for path in mod.frontend_tests:
            if path not in fe:
                fe.append(path)
    return be, fe, [m.name for m in modules]


def _check_eval_prereqs(spec: OfflineEvalSpec, repo_root: Path) -> list[str]:
    """检查单条离线评测缺失的本机文件、PDF 语料或 Docker 依赖。"""
    missing = [rel for rel in spec.required_files if not (repo_root / rel).is_file()]
    if spec.needs_local_pdfs:
        missing.extend("本机缺少公开 PDF 样本" for _ in check_local_pdfs(repo_root))
    if spec.needs_docker:
        ok, _ = check_docker_sandbox()
        if not ok:
            missing.append("Docker 或沙箱镜像不可用")
    return missing


def _pg_reason(pg: PgCheckResult) -> str:
    if pg.usable:
        return "一次性测试库可达"
    if not pg.requested:
        return "未传入 --pg-url，相关测试跳过"
    return "连接串不合规或一次性测试库不可达，相关测试跳过"


def preview_plan(plan: ExecutionPlan) -> ExecutionPlan:
    """仅展示仓库相对命令，隐藏本机路径。仅用于 CLI 展示，不能执行。"""
    return replace(
        plan,
        steps=tuple(
            replace(
                step,
                cwd=".",
                command=tuple(arg.removeprefix(step.cwd + "/") for arg in step.command),
            )
            for step in plan.steps
        ),
    )


def build_plan(req: SelectionRequest, repo_root: Path = REPO_ROOT) -> ExecutionPlan:
    """构建无副作用执行计划（不写磁盘、不启动任何测试或评测子进程）。"""
    modules, offline_evals, paid_previews = resolve_selection(req)
    be_files, fe_files, resolved_modules = _collect_logic_files(
        modules, full=req.full, repo_root=repo_root
    )
    pg = check_pg_url(req.pg_url)
    pg_check = replace(pg, sanitized_url=None, reason=_pg_reason(pg))
    steps: list[PlannedStep] = []
    py_bin = str(repo_root / "backend" / ".venv" / "bin" / "python")

    if be_files:
        notes = [pg_check.reason] if (req.full or any(m.optional_pg for m in modules)) else []
        steps.append(
            PlannedStep(
                name="backend:pytest",
                kind="logic_backend",
                title=f"后端逻辑测试（{len(be_files)} 文件，单次 pytest）",
                command=(py_bin, "-B", "-m", "qa_lib.pytest_index", *be_files),
                cwd=str(repo_root),
                coverage_files=tuple(be_files),
                notes=tuple(notes),
            )
        )
    if fe_files:
        steps.append(
            PlannedStep(
                name="frontend:node",
                kind="logic_frontend",
                title=f"前端逻辑测试（{len(fe_files)} 文件，单次 node --test）",
                command=("node", "--test", "--test-reporter=tap", *fe_files),
                cwd=str(repo_root),
                coverage_files=tuple(fe_files),
            )
        )
    for spec in offline_evals:
        missing = _check_eval_prereqs(spec, repo_root)
        cmd = (py_bin, "-B", spec.script, *spec.args)
        notes = (spec.replay_note,) if spec.replay_note else ()
        steps.append(
            PlannedStep(
                name=f"eval:{spec.id}",
                kind="candidate_eval" if spec == RESEARCH_GOAL else "offline_eval",
                title=spec.title,
                command=cmd,
                cwd=str(repo_root),
                missing_prerequisites=tuple(missing),
                eval_spec=spec,
                notes=notes,
            )
        )
    if req.check:
        steps.append(
            PlannedStep(
                name="static:check",
                kind="static_check",
                title="全仓静态门禁（scripts/check.sh）",
                command=(str(repo_root / "scripts" / "check.sh"),),
                cwd=str(repo_root),
            )
        )
    if req.build:
        steps.append(
            PlannedStep(
                name="frontend:build",
                kind="frontend_build",
                title="前端生产构建（pnpm build）",
                command=("pnpm", "--dir", str(repo_root / "frontend"), "build"),
                cwd=str(repo_root),
            )
        )

    budget = evaluate_budget(
        offline_evals,
        paid_previews,
        allow_paid=req.allow_paid,
        max_tokens=req.max_tokens,
    )
    isolation = {
        "temp_sqlite_db": True,
        "temp_data_dir": True,
        "dotenv_disabled": True,
        "external_api_env_stripped": True,
        "historical_baselines_protected": True,
    }
    return ExecutionPlan(
        modules=tuple(resolved_modules),
        full=req.full,
        steps=tuple(steps),
        paid_previews=tuple(paid_previews),
        budget=budget,
        pg_check=pg_check,
        isolation=isolation,
        strict=req.strict,
    )


def _git_metadata(repo_root: Path) -> dict[str, Any]:
    """仅保存提交指纹与脏状态。分支名称、文件名和 Git 错误均可能含私人信息。"""

    def _run_git(*args: str) -> bytes | None:
        try:
            proc = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, check=False)
        except OSError:
            return None
        return proc.stdout.strip() if proc.returncode == 0 else None

    head = _run_git("rev-parse", "--verify", "HEAD")
    status = _run_git("status", "--porcelain")
    commit = head[:12].decode() if head and re.fullmatch(rb"[0-9a-f]{40,64}", head) else "unknown"
    return {"commit": commit, "branch": None, "dirty": bool(status) if status is not None else None}


def _early_stop(
    suite: str, proc: subprocess.CompletedProcess[bytes], result: dict[str, Any]
) -> None:
    detail = project_cases(suite, None)
    result["case_detail"] = detail
    if not proc.stdout:
        return
    detail["reason"] = "invalid_report"
    if proc.returncode != 1:
        return
    try:
        data = json.loads(proc.stdout, object_pairs_hook=unique_fields)
        if validate(suite, data) != proc.stdout:
            return
    except (ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError):
        return
    detail.update(reason="early_stop", early_stop=data)
    result["diagnostics"]["early_stop"] = data


def _collect_offline(
    spec: OfflineEvalSpec | None,
    proc: subprocess.CompletedProcess[bytes],
    result: dict[str, Any],
) -> None:
    if not spec:
        raise ValueError("未登记评测")
    if proc.returncode and spec.id not in ADAPTERS:
        return
    diagnostics = result["diagnostics"]
    report = proc.stdout if proc.stdout.strip() else None
    diagnostics["machine_report"] = fingerprint(report)
    if proc.returncode and spec.id in {"reproduction", "team-contrast"}:
        _early_stop(spec.id, proc, result)
        return
    if spec.id in ADAPTERS:
        result["case_detail"] = project_cases(spec.id, report)
    if proc.returncode:
        return
    result["metrics"] = project_metrics(spec, report)
    if not result["metrics"]:
        diagnostics["category"] = "report_missing" if report is None else "invalid_metrics"
        result["error"] = "未采集到有效质量指标，请检查登记的报告来源和指标类型"
        result["counts"]["failed"] = 1


def _collect_pytest(
    proc: subprocess.CompletedProcess[bytes], step: PlannedStep, result: dict[str, Any]
) -> None:
    diagnostics = result["diagnostics"]
    code = proc.returncode
    interrupted = code == 2 or code < 0
    diagnostics["pytest"]["interrupted"] = interrupted
    try:
        collect_pytest(proc.stdout, step.coverage_files, Path(step.cwd), result)
    except (OSError, ValueError, TypeError, RecursionError):
        result["counts"]["errors"] = 1
        diagnostics["category"] = "pytest_interrupted" if interrupted else "invalid_pytest_index"
        result["error"] = "未取得可信的 pytest 索引，框架测试结果缺测"
        return
    if not code:
        result["status"] = "passed"
        diagnostics.update(stage="complete", category="ok")
        return
    category, error = {
        1: ("pytest_failed", "框架回归有失败或错误，请核对失败索引"),
        2: ("pytest_interrupted", "pytest 中断，未完成项不计入失败"),
        5: ("pytest_no_tests", "未采集到可执行测试"),
    }.get(code, ("pytest_error", "pytest 运行异常，请核对退出码"))
    diagnostics.update(stage="execute", category=category)
    result["error"] = error


def _collect_result(
    step: PlannedStep,
    result: dict[str, Any],
    proc: subprocess.CompletedProcess[bytes],
) -> None:
    diagnostics = result["diagnostics"]
    diagnostics["stdout"] = fingerprint(proc.stdout)
    diagnostics["stderr"] = fingerprint(proc.stderr)
    result["exit_code"] = proc.returncode
    passed = proc.returncode == 0
    if step.kind == "logic_backend":
        _collect_pytest(proc, step, result)
        return
    if step.kind == "logic_frontend":
        result["counts"] = parse_node_tap_counts(proc.stdout.decode(errors="replace"))
    elif step.eval_spec == RESEARCH_GOAL:
        diagnostics["machine_report"] = diagnostics["stdout"]
        result["attribution"] = project_goal(proc.stdout)
    elif step.kind == "offline_eval":
        _collect_offline(step.eval_spec, proc, result)
        if passed and not result["metrics"]:
            return
    if step.kind not in {"logic_backend", "logic_frontend"}:
        result["counts"]["passed" if passed else "failed"] = 1
    result["status"] = "passed" if passed else "failed"
    diagnostics["stage"] = "complete" if passed else "execute"
    diagnostics["category"] = "ok" if passed else "nonzero_exit"
    if not passed:
        result["error"] = "子进程非零退出，请按步骤与退出码在隔离环境复测"


def _execute_step(
    step: PlannedStep,
    *,
    env: dict[str, str],
    scratch: Path,
    result: dict[str, Any],
) -> None:
    scratch.mkdir()
    cmd = [arg.replace("{artifact_dir}", str(scratch)) for arg in step.command]
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            cwd=step.cwd,
            env={**env, "QUILL_EVAL_OUT_DIR": str(scratch)},
            capture_output=True,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        result["counts"]["errors"] = 1
        result["error"] = "子进程未正常启动，请核对本机依赖与工作目录"
        return
    result["duration_ms"] = round((time.perf_counter() - started) * 1000)
    result["diagnostics"]["stage"] = "collect"
    try:
        _collect_result(step, result, proc)
    except (
        OSError,
        ValueError,
        OverflowError,
        RecursionError,
        AttributeError,
        KeyError,
        TypeError,
    ):
        result["counts"]["failed"] = 1
        result["diagnostics"]["category"] = "invalid_metrics"
        result["error"] = "未采集到有效质量指标，请核对报告格式与编码"


def _step_identity(step: PlannedStep, index: int) -> tuple[str, str]:
    if step.eval_spec == RESEARCH_GOAL:
        return "eval:research-goal", "candidate_eval"
    if step.kind == "offline_eval" and step.eval_spec:
        return f"eval:{step.eval_spec.id}", "offline_eval"
    names = {
        "logic_backend": "backend:pytest",
        "logic_frontend": "frontend:node",
        "static_check": "static:check",
        "frontend_build": "frontend:build",
    }
    if step.kind in names and step.name == names[step.kind]:
        return step.name, step.kind
    return f"step-{index}", step.kind if step.kind in names else "unknown"


def _initial_index(kind: str, run_id: str) -> dict[str, Any]:
    if kind != "logic_backend":
        return {}
    return {
        "pytest": {
            "issue": 66,
            "run_id": run_id,
            "collected": None,
            "collect_skipped": None,
            "teardown_skipped": None,
            "interrupted": False,
            "missing": None,
            "locations": [],
        }
    }


def _run_step(
    step: PlannedStep, env: dict[str, str], scratch: Path, run_dir: Path, index: int
) -> dict[str, Any]:
    spec = EVAL_BY_ID.get(step.eval_spec.id) if step.eval_spec else None
    step = replace(step, eval_spec=spec)
    name, kind = _step_identity(step, index)
    missing = [
        item
        if spec
        and item in (*spec.required_files, "本机缺少公开 PDF 样本", "Docker 或沙箱镜像不可用")
        else "本机前提不可用"
        for item in step.missing_prerequisites
    ]
    result: dict[str, Any] = {
        "name": name,
        "kind": kind,
        "title": spec.title if spec else kind,
        "status": "skipped" if missing else "failed",
        "exit_code": None,
        "duration_ms": None,
        "counts": {"passed": 0, "failed": 0, "skipped": int(bool(missing)), "errors": 0},
        "missing_prerequisites": missing,
        "log_path": f"{run_dir.name}/logs/{index}.log",
        "metrics": [],
        "error": None,
        "comparability_key": spec.comparability_key if spec else None,
        "baseline_id": spec.baseline_id if spec else None,
        "diagnostics": {
            **_initial_index(kind, run_dir.name),
            "stage": "prerequisites" if missing else "launch",
            "category": "missing_prerequisite" if missing else "launch_error",
            "stdout": None,
            "stderr": None,
            "machine_report": None,
            "purpose": "字节数和 SHA-256 仅供复测核对；null 表示未采集或不适用。按步骤与退出码定位，原文未保留。",
        },
    }
    if not missing:
        _execute_step(step, env=env, scratch=scratch / str(index), result=result)
    if spec == RESEARCH_GOAL:
        result["registry"] = deepcopy(PROTOCOL) | {"config_sha256": digest(step.command[1:])}
    if spec == RESEARCH_GOAL and "attribution" not in result:
        result["attribution"] = missing_goal(result["diagnostics"]["category"])
    log = {k: result[k] for k in ("name", "status", "counts", "exit_code", "diagnostics")}
    (run_dir.parent / result["log_path"]).write_text(
        json.dumps(log, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    target = run_dir / "artifacts" / str(index)
    if spec and spec.id in ADAPTERS:
        detail = result.pop("case_detail", None)
        if detail is None:
            detail = project_cases(spec.id, None)
            detail["reason"] = "missing_resource" if missing else "launch_error"
        if spec.id == "agent-state":
            detail["history"] = {"baseline_id": spec.baseline_id, "reason": "aggregate_only"}
        result["case_summary"] = write_cases(detail, run_dir, index)
    if "attribution" in result:
        target.mkdir()
        (target / "attribution.json").write_text(
            json.dumps(result["attribution"], ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if result["metrics"]:
        target.mkdir(exist_ok=True)
        (target / "metrics.json").write_text(
            json.dumps({"name": name, "metrics": result["metrics"]}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return result


def _gate_section(summary: dict[str, Any]) -> list[str]:
    if "candidate_gate" in summary:
        return ["", "## 候选准入", format_gate(summary["candidate_gate"])]
    return []


def _pytest_section(summary: dict[str, Any]) -> list[str]:
    lines = []
    for step in summary["steps"]:
        if index := step["diagnostics"].get("pytest"):
            missing = index["missing"] if index["missing"] is not None else "未知"
            interrupted = "是" if index["interrupted"] else "否"
            lines.extend(["", f"## 框架回归 #66 · 中断 {interrupted} · 缺测 {missing}"])
            if index["collect_skipped"] or index["teardown_skipped"]:
                lines.append(
                    f"采集跳过 {index['collect_skipped']} · 清理跳过 {index['teardown_skipped']}"
                )
            for row in index["locations"]:
                line = f":{row['line']}" if row["line"] else ""
                lines.append(f"- `{row['file']}{line}` {row['phase']} × {row['count']}")
    return lines


def _early_section(summary: dict[str, Any]) -> list[str]:
    lines = []
    for step in summary["steps"]:
        if stop := step["diagnostics"].get("early_stop"):
            failed = "、".join(f"`{key}`（`{value}`）" for key, value in stop["failed"].items())
            unknown = "、".join(stop["unjudged"])
            lines.extend(
                [
                    "",
                    f"## 早停 #69 · {stop['suite']}",
                    f"已完成检查 {len(stop['completed'])} · 未执行 {len(stop['not_run'])} · 未判 {unknown or '无'}",
                    f"最早可证阶段 {stop['earliest_stage'] or '未知'} · 已确认失败 {failed or '无'}",
                ]
            )
    return lines


def _render_summary_md(summary: dict[str, Any]) -> str:
    """生成简短中文 Markdown 汇总报告。"""
    git = summary["git"]
    totals = summary["totals"]
    budget = summary["budget"]
    lines = [
        f"# QA 运行报告 · {summary['run_id']}",
        "",
        f"- Git：`{git['commit']}`（dirty={git['dirty']}）",
        f"- 状态：**{summary['status']}**（通过 {totals['passed']} / 失败 {totals['failed']} / 跳过 {totals['skipped']} / 异常 {totals['errors']}，总耗时 {summary['duration_ms']} ms）",
        f"- 模块：`{', '.join(summary['modules']) or '-'}`",
        f"- 预算：本次新增模型 token = `{budget['new_model_tokens']['actual']}`；离线回放估算 = `{budget['replay_approx_tokens']}`；历史参考用量 = `{budget['historical_usage_tokens']}`",
        f"- 计费口径：{budget['billing_note']}",
        "",
        "文件路径相对输出根目录。日志含阶段、计数、框架定位与输出指纹。未采集的耗时标为 —。",
        "",
        "| 步骤 | 状态 | 通过/失败/跳过 | 耗时 ms | 日志 |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    for step in summary["steps"]:
        c = step["counts"]
        lines.append(
            f"| {step['name']} | {step['status']} | {c['passed']}/{c['failed']}/{c['skipped']} "
            f"| {step['duration_ms'] if step['duration_ms'] is not None else '—'} | `{step['log_path']}` |"
        )
    lines.extend(_early_section(summary))
    lines.extend(_pytest_section(summary))
    lines.extend(evidence_lines(summary))
    lines.extend(_gate_section(summary))
    metric_steps = [s for s in summary["steps"] if s.get("metrics")]
    if metric_steps:
        lines.extend(["", "## 质量指标"])
        for step in metric_steps:
            lines.append(f"- **{step['name']}**（{step['title']}）")
            for m in step["metrics"]:
                denom = format_denominator(m)
                lines.append(f"  - {m['label']}: {m['value']}{denom} {m['unit']}")
    error_steps = [s for s in summary["steps"] if s.get("error")]
    if error_steps:
        lines.extend(["", "## 步骤失败"])
        for step in error_steps:
            lines.append(f"- **{step['name']}**：{step['error']}")
    skipped_steps = [s for s in summary["steps"] if s.get("missing_prerequisites")]
    if skipped_steps:
        lines.extend(["", "## 缺项与部分覆盖"])
        for step in skipped_steps:
            lines.append(f"- **{step['name']}**：缺少 {', '.join(step['missing_prerequisites'])}")
    return "\n".join(lines) + "\n"


def _overall_status(results: list[dict[str, Any]]) -> str:
    has_failed = any(step["status"] == "failed" for step in results)
    has_skipped = any(step["status"] == "skipped" for step in results)
    if has_failed:
        return "failed"
    if has_skipped and any(step["status"] == "passed" for step in results):
        return "partial"
    if has_skipped:
        return "skipped"
    return "passed"


def execute_plan(
    plan: ExecutionPlan,
    *,
    out_root: Path = DEFAULT_QA_OUT_ROOT,
    repo_root: Path = REPO_ROOT,
    pg_url: str | None = None,
    relative_paths: bool = False,
) -> tuple[int, dict[str, Any]]:
    """执行已构建计划：先预算门禁，再隔离执行，最终持久化报告。"""
    if not plan.budget.allowed:
        return plan.budget.exit_code, {
            "status": "blocked_by_budget",
            "budget": plan.budget.to_dict(),
            "steps": [],
            "report_dir": None,
        }

    git = _git_metadata(repo_root)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    run_id = f"{stamp}-{git['commit']}-{uuid.uuid4().hex[:6]}"
    run_dir = out_root / run_id
    logs_dir, artifacts_dir = run_dir / "logs", run_dir / "artifacts"
    run_dir.mkdir(parents=True, mode=0o700)
    logs_dir.mkdir()
    artifacts_dir.mkdir()

    started = time.perf_counter()
    usable_pg = pg_url if plan.pg_check.usable else None
    with tempfile.TemporaryDirectory(prefix="quill-qa-env-") as tmp_dir:
        env = build_isolated_env(Path(tmp_dir), repo_root=repo_root, pg_url=usable_pg)
        results = [
            _run_step(step, env, Path(tmp_dir), run_dir, index)
            for index, step in enumerate(plan.steps, 1)
        ]

    status = _overall_status(results)
    summary: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "git": git,
        "mode": "full" if plan.full else "targeted",
        "modules": [name for name in plan.modules if name in MODULE_BY_NAME],
        "status": status,
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "totals": {
            key: sum(int(step["counts"].get(key, 0)) for step in results)
            for key in ("passed", "failed", "skipped", "errors")
        },
        "budget": plan.budget.to_dict(),
        "pg": {
            "requested": plan.pg_check.requested,
            "usable": plan.pg_check.usable,
            "status": "ready" if plan.pg_check.usable else "skipped",
            "reason": _pg_reason(plan.pg_check),
        },
        "report_dir": run_id,
        "summary_json": f"{run_id}/summary.json",
        "summary_md": f"{run_id}/summary.md",
        "steps": results,
        "coverage": inventory(results),
    }
    if plan.strict or any("attribution" in s for s in results):
        summary["candidate_gate"] = candidate_gate(summary)
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / "summary.md").write_text(_render_summary_md(summary), encoding="utf-8")
    if not relative_paths:
        # 本地 Python 调用方可直接打开文件。落盘报告和 CLI 均只使用相对路径。
        for key in ("report_dir", "summary_md", "summary_json"):
            summary[key] = str(out_root / summary[key])
        for step in results:
            step["log_path"] = str(out_root / step["log_path"])
    rejected = plan.strict and not summary["candidate_gate"]["candidate_passed"]
    return int(status == "failed" or rejected), summary
