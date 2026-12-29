"""QA 主任务经 CLI 和实际进程边界保留可复核证据。"""

import json
import subprocess
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.catalog import EVAL_BY_ID, PAID_BY_ID  # noqa: E402 脚本目录已定位
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402

type Row = dict[str, Any]


def _cli(*args: str) -> tuple[int, Row]:
    proc = subprocess.run(
        ["./scripts/qa", *args, "--json"], cwd=ROOT, capture_output=True, check=False
    )
    return proc.returncode, json.loads(proc.stdout)


@pytest.fixture(scope="module")
def candidate(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """一次真实研究流，后续读副本破坏单项证据。"""
    root = tmp_path_factory.mktemp("research")
    code, report = _cli("run", "--eval", "research-goal", "--out-dir", str(root))
    assert code == 0, report
    return root / report["summary_json"]


def test_research_goal_attribution(candidate: Path) -> None:
    """通过亦留台账，拒答及负控单独列出。"""
    step = json.loads(candidate.read_text())["steps"][0]
    artifact = candidate.parent / "artifacts/1/attribution.json"
    evidence = json.loads(artifact.read_text())
    assert evidence == step["attribution"]
    assert evidence["execution_source"] == "synthetic"
    assert evidence["grading_source"] == "local_execution"
    assert evidence["summary"]["trials_passed"] == 5
    assert evidence["summary"]["negative_controls_caught"] == 3
    assert evidence["ledger"]["counts"]["abstained_correct"] == 1
    assert len(evidence["cases"]) == 8
    assert evidence["native_trace_version"] == "goal-links.v1"
    assert sum(len(case["native_runs"]) for case in evidence["cases"]) == 10


def _inject(tmp_path: Path, script: str, *, skipped: bool = False) -> Row:
    plan = build_plan(SelectionRequest(evals=("research-goal",)))
    step = replace(
        plan.steps[0],
        command=(sys.executable, "-c", script),
        missing_prerequisites=("missing",) if skipped else (),
    )
    _, summary = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path, relative_paths=True)
    return summary


@pytest.mark.parametrize("skipped", [True, False])
def test_missing_execution_has_no_invented_failure(tmp_path: Path, *, skipped: bool) -> None:
    """未启动与输出损坏时，保留计划分母与明确缺测状态。"""
    report = _inject(tmp_path, "print('sk-mock-do-not-save')", skipped=skipped)
    step = report["steps"][0]
    assert step["status"] == ("skipped" if skipped else "failed")
    evidence = json.loads(
        (tmp_path / report["report_dir"] / "artifacts/1/attribution.json").read_text()
    )
    assert evidence["summary"]["eligible"] == 0
    assert evidence["ledger"]["counts"]["skipped" if skipped else "missing_unknown"] == 8
    assert all("failure" not in row for row in evidence["ledger"]["rows"])
    assert "sk-mock-do-not-save" not in json.dumps(report)


def _prepare_faults(tmp_path: Path) -> None:
    work = tmp_path / "eval"
    (work / "datasets").mkdir(parents=True)
    fixture = "datasets/research-goal.v1.json"
    (work / fixture).write_bytes((ROOT / "eval" / fixture).read_bytes())
    cli = (ROOT / "eval/research_goal.py").read_text()
    cli = cli.replace(
        "case = run(root / name, name, data)",
        """if name == "approve":
            raise ValueError("sk-mock-body")
        case = run(root / name, name, data)
        if name == "forged":
            case["checks"]["invalid_citation"] = False
        case["trace"].append({"private": "sk-mock-body"})
        case["path"] = "/Users/mock-owner" """,
    )
    (work / "research_goal.py").write_text(cli)


