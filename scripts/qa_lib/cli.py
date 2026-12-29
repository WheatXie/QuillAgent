"""统一评测与回归命令行入口（./scripts/qa）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, NoReturn

from qa_lib.acceptance import acceptance
from qa_lib.acceptance_report import format_text
from qa_lib.assessment import format_assessment_text, load_assessment_matrix, review_assessment
from qa_lib.attachments import read_attachments, verify_attachments
from qa_lib.baselines import (
    compare_run_to_baselines,
    find_latest_summary,
    format_comparison_text,
    format_history_text,
    load_baselines,
)
from qa_lib.budget import preview_paid_item
from qa_lib.candidate_gate import candidate_gate, format_gate
from qa_lib.catalog import (
    BASELINE_PATH,
    DEFAULT_QA_OUT_ROOT,
    EVAL_BY_ID,
    LOGIC_MODULES,
    PAID_PREVIEWS,
    REPO_ROOT,
)
from qa_lib.recurrence import review_probes, trace_cases
from qa_lib.runner import ExecutionPlan, SelectionRequest, build_plan, execute_plan, preview_plan

SUBCOMMANDS = (
    "acceptance",
    "badcases",
    "assessment",
    "attachments",
    "gate",
    "list",
    "plan",
    "run",
    "history",
    "compare",
)


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _format_catalog_text() -> str:
    """渲染简洁的帮助与模块/评测/付费预览清单。"""
    lines = [
        "QuillAgent 统一测试与离线评测入口（./scripts/qa）",
        "",
        "常用命令：",
        "  ./scripts/qa list [--json]                     列出全部逻辑模块、离线评测与付费预览项",
        "  ./scripts/qa plan <模块...> [--eval ...]       预览计划、命令、依赖、缺项与预算（无副作用）",
        "  ./scripts/qa run <模块...>                     按模块运行隔离逻辑回归",
        "  ./scripts/qa run --full                        全量逻辑回归（自动覆盖新增测试文件）",
        "  ./scripts/qa run --eval memory-check           运行白名单离线质量评测（0 新增模型 token）",
        "  ./scripts/qa run --eval research-goal --strict  脚本演练与候选门禁",
        "  ./scripts/qa badcases [--case <id>]             查看失败历史，可按时间顺序重复 --summary",
        "  ./scripts/qa attachments <summary.json>         只读核验所选子集的附件一致性",
        "  ./scripts/qa acceptance <summary.json> ...     按时间逐包只读验收全套离线证据，不授予产品资格",
        "  ./scripts/qa assessment [--summary <path>]      查看 21 项矩阵并分离清单与质量状态",
        "  ./scripts/qa gate <summary.json>                复核候选报告",
        "  ./scripts/qa run --check --build               单独运行静态门禁与前端 build",
        "  ./scripts/qa history [id]                      查看归档历史基线、前后数值与退步",
        "  ./scripts/qa compare [summary.json]            与归档基线做同口径对比",
        "",
        "快速逻辑回归模块（均 0 模型 token，隔离临时库且禁用 .env）：",
    ]
    for mod in LOGIC_MODULES:
        counts = f"BE:{len(mod.backend_tests)} FE:{len(mod.frontend_tests)}"
        lines.append(f"  - {mod.name:12s} {mod.title}（{counts}）— {mod.description}")
    lines.extend(["", "离线质量评测白名单（--eval <id> 或 eval:<id>，0 新增模型 token）："])
    for ev in EVAL_BY_ID.values():
        lines.append(f"  - {ev.id:18s} {ev.title}")
    lines.extend(["", "付费/在线项目（仅预算预览，无硬限，启动前拒绝执行）："])
    for paid in PAID_PREVIEWS:
        cap = (
            f"{paid.estimated_tokens_min}~{paid.estimated_tokens_max} tokens"
            if paid.estimated_tokens_max is not None
            else "上限未知（不可标零）"
        )
        lines.append(f"  - {paid.id:24s} {paid.title} [{cap}]")
    return "\n".join(lines)


def _format_plan_text(plan: ExecutionPlan) -> str:
    """将无副作用计划渲染为易读中文文本。"""
    b = plan.budget
    lines = [
        f"执行计划（mode={'full' if plan.full else 'targeted'}，无副作用预览）",
        f"选中模块：{', '.join(plan.modules) or '-'}",
        f"PG 集成：{plan.pg_check.status}（{plan.pg_check.reason}）",
        "隔离保证：临时 SQLite + 临时 QUILL_DATA_DIR + 禁用 .env + 清除外部 API 环境变量",
        "",
        "步骤清单：",
    ]
    if not plan.steps:
        lines.append("  （无可执行的本地步骤）")
    for step in plan.steps:
        state = "就绪" if not step.missing_prerequisites else "缺项将跳过"
        lines.append(f"  - [{state}] {step.name}: {step.title}")
        lines.append(f"    命令: {' '.join(step.command)}")
        if step.missing_prerequisites:
            lines.append(f"    缺失前提: {', '.join(step.missing_prerequisites)}")
        for note in step.notes:
            lines.append(f"    说明: {note}")

    upper_text = str(b.new_tokens_max) if b.new_tokens_max is not None else "未知"
    lines.extend(
        [
            "",
            "预算摘要：",
            f"  - 新增模型 token 预估: {b.new_tokens_min} ~ {upper_text}",
            f"  - 历史参考用量（非本次消耗）: {b.historical_model_tokens} tokens",
            f"  - 离线回放估算（非模型调用）: {b.replay_approx_tokens} approx_tokens",
            f"  - 预算门禁: {'通过' if b.allowed else '拒绝启动'}",
            f"  - 计费提示: {b.billing_note}",
        ]
    )
    for reason in b.reasons:
        lines.append(f"  - 拒绝原因: {reason}")
    for factor in b.unknown_factors:
        lines.append(f"  - 未知消耗项: {factor}")
    return "\n".join(lines)


def _add_selection_args(parser: argparse.ArgumentParser) -> None:
    """为 plan 与 run 共用的选择与预算参数注册 CLI 选项。"""
    parser.add_argument(
        "modules", nargs="*", help="逻辑回归模块名（可多选，也支持 eval:<id> 或 live:<id>）"
    )
    parser.add_argument("--full", action="store_true", help="显式运行全量前后端逻辑测试")
    parser.add_argument(
        "--eval",
        dest="evals",
        action="append",
        default=[],
        help="运行指定离线评测（可重复或逗号分隔）",
    )
    parser.add_argument("--all-evals", action="store_true", help="选中全部白名单离线评测")
    parser.add_argument(
        "--paid",
        dest="paid_previews",
        action="append",
        default=[],
        help="指定付费项目做预算预览/校验",
    )
    parser.add_argument("--check", action="store_true", help="独立运行静态门禁 scripts/check.sh")
    parser.add_argument("--build", action="store_true", help="独立运行前端生产构建 pnpm build")
    parser.add_argument("--pg-url", default=None, help="显式传入一次性 PostgreSQL 测试库连接串")
    parser.add_argument("--max-tokens", type=int, default=None, help="付费项目预算上限（tokens）")
    parser.add_argument(
        "--allow-paid", action="store_true", help="显式声明允许付费（仍受硬限门禁约束）"
    )
    parser.add_argument(
        "--out-dir", type=Path, default=DEFAULT_QA_OUT_ROOT, help="持久化运行报告根目录"
    )
    parser.add_argument(
        "--plan", "--dry-run", dest="dry_run", action="store_true", help="仅输出计划与预算，不执行"
    )
    parser.add_argument("--json", action="store_true", help="以机器可读 JSON 输出")


class _PrivateParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """argparse 默认回显未知选项、非法值，错误提示只给出帮助入口。"""
        del message
        super().error("参数错误，请使用 --help 核对选项与取值类型")


def _badcase_args(p_cases: argparse.ArgumentParser) -> None:
    p_cases.add_argument(
        "--summary",
        type=Path,
        action="append",
        help="按时间先后重复传入 summary.json，缺省复核固定探针",
    )
    p_cases.add_argument("--case", help="案例索引，缺省列出失败案例")
    p_cases.add_argument("--at", type=int, help="回到第几次观察，从 1 开始")
    p_cases.add_argument("--json", action="store_true")


def _evidence_args(sub: argparse._SubParsersAction) -> None:
    p_attach = sub.add_parser("attachments", help="只读核验所选子集的附件一致性")
    p_attach.add_argument("summary_path", type=Path)
    p_attach.add_argument(
        "--require-chunk-stages",
        action="store_true",
        help="要求切块脱敏凭据，复核题次计划与指标，仅供审计",
    )
    p_attach.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_accept = sub.add_parser("acceptance", help="离线全套四项验收，退出 0 仅表示离线通过")
    p_accept.add_argument(
        "summaries", nargs="+", type=Path, help="按时间顺序给出完整包的 summary.json"
    )
    p_accept.add_argument("--json", action="store_true", help="以 JSON 输出全部判据与坏例索引")

    p_assessment = sub.add_parser("assessment", help="只读复核模块矩阵与已有归档对比")
    p_assessment.add_argument("--summary", dest="summary_path", type=Path)
    p_assessment.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    p_assessment.add_argument("--json", action="store_true", help="以 JSON 输出")


def _build_parser() -> argparse.ArgumentParser:
    parser = _PrivateParser(prog="./scripts/qa", description="QuillAgent 统一评测与回归入口")
    sub = parser.add_subparsers(dest="command")

    p_list = sub.add_parser("list", help="列出全部模块、离线评测与付费预算预览项")
    p_list.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_plan = sub.add_parser("plan", help="仅预览计划、命令、依赖、缺项与预算（无副作用）")
    _add_selection_args(p_plan)

    p_run = sub.add_parser("run", help="按模块/离线评测/全量执行隔离回归")
    _add_selection_args(p_run)
    p_run.add_argument("--strict", action="store_true", help="要求 research-goal 候选门禁通过")

    _badcase_args(sub.add_parser("badcases", help="按匿名案例复算失败历史"))

    _evidence_args(sub)

    p_gate = sub.add_parser("gate", help="只读重算 research-goal 候选准入")
    p_gate.add_argument("summary_path", type=Path)
    p_gate.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_hist = sub.add_parser("history", help="查看 Git 归档的历史基线与典型前后/退步指标")
    p_hist.add_argument("filter_id", nargs="?", default=None, help="可选基线 ID 或 eval 目标名")
    p_hist.add_argument("--baseline", type=Path, default=BASELINE_PATH, help="基线 JSON 路径")
    p_hist.add_argument("--json", action="store_true", help="以 JSON 输出")

    p_cmp = sub.add_parser("compare", help="将新报告与归档基线做同口径对比")
    p_cmp.add_argument(
        "summary_path", nargs="?", type=Path, default=None, help="summary.json 路径（默认最新一次）"
    )
    p_cmp.add_argument(
        "--out-dir", type=Path, default=DEFAULT_QA_OUT_ROOT, help="查找最新报告的目录"
    )
    p_cmp.add_argument("--baseline", type=Path, default=BASELINE_PATH, help="基线 JSON 路径")
    p_cmp.add_argument(
        "--strict", action="store_true", help="严格检查所选历史基线，不授予产品准入资格"
    )
    p_cmp.add_argument("--json", action="store_true", help="以 JSON 输出")
    return parser


def _handle_list(as_json: bool) -> int:
    if as_json:
        _print_json(
            {
                "modules": [
                    {
                        "name": m.name,
                        "title": m.title,
                        "description": m.description,
                        "backend_tests": list(m.backend_tests),
                        "frontend_tests": list(m.frontend_tests),
                        "optional_pg": m.optional_pg,
                        "optional_docker": m.optional_docker,
                    }
                    for m in LOGIC_MODULES
                ],
                "offline_evals": [
                    {
                        "id": e.id,
                        "title": e.title,
                        "script": e.script,
                        "args": list(e.args),
                        "comparability_key": e.comparability_key,
                        "baseline_id": e.baseline_id,
                        "replay_approx_tokens": e.replay_approx_tokens,
                    }
                    for e in EVAL_BY_ID.values()
                ],
                "paid_previews": [preview_paid_item(p) for p in PAID_PREVIEWS],
            }
        )
    else:
        print(_format_catalog_text())
    return 0


def _emit_error(msg: str, *, as_json: bool) -> int:
    if as_json:
        _print_json({"error": msg})
    else:
        print(msg, file=sys.stderr)
    return 2


def _emit_run_result(summary: dict[str, Any], *, as_json: bool, out_root: Path) -> None:
    if as_json:
        _print_json(summary)
    elif summary.get("status") == "blocked_by_budget":
        print("预算门禁拒绝启动子进程：", file=sys.stderr)
        for reason in summary["budget"]["reasons"]:
            print(f"  - {reason}", file=sys.stderr)
    else:
        print((out_root / summary["summary_md"]).read_text(encoding="utf-8").rstrip())
        print(f"\n报告目录（相对输出根目录）：{summary['report_dir']}")


def _handle_plan_or_run(args: argparse.Namespace, *, is_plan: bool) -> int:
    has_target = any(
        (
            args.modules,
            args.full,
            args.evals,
            args.all_evals,
            args.paid_previews,
            args.check,
            args.build,
        )
    )
    if not has_target:
        msg = "未指定任何目标：请传入模块名、--eval <id>、--full、--check 或 --build（运行 ./scripts/qa list 查看清单）"
        return _emit_error(msg, as_json=bool(args.json))

    req = SelectionRequest(
        modules=tuple(args.modules),
        full=bool(args.full),
        evals=tuple(args.evals),
        all_evals=bool(args.all_evals),
        paid_previews=tuple(args.paid_previews),
        check=bool(args.check),
        build=bool(args.build),
        pg_url=args.pg_url,
        allow_paid=bool(args.allow_paid),
        max_tokens=args.max_tokens,
        out_root=args.out_dir,
        strict=not is_plan and args.strict,
    )
    try:
        plan = build_plan(req, repo_root=REPO_ROOT)
    except (ValueError, OSError):
        return _emit_error(
            "目标或连接参数无效，请检查本机依赖与 qa list 清单", as_json=bool(args.json)
        )

    if is_plan or args.dry_run:
        plan = preview_plan(plan)
        if args.json:
            _print_json(plan.to_dict())
        else:
            print(_format_plan_text(plan))
        return 0

    try:
        exit_code, summary = execute_plan(
            plan,
            out_root=args.out_dir,
            repo_root=REPO_ROOT,
            pg_url=args.pg_url,
            relative_paths=True,
        )
        _emit_run_result(summary, as_json=bool(args.json), out_root=args.out_dir)
    except (OSError, ValueError):
        return _emit_error(
            "QA 隔离目录或报告读写失败，请核对可用空间与权限", as_json=bool(args.json)
        )
    return exit_code


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("重复 JSON 字段")
    return fields


def _strict_compare(target: Path, baseline: Path) -> dict[str, Any]:
    summary = json.loads(target.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    entries = json.loads(baseline.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    result = compare_run_to_baselines(summary, entries, strict=True)
    json.dumps(result, allow_nan=False)
    return result


def _handle_attachments(args: argparse.Namespace) -> int:
    result = verify_attachments(args.summary_path, require_chunk_stages=args.require_chunk_stages)
    if args.json:
        _print_json(result)
    else:
        print("所选子集附件一致性", *result["issues"] or ["consistent"])
        for name, status in result["suites"].items():
            print(name, status)
    return int(not result["consistent"])


def _handle_acceptance(args: argparse.Namespace) -> int:
    code, result = acceptance(args.summaries)
    if args.json:
        _print_json(result)
    else:
        print(format_text(result))
    return code


def _handle_assessment(args: argparse.Namespace) -> int:
    matrix = load_assessment_matrix()
    if args.summary_path is None:
        return _emit_assessment(review_assessment(matrix), as_json=args.json, exit_code=0)

    try:
        summary, details = read_attachments(args.summary_path)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        return _emit_attachment_failure(matrix, exc, as_json=args.json)

    comparison = compare_run_to_baselines(summary, load_baselines(args.baseline), strict=True)
    review = review_assessment(
        matrix,
        attached=(summary, details),
        archive_comparison=comparison,
    )
    review["attachment_check"] = {"consistent": True, "suite_count": len(details), "issues": []}
    review["recheck_command"] = "./scripts/qa compare <summary.json> --strict"
    return _emit_assessment(
        review,
        as_json=args.json,
        exit_code=0 if review["quality_status"] == "archive_passed" else 1,
    )


def _emit_assessment(review: dict[str, Any], *, as_json: bool, exit_code: int) -> int:
    if as_json:
        _print_json(review)
    else:
        print(format_assessment_text(review))
    return exit_code


def _emit_attachment_failure(matrix: dict[str, Any], error: Exception, *, as_json: bool) -> int:
    allowed_issues = {
        "unsafe_path",
        "empty_selection",
        "legacy_missing",
        "missing_attachment",
        "invalid_evidence",
    }
    issue = str(error)
    if issue not in allowed_issues:
        issue = "invalid_evidence"
    review = review_assessment(matrix)
    review["quality_status"] = "archive_incomplete"
    review["evidence_type"] = "attachment_validation_failed"
    review["attachment_check"] = {"consistent": False, "issues": [issue]}
    return _emit_assessment(review, as_json=as_json, exit_code=2)


def _handle_gate(args: argparse.Namespace) -> int:
    summary = json.loads(args.summary_path.read_bytes(), object_pairs_hook=_unique_fields)
    result = candidate_gate(summary)
    if args.json:
        _print_json(result)
    else:
        print(format_gate(result))
    return 0 if result["candidate_passed"] else 1


def _handle_compare(args: argparse.Namespace) -> int:
    target = args.summary_path or find_latest_summary(args.out_dir)
    if target is None or not target.is_file():
        msg = "未找到可对比的 QA 运行报告，请核对报告路径或 --out-dir"
        if args.json:
            _print_json({"error": msg})
        else:
            print(msg, file=sys.stderr)
        return 2
    if args.strict:
        try:
            result = _strict_compare(target, args.baseline)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            return _emit_error(
                "严格对比无法读取报告或基线，请检查 JSON 结构、重复字段和数值。", as_json=args.json
            )
    else:
        run_summary = json.loads(target.read_text(encoding="utf-8"))
        result = compare_run_to_baselines(run_summary, load_baselines(args.baseline))
    if args.json:
        _print_json(result)
    else:
        print(format_comparison_text(result))
    return 1 if args.strict and not result["gate"]["archive_passed"] else 0


def _handle_history(args: argparse.Namespace) -> int:
    baselines = load_baselines(args.baseline)
    if args.json:
        entries = baselines.get("entries", [])
        if args.filter_id:
            entries = [
                e
                for e in entries
                if e["id"] == args.filter_id or e.get("eval_target") == args.filter_id
            ]
        _print_json({**baselines, "entries": entries})
    else:
        print(format_history_text(baselines, filter_id=args.filter_id))
    return 0


def _handle_badcases(args: argparse.Namespace) -> int:
    try:
        if args.summary:
            if args.at is not None and not 1 <= args.at <= len(args.summary):
                raise ValueError("invalid_position")
            packages = [read_attachments(p) for p in args.summary[: args.at]]
            result = trace_cases(packages, case=args.case)
        else:
            result = review_probes(args.case, args.at)
        if args.json or args.case is not None:
            _print_json(result)
        else:
            print("案例 / 套件 / 策略 / 最近一次变化")
            for row in result["cases"]:
                print(row["case"], row["suite"], row["variant"], row["transition"])
    except (ValueError, OSError) as exc:
        code = str(exc)
        return _emit_error(
            code
            if code
            in {
                "unknown_case",
                "invalid_position",
                "probe_mismatch",
                "missing_identity",
                "invalid_order",
                "duplicate_case",
                "duplicate_run",
                "unregistered_group",
                "missing_attachment",
                "legacy_missing",
                "empty_selection",
                "unsafe_path",
            }
            else "invalid_evidence",
            as_json=args.json,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    """命令行主函数。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        print(_format_catalog_text())
        return 0
    if raw[0] not in (*SUBCOMMANDS, "-h", "--help"):
        raw = ["run", *raw]

    args = _build_parser().parse_args(raw)
    handlers = {
        "badcases": lambda: _handle_badcases(args),
        "acceptance": lambda: _handle_acceptance(args),
        "assessment": lambda: _handle_assessment(args),
        "list": lambda: _handle_list(bool(args.json)),
        "plan": lambda: _handle_plan_or_run(args, is_plan=True),
        "run": lambda: _handle_plan_or_run(args, is_plan=False),
        "history": lambda: _handle_history(args),
        "attachments": lambda: _handle_attachments(args),
        "gate": lambda: _handle_gate(args),
        "compare": lambda: _handle_compare(args),
    }
    handler = handlers.get(args.command)
    if handler is not None:
        try:
            return handler()
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OverflowError,
            RecursionError,
        ):
            if args.command not in ("assessment", "history", "compare", "gate"):
                raise
            return _emit_error("无法读取报告或基线，请核对文件和 JSON 结构", as_json=args.json)
    print(_format_catalog_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
