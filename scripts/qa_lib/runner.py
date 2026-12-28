"""计划构建（无副作用）、隔离执行、持久化报告写入与失败保留。"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from qa_lib.budget import BudgetGateResult, evaluate_budget, preview_paid_item
from qa_lib.catalog import (
    DEFAULT_QA_OUT_ROOT,
    EVAL_BY_ID,
    MODULE_BY_NAME,
    OFFLINE_EVALS,
    PAID_BY_ID,
    REPO_ROOT,
    ModuleSpec,
    OfflineEvalSpec,
    PaidPreviewSpec,
    discover_test_files,
)
from qa_lib.env_guard import (
    PgCheckResult,
    build_isolated_env,
    check_docker_sandbox,
    check_local_pdfs,
    check_pg_url,
)
from qa_lib.parsers import (
    parse_eval_metrics,
    parse_node_tap_counts,
    parse_pytest_counts,
    safe_load_json,
)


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

    def to_dict(self) -> dict[str, Any]:
        """序列化为机器可读 JSON。"""
        return {
            "mode": "full" if self.full else "targeted",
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
        [e.id for e in OFFLINE_EVALS]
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
        raise ValueError(f"无效目标名称：{', '.join(invalid)}")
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
        missing.extend(check_local_pdfs(repo_root))
    if spec.needs_docker:
        ok, reason = check_docker_sandbox()
        if not ok:
            missing.append(reason)
    return missing


def build_plan(req: SelectionRequest, repo_root: Path = REPO_ROOT) -> ExecutionPlan:
    """构建无副作用执行计划（不写磁盘、不启动任何测试或评测子进程）。"""
    modules, offline_evals, paid_previews = resolve_selection(req)
    be_files, fe_files, resolved_modules = _collect_logic_files(
        modules, full=req.full, repo_root=repo_root
    )
    pg_check = check_pg_url(req.pg_url)
    steps: list[PlannedStep] = []
    py_bin = str(repo_root / "backend" / ".venv" / "bin" / "python")

    if be_files:
        notes = [pg_check.reason] if (req.full or any(m.optional_pg for m in modules)) else []
        steps.append(
            PlannedStep(
                name="backend:pytest",
                kind="logic_backend",
                title=f"后端逻辑测试（{len(be_files)} 文件，单次 pytest）",
                command=(py_bin, "-B", "-m", "pytest", "-q", *be_files),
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
                kind="offline_eval",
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
    )


def _git_metadata(repo_root: Path) -> dict[str, Any]:
    """读取当前仓库提交号、分支与工作区脏状态。"""

    def _run_git(*args: str) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False
        )
        return proc.stdout.strip() if proc.returncode == 0 else "unknown"

    return {
        "commit": _run_git("rev-parse", "--short", "HEAD"),
        "branch": _run_git("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(_run_git("status", "--porcelain")),
    }


def _collect_offline_eval_result(
    spec: OfflineEvalSpec,
    *,
    returncode: int,
    stdout: str,
    step_artifact_dir: Path,
) -> tuple[str, dict[str, int], list[dict[str, Any]], str | None]:
    """收集并校验离线评测指标；退出码为 0 但缺有效指标时判失败，不得误报通过。"""
    if returncode != 0:
        return "failed", {"passed": 0, "failed": 1, "skipped": 0, "errors": 0}, [], None
    payload: dict[str, Any] | None = None
    if spec.output_kind == "stdout_json":
        payload = safe_load_json(stdout)
    elif spec.output_file:
        out_file = step_artifact_dir / spec.output_file
        if out_file.is_file():
            payload = safe_load_json(out_file.read_text(encoding="utf-8"))
    metrics = parse_eval_metrics(spec.parser_key, payload)
    if spec.parser_key and (payload is None or not metrics):
        reason = (
            f"脚本退出码为 0，但未采集到有效质量指标（output_kind={spec.output_kind}"
            f", output_file={spec.output_file or '-'}, parser={spec.parser_key}）"
        )
        return "failed", {"passed": 0, "failed": 1, "skipped": 0, "errors": 0}, [], reason
    return "passed", {"passed": 1, "failed": 0, "skipped": 0, "errors": 0}, metrics, None


def _execute_step(
    step: PlannedStep,
    *,
    env: dict[str, str],
    log_path: Path,
    artifact_dir: Path,
) -> dict[str, Any]:
    """执行单个计划步骤并安全解析输出，缺项时直接诚实跳过。"""
    if step.missing_prerequisites:
        log_path.write_text(
            "跳过执行：缺少本机前提\n"
            + "\n".join(f"- {m}" for m in step.missing_prerequisites)
            + "\n",
            encoding="utf-8",
        )
        return {
            "name": step.name,
            "kind": step.kind,
            "title": step.title,
            "status": "skipped",
            "exit_code": None,
            "duration_ms": 0,
            "counts": {"passed": 0, "failed": 0, "skipped": 1, "errors": 0},
            "missing_prerequisites": list(step.missing_prerequisites),
            "log_path": str(log_path),
            "metrics": [],
            "error": None,
            "comparability_key": step.eval_spec.comparability_key if step.eval_spec else None,
            "baseline_id": step.eval_spec.baseline_id if step.eval_spec else None,
        }

    step_artifact_dir = artifact_dir / step.name.replace(":", "_")
    step_artifact_dir.mkdir(parents=True, exist_ok=True)
    cmd = [arg.replace("{artifact_dir}", str(step_artifact_dir)) for arg in step.command]
    step_env = {**env, "QUILL_EVAL_OUT_DIR": str(step_artifact_dir)}

    started = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=step.cwd,
        env=step_env,
        capture_output=True,
        text=True,
        check=False,
    )
    duration_ms = round((time.perf_counter() - started) * 1000)
    combined = proc.stdout + ("\n--- STDERR ---\n" + proc.stderr if proc.stderr else "")
    log_path.write_text(combined, encoding="utf-8")

    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    metrics: list[dict[str, Any]] = []
    status = "passed" if proc.returncode == 0 else "failed"
    error: str | None = None

    if step.kind == "logic_backend":
        counts = parse_pytest_counts(combined)
    elif step.kind == "logic_frontend":
        counts = parse_node_tap_counts(proc.stdout)
    elif step.kind == "offline_eval" and step.eval_spec is not None:
        status, counts, metrics, error = _collect_offline_eval_result(
            step.eval_spec,
            returncode=proc.returncode,
            stdout=proc.stdout,
            step_artifact_dir=step_artifact_dir,
        )
    else:
        counts["passed" if proc.returncode == 0 else "failed"] = 1

    return {
        "name": step.name,
        "kind": step.kind,
        "title": step.title,
        "status": status,
        "exit_code": proc.returncode,
        "duration_ms": duration_ms,
        "counts": counts,
        "missing_prerequisites": [],
        "log_path": str(log_path),
        "metrics": metrics,
        "error": error,
        "comparability_key": step.eval_spec.comparability_key if step.eval_spec else None,
        "baseline_id": step.eval_spec.baseline_id if step.eval_spec else None,
    }


def _render_summary_md(summary: dict[str, Any]) -> str:
    """生成简短中文 Markdown 汇总报告。"""
    git = summary["git"]
    totals = summary["totals"]
    budget = summary["budget"]
    lines = [
        f"# QA 运行报告 · {summary['run_id']}",
        "",
        f"- Git：`{git['branch']}@{git['commit']}`（dirty={git['dirty']}）",
        f"- 状态：**{summary['status']}**（通过 {totals['passed']} / 失败 {totals['failed']} / 跳过 {totals['skipped']} / 异常 {totals['errors']}，总耗时 {summary['duration_ms']} ms）",
        f"- 模块：`{', '.join(summary['modules']) or '-'}`",
        f"- 预算：本次新增模型 token = `{budget['new_model_tokens']['actual']}`；离线回放估算 = `{budget['replay_approx_tokens']}`；历史参考用量 = `{budget['historical_usage_tokens']}`",
        f"- 计费口径：{budget['billing_note']}",
        "",
        "| 步骤 | 状态 | 通过/失败/跳过 | 耗时 ms | 日志 |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    for step in summary["steps"]:
        c = step["counts"]
        lines.append(
            f"| {step['name']} | {step['status']} | {c['passed']}/{c['failed']}/{c['skipped']} "
            f"| {step['duration_ms']} | `{step['log_path']}` |"
        )
    metric_steps = [s for s in summary["steps"] if s.get("metrics")]
    if metric_steps:
        lines.extend(["", "## 质量指标"])
        for step in metric_steps:
            lines.append(f"- **{step['name']}**（{step['title']}）")
            for m in step["metrics"]:
                denom = f"/{m['denominator']}" if m.get("denominator") is not None else ""
                lines.append(f"  - {m['label']}: {m['value']}{denom} {m['unit']}")
    error_steps = [s for s in summary["steps"] if s.get("error")]
    if error_steps:
        lines.extend(["", "## 指标采集失败"])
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
    logs_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    usable_pg = pg_url if plan.pg_check.usable else None
    with tempfile.TemporaryDirectory(prefix="quill-qa-env-") as tmp_dir:
        env = build_isolated_env(Path(tmp_dir), repo_root=repo_root, pg_url=usable_pg)
        results = [
            _execute_step(
                step,
                env=env,
                log_path=logs_dir / f"{step.name.replace(':', '_')}.log",
                artifact_dir=artifacts_dir,
            )
            for step in plan.steps
        ]

    status = _overall_status(results)
    summary: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "git": git,
        "mode": "full" if plan.full else "targeted",
        "modules": list(plan.modules),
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
            "status": plan.pg_check.status,
            "reason": plan.pg_check.reason,
        },
        "report_dir": str(run_dir),
        "summary_json": str(run_dir / "summary.json"),
        "summary_md": str(run_dir / "summary.md"),
        "steps": results,
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (run_dir / "summary.md").write_text(_render_summary_md(summary), encoding="utf-8")
    return (1 if status == "failed" else 0), summary
