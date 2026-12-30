"""只用合成子进程注入，逐个检查 QA 持久化出口。"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from qa_lib.cli import main as qa_main  # noqa: E402
from qa_lib.runner import PlannedStep, SelectionRequest, build_plan, execute_plan  # noqa: E402

MARKERS = (
    "sk-synthetic-000000000",
    "unpublished-question",
    "hidden-answer",
    "private-reasoning",
    "sensitive-tool-arguments",
    "/Users/synthetic-owner",
    "unique-paper-sentence",
)
CHILD = """
import json, os, sys
from pathlib import Path
out = Path(os.environ["QUILL_EVAL_OUT_DIR"])
assert out == Path(sys.argv[1])
Path("scratch-location").write_text(str(out))
private = dict(zip(("key","question","answer","reasoning","arguments","config","paper"),sys.argv[2:]))
private["paper"] *= 1000
print(private, file=sys.stderr)
print(json.dumps(dict(private, cold_ms=12, p50_ms=3, p95_ms=5)), flush=True)
assert not list(out.iterdir())
"""


def test_success_projects_only_metrics_and_diagnostic_digests(tmp_path: Path) -> None:
    """可核对数值和输出指纹，所有永久文件均不含注入文本。"""
    plan = build_plan(SelectionRequest(pg_url="invalid://synthetic-owner/hidden-answer"))
    step = PlannedStep(
        name="eval:search-bench",
        title=MARKERS[2],
        kind="offline_eval",
        command=(sys.executable, "-c", CHILD, "{artifact_dir}", *MARKERS),
        cwd=str(tmp_path),
        eval_spec=EVAL_BY_ID["search-bench"],
    )
    root = tmp_path / "synthetic-owner"
    code, summary = execute_plan(replace(plan, steps=(step,)), out_root=root, repo_root=tmp_path)
    assert code == 0
    scratch = Path((tmp_path / "scratch-location").read_text())
    assert not scratch.is_relative_to(root.resolve()) and not scratch.exists()
    run = root / summary["run_id"]
    files = [f for f in run.rglob("*") if f.is_file()]
    assert {f.name for f in files} >= {"summary.json", "summary.md", "metrics.json"}
    assert any(f.suffix == ".log" for f in files)
    for f in files:
        for marker in (*MARKERS, "synthetic-owner"):
            assert marker not in str(f.relative_to(root)) + f.read_text()
    result = json.loads((run / "summary.json").read_text())["steps"][0]
    assert [m["value"] for m in result["metrics"]] == [12, 3, 5]
    diagnostics = result["diagnostics"]
    for channel in ("stdout", "stderr", "machine_report"):
        assert diagnostics[channel]["bytes"] > 1000
        assert len(diagnostics[channel]["sha256"]) == 64


@pytest.mark.parametrize(
    ("command", "missing", "category"),
    [
        (
            (sys.executable, "-c", CHILD + "\nsys.exit(4)", "{artifact_dir}", *MARKERS),
            (),
            "nonzero_exit",
        ),
        (
            (sys.executable, "-c", CHILD + "os.kill(os.getpid(), 9)", "{artifact_dir}", *MARKERS),
            (),
            "nonzero_exit",
        ),
        (
            (
                sys.executable,
                "-c",
                CHILD + "raise RuntimeError(private)",
                "{artifact_dir}",
                *MARKERS,
            ),
            (),
            "nonzero_exit",
        ),
        ((sys.executable, "-c", "print('  ')"), (), "report_missing"),
        ((sys.executable, "-c", "print('{')"), (), "invalid_metrics"),
        (
            (sys.executable, "-c", """print('{"cold_ms":1,"cold_ms":2,"p50_ms":3,"p95_ms":4}')"""),
            (),
            "invalid_metrics",
        ),
        (
            (sys.executable, "-c", CHILD + "print('truncated')", "{artifact_dir}", *MARKERS),
            (),
            "invalid_metrics",
        ),
        ((MARKERS[5] + "/hidden-answer",), (), "launch_error"),
        ((sys.executable, "-c", "pass"), (MARKERS[5],), "missing_prerequisite"),
        ((sys.executable, "-c", "pass"), (), "report_missing"),
        (
            (
                sys.executable,
                "-c",
                CHILD + "sys.stdout.buffer.write(bytes([255]))",
                "{artifact_dir}",
                *MARKERS,
            ),
            (),
            "invalid_metrics",
        ),
    ],
)
def test_failed_steps_leave_only_safe_evidence(
    tmp_path: Path, command: tuple[str, ...], missing: tuple[str, ...], category: str
) -> None:
    """异常、缺项与非零退出均应保留阶段和原因，消除失败上下文中的私人数据。"""
    root = tmp_path / "qa"
    step = PlannedStep(
        name=MARKERS[0],
        kind="offline_eval",
        title=MARKERS[1],
        command=command,
        cwd=str(tmp_path),
        eval_spec=EVAL_BY_ID["search-bench"],
        missing_prerequisites=missing,
    )
    plan = replace(build_plan(SelectionRequest()), steps=(step,), modules=(MARKERS[3],))
    code, summary = execute_plan(plan, out_root=root, repo_root=tmp_path)
    assert code == (0 if missing else 1)
    result = summary["steps"][0]
    assert result["diagnostics"]["category"] == category
    assert result["diagnostics"]["stage"] != "complete"
    assert result["status"] == ("skipped" if missing else "failed")
    assert result["metrics"] == []
    location = tmp_path / "scratch-location"
    if location.exists():
        assert not Path(location.read_text()).exists()
    for path in root.rglob("*"):
        content = str(path.relative_to(root)) + (path.read_text() if path.is_file() else "")
        assert not any(m in content for m in MARKERS)


@pytest.mark.parametrize("as_json", [True, False])
def test_cli_suppresses_private_paths_and_failure_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
) -> None:
    """真实 CLI 读取合成的构建失败，文本与 JSON 均只公开归档相对路径。"""
    tool = tmp_path / "pnpm"
    tool.write_text("#!/bin/sh\necho hidden-answer\necho private-reasoning >&2\nexit 9\n")
    tool.chmod(0o700)
    git = tmp_path / "git"
    git.write_text("#!/bin/sh\necho hidden-answer\necho private-reasoning >&2\n")
    git.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    options = ["--json"] if as_json else []
    root = tmp_path / "synthetic-owner"
    assert qa_main(["run", "--build", "--out-dir", str(root), *options]) == 1
    text, err = capsys.readouterr()
    assert not err and "frontend:build" in text
    if as_json:
        result = json.loads(text)
        assert result == json.loads((root / result["summary_json"]).read_text())
    assert qa_main(["run", MARKERS[1], *options]) == 2
    out, err = capsys.readouterr()
    assert qa_main(["plan", "citation", "--pg-url", "invalid://hidden-answer", *options]) == 0
    preview, _ = capsys.readouterr()
    assert qa_main(["compare", "--out-dir", str(root / "missing"), *options]) == 2
    compare_out, compare_err = capsys.readouterr()
    for marker in (*MARKERS, str(ROOT), str(root)):
        assert marker not in text + out + err + preview + compare_out + compare_err


@pytest.mark.parametrize("field", ["answer_pass", "answered_pool", "negative_pool"])
def test_stdout_report_rejects_free_text_inside_metric_slots(tmp_path: Path, field: str) -> None:
    """即便出现在已登记解析器会提取的数值槽内，原文也不能进入报告。"""
    payload = {
        "answered_pool": 5,
        "ranking": {"rrf": {"ndcg": 1.0}},
        "complete_at_3": {"rrf": 4},
        "answer_pass": 4,
        "right_but_unsupported": 0,
        "refusal_pass": 2,
        "negative_pool": 2,
        "paired_rewrite": {"rrf": 3},
        "paired_count": 3,
        "question": MARKERS[1],
    }
    payload[field] = {"nested": MARKERS[2]}
    step = PlannedStep(
        name="eval:industry",
        kind="offline_eval",
        title="industry",
        command=(sys.executable, "-c", "import sys; print(sys.argv[1])", json.dumps(payload)),
        cwd=str(tmp_path),
        eval_spec=EVAL_BY_ID["industry"],
    )
    plan = replace(build_plan(SelectionRequest()), steps=(step,))
    code, summary = execute_plan(plan, out_root=tmp_path, repo_root=tmp_path)
    assert code == 1 and summary["steps"][0]["metrics"] == []
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert not any(marker in file.read_text() for marker in MARKERS)


def test_argument_errors_never_echo_private_values(capsys: pytest.CaptureFixture[str]) -> None:
    """参数解析器须隐藏非法值及未知选项。"""
    with pytest.raises(SystemExit) as exc:
        qa_main(["run", "--check", "--max-tokens", MARKERS[4]])
    assert exc.value.code == 2
    assert MARKERS[4] not in capsys.readouterr().err
