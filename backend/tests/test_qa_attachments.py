"""迁移真实 QA 包，并且只通过公开 API 或 CLI 复核。"""

import json
import shutil
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from qa_state_fixture import assert_state_rejections, passing_package

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attachments import read_attachments, verify_attachments  # noqa: E402
from qa_lib.case_projection import Group, project_group  # noqa: E402
from qa_lib.case_registry import case_index  # noqa: E402
from qa_lib.cli import main  # noqa: E402
from qa_lib.coverage import inventory  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """一次真实合成脚本执行供各对照复制。"""
    plan = build_plan(SelectionRequest(evals=("agent-state", "research-goal")))
    code, report = execute_plan(plan, out_root=tmp_path_factory.mktemp("runs"))
    assert_state_rejections(code, report)
    return Path(report["report_dir"])


def test_detached_summary(
    package: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """旧命令接受的单份摘要，无法证明随附的三份 JSON 齐全。"""
    path = shutil.copy(package / "summary.json", tmp_path)
    assert main(["attachments", str(path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["issues"] == ["missing_attachment"]


@pytest.fixture
def moved(package: Path, tmp_path: Path) -> Path:
    """包可以迁移和改名。"""
    return shutil.copytree(package, tmp_path / "moved") / "summary.json"


@pytest.fixture(scope="module")
def successful(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """通过的回放才有可迁移的指标文件。"""
    return passing_package(tmp_path_factory.mktemp("passing")).parent


@pytest.fixture
def moved_success(successful: Path, tmp_path: Path) -> Path:
    """保留原始成功包供每次篡改前独立复制。"""
    return shutil.copytree(successful, tmp_path / "moved_success") / "summary.json"


def test_portable(moved: Path) -> None:
    """同一次读取返回原登记数据以供外部清单核验，不授予产品资格。"""
    before = {p: p.read_bytes() for p in moved.parent.rglob("*") if p.is_file()}
    assert verify_attachments(moved) == {
        "scope": "selected_subset",
        "consistent": True,
        "issues": [],
        "suites": {"agent-state": "recorded", "research-goal": "recorded"},
    }
    summary, details = read_attachments(moved)
    assert details["agent-state"]["groups"][0]["summary"]["eligible"] == 15
    assert details["research-goal"] == summary["steps"][1]["attribution"]
    assert before == {p: p.read_bytes() for p in moved.parent.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "name",
    [
        "summary.json",
        "artifacts",
        "artifacts/1",
        "artifacts/1/metrics.json",
        "artifacts/1/cases.json",
        "artifacts/2/attribution.json",
    ],
)
def test_symlink(moved_success: Path, name: str) -> None:
    """链接到原字节也必须拒绝。"""
    target = moved_success.parent / name
    target.symlink_to(target.rename(moved_success.parent.parent / "private"))
    assert verify_attachments(moved_success)["issues"] == ["unsafe_path"]


@pytest.mark.parametrize(
    "raw",
    [b'{"steps":[]}', b'{"steps":[],"steps":[]}', b'{"steps":[],"raw":1e999}', b"private-text"],
)
def test_invalid_summary(tmp_path: Path, raw: bytes) -> None:
    """不可信的输入不能出现在异常或输出。"""
    path = tmp_path / "summary.json"
    path.write_bytes(raw)
    result = verify_attachments(path)
    assert result["issues"] in (["empty_selection"], ["invalid_evidence"])
    assert not result["consistent"] and not result["suites"]


@pytest.mark.parametrize(
    "fault",
    [
        "hash",
        "denominator",
        "trial",
        "raw",
        "ticket",
        "defect",
        "control",
        "source",
        "count",
        "path",
        "duplicate",
        "nonfinite",
        "swap",
    ],
)
def test_inconsistent_cases(moved: Path, fault: str) -> None:
    """即使同步重写文件哈希、摘要，也不接受错链、错分母、越界和未登记字段。"""
    report = json.loads(moved.read_bytes())
    index = report["steps"][0]["case_summary"]
    file = moved.parent / index["path"]
    data = json.loads(file.read_bytes())
    group = data["groups"][0]
    row = group["ledger"]["rows"][0]
    if fault == "swap":
        group["observations"].reverse()
    elif fault == "duplicate":
        data["groups"] *= 2
    else:
        target, key, value = {
            "hash": (row, "status", "skipped"),
            "denominator": (group["summary"], "eligible", 14),
            "trial": (row, "trial_id", "a" * 64),
            "raw": (group, "raw", "private-text"),
            "ticket": (row, "ticket", "private-text"),
            "defect": (group["controls"], next(iter(group["controls"])), "private-text"),
            "control": (row, "negative_control", True),
            "source": (group, "grading_source", "human_review"),
            "count": (group["summary"]["counts"], "failed", False),
            "path": (index, "path", "../private-text"),
            "nonfinite": (group["observations"][0], "measurements", {"latency_ms": float("inf")}),
        }[fault]
        target[key] = value
    file.write_text(json.dumps(data))
    if fault != "hash":
        index["sha256"] = sha256(file.read_bytes()).hexdigest()
    index["groups"][0]["summary"] = group["summary"]
    moved.write_text(json.dumps(report))
    assert verify_attachments(moved)["issues"] == ["invalid_evidence"]


@pytest.mark.parametrize(
    "fault",
    [
        "detached",
        "native",
        "facts",
        "diagnosis",
        "trial",
        "unknown",
        "legacy",
        "registry",
        "check",
        "observation",
    ],
)
def test_goal_links(moved: Path, fault: str) -> None:
    """内外逐题文本一致时，仍重算原生关联、观察和诊断。"""
    report = json.loads(moved.read_bytes())
    step = report["steps"][1]
    goal = step["attribution"]
    case = goal["cases"][0]
    target, key, value = {
        "detached": (case, "passed", False),
        "native": (case["native_runs"][0]["export"], "event_count", True),
        "facts": (case["facts"], "target_absent", True),
        "diagnosis": (case["diagnosis"], "execution", "not_called"),
        "trial": (case, "trial_id", "0" * 64),
        "unknown": (case, "raw", "private-text"),
        "legacy": (goal, "diagnosis_version", None),
        "registry": (step["registry"], "config_sha256", "1" * 64),
        "check": (case["checks"], "write", 1),
        "observation": (case["observation"], "raw", "private-text"),
    }[fault]
    target[key] = value
    if fault == "legacy":
        del target[key]
    if fault != "detached":
        moved.write_text(json.dumps(report))
    (moved.parent / "artifacts/2/attribution.json").write_text(json.dumps(goal))
    assert verify_attachments(moved)["issues"] == [
        "legacy_missing" if fault == "legacy" else "invalid_evidence"
    ]


@pytest.mark.parametrize(
    "field",
    [
        "top",
        "free",
        "path",
        "budget",
        "coverage",
        "diagnostics",
        "metric",
        "status",
        "totals",
        "log",
        "git",
        "gate",
        "id",
        "duplicate",
    ],
)
def test_summary_allowlist(moved_success: Path, field: str) -> None:
    """不可信摘要不得经指标、错误、路径、计数或附带登记字段夹带原文。"""
    report = json.loads(moved_success.read_bytes())
    step = report["steps"][0]
    target, key = {
        "top": (report, "raw"),
        "free": (step, "error"),
        "path": (report, "report_dir"),
        "budget": (report["budget"], "billing_note"),
        "coverage": (report["coverage"]["industry"], "reason"),
        "diagnostics": (step["diagnostics"], "purpose"),
        "metric": (step["metrics"][0], "label"),
        "status": (step, "status"),
        "totals": (report["totals"], "passed"),
        "log": (step, "log_path"),
        "git": (report["git"], "branch"),
        "gate": (report["candidate_gate"], "raw"),
        "id": (report, "run_id"),
        "duplicate": (step["metrics"][1], "key"),
    }[field]
    target[key] = step["metrics"][0]["key"] if field == "duplicate" else "private-text"
    moved_success.write_text(json.dumps(report))
    metric_file = moved_success.parent / "artifacts/1/metrics.json"
    metric_file.write_text(json.dumps({"name": step["name"], "metrics": step["metrics"]}))
    assert verify_attachments(moved_success)["issues"] == ["invalid_evidence"]


def test_skips_and_launch_failure(tmp_path: Path) -> None:
    """缺前提和无法启动不是明细文件损坏。"""
    plan = build_plan(SelectionRequest(evals=("agent-state", "research-goal")))
    steps = (
        replace(plan.steps[0], command=(str(tmp_path / "absent"),)),
        replace(plan.steps[1], missing_prerequisites=("unavailable",)),
    )
    _, report = execute_plan(replace(plan, steps=steps), out_root=tmp_path)
    result = verify_attachments(Path(report["summary_json"]))
    assert result["consistent"] and result["suites"] == {
        "agent-state": "not_run",
        "research-goal": "skipped",
    }


def test_nonzero_execution(tmp_path: Path) -> None:
    """执行失败但保留了合规缺证记录，不误报为文件损坏。"""
    plan = build_plan(SelectionRequest(evals=("agent-state",)))
    step = replace(plan.steps[0], command=(sys.executable, "-B", "-c", "raise SystemExit(7)"))
    _, report = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path)
    result = verify_attachments(Path(report["summary_json"]))
    assert result["consistent"] and result["suites"] == {"agent-state": "missing_evidence"}


@pytest.mark.parametrize(
    ("suite", "raw", "field", "value"),
    [
        (
            "memory-check",
            {
                "questions": 3,
                "memory": {
                    "negative": 1,
                    "exact_sets": 0,
                    "false_alarms": 1,
                    "expected": 2,
                    "recall": 0.7,
                },
            },
            "value",
            101,
        ),
        (
            "chunking",
            {
                "strategies": {
                    "D": {
                        "metrics": {
                            "answer_question_count": 9,
                            "satisfied_count": 1,
                            "mrr": 0.22,
                            "ndcg": 0.4,
                        }
                    }
                }
            },
            "value",
            -0.1,
        ),
        (
            "chunking",
            {
                "strategies": {
                    "D": {
                        "metrics": {
                            "answer_question_count": 9,
                            "satisfied_count": 1,
                            "mrr": 0.22,
                            "ndcg": 0.4,
                        }
                    }
                }
            },
            "denominator",
            0,
        ),
    ],
)
def test_metric_domain(tmp_path: Path, suite: str, raw: dict, field: str, value: float) -> None:
    """只提供合法聚合值不构成逐题证据，越界值即使同步篡改也拒绝。"""
    plan = build_plan(SelectionRequest(evals=(suite,)))
    command = (sys.executable, "-B", "-c", f"print({json.dumps(raw)!r})")
    step = replace(plan.steps[0], command=command, missing_prerequisites=())
    _, report = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path)
    moved = Path(report["summary_json"])
    assert verify_attachments(moved)["suites"] == {suite: "missing_evidence"}
    summary = json.loads(moved.read_bytes())
    metrics = summary["steps"][0]["metrics"]
    metrics[-1][field] = value
    moved.write_text(json.dumps(summary))
    (moved.parent / "artifacts/1/metrics.json").write_text(
        json.dumps({"name": f"eval:{suite}", "metrics": metrics})
    )
    assert verify_attachments(moved)["issues"] == ["invalid_evidence"]


def test_mixed_regression_and_offline(tmp_path: Path) -> None:
    """索引关联回归批次，逻辑测试不占产品逐题分母。"""
    plan = build_plan(SelectionRequest(modules=("eval-tests",), evals=("agent-state",)))
    command = (sys.executable, "-B", "-c", "print('[1,0,0,0,0,0,[[0,1,\"call\",1]]]');quit(1)")
    steps = (
        replace(plan.steps[0], command=command),
        replace(plan.steps[-1], missing_prerequisites=("missing",)),
    )
    _, report = execute_plan(replace(plan, steps=steps), out_root=tmp_path)
    path = Path(report["summary_json"])
    summary = json.loads(path.read_bytes())
    index = summary["steps"][0]["diagnostics"]["pytest"]
    assert len(index["locations"]) == 1
    assert verify_attachments(path)["suites"] == {"agent-state": "skipped"}
    index["locations"][0]["file"] = "private-text"
    path.write_text(json.dumps(summary))
    assert verify_attachments(path)["issues"] == ["invalid_evidence"]


@pytest.mark.parametrize(
    "name", ["artifacts/1/metrics.json", "artifacts/1/cases.json", "artifacts/2/attribution.json"]
)
def test_each_attachment(moved_success: Path, name: str) -> None:
    """逐一删除附件，保留摘要也必须报缺件。"""
    (moved_success.parent / name).unlink()
    assert verify_attachments(moved_success)["issues"] == ["missing_attachment"]


def test_other_run_same_name(tmp_path: Path) -> None:
    """相同计划和结论的两次执行仍有不同运行号与题次，不能移花接木。"""
    raw = {
        "schema_version": "state-trials.v1",
        "execution_mode": "offline_scripted_model",
        "dataset": "eval/datasets/state-trials.v1.json",
        "cases": [
            {
                "id": "write_note_approved",
                "kind": "trial",
                "negative_control": False,
                "grade_passed": False,
                "passed": False,
                "expected_grade_pass": True,
                "trajectory": {"passed": True, "violations": []},
                "outcome": {"passed": False, "violations": ["unknown"]},
            }
        ],
    }
    plan = build_plan(SelectionRequest(evals=("agent-state",)))
    command = (sys.executable, "-B", "-c", f"print({json.dumps(raw)!r});quit(1)")
    step = replace(plan.steps[0], command=command)
    paths = [
        Path(execute_plan(replace(plan, steps=(step,)), out_root=tmp_path)[1]["summary_json"])
        for _ in range(2)
    ]
    for path in paths:
        assert verify_attachments(path)["suites"] == {"agent-state": "incomplete_trials"}
    target = paths[1].parent / "artifacts/1/cases.json"
    shutil.copyfile(paths[0].parent / "artifacts/1/cases.json", target)
    summary = json.loads(paths[1].read_bytes())
    summary["steps"][0]["case_summary"]["sha256"] = sha256(target.read_bytes()).hexdigest()
    paths[1].write_text(json.dumps(summary))
    assert verify_attachments(paths[1])["issues"] == ["invalid_evidence"]


def test_measurement_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """已测量而未判分的组必须区分于成功和证据缺失。"""
    plan = build_plan(SelectionRequest(evals=("search-bench",)))
    command = (sys.executable, "-B", "-c", 'print(\'{"cold_ms":2,"p50_ms":1,"p95_ms":1}\')')
    step = replace(plan.steps[0], command=command, missing_prerequisites=())
    _, report = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path)
    path = Path(report["summary_json"])
    summary = json.loads(path.read_bytes())
    group = project_group(
        Group(
            "search.v1",
            "0" * 64,
            "workspace",
            "bm25",
            "local_execution",
            {"Q1": 1},
            [
                {
                    "task_id": "Q1",
                    "status": "skipped",
                    "reason": "measurement_only",
                    "measurements": {"latency_ms": 2},
                }
            ],
        )
    )
    detail = {"suite": "search-bench", "schema_version": 1, "reason": None, "groups": [group]}
    raw = json.dumps(detail).encode()
    (path.parent / "artifacts/1/cases.json").write_bytes(raw)
    summary["steps"][0]["case_summary"] = case_index(detail, raw, 1)
    summary["coverage"] = inventory(summary["steps"])
    path.write_text(json.dumps(summary))
    assert group["summary"]["eligible"] == 0
    assert verify_attachments(path)["suites"] == {"search-bench": "measurement_only"}
    assert main(["attachments", str(path)]) == 0
    assert "measurement_only" in capsys.readouterr().out


def test_missing_machine_fingerprint(moved_success: Path) -> None:
    """成功的离线步骤不能抹掉与管道报告的联系。"""
    summary = json.loads(moved_success.read_bytes())
    summary["steps"][0]["diagnostics"]["machine_report"] = None
    moved_success.write_text(json.dumps(summary))
    assert verify_attachments(moved_success)["issues"] == ["invalid_evidence"]
