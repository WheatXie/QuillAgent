"""用合成仓库验证 QA 的 pytest 命令、脱敏管道与最终归档。"""

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def _run(
    tmp_path: Path, source: str, module: str = "test_qa_harness"
) -> tuple[int, dict[str, Any]]:
    target = tmp_path / f"backend/tests/{module}.py"
    target.parent.mkdir(parents=True)
    target.write_text(source)
    (tmp_path / "backend/pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (tmp_path / "backend/.venv").symlink_to(ROOT / "backend/.venv")
    (tmp_path / "scripts").symlink_to(ROOT / "scripts")
    plan = build_plan(SelectionRequest(full=True), repo_root=tmp_path)
    return execute_plan(plan, repo_root=tmp_path, out_root=tmp_path / "reports")


def test_parameterized_failures_are_locatable_without_private_text(tmp_path: Path) -> None:
    """参数合并到同一行，输出与参数 ID 不落盘。"""
    code, summary = _run(
        tmp_path,
        """
import pytest, os
secret = 'PRIVATE' + 'MARKER'
@pytest.mark.parametrize("arg", [secret, secret], ids=[secret, secret])
def test_case(arg):
    print(arg)
    os.write(2, arg.encode())
    raise AssertionError(arg)
def test_ok(): pass
def test_skip(): pytest.skip(secret)
def test_error(absent_fixture): pass
""",
    )
    assert code == 1
    step = summary["steps"][0]
    assert step["counts"] == {"passed": 1, "failed": 2, "skipped": 1, "errors": 1}
    assert step["metrics"] == []
    index = step["diagnostics"]["pytest"]
    assert index["issue"] == 66
    assert index["run_id"] == summary["run_id"]
    assert index["missing"] == 0 and index["interrupted"] is False
    assert index["locations"] == [
        {"file": "test_qa_harness", "line": 4, "phase": "call", "count": 2},
        {"file": "test_qa_harness", "line": 11, "phase": "setup", "count": 1},
    ]
    assert json.loads(Path(step["log_path"]).read_text())["diagnostics"]["pytest"] == index
    assert "test_qa_harness:4" in Path(summary["summary_md"]).read_text()
    assert not list(tmp_path.rglob(".pytest_cache"))
    for file in (tmp_path / "reports").rglob("*"):
        if file.is_file():
            assert "PRIVATEMARKER" not in file.read_text()


def test_collection_error_has_no_invented_test_or_line(tmp_path: Path) -> None:
    """收集异常只定位到登记文件。"""
    code, summary = _run(tmp_path, "raise RuntimeError('synthetic')")
    assert code != 0
    step = summary["steps"][0]
    assert step["counts"]["errors"] == 1
    index = step["diagnostics"]["pytest"]
    assert index["locations"] == [
        {"file": "test_qa_harness", "line": None, "phase": "collect", "count": 1}
    ]
    assert index["missing"] is None


@pytest.mark.parametrize(
    "payload",
    [
        "1 passed",
        '[1, 1, 0, 0, 0, 0, [[0, 1, "PRIVATE_LABEL", 1]]]',
        '[1, 0, 0, 0, 0, 0, [[42, 1, "call", 1]]]',
        '[1, 0, 0, 0, 0, 0, [[0, 1, "call", 1]]]',
        "[1, 0, 0, 0, 0, 0, []]",
        "[1, 2, 0, 0, 0, 0, []]",
        "[1, 1, 1, 0, 0, 0, []]",
        "[0, 0, 0, 0, 0, 0, []]",
    ],
    ids=["text", "phase", "outside", "contradiction", "omission", "overcount", "skipover", "empty"],
)
def test_unverified_success_is_an_index_error(tmp_path: Path, payload: str) -> None:
    """不可验证的报告即使零退出也拒绝放行。"""
    plan = build_plan(SelectionRequest(modules=("eval-tests",)))
    command = (sys.executable, "-c", f"print({payload!r})")
    step = replace(plan.steps[0], command=command)
    code, summary = execute_plan(
        replace(plan, steps=(step,)), repo_root=tmp_path, out_root=tmp_path
    )
    assert code == 1
    assert summary["totals"] == {"passed": 0, "failed": 0, "errors": 1, "skipped": 0}
    diagnostics = summary["steps"][0]["diagnostics"]
    assert diagnostics["category"] == "invalid_pytest_index"
    assert diagnostics["pytest"]["missing"] is None
    assert "PRIVATE_LABEL" not in json.dumps(summary)


@pytest.mark.parametrize(
    ("source", "category", "missing"),
    [
        (
            "def test_stop(): raise KeyboardInterrupt\ndef test_pending(): pass",
            "pytest_interrupted",
            2,
        ),
        ("", "pytest_no_tests", None),
        ("def test_stop(): __import__('os')._exit(0)", "invalid_pytest_index", None),
        (
            "def test_stop(): __import__('os').kill(__import__('os').getpid(), 15)",
            "pytest_interrupted",
            None,
        ),
    ],
    ids=["interrupt", "empty", "early", "signal"],
)
def test_incomplete_run_is_not_a_test_failure(
    tmp_path: Path, source: str, category: str, missing: int | None
) -> None:
    """未运行和中断不能标作断言失败。"""
    code, summary = _run(tmp_path, source)
    assert code != 0
    step = summary["steps"][0]
    assert step["counts"]["failed"] == 0
    diagnostics = step["diagnostics"]
    assert diagnostics["category"] == category
    assert diagnostics["pytest"]["interrupted"] == (category == "pytest_interrupted")
    assert diagnostics["pytest"]["missing"] == missing


def test_success_keeps_capture_and_ignores_machine_pytest_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI、子进程和显式 fd 捕获仍可用，继承的选项不能打开文件报告。"""
    monkeypatch.setenv("PYTEST_ADDOPTS", "--junitxml=unwanted.xml")
    code, summary = _run(
        tmp_path,
        """
import os, subprocess, sys
from qa_lib.cli import main

def test_cli(capsys):
    assert main(["plan", "eval-tests", "--json"]) == 0
    assert "backend:pytest" in capsys.readouterr().out

def test_fd(capfd):
    os.write(1, b"fd")
    subprocess.run([sys.executable, "-c", "print(42)"], check=True)
    assert capfd.readouterr().out.strip() == "fd42"
""",
    )
    assert code == 0
    assert summary["totals"]["passed"] == 2
    assert not (tmp_path / "unwanted.xml").exists()


def test_unregistered_file_is_not_executed_or_disclosed(tmp_path: Path) -> None:
    """动态扫描到清单外文件时，QA 拒绝执行并标明缺测。"""
    code, summary = _run(tmp_path, "def test_ok(): pass", "test_PRIVATE_LABEL")
    assert code != 0
    assert summary["totals"]["errors"] == 1
    assert "PRIVATE_LABEL" not in json.dumps(summary)


@pytest.mark.parametrize(
    "payload",
    [
        '[1, 0, 0, 0, 0, 0, [[0, 99999, "call", 1]]]',
        '[2, 0, 0, 0, 0, 0, [[0, 1, "call", 1], [0, 1, "call", 1]]]',
        '[9, 0, 0, 0, 0, 0, [[0, 1, "call", 1]]]',
        '[1, 1, 0, 0, 0, 0, [[0, 1, "setup", 1]]]',
        '[1, 0, 0, 0, 0, 0, [[0, 1, "teardown", 1]]]',
        '[1, 1, 0, 0, 0, 0, [[0, 1, "teardown", 2]]]',
    ],
    ids=["line", "duplicate", "lost", "setup", "teardown_only", "teardown_extra"],
)
def test_contradictory_failure_is_not_archived(tmp_path: Path, payload: str) -> None:
    """非零退出也不能记录无从证实的定位或数量。"""
    file = tmp_path / "backend/tests/test_qa_harness.py"
    file.parent.mkdir(parents=True)
    file.write_text("def test_case(): pass")
    plan = build_plan(SelectionRequest(full=True), repo_root=tmp_path)
    command = (sys.executable, "-c", f"print({payload!r}); raise SystemExit(1)")
    step = replace(plan.steps[0], command=command)
    code, summary = execute_plan(
        replace(plan, steps=(step,)), repo_root=tmp_path, out_root=tmp_path
    )
    assert code == 1
    diagnostics = summary["steps"][0]["diagnostics"]
    assert diagnostics["category"] == "invalid_pytest_index"
    assert diagnostics["pytest"]["locations"] == []


def test_root_relative_locations_and_non_case_skips(tmp_path: Path) -> None:
    """backend 自有配置不能错配路径；模块和清理阶段跳过不能占用用例数。"""
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval/test_rag_rank.py").write_text("\ndef test_fail(): assert False\n")
    (tmp_path / "eval/test_rag_score.py").write_text(
        "import pytest\npytest.skip('synthetic', allow_module_level=True)\n"
    )
    code, summary = _run(
        tmp_path,
        """import pytest
@pytest.fixture
def scope():
    yield
    pytest.skip("synthetic")
def test_ok(scope): pass
def test_fail(): assert False
""",
    )
    assert code == 1
    step = summary["steps"][0]
    assert step["counts"] == {"passed": 1, "failed": 2, "skipped": 0, "errors": 0}
    index = step["diagnostics"]["pytest"]
    assert index["collected"] == 3 and index["missing"] == 0
    assert index["collect_skipped"] == index["teardown_skipped"] == 1
    assert "采集跳过 1 · 清理跳过 1" in Path(summary["summary_md"]).read_text()
    assert {(row["file"], row["line"]) for row in index["locations"]} == {
        ("test_qa_harness", 7),
        ("test_rag_rank", 2),
    }
