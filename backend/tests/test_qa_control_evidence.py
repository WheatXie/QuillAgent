"""直接核对短时离线附件，不依赖本机历史报告。"""

import json
import sys
from pathlib import Path

import pytest
from qa_state_fixture import assert_state_rejections

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_controls import main  # noqa: E402
from qa_lib.attachments import read_attachments  # noqa: E402
from qa_lib.attribution import Row, digest  # noqa: E402
from qa_lib.control_evidence import verify_controls  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """合成运行与冻结重放只写临时报告。"""
    plan = build_plan(
        SelectionRequest(
            evals=(
                "agent-state",
                "research-goal",
                "team-contrast",
                "memory-arena-blind",
                "memory-check",
            )
        )
    )
    code, report = execute_plan(plan, out_root=tmp_path_factory.mktemp("controls"))
    assert_state_rejections(code, report)
    return Path(report["report_dir"]) / "summary.json"


def _rows(result: Row, suite: str) -> list[Row]:
    return [r for r in result["records"] if r["suite"] == suite]


def test_state_excludes_regular_refusals_and_preserves_legacy_claim(package: Path) -> None:
    """只认登记的四条状态负控，历史通过保留声明。"""
    summary, details = read_attachments(package)
    before = digest([summary, details])
    result = verify_controls(summary, details)
    assert digest([summary, details]) == before
    assert result["blocked"] and "incomplete_plan" in result["issues"]
    records = _rows(result, "agent-state")
    assert len(records) == 4
    assert all(r["finding"] == "detected" and r["purpose"] == "fault_injection" for r in records)
    group = details["agent-state"]["groups"][0]
    for obs in group["observations"]:
        if "control_signals" in obs["measurements"]:
            obs["measurements"] = {}
    legacy = _rows(verify_controls(summary, details), "agent-state")
    assert len(legacy) == 4
    assert all(
        r["status"] == "passed"
        and r["finding"] == "unverified"
        and r["evidence"] == "identity_only"
        for r in legacy
    )


def test_signals_must_match_identity_and_reported_status(package: Path) -> None:
    """拒绝信号串位与虚报通过，明确区分缺证和漏检。"""
    summary, details = read_attachments(package)
    group = details["agent-state"]["groups"][0]
    obs = [o for o in group["observations"] if "control_signals" in o["measurements"]]
    a, b = obs[1:3]
    a["measurements"], b["measurements"] = b["measurements"], a["measurements"]
    result = verify_controls(summary, details)
    assert {r["trial_id"] for r in result["records"] if r["finding"] == "contradiction"} == {
        a["trial_id"],
        b["trial_id"],
    }
    a["measurements"] = {"control_signals": 0}
    b["measurements"] = {}
    assert "contradiction" in verify_controls(summary, details)["issues"]
    row = next(r for r in group["ledger"]["rows"] if r["trial_id"] == a["trial_id"])
    row.update(
        status="failed",
        failure={"earliest_stage": "grading", "category": "GRADING", "unknown_items": []},
    )
    assert "missed" in verify_controls(summary, details)["issues"]
    group["controls"][row["task_id"]] = "PRIVATE_VALUE"
    rejected = verify_controls(summary, details)
    assert not _rows(rejected, "agent-state") and "PRIVATE_VALUE" not in json.dumps(rejected)


def test_goal_only_catches_native_candidate_controls(package: Path) -> None:
    """核准候选原生观察与逐题缺陷标签。"""
    summary, details = read_attachments(package)
    goal = details["research-goal"]
    rows = _rows(verify_controls(summary, details), "research-goal")
    assert {r["defect_type"]: r["status"] for r in rows} == {
        "stale_source": "passed",
        "unsupported_claim": "abstained_correct",
        "forged_citation": "passed",
    }
    assert all(r["finding"] == "detected" and r["scope"] == "candidate" for r in rows)
    case = next(c for c in goal["cases"] if c["id"] == "forged")
    case["observation"] = {"PRIVATE": True}
    result = verify_controls(summary, details)
    assert "contradiction" in result["issues"] and "PRIVATE" not in json.dumps(result)
    goal["cases"].remove(case)
    assert not _rows(verify_controls(summary, details), "research-goal")