def test_nonzero_keeps_badcase_and_missing_separate(tmp_path: Path) -> None:
    """非零子进程的真实失败保留证据，缺测无归因，三个落盘出口不存正文。"""
    _prepare_faults(tmp_path)
    plan = build_plan(SelectionRequest(evals=("research-goal",)))
    step = replace(plan.steps[0], cwd=str(tmp_path))
    out = tmp_path / "out"
    code, report = execute_plan(replace(plan, steps=(step,)), out_root=out, relative_paths=True)
    assert code == 1
    assert report["status"] == "failed"
    goal = report["steps"][0]["attribution"]
    assert goal["summary"]["eligible"] == 7
    assert [r["failure"]["category"] for r in goal["ledger"]["rows"] if "failure" in r] == [
        "UNKNOWN_PENDING"
    ]
    assert goal["ledger"]["rows"][0]["status"] == "missing_unknown"
    artifact = out / report["report_dir"] / "artifacts/1/attribution.json"
    assert json.loads(artifact.read_text()) == goal
    code, gate = _cli("gate", str(out / report["summary_json"]))
    assert code == 1 and gate == report["candidate_gate"]
    assert gate["controls"]["forged"]["status"] == "missed"
    assert gate["diagnoses"] == {case["id"]: case["diagnosis"] for case in goal["cases"]}
    forged = next(case for case in goal["cases"] if case["id"] == "forged")
    forged["diagnosis"]["failure"]["category"] = "CITATION"
    copy = out / "altered.json"
    copy.write_text(json.dumps(report))
    code, altered = _cli("gate", str(copy))
    assert code == 1 and "forged.invalid" in altered["quality_failures"]
    assert "forged" not in altered["diagnoses"]
    for path in out.rglob("*"):
        if path.is_file():
            assert "sk-mock-body" not in path.read_text()
            assert "/Users/mock-owner" not in path.read_text()


def test_fabricated_observation_without_trace_rejected(candidate: Path, tmp_path: Path) -> None:
    """删掉原始回执，旧归档和自报的观察值均不能补齐。"""
    data = json.loads(candidate.read_text())["steps"][0]["attribution"]
    for case in data["cases"]:
        case["trace"] = []
    report = _inject(tmp_path, f"print({json.dumps(data)!r})")
    assert report["steps"][0]["attribution"]["summary"]["eligible"] == 0
    assert not report["candidate_gate"]["candidate_passed"]


def test_inventory_covers_unavailable_suites(candidate: Path) -> None:
    """归档、未跑与付费预览均不授予候选覆盖。"""
    coverage = json.loads(candidate.read_text())["coverage"]
    assert coverage["research-goal"]["per_case_available"]
    assert coverage["industry"]["execution_source"] == "frozen_replay"
    assert coverage["memory-paired"]["execution_source"] == "local_execution"
    assert coverage["live:agent-dev"]["reason"] == "preview_only"
    assert coverage.keys() == EVAL_BY_ID.keys() | PAID_BY_ID.keys()
    assert all(
        r["reason"] and not r["per_case_available"] and r["status"] == "not_run"
        for name, r in coverage.items()
        if name != "research-goal"
    )


def test_candidate_gate_rechecks_each_control(candidate: Path, tmp_path: Path) -> None:
    """放行只限候选演练，篡改底层检查不能沿用旧通过位。"""
    code, gate = _cli("gate", str(candidate))
    assert code == 0 and gate["candidate_passed"] and not gate["product_eligible"]
    assert gate["intent"] == "candidate_admission"
    assert {k: r["defect_type"] for k, r in gate["controls"].items()} == {
        "forged": "forged_citation",
        "insufficient": "unsupported_claim",
        "changed": "stale_source",
    }
    report = json.loads(candidate.read_text())
    cases = report["steps"][0]["attribution"]["cases"]
    next(c for c in cases if c["id"] == "forged")["checks"]["invalid_citation"] = False
    altered = tmp_path / "summary.json"
    altered.write_text(json.dumps(report))
    code, rejected = _cli("gate", str(altered))
    assert code == 1 and not rejected["candidate_passed"]
    assert rejected["controls"]["forged"]["status"] == "missed"
    assert rejected["controls"]["changed"]["status"] == "caught"
    assert not rejected["run_failures"]
    assert rejected["quality_failures"]


def test_strict_cannot_promote_frozen_only(tmp_path: Path) -> None:
    """冻结复算可成功且归档通过，候选准入必须独立拒绝。"""
    code, result = _cli(
        "run", "--eval", "agent-reliability", "--strict", "--out-dir", str(tmp_path)
    )
    assert code == 1 and result["status"] == "passed"
    assert not result["candidate_gate"]["candidate_passed"]
    assert not result["candidate_gate"]["run_failures"]
    coverage = result["coverage"]["agent-reliability"]
    assert coverage["execution_source"] == "frozen_replay"
    assert coverage["reason"] is None and coverage["per_case_available"]
    summary = tmp_path / result["summary_json"]
    assert _cli("compare", str(summary), "--strict")[1]["gate"]["archive_passed"]
    assert "gate" not in _cli("compare", str(summary))[1]


