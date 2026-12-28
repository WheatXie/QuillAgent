"""统一评测入口（./scripts/qa）与预算/隔离/报告解析/基线对比的离线自动化测试。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from qa_lib.baselines import compare_run_to_baselines, load_baselines  # noqa: E402
from qa_lib.budget import evaluate_budget  # noqa: E402
from qa_lib.catalog import (  # noqa: E402
    BASELINE_PATH,
    EVAL_BY_ID,
    PAID_BY_ID,
    PaidPreviewSpec,
    discover_test_files,
    registered_test_files,
)
from qa_lib.cli import main as qa_main  # noqa: E402
from qa_lib.env_guard import build_isolated_env, check_pg_url  # noqa: E402
from qa_lib.parsers import (  # noqa: E402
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
    assert by_name["eval:missing-local"]["status"] == "skipped"
    assert by_name["eval:missing-local"]["missing_prerequisites"] == [
        "eval/report/context/tools.json"
    ]
    assert by_name["logic:failing"]["status"] == "failed"
    assert Path(by_name["logic:failing"]["log_path"]).is_file()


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