def test_behavioral_comparisons_and_missing_results(package: Path) -> None:
    """区分无返回与合法排除，按策略保留行为失败。"""
    summary, details = read_attachments(package)
    result = verify_controls(summary, details)
    team = _rows(result, "team-contrast")
    assert len(team) == 12 and {r["variant"] for r in team} == {"team", "one3", "wide6", "pooled"}
    assert all(
        r["purpose"] == "behavioral_negative"
        and r["defect_type"] == "no_evidence"
        and r["evidence"] == "team_slots"
        for r in team
    )
    assert sum(r["finding"] == "failed" for r in team) == 8
    assert sum(r["finding"] == "satisfied" for r in team) == 4
    team_details = details["team-contrast"]["groups"]
    refused = [
        (row, observation)
        for group in team_details
        for row in group["ledger"]["rows"]
        if row["negative_control"]
        for observation in group["observations"]
        if observation["trial_id"] == row["trial_id"]
    ]
    assert (
        sum(
            row["status"] == "failed" and obs["measurements"]["refused"] == 0
            for row, obs in refused
        )
        == 8
    )
    assert (
        sum(
            row["status"] == "abstained_correct" and obs["measurements"]["refused"] == 1
            for row, obs in refused
        )
        == 4
    )
    blind = _rows(result, "memory-arena-blind")
    assert len(blind) == 270
    assert sum(r["finding"] == "excluded" for r in blind) == 36
    missing = [r for r in blind if r["finding"] == "missing_result"]
    assert len(missing) == 3
    assert all(
        r["source"] == "frozen_replay"
        and r["grading_source"] == "local_execution"
        and r["comparison"] == "historical"
        for r in missing
    )
    assert not any(r["finding"] == "failed" and r["comparison"] == "current" for r in blind)
    for group in details["memory-arena-blind"]["groups"]:
        group["ledger"]["rows"].reverse()
        group["observations"].reverse()
    assert verify_controls(summary, details) == result


def test_memory_uses_counts_and_does_not_upgrade_forged_success(package: Path) -> None:
    """原生计数矛盾时拒绝采信，缺失时降级。"""
    summary, details = read_attachments(package)

    def selected() -> list[Row]:
        return [
            r
            for r in _rows(verify_controls(summary, details), "memory-check")
            if r["variant"] == "memory"
        ]

    controls = selected()
    assert len(controls) == 4 and all(r["finding"] == "satisfied" for r in controls)
    group = next(
        g for g in details["memory-check"]["groups"] if g["ledger"]["run"]["variant"] == "memory"
    )
    control_ids = {r["trial_id"] for r in controls}
    assert all(
        obs["measurements"]["picked"] == 0
        for obs in group["observations"]
        if obs["trial_id"] in control_ids
    )
    obs = next(o for o in group["observations"] if o["trial_id"] == controls[0]["trial_id"])
    obs["measurements"]["picked"] = 1
    assert selected()[0]["finding"] == "contradiction"
    obs["measurements"] = {}
    assert selected()[0]["finding"] == "unverified"


def test_cli_requires_attached_package_and_sanitizes_errors(
    package: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """独立命令先读附件，参数和路径均不得回显。"""

    assert main([str(package)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result == verify_controls(*read_attachments(package))
    for argv in [["PRIVATE", "--PRIVATE"], [str(package.parent / "PRIVATE")], []]:
        assert main(argv) == 2
        captured = capsys.readouterr()
        assert (
            not captured.err
            and "PRIVATE" not in captured.out
            and str(package.parent) not in captured.out
        )
        assert json.loads(captured.out)["blocked"]


def test_malformed_inputs_and_wrong_binding_fail_closed(package: Path) -> None:
    """只输出登记身份及固定短码。"""
    summary, details = read_attachments(package)
    group = details["agent-state"]["groups"][0]
    labels = group["controls"]
    a, b, *_ = labels
    labels[a], labels[b] = labels[b], labels[a]
    result = verify_controls(summary, details)
    assert result["blocked"] and not _rows(result, "agent-state")
    result = verify_controls({"steps": [{"PRIVATE": True}]}, {})
    assert result == {"blocked": True, "issues": ["invalid_evidence"], "records": []}


def test_counts_do_not_qualify_unregistered_variants(package: Path) -> None:
    """同一数据集的其他策略不可借用计数取得复核资格。"""
    summary, details = read_attachments(package)
    group = next(
        g for g in details["memory-check"]["groups"] if g["ledger"]["run"]["variant"] == "lexical"
    )
    row = next(
        r for r in group["ledger"]["rows"] if r["negative_control"] and r["status"] == "passed"
    )
    obs = next(o for o in group["observations"] if o["trial_id"] == row["trial_id"])
    obs["measurements"] = {"targets": 0, "picked": 0, "hits": 0}
    result = verify_controls(summary, details)
    record = next(r for r in result["records"] if r["trial_id"] == row["trial_id"])
    assert record["finding"] == "contradiction"


@pytest.mark.parametrize(
    "change", [{"refused": 0}, {"used_slots": 1}, {"arm": 2}, {"used_slots": False}, {"PRIVATE": 1}]
)
def test_team_behavior_binding(package: Path, change: Row) -> None:
    """错臂、拒答矛盾和未授权观测不能核准。"""
    summary, details = read_attachments(package)
    group = next(
        g for g in details["team-contrast"]["groups"] if g["ledger"]["run"]["variant"] == "one3"
    )
    trial = next(
        r["trial_id"] for r in group["ledger"]["rows"] if r["status"] == "abstained_correct"
    )
    obs = next(o for o in group["observations"] if o["trial_id"] == trial)
    assert obs["measurements"]["used_slots"] == 0
    obs["measurements"].update(change)
    result = verify_controls(summary, details)
    assert "PRIVATE" not in json.dumps(result)
    assert all(r["finding"] == "contradiction" for r in result["records"] if r["trial_id"] == trial)
    obs["measurements"] = {}
    assert (
        next(r for r in verify_controls(summary, details)["records"] if r["trial_id"] == trial)[
            "finding"
        ]
        == "unverified"
    )