@pytest.mark.parametrize(
    ("key", "replacement"),
    [
        ("registry.protocol_sha256", "a" * 64),
        ("registry.config_sha256", "a" * 64),
        ("registry.expected_metrics.trials_passed.denominator", 4),
        ("registry.expected_metrics", {}),
        ("attribution.ledger.run.dataset_sha256", "0" * 64),
        ("attribution.ledger.rows.0.attempt", 2),
        ("attribution.ledger.rows.0.task_id", "restart"),
        ("attribution.ledger.rows.0.trace_id", "arbitrary-label"),
        ("attribution.cases.3.defect_type", "sk-mock-not-allowed"),
        ("attribution.cases.4.negative_control", False),
        ("attribution.cases.5.checks", {}),
        ("attribution.cases.5.observation_sha256", "e" * 64),
        ("attribution.summary.eligible", 7),
        ("attribution.execution_source", "live_model"),
        ("attribution.reason", "missing"),
        ("metrics", [{"key": "unknown"}]),
        ("exit_code", 1),
    ],
)
def test_gate_rejects_evidence_drift(
    candidate: Path, tmp_path: Path, key: str, replacement: object
) -> None:
    """即使原报告自称通过，偏离登记约定仍逐项拒绝。"""
    report = json.loads(candidate.read_text())
    assert report["candidate_gate"]["candidate_passed"]
    entry = report["steps"][0]
    *keys, last = key.split(".")
    for part in keys:
        entry = entry[int(part) if part.isdigit() else part]
    entry[last] = replacement
    target = tmp_path / "report.json"
    target.write_text(json.dumps(report))
    code, gate = _cli("gate", str(target))
    assert code == 1 and not gate["candidate_passed"]
    assert "sk-mock-not-allowed" not in json.dumps(gate)
    if key == "exit_code":
        assert gate["run_failures"] and not gate["quality_failures"]
    else:
        assert gate["quality_failures"]


def test_unregistered_case_label_never_reaches_disk(candidate: Path, tmp_path: Path) -> None:
    """通用台账可接受的短标签也不能穿透主任务白名单。"""
    data = json.loads(candidate.read_text())["steps"][0]["attribution"]
    for case in data["cases"]:
        case["trace"] = []
    data["ledger"]["rows"][0]["ticket"] = "privateLabel"
    report = _inject(tmp_path, f"print({json.dumps(data)!r})")
    assert report["steps"][0]["attribution"]["ledger"]["counts"]["missing_unknown"] == 8
    assert not report["candidate_gate"]["candidate_passed"]
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert "privateLabel" not in path.read_text()


def test_gate_rejects_duplicate_step_and_json_keys(candidate: Path, tmp_path: Path) -> None:
    """重复步骤不能重复计分，重复字段不能覆盖前值。"""
    report = json.loads(candidate.read_text())
    report["steps"] *= 2
    report["totals"]["passed"] = 2
    target = tmp_path / "summary.json"
    target.write_text(json.dumps(report))
    assert _cli("gate", str(target))[0] == 1
    target.write_text('{"steps":null,"steps":[]}')
    assert _cli("gate", str(target))[0] == 2


def test_reverse_reads_publish_valid_note(tmp_path: Path) -> None:
    """把 restart 已用的反向读取和相应编号同时用于 approve，真实服务重跑。"""
    plan = build_plan(SelectionRequest(evals=("research-goal",), strict=True))
    work = tmp_path / "eval"
    (work / "datasets").mkdir(parents=True)
    for rel in ("research_goal.py", "datasets/research-goal.v1.json"):
        (work / rel).write_bytes((ROOT / "eval" / rel).read_bytes())
    flow = (ROOT / "eval/research_goal_flow.py").read_text()
    script = flow.replace('if name == "restart":', 'if name in {"restart", "approve"}:', 2)
    (work / "research_goal_flow.py").write_text(script)
    step = replace(plan.steps[0], cwd=str(tmp_path))
    code, report = execute_plan(replace(plan, steps=(step,)), out_root=tmp_path / "out")
    assert report["status"] == "passed"
    assert code == 0, report["candidate_gate"]
    case = next(c for c in report["steps"][0]["attribution"]["cases"] if c["id"] == "approve")
    assert case["observation"]["citations"] == {"alpha": "E2", "beta": "E1"}


