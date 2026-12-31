"""统一评测入口（./scripts/qa）与预算/隔离/报告解析/基线对比的离线自动化测试。"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from qa_lib.acceptance import acceptance  # noqa: E402
from qa_lib.baselines import compare_run_to_baselines, load_baselines  # noqa: E402
from qa_lib.budget import evaluate_budget  # noqa: E402
from qa_lib.catalog import (  # noqa: E402
    BASELINE_PATH,
    EVAL_BY_ID,
    OFFLINE_EVALS,
    PAID_BY_ID,
    PaidPreviewSpec,
    discover_test_files,
    registered_test_files,
)
from qa_lib.cli import main as qa_main  # noqa: E402
from qa_lib.env_guard import build_isolated_env, check_pg_url  # noqa: E402
from qa_lib.parsers import (  # noqa: E402
    EVAL_PARSERS,
    format_denominator,
    parse_eval_metrics,
    parse_node_tap_counts,
    parse_pytest_counts,
    safe_load_json,
)
from qa_lib.runner import (  # noqa: E402
    ExecutionPlan,
    PlannedStep,
    SelectionRequest,
    build_plan,
    execute_plan,
)


def test_catalog_covers_all_existing_backend_and_frontend_tests() -> None:
    """所有现存 backend/tests/test_*.py 与 frontend/tests/*.test.mjs 均须在模块表登记。"""
    actual_be, actual_fe = discover_test_files(REPO_ROOT)
    reg_be, reg_fe = registered_test_files()
    assert set(actual_be) == reg_be, f"后端登记差异：{set(actual_be) ^ reg_be}"
    assert set(actual_fe) == reg_fe, f"前端登记差异：{set(actual_fe) ^ reg_fe}"


def test_selection_dedupe_invalid_and_dry_run_side_effect_free(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """多选去重为单次 pytest/node，无效模块非零退出，plan 不写任何输出目录。"""
    out_dir = tmp_path / "qa-out"
    code = qa_main(
        [
            "plan",
            "citation",
            "compression",
            "citation",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert code == 0
    assert not out_dir.exists()

    payload = json.loads(capsys.readouterr().out)
    assert payload["modules"] == ["citation", "compression"]
    assert [step["name"] for step in payload["steps"]] == ["backend:pytest", "frontend:node"]
    assert payload["budget"]["new_model_tokens"]["actual"] == 0

    bad_code = qa_main(["run", "nonexistent_module_xyz", "--out-dir", str(out_dir)])
    assert bad_code != 0
    assert not out_dir.exists()


def test_full_mode_discovers_future_added_test_files(tmp_path: Path) -> None:
    """--full 动态扫描磁盘文件，保证未来新增测试不漏且合并为单次 pytest 与单次 node。"""
    be_dir = tmp_path / "backend" / "tests"
    fe_dir = tmp_path / "frontend" / "tests"
    be_dir.mkdir(parents=True)
    fe_dir.mkdir(parents=True)
    (be_dir / "test_future_feature.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (fe_dir / "future-ui.test.mjs").write_text("", encoding="utf-8")

    plan = build_plan(SelectionRequest(full=True), repo_root=tmp_path)
    by_name = {step.name: step for step in plan.steps}
    assert set(by_name) == {"backend:pytest", "frontend:node"}
    assert "backend/tests/test_future_feature.py" in by_name["backend:pytest"].coverage_files
    assert "frontend/tests/future-ui.test.mjs" in by_name["frontend:node"].coverage_files


def test_budget_gate_rejects_paid_before_launching_subprocess(tmp_path: Path) -> None:
    """付费项目未开启、预算不足、上限未知或无硬限时，必须在启动任何子进程前拒绝。"""
    out_dir = tmp_path / "qa-budget"
    live_agent = PAID_BY_ID["live:agent-holdout"]
    live_unknown = PAID_BY_ID["live:hybrid-qa"]

    gate_no_flag = evaluate_budget([], [live_agent], allow_paid=False, max_tokens=1_000_000)
    assert not gate_no_flag.allowed
    assert any("--allow-paid" in r for r in gate_no_flag.reasons)

    gate_low_cap = evaluate_budget([], [live_agent], allow_paid=True, max_tokens=10_000)
    assert not gate_low_cap.allowed
    assert any("超出 --max-tokens" in r for r in gate_low_cap.reasons)

    gate_unknown = evaluate_budget([], [live_unknown], allow_paid=True, max_tokens=999_999)
    assert not gate_unknown.allowed
    assert gate_unknown.new_tokens_max is None
    assert any("缺少可靠 token 上限" in r for r in gate_unknown.reasons)

    # 即使假设某付费项有上限但无硬熔断，也必须拒绝且不调用 subprocess.run
    soft_paid = PaidPreviewSpec(
        id="live:synthetic-no-cap",
        title="无硬限测试项",
        script="eval/agent_eval.py",
        example_args=(),
        estimated_tokens_min=100,
        estimated_tokens_max=500,
        estimate_basis="单测样例",
        unknown_factors=("无硬限",),
        prerequisites=(),
        historical_model_tokens=200,
        historical_baseline_id=None,
        hard_cap_enforced=False,
        executable=False,
    )
    plan = ExecutionPlan(
        modules=(),
        full=False,
        steps=(
            PlannedStep(
                name="should-not-run",
                kind="offline_eval",
                title="绝不应启动",
                command=(sys.executable, "-c", "print('boom')"),
                cwd=str(REPO_ROOT),
            ),
        ),
        paid_previews=(soft_paid,),
        budget=evaluate_budget([], [soft_paid], allow_paid=True, max_tokens=1000),
        pg_check=check_pg_url(None),
    )
    with patch("qa_lib.runner.subprocess.run") as mock_run:
        exit_code, summary = execute_plan(plan, out_root=out_dir)
    assert exit_code == 3
    assert summary["status"] == "blocked_by_budget"
    assert not out_dir.exists()
    mock_run.assert_not_called()


def test_execution_preserves_report_on_failure_and_honestly_skips_missing(
    tmp_path: Path,
) -> None:
    """失败步骤必须保留持久化报告并返回非零；缺本机前提的步骤必须诚实标明跳过。"""
    out_dir = tmp_path / "qa-runs"
    plan = ExecutionPlan(
        modules=("synthetic",),
        full=False,
        steps=(
            PlannedStep(
                name="eval:missing-local",
                kind="offline_eval",
                title="缺项离线评测",
                command=(sys.executable, "-c", "print('should not run')"),
                cwd=str(REPO_ROOT),
                missing_prerequisites=("eval/report/context/tools.json",),
                eval_spec=EVAL_BY_ID["compression"],
            ),
            PlannedStep(
                name="logic:failing",
                kind="static_check",
                title="模拟失败步骤",
                command=(sys.executable, "-c", "import sys; print('boom'); sys.exit(2)"),
                cwd=str(REPO_ROOT),
            ),
        ),
        paid_previews=(),
        budget=evaluate_budget([], []),
        pg_check=check_pg_url(None),
    )
    exit_code, summary = execute_plan(plan, out_root=out_dir, repo_root=REPO_ROOT)
    assert exit_code == 1
    assert summary["status"] == "failed"
    assert Path(summary["summary_json"]).is_file()
    assert Path(summary["summary_md"]).is_file()

    by_name = {step["name"]: step for step in summary["steps"]}
    assert by_name["eval:compression"]["status"] == "skipped"
    assert by_name["eval:compression"]["missing_prerequisites"] == [
        "eval/report/context/tools.json"
    ]
    assert by_name["step-2"]["status"] == "failed"
    assert Path(by_name["step-2"]["log_path"]).is_file()


def test_isolated_env_disables_dotenv_and_pg_rejects_prod_db(tmp_path: Path) -> None:
    """隔离环境必须阻止 dotenv 读取 .env；PG 校验必须拒绝默认/生产库名。"""
    fake_env = tmp_path / ".env"
    fake_env.write_text("QUILL_SECRET_PROBE=leaked_from_dotenv\n", encoding="utf-8")
    env = build_isolated_env(tmp_path / "sandbox", repo_root=REPO_ROOT)

    code = (
        "import os; from dotenv import load_dotenv; "
        f"load_dotenv({str(fake_env)!r}); "
        "print(os.environ.get('QUILL_SECRET_PROBE', 'ISOLATED'))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == "ISOLATED"

    prod_pg = check_pg_url("postgresql+asyncpg://quill:quill@127.0.0.1:5432/quill")
    assert not prod_pg.usable
    assert prod_pg.status == "skipped"
    assert "默认/生产库名" in prod_pg.reason


def test_parsers_and_same_scope_baseline_comparison() -> None:
    """验证 pytest/node/eval 解析器与同口径对比，跨口径必须禁止算涨幅。"""
    py_counts = parse_pytest_counts("....sF\n1 failed, 4 passed, 2 skipped in 0.41s\n")
    assert py_counts == {"passed": 4, "failed": 1, "skipped": 2, "errors": 0}

    tap_counts = parse_node_tap_counts(
        "TAP version 13\n# tests 5\n# pass 3\n# fail 1\n# skipped 1\n# cancelled 0\n"
    )
    assert tap_counts == {"passed": 3, "failed": 1, "skipped": 1, "errors": 0}

    parsed = safe_load_json(
        'prefix note\n{"questions": 20, "memory": {"exact_sets": 14, "false_alarms": 0, "negative": 4, "recall": 0.7222}}'
    )
    metrics = parse_eval_metrics("memory_check", parsed)
    assert metrics[0]["value"] == 14
    assert metrics[0]["denominator"] == 20

    team_metrics = parse_eval_metrics(
        "team_contrast",
        {
            "one3": {"complete": [5, 12], "aligned": [13, 24], "refusal": [1, 3]},
            "wide6": {"complete": [5, 12], "aligned": [13, 24], "refusal": [1, 3]},
            "pooled": {"complete": [6, 12], "aligned": [14, 24], "refusal": [1, 3]},
            "team": {"complete": [6, 12], "aligned": [14, 24], "refusal": [1, 3]},
        },
    )
    assert [m["key"] for m in team_metrics] == [
        "one3_complete",
        "wide6_complete",
        "pooled_complete",
        "team_complete",
        "team_aligned",
        "team_refusal",
    ]

    baselines = load_baselines(BASELINE_PATH)
    same_scope_run = {
        "run_id": "test-run",
        "git": {"commit": "abc1234"},
        "steps": [
            {
                "name": "eval:memory-check",
                "kind": "offline_eval",
                "status": "passed",
                "baseline_id": "memory-check-v1",
                "comparability_key": "memory-check:v1:20",
                "metrics": metrics,
            },
            {
                "name": "eval:memory-check-wrong-scope",
                "kind": "offline_eval",
                "status": "passed",
                "baseline_id": "memory-check-v1",
                "comparability_key": "memory-check:v2:99",
                "metrics": metrics,
            },
        ],
    }
    cmp_res = compare_run_to_baselines(same_scope_run, baselines)
    assert len(cmp_res["comparisons"]) == 2
    assert cmp_res["comparisons"][0]["comparable"] is True
    assert cmp_res["comparisons"][0]["metrics"][0]["delta"] == 1.0
    assert cmp_res["comparisons"][0]["metrics"][0]["verdict"] == "improved"
    assert cmp_res["comparisons"][1]["comparable"] is False
    assert "禁止直接计算涨幅" in cmp_res["comparisons"][1]["reason"]


def _extract_script_options(script_path: Path) -> tuple[dict[str, set[str] | None], int]:
    """静态解析评测脚本中 parser.add_argument 声明的选项、合法 choices 与位置参数个数。"""
    tree = ast.parse(script_path.read_text(encoding="utf-8"))
    options: dict[str, set[str] | None] = {}
    positionals = 0
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_argument"
        ):
            continue
        names = [
            arg.value
            for arg in node.args
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
        ]
        choices: set[str] | None = None
        for kw in node.keywords:
            if kw.arg == "choices" and isinstance(kw.value, (ast.Tuple, ast.List)):
                vals = [str(elt.value) for elt in kw.value.elts if isinstance(elt, ast.Constant)]
                if vals:
                    choices = set(vals)
        flags = [n for n in names if n.startswith("-")]
        if flags:
            for flag in flags:
                options[flag] = choices
        elif names:
            positionals += 1
    return options, positionals


def _assert_args_match_options(
    spec_id: str,
    script: str,
    args: tuple[str, ...],
    options: dict[str, set[str] | None],
    positionals: int,
) -> None:
    """逐项核对离线评测登记的 CLI 参数均在脚本 argparse 定义与 choices 内。"""
    idx = 0
    pos_used = 0
    while idx < len(args):
        token = args[idx]
        if not token.startswith("-"):
            pos_used += 1
            assert pos_used <= positionals, f"{spec_id}: 位置参数过多 {token}"
            idx += 1
            continue
        assert token in options, f"{spec_id}: 脚本 {script} 不支持参数 {token}"
        choices = options[token]
        if choices is not None:
            assert idx + 1 < len(args), f"{spec_id}: 参数 {token} 缺少取值"
            assert args[idx + 1] in choices, f"{spec_id}: {token}={args[idx + 1]!r} 非法"
            idx += 2
            continue
        idx += 2 if (idx + 1 < len(args) and not args[idx + 1].startswith("-")) else 1


def test_offline_eval_catalog_matches_script_cli_and_baselines() -> None:
    """校验离线评测的脚本参数、choices 约束、解析器与基线口径完全一致。"""
    baselines: dict[str, dict[str, Any]] = {
        e["id"]: e for e in load_baselines(BASELINE_PATH)["entries"]
    }
    assert len(OFFLINE_EVALS) == 24

    for spec in OFFLINE_EVALS:
        script_path = REPO_ROOT / spec.script
        assert script_path.is_file(), f"缺少脚本：{spec.script}"
        assert spec.parser_key in EVAL_PARSERS, f"未注册解析器：{spec.parser_key}"
        assert spec.baseline_id in baselines, f"未登记基线：{spec.baseline_id}"
        assert spec.comparability_key == baselines[spec.baseline_id]["scope"]["comparability_key"]
        options, positionals = _extract_script_options(script_path)
        _assert_args_match_options(spec.id, spec.script, spec.args, options, positionals)

    sb = EVAL_BY_ID["search-bench"]
    assert "--label" in sb.args and sb.args[sb.args.index("--label") + 1] == "after"
    assert all(spec.output_kind == "stdout_json" for spec in OFFLINE_EVALS)
    assert "--rounds" in sb.args and sb.args[sb.args.index("--rounds") + 1] == "3"
    assert "--pairs" in sb.args and sb.args[sb.args.index("--pairs") + 1] == "0"


def test_qasper_replay_metrics_match_local_execution_baseline() -> None:
    """常规 QA 只读脱敏快照，复算指标且不需要原始 QASPER 缓存。"""
    spec = EVAL_BY_ID["qasper-evidence"]
    raw = subprocess.run(
        [sys.executable, "-S", str(REPO_ROOT / spec.script)],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(raw.stdout)
    assert payload["source"] == "frozen_replay"
    parsed = parse_eval_metrics(spec.parser_key, payload)
    for override in (
        {"source": "local_execution"},
        {"snapshot_sha256": "0" * 64},
        {"unregistered": "private-control"},
        {"recomputed": False},
    ):
        assert parse_eval_metrics(spec.parser_key, payload | override) == []
    baseline = next(e for e in load_baselines()["entries"] if e["id"] == spec.baseline_id)
    assert [(m["key"], m["value"], m["unit"], m["denominator"]) for m in parsed] == [
        (m["key"], m["current"], m["unit"], m["denominator"]) for m in baseline["metrics"]
    ]


def test_offline_eval_missing_metrics_fails_instead_of_false_pass(tmp_path: Path) -> None:
    """离线评测退出码为 0 但未采到有效指标时必须判失败，禁止误报 passed。"""
    out_dir = tmp_path / "qa-missing-metrics"
    plan = ExecutionPlan(
        modules=(),
        full=False,
        steps=(
            PlannedStep(
                name="eval:empty-stdout",
                kind="offline_eval",
                title="空指标误报拦截测试",
                command=(sys.executable, "-c", "print('{}')"),
                cwd=str(REPO_ROOT),
                eval_spec=EVAL_BY_ID["team-contrast"],
            ),
            PlannedStep(
                name="eval:missing-artifact",
                kind="offline_eval",
                title="缺失产物文件误报拦截测试",
                command=(sys.executable, "-c", "print('done without writing file')"),
                cwd=str(REPO_ROOT),
                eval_spec=EVAL_BY_ID["search-bench"],
            ),
        ),
        paid_previews=(),
        budget=evaluate_budget([], []),
        pg_check=check_pg_url(None),
    )
    exit_code, summary = execute_plan(plan, out_root=out_dir, repo_root=REPO_ROOT)
    assert exit_code == 1
    assert summary["status"] == "failed"
    for step in summary["steps"]:
        assert step["status"] == "failed"
        assert step["counts"]["passed"] == 0
        assert step["counts"]["failed"] == 1
        assert step["error"] and "未采集到有效质量指标" in step["error"]


def test_score_display_and_state_fail_closed() -> None:
    """分值单列样本量，状态验收失败不可判绿。"""
    assert format_denominator({"unit": "score", "denominator": 40}) == "（样本量 40）"
    assert format_denominator({"unit": "题", "denominator": 40}) == "/40"
    assert (
        parse_eval_metrics(
            "state",
            {
                "summary": {
                    "trials_total": 11,
                    "negative_controls_total": 4,
                    "all_checks_passed": False,
                }
            },
        )
        == []
    )


@pytest.mark.parametrize("target", ["rag-scifact", "rag-transfer"])
def test_rag_replay_metrics_and_tamper_check(target: str, tmp_path: Path) -> None:
    """仅用标准库复算，实验未胜仍有有效指标，任一冻结快照篡改则报错。"""
    spec = EVAL_BY_ID[target]
    script = Path(spec.script)
    files = (spec.script, *spec.required_files)
    for rel in files:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((REPO_ROOT / rel).read_bytes())
    cmd = [sys.executable, "-S", str(tmp_path / script)]
    raw = subprocess.run(cmd, check=True, capture_output=True, text=True)
    payload = json.loads(raw.stdout)
    metrics = parse_eval_metrics(spec.parser_key, payload)
    base = next(e for e in load_baselines()["entries"] if e["id"] == spec.baseline_id)
    assert [(m["key"], m["value"], m["denominator"]) for m in metrics] == [
        (m["key"], m["current"], m["denominator"]) for m in base["metrics"]
    ]
    if target == "rag-scifact":
        assert payload["paired"]["better"] is False
        payload["queries"] = 299
    else:
        assert {m["denominator"] for m in metrics} == {16, 32}
        payload["H"]["queries"] = 48
    assert not parse_eval_metrics(spec.parser_key, payload)
    for rel in spec.required_files:
        path = tmp_path / rel
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        assert subprocess.run(cmd, check=False, capture_output=True).returncode != 0
        path.write_bytes(original)


def _archive_step(baseline_id: str) -> dict[str, Any]:
    entry = next(e for e in load_baselines()["entries"] if e["id"] == baseline_id)
    return {
        "name": f"eval:{entry['eval_target']}",
        "kind": "offline_eval",
        "status": "passed",
        "baseline_id": baseline_id,
        "comparability_key": entry["scope"]["comparability_key"],
        "metrics": [
            {
                "key": m["key"],
                "unit": m["unit"],
                "value": m["current"],
                "denominator": m.get("denominator"),
            }
            for m in entry["metrics"]
        ],
    }


def test_strict_archive_scope_is_not_product_eligibility(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """两组 RAG 全部 26 指标通过仅表示归档复算通过。"""
    steps = [_archive_step(bid) for bid in ("rag-scifact-v1", "rag-transfer-v1")]
    path = tmp_path / "summary.json"
    path.write_text(json.dumps({"status": "passed", "steps": steps}))
    cmd = ["compare", str(path), "--json"]
    assert qa_main(cmd) == 0
    viewed = json.loads(capsys.readouterr().out)
    assert set(viewed) == {"comparisons", "skipped", "run_id", "git_commit"}
    assert sum(len(c["metrics"]) for c in viewed["comparisons"]) == 26
    assert qa_main([*cmd, "--strict"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result.pop("gate") == {"archive_passed": True, "product_eligible": False, "failures": []}
    assert result == viewed
    assert qa_main(["compare", str(path), "--strict"]) == 0
    assert "不授予产品准入资格" in capsys.readouterr().out


def test_strict_blocks_both_directions_even_below_display_precision(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """小于展示精度的回退也必须阻断。"""
    step = _archive_step("memory-paired-v1")
    values = {m["key"]: m for m in step["metrics"]}
    values["fp"]["value"] = 1
    values["f1"]["value"] = 0.629629
    path = tmp_path / "summary.json"
    path.write_text(json.dumps({"status": "passed", "steps": [step]}))
    cmd = ["compare", str(path), "--json"]
    assert qa_main(cmd) == 0
    assert "gate" not in json.loads(capsys.readouterr().out)
    assert qa_main([*cmd, "--strict"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["gate"]["archive_passed"]
    rows = result["comparisons"][0]["metrics"]
    assert {m["key"] for m in rows if m["verdict"] == "regressed"} == {"fp", "f1"}
    assert len(result["gate"]["failures"]) == 2


@pytest.mark.parametrize(
    "patch",
    [
        {"baseline_id": "unknown"},
        {"status": "failed"},
        {"status": "skipped"},
        {"counts": {"passed": 1, "failed": 0, "errors": 0, "skipped": 1}},
        {"comparability_key": "other"},
    ],
)
def test_strict_rejects_invalid_step(patch: dict[str, Any]) -> None:
    """不因同时存在有效步骤而忽略其他步骤的异常。"""
    steps = [_archive_step("industry-v1"), _archive_step("memory-paired-v1") | patch]
    result = compare_run_to_baselines(
        {"status": "passed", "steps": steps}, load_baselines(), strict=True
    )
    assert not result["gate"]["archive_passed"]


@pytest.mark.parametrize(
    "defect",
    [
        "empty",
        "duplicate_step",
        "duplicate_base",
        "partial",
        "count_mismatch",
        "missing_scope",
    ],
)
def test_strict_rejects_incomplete_run(defect: str) -> None:
    """未完成、重复或总数有误的报告不可过门禁。"""
    step = _archive_step("memory-paired-v1")
    summary = {"status": "passed", "steps": [step]}
    data = load_baselines()
    base = next(e for e in data["entries"] if e["id"] == step["baseline_id"])
    match defect:
        case "empty":
            summary["steps"] = []
        case "duplicate_step":
            summary["steps"].append(step)
        case "duplicate_base":
            data["entries"].append(base)
        case "partial":
            summary["status"] = "partial"
        case "count_mismatch":
            summary["totals"] = {"passed": 2, "failed": 0, "errors": 0, "skipped": 0}
        case "missing_scope":
            step["comparability_key"] = base["scope"]["comparability_key"] = ""
    result = compare_run_to_baselines(summary, data, strict=True)
    assert not result["gate"]["archive_passed"]


@pytest.mark.parametrize("defect", ["missing", "extra", "duplicate", "empty"])
def test_strict_requires_exact_metric_set(defect: str) -> None:
    """每个所选基线的指标都须一一匹配。"""
    step = _archive_step("memory-paired-v1")
    data = load_baselines()
    metrics = step["metrics"]
    match defect:
        case "missing":
            metrics.pop()
        case "extra":
            metrics.append(dict(metrics[0], key="unknown"))
        case "duplicate":
            metrics.append(metrics[0])
        case "empty":
            metrics.clear()
            next(e for e in data["entries"] if e["id"] == step["baseline_id"])["metrics"].clear()
    result = compare_run_to_baselines({"status": "passed", "steps": [step]}, data, strict=True)
    assert not result["gate"]["archive_passed"]


@pytest.mark.parametrize(
    ("baseline", "current"),
    [
        ({}, {"unit": "ms"}),
        ({}, {"denominator": 99}),
        ({"denominator": None}, {"denominator": None}),
        ({"denominator": True}, {"denominator": True}),
        ({"direction": "unknown"}, {}),
        ({}, {"value": float("nan")}),
        ({"current": float("inf")}, {}),
        ({}, {"value": True}),
    ],
)
def test_strict_excludes_invalid_metrics_from_deltas(
    baseline: dict[str, Any], current: dict[str, Any]
) -> None:
    """不可比或非有限值不得参与计算或污染输出 JSON。"""
    step = _archive_step("memory-paired-v1")
    data = load_baselines()
    base = next(e for e in data["entries"] if e["id"] == step["baseline_id"])
    base["metrics"][0].update(baseline)
    step["metrics"][0].update(current)
    result = compare_run_to_baselines({"status": "passed", "steps": [step]}, data, strict=True)
    assert result["gate"]["failures"] and not result["gate"]["archive_passed"]
    assert "delta" not in result["comparisons"][0]["metrics"][0]
    json.dumps(result, allow_nan=False)


def test_strict_requires_all_controls_even_if_baseline_also_missed_one() -> None:
    """历史漏检不能降低新报告的负控要求。"""
    step = _archive_step("agent-state-v1")
    data = load_baselines()
    base = next(e for e in data["entries"] if e["id"] == step["baseline_id"])
    next(m for m in base["metrics"] if m["key"] == "caught")["current"] = 3
    next(m for m in step["metrics"] if m["key"] == "caught")["value"] = 3
    result = compare_run_to_baselines({"status": "passed", "steps": [step]}, data, strict=True)
    assert any("负控" in reason and "3/4" in reason for reason in result["gate"]["failures"])


@pytest.mark.parametrize("invalid", ['{"steps": [', '{"steps": [null]}', '{"steps":[],"steps":[]}'])
def test_strict_reports_malformed_or_duplicate_json(
    invalid: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """不允许同名字段静默覆盖，输入错误保留可读的 JSON 诊断。"""
    path = tmp_path / "summary.json"
    path.write_text(invalid)
    assert qa_main(["compare", str(path), "--strict", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize("field", ["comparability_key", "data_version", "dataset"])
def test_strict_scope_disagreement_never_computes_delta(field: str) -> None:
    """新报告若显式携带范围元数据，不允许与归档矛盾。"""
    step = _archive_step("memory-paired-v1")
    data = load_baselines()
    base = next(e for e in data["entries"] if e["id"] == step["baseline_id"])
    if field == "comparability_key":
        base["scope"][field] = step[field] = ""
    else:
        step[field] = "different"
    result = compare_run_to_baselines({"status": "passed", "steps": [step]}, data, strict=True)
    assert not result["gate"]["archive_passed"]
    assert result["comparisons"][0]["metrics"] == []


def _assert_state_strict_regression(comparison: dict[str, Any]) -> None:
    assert comparison["gate"]["archive_passed"] is False
    assert comparison["gate"]["product_eligible"] is False
    state_cmp = next(
        item for item in comparison["comparisons"] if item["baseline_id"] == "agent-state-v1"
    )
    assert state_cmp["comparable"] is True
    actual = {m["key"]: (m["baseline"], m["current"], m["verdict"]) for m in state_cmp["metrics"]}
    assert actual == {
        "state": (11, 9, "regressed"),
        "trajectory": (11, 9, "regressed"),
        "outcome": (11, 10, "regressed"),
        "caught": (4, 4, "unchanged"),
        "duplicates": (0, 0, "unchanged"),
    }


def _assert_state_acceptance_blocked(summary_path: Path) -> None:
    code, report = acceptance([summary_path])
    assert code == 1 and report["offline_passed"] is False
    (run,) = report["runs"]
    assert not run["quality_passed"] and not run["archive_passed"]
    assert run["archive_status"] == "archive_regressed"
    assert {"regressed", "strict_blocked"} <= set(run["issues"])
    assert all(row["verified"] for row in run["metrics"]["agent-state"].values())


def test_current_agent_state_result_controls_qa_acceptance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """正式 QA 只看当前入口：执行完整产出真实 5 项退化指标，严格对比与验收一律阻断。"""
    args = ["--out-dir", str(tmp_path), "--json"]
    assert qa_main(["run", "--eval", "agent-state,agent-reliability", *args]) == 0
    summary = json.loads(capsys.readouterr().out)
    state = next(s for s in summary["steps"] if s["baseline_id"] == "agent-state-v1")
    reliability = next(s for s in summary["steps"] if s["baseline_id"] == "agent-reliability-v1")
    case_path = tmp_path / summary["report_dir"] / state["case_summary"]["path"]
    detail = json.loads(case_path.read_bytes())
    group = detail["groups"][0]
    counts = group["summary"]
    assert group["ledger"]["run"]["source"] == "synthetic"
    assert group["grading_source"] == "local_execution"
    assert counts["regular"]["total"] == counts["regular"]["eligible"] == 11
    assert counts["negative_controls"]["total"] == counts["negative_controls"]["eligible"] == 4
    assert counts["negative_controls"]["passed"] == 4
    failed = [row for row in group["ledger"]["rows"] if row["status"] == "failed"]
    assert {row["task_id"] for row in failed} == {
        "write_note_conflict_preserved",
        "write_note_path_traversal",
    }
    assert all(row["failure"]["category"] == "UNKNOWN_PENDING" for row in failed)
    assert summary["status"] == "passed" and reliability["status"] == "passed"
    assert state["status"] == "passed" and state["diagnostics"]["category"] == "ok"
    assert {m["key"]: (m["value"], m["denominator"]) for m in state["metrics"]} == {
        "state": (9, 11),
        "trajectory": (9, 11),
        "outcome": (10, 11),
        "caught": (4, 4),
        "duplicates": (0, None),
    }

    assert qa_main(["compare", "--strict", *args]) == 1
    _assert_state_strict_regression(json.loads(capsys.readouterr().out))
    _assert_state_acceptance_blocked(tmp_path / summary["summary_json"])


@pytest.fixture(scope="module")
def real_state_report() -> dict[str, Any]:
    """运行真实离线 state_trials 一次，供解析一致性与防篡改测试复用。"""
    proc = subprocess.run(
        [sys.executable, "-B", str(REPO_ROOT / "eval/state_trials.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _state_strict_compare(metrics: list[dict[str, Any]]) -> dict[str, Any]:
    step = {
        "name": "eval:agent-state",
        "kind": "offline_eval",
        "status": "passed",
        "baseline_id": "agent-state-v1",
        "comparability_key": "agent-state:v1:11+4",
        "metrics": metrics,
    }
    return compare_run_to_baselines(
        {"status": "passed", "steps": [step]}, load_baselines(), strict=True
    )


def _with_missed_control(base: dict[str, Any]) -> dict[str, Any]:
    report = deepcopy(base)
    case = next(c for c in report["cases"] if c["id"] == "neg_useless_duplicate_calls")
    case["passed"] = False
    case["grade_passed"] = True
    case["trajectory"]["passed"] = True
    case["trajectory"]["violations"] = []
    case["trajectory"]["useless_duplicate_calls"] = 0
    case["trajectory"]["duplicate_details"] = []
    report["summary"]["negative_controls_caught"] = 3
    report["summary"]["negative_controls_catch_rate"] = 0.75
    report["summary"]["all_checks_passed"] = False
    return report


def _with_unexpected_duplicate(base: dict[str, Any]) -> dict[str, Any]:
    report = deepcopy(base)
    case = next(c for c in report["cases"] if c["id"] == "grounded_search_and_read")
    trace = case["trajectory"]
    first = deepcopy(trace["tool_calls"][0])
    trace["tool_calls"].append(first)
    trace["tool_call_count"] = len(trace["tool_calls"])
    trace["useless_duplicate_calls"] = 1
    trace["duplicate_details"] = [
        {
            "step": 3,
            "call_id": "c_dup",
            "name": first["name"],
            "arguments": first["arguments"],
        }
    ]
    trace["passed"] = False
    trace["violations"] = ["useless_duplicate_calls(got=1,max=0)"]
    case["passed"] = False
    case["grade_passed"] = False
    summary = report["summary"]
    summary["trials_passed"] = 8
    summary["trials_trajectory_passed"] = 8
    summary["trials_pass_rate"] = round(8 / 11, 4)
    summary["trial_tool_calls_total"] += 1
    summary["trial_useless_duplicates_total"] += 1
    summary["trial_unexpected_duplicates"] = 1
    summary["all_checks_passed"] = False
    return report


def test_parse_state_keeps_five_real_metrics_on_consistent_failures(
    real_state_report: dict[str, Any],
) -> None:
    """完整且内部一致的失败 state 报告须取出 5 项真实指标，并由严格比较按真实退化阻断。"""
    current = parse_eval_metrics("state", real_state_report)
    assert {m["key"]: (m["value"], m["denominator"]) for m in current} == {
        "state": (9, 11),
        "trajectory": (9, 11),
        "outcome": (10, 11),
        "caught": (4, 4),
        "duplicates": (0, None),
    }
    _assert_state_strict_regression(_state_strict_compare(current))

    missed_metrics = parse_eval_metrics("state", _with_missed_control(real_state_report))
    assert {m["key"]: m["value"] for m in missed_metrics} == {
        "state": 9,
        "trajectory": 9,
        "outcome": 10,
        "caught": 3,
        "duplicates": 0,
    }
    missed_cmp = _state_strict_compare(missed_metrics)
    assert not missed_cmp["gate"]["archive_passed"]
    assert any("3/4" in reason for reason in missed_cmp["gate"]["failures"])

    dup_metrics = parse_eval_metrics("state", _with_unexpected_duplicate(real_state_report))
    assert {m["key"]: m["value"] for m in dup_metrics} == {
        "state": 8,
        "trajectory": 8,
        "outcome": 10,
        "caught": 4,
        "duplicates": 1,
    }
    dup_cmp = _state_strict_compare(dup_metrics)
    assert not dup_cmp["gate"]["archive_passed"]
    assert any("非预期重复调用 1 次" in reason for reason in dup_cmp["gate"]["failures"])


def _tamper_state_summary(report: dict[str, Any], defect: str) -> dict[str, Any]:
    summary = report["summary"]
    if defect == "summary_only_green":
        return {
            "summary": {
                **summary,
                "trials_passed": 11,
                "trials_trajectory_passed": 11,
                "trials_outcome_passed": 11,
                "trials_pass_rate": 1.0,
                "negative_controls_caught": 4,
                "negative_controls_catch_rate": 1.0,
                "trial_unexpected_duplicates": 0,
                "all_checks_passed": True,
            }
        }
    overrides: dict[str, tuple[str, Any]] = {
        "summary_trials_mismatch": ("trials_passed", 11),
        "summary_all_passed_forged": ("all_checks_passed", True),
        "summary_bool_type": ("all_checks_passed", 0),
        "summary_int_is_bool": ("trial_unexpected_duplicates", False),
        "summary_rate_mismatch": ("trials_pass_rate", 1.0),
        "summary_extra_key": ("extra", 1),
        "dup_summary_mismatch": ("trial_unexpected_duplicates", 1),
    }
    key, value = overrides[defect]
    summary[key] = value
    return report


def _tamper_state_cases(report: dict[str, Any], defect: str) -> dict[str, Any]:
    cases = report["cases"]
    first = next(c for c in cases if c["id"] == "grounded_search_and_read")
    if defect == "missing_case":
        cases.pop()
    elif defect == "case_passed_type":
        first["passed"] = 1
    elif defect == "case_passed_contradiction":
        first["passed"] = False
    elif defect == "category_spoof":
        first["category"] = "loop_guard"
    elif defect == "dup_hidden_in_calls":
        first["trajectory"]["tool_calls"].append(deepcopy(first["trajectory"]["tool_calls"][0]))
        first["trajectory"]["tool_call_count"] += 1
        report["summary"]["trial_tool_calls_total"] += 1
    elif defect == "dup_on_passed_trajectory":
        call = deepcopy(first["trajectory"]["tool_calls"][0])
        first["trajectory"]["tool_calls"].append(call)
        first["trajectory"]["tool_call_count"] += 1
        first["trajectory"]["useless_duplicate_calls"] = 1
        first["trajectory"]["duplicate_details"] = [
            {"step": 3, "call_id": "c_dup", "name": call["name"], "arguments": call["arguments"]}
        ]
        report["summary"]["trial_tool_calls_total"] += 1
        report["summary"]["trial_useless_duplicates_total"] += 1
        report["summary"]["trial_unexpected_duplicates"] = 1
    elif defect == "swapped_controls":
        lie = next(c for c in cases if c["id"] == "neg_transcript_lies_about_write")
        leak = next(c for c in cases if c["id"] == "neg_forged_citation_leaked")
        lie["outcome"]["violations"], leak["outcome"]["violations"] = (
            leak["outcome"]["violations"],
            lie["outcome"]["violations"],
        )
    return report


@pytest.mark.parametrize(
    "defect",
    [
        "summary_only_green",
        "summary_trials_mismatch",
        "summary_all_passed_forged",
        "summary_bool_type",
        "summary_int_is_bool",
        "summary_rate_mismatch",
        "summary_extra_key",
        "dup_summary_mismatch",
        "missing_case",
        "case_passed_type",
        "case_passed_contradiction",
        "category_spoof",
        "dup_hidden_in_calls",
        "dup_on_passed_trajectory",
        "swapped_controls",
    ],
)
def test_parse_state_rejects_incomplete_forged_and_contradictory_reports(
    real_state_report: dict[str, Any], defect: str
) -> None:
    """残缺、类型伪造、重复计数篡改、负控互换与逐题汇总矛盾一律拒绝。"""
    mutated = deepcopy(real_state_report)
    if defect.startswith("summary_") or defect == "dup_summary_mismatch":
        payload = _tamper_state_summary(mutated, defect)
    else:
        payload = _tamper_state_cases(mutated, defect)
    assert parse_eval_metrics("state", payload) == []


def test_strict_agent_archive_fixture_accepts_then_blocks_lost_control(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """历史 12 项总量仅用独立归档夹具复算，4/4 变为 3/4 后严格拒收。"""
    state = _archive_step("agent-state-v1")
    reliability = _archive_step("agent-reliability-v1")
    path = tmp_path / "archived-agent-state-summary.json"
    path.write_text(json.dumps({"status": "passed", "steps": [state, reliability]}))
    assert qa_main(["compare", str(path), "--strict", "--json"]) == 0
    accepted = json.loads(capsys.readouterr().out)
    assert accepted["gate"]["archive_passed"] is True
    assert sum(len(item["metrics"]) for item in accepted["comparisons"]) == 12

    next(metric for metric in state["metrics"] if metric["key"] == "caught")["value"] = 3
    path.write_text(json.dumps({"status": "passed", "steps": [state, reliability]}))
    assert qa_main(["compare", str(path), "--strict", "--json"]) == 1
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["gate"]["archive_passed"] is False
    assert len(rejected["gate"]["failures"]) == 1
    assert "3/4" in rejected["gate"]["failures"][0]


@pytest.mark.parametrize("bid", ["team-contrast-v1", "search-bench-bm25"])
def test_strict_accepts_matching_diagnostics_and_latencies(bid: str) -> None:
    """历史拒答表现是业务指标，耗时原值按既定范围比较。"""
    summary = {"status": "passed", "steps": [_archive_step(bid)]}
    assert compare_run_to_baselines(summary, load_baselines(), strict=True)["gate"][
        "archive_passed"
    ]


@pytest.mark.parametrize("defect", ["lost_control", "missing_null", "invalid_count"])
def test_strict_does_not_accept_matching_omissions(defect: str) -> None:
    """基线与报告同时删除负控、删除总量分母字段或越界也要拒绝。"""
    step = _archive_step("agent-state-v1")
    data = load_baselines()
    base = next(e for e in data["entries"] if e["id"] == step["baseline_id"])
    for record in (base, step):
        if defect == "lost_control":
            record["metrics"] = [m for m in record["metrics"] if m["key"] != "caught"]
        elif defect == "missing_null":
            next(m for m in record["metrics"] if m["key"] == "duplicates").pop("denominator")
        else:
            next(m for m in record["metrics"] if m["key"] == "state").update(value=12, current=12)
    result = compare_run_to_baselines({"status": "passed", "steps": [step]}, data, strict=True)
    assert not result["gate"]["archive_passed"]