@pytest.mark.parametrize(
    ("task", "field", "value"),
    [
        ("approve", "citations", {"alpha": "E2", "beta": "E1"}),
        (
            "approve",
            "signals",
            ["read", "hit", "read", "hit", "preview", "write", "approve", "published", "done"],
        ),
        (
            "restart",
            "signals",
            [
                "read",
                "hit",
                "read",
                "hit",
                "preview",
                "approve",
                "write",
                "published",
                "restart",
                "write",
                "published",
                "done",
            ],
        ),
        ("changed", "last_event", "done"),
        ("forged", "note_sha256", "f" * 64),
        ("insufficient", "signals", ["read", "hit", "read", "empty", "done"]),
        ("approve", "note_sha256", None),
    ],
)
def test_rehashed_contradictions_block_admission(
    candidate: Path, tmp_path: Path, task: str, field: str, value: object
) -> None:
    """即使重算本轮摘要，未授权、重复写、终态矛盾和编号错配仍会被拒绝。"""
    report = json.loads(candidate.read_text())
    cases = report["steps"][0]["attribution"]["cases"]
    case = next(c for c in cases if c["id"] == task)
    case["observation"][field] = value
    case["observation_sha256"] = sha256(
        json.dumps(case["observation"], sort_keys=True).encode()
    ).hexdigest()
    target = tmp_path / "summary.json"
    target.write_text(json.dumps(report))
    code, gate = _cli("gate", str(target))
    assert code == 1
    assert f"{task}.invalid" in gate["quality_failures"]


@pytest.mark.parametrize(
    "fault",
    [
        "lost",
        "duplicate",
        "shared",
        "wrong",
        "dropped",
        "replayed",
        "false_complete",
        "approval",
        "read",
    ],
)
def test_rehashed_native_corruption_cannot_pass_gate(
    candidate: Path, tmp_path: Path, fault: str
) -> None:
    """单题的运行链要独立与业务动作相符，旧随机编号不授新准入。"""
    report = json.loads(candidate.read_text())
    goal = report["steps"][0]["attribution"]
    cases = {case["id"]: case for case in goal["cases"]}
    runs = cases["restart"]["native_runs"]
    match fault:
        case "lost":
            runs.pop(0)
        case "duplicate":
            runs.insert(0, runs[0])
        case "shared":
            key = cases["approve"]["trace_id"]
            runs[0]["run_id"] = key
            for source in ("stream", "detail", "export", "history"):
                runs[0][source]["run_id"] = key
        case "wrong":
            runs[0]["history"]["run_id"] = runs[1]["run_id"]
        case "dropped":
            runs[0]["stream"]["event_count"] -= 1
        case _:
            index, field, value = {
                "replayed": (1, "write_calls", 1),
                "false_complete": (0, "stream_complete", True),
                "approval": (0, "approval", "rejected"),
                "read": (0, "read_count", 1),
            }[fault]
            runs[index][field] = value
    _rehash(cases["restart"])
    target = tmp_path / "summary.json"
    target.write_text(json.dumps(report))
    code, gate = _cli("gate", str(target))
    assert code == 1 and not gate["candidate_passed"]


def _rehash(case: Row) -> None:
    value = ["goal-links.v1", case["id"], case["trial_id"], case["native_runs"]]
    case["native_sha256"] = sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def test_legacy_goal_is_readable_but_lacks_native_evidence(candidate: Path, tmp_path: Path) -> None:
    """保留历史分母，不以旧的 32 位随机编号授予新版准入。"""
    report = json.loads(candidate.read_text())
    goal = report["steps"][0]["attribution"]
    del goal["native_trace_version"]
    for row, case in zip(goal["ledger"]["rows"], goal["cases"], strict=True):
        row["trace_id"] = case["trace_id"] = row["trial_id"][:32]
        del case["native_runs"], case["native_sha256"]
        case.pop("native_status", None)
    target = tmp_path / "summary.json"
    target.write_text(json.dumps(report))
    code, gate = _cli("gate", str(target))
    assert code == 1 and "legacy_native_evidence_unavailable" in gate["quality_failures"]
    assert json.loads(target.read_text())["steps"][0]["attribution"]["summary"]["eligible"] == 8


def test_private_native_field_is_rejected_before_persistence(
    candidate: Path, tmp_path: Path
) -> None:
    """即使摘要匹配，也禁止在运行明细里夹带原文。"""
    goal = json.loads(candidate.read_text())["steps"][0]["attribution"]
    for case in goal["cases"]:
        case["trace"] = []
    case = goal["cases"][0]
    case["native_runs"][0]["stream"]["content"] = "sk-mock-private-note"
    _rehash(case)
    report = _inject(tmp_path, f"print({json.dumps(goal)!r})")
    assert report["steps"][0]["attribution"]["summary"]["eligible"] == 0
    assert "sk-mock-private-note" not in json.dumps(report)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert "sk-mock-private-note" not in path.read_text()
