"""失败历史只由已验附件或固定探针复算。"""

import json
import sys
from pathlib import Path

import pytest
from qa_state_fixture import BLOCKED_NOTES, assert_state_rejections

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.attribution import digest  # noqa: E402
from qa_lib.case_projection import Group, Row, project_group  # noqa: E402
from qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from qa_lib.cli import main  # noqa: E402
from qa_lib.coverage import inventory  # noqa: E402
from qa_lib.coverage_v1 import expected_groups  # noqa: E402
from qa_lib.recurrence import Package, trace_cases  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def test_alias_title_is_an_intake_fix_only(capsys: pytest.CaptureFixture[str]) -> None:
    """同题库、同历史参数的两次真实准入验证。"""
    assert main(["badcases", "--case", "alias-title", "--json"]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["transition"] == "improved"
    assert record["suite"] == "corpus-intake"
    before, after = record["history"]
    assert before["failure"]["category"] == "ALIAS_TITLE"
    assert after["fix"] == "f08374e"
    assert after["status"] == "passed"


def test_write_guard_does_not_fix_the_task(capsys: pytest.CaptureFixture[str]) -> None:
    """同一错引在写入拦截后仍失败。"""
    args = ["badcases", "--case", "swapped-refs", "--json"]
    assert main(args) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["transition"] == "still_failed"
    rows = record["history"]
    assert [x["published"] for x in rows] == [True, False, False, False]
    assert [x["failure"]["category"] for x in rows] == ["UNKNOWN_PENDING"] * 3 + ["LOCATOR"]
    assert record["unresolved"] == ["locator"]
    assert main([*args, "--at", "2"]) == 0
    prior = json.loads(capsys.readouterr().out)
    assert prior["history"] == rows[:2]
    assert prior["unresolved"] == ["locator", "tool", "grading"]
    assert "9e91dbd" not in str(prior)


def _package(
    n: int,
    status: str,
    *,
    pending: bool = False,
    changes: dict[str, str] | None = None,
    spoof: bool = False,
) -> Package:

    plan = expected_groups()["agent-state"][0] | (changes or {})
    state = json.loads((ROOT / "eval/datasets/state-trials.v1.json").read_bytes())
    tasks = [t["id"] for t in state["trials"]]
    controls = {t["id"]: t["defect_type"] for t in state["negative_controls"]}
    if spoof:
        tasks[0] = "hidden_word"
    item: Row = {"task_id": tasks[0], "status": status}
    if status == "failed":
        item["failure"] = {
            "earliest_stage": "tool",
            "unknown_items": ["answer"] if pending else [],
            "evidence_sha256": "a" * 64,
        }
    group = project_group(
        Group(
            dataset=plan["dataset"],
            dataset_sha256=plan["dataset_sha256"],
            version=plan["version"],
            variant=plan["variant"],
            source=plan["source"],
            grading_source=plan["grading_source"],
            comparability_key=plan["comparability_key"],
            rows=[item, *({"task_id": t, "status": "passed"} for t in [*tasks[1:], *controls])],
            tasks=dict.fromkeys([*tasks, *controls], 1),
            controls=controls,
        )
    )
    commit = str(n) * 12
    summary: Row = {
        "git": {"commit": commit, "dirty": False},
        "run_id": f"20261229-08000{n}-{commit}-aaaaaa",
        "timestamp_utc": f"2026-12-29T08:00:0{n}.100000+00:00",
    }
    spec = EVAL_BY_ID["agent-state"]
    detail: Row = {
        "groups": [group],
        "suite": "agent-state",
        "schema_version": 1,
        "reason": None,
        "history": {"baseline_id": "agent-state-v1", "reason": "aggregate_only"},
    }
    step: Row = {
        "case_summary": detail,
        "kind": "offline_eval",
        "name": "eval:agent-state",
        "baseline_id": spec.baseline_id,
        "comparability_key": spec.comparability_key,
        "status": "passed",
    }
    summary.update(steps=[step], schema_version=1, coverage=inventory([step]))
    return summary, {"agent-state": detail}


def test_follow_one_attempt_through_fix_and_regression() -> None:
    """同一题次先改善再回退，保留逐次证据。"""

    packages = [_package(1, "failed"), _package(2, "passed"), _package(3, "failed")]
    [index] = trace_cases(packages)["cases"]
    assert index["transition"] == "regressed"
    assert index["attempt"] == 1
    assert "hidden_word" not in str(index)
    record = trace_cases(packages, case=index["case"])
    assert [r["transition"] for r in record["history"]] == ["initial", "improved", "regressed"]
    assert record["history"][0]["failure"]["evidence_sha256"] == "a" * 64
    assert trace_cases(packages, case=index["case"], at=2)["unresolved"] == []


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "frozen_replay"},
        {"grading_source": "frozen_replay"},
        {"version": "v2"},
        {"comparability_key": "v2"},
        {"dataset_sha256": "b" * 64},
    ],
)
def test_changed_protocol_never_fixes_a_case(changes: dict[str, str]) -> None:
    """任一口径变化都不承认转好。"""

    [record] = trace_cases([_package(1, "failed"), _package(2, "passed", changes=changes)])["cases"]
    assert record["transition"] == "incomparable"
    assert record["unresolved"] == ["tool"]


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("frozen", "incomparable"),
        ("pending", "pending"),
        ("missing", "unscored"),
        ("omitted", "unscored"),
        ("skipped", "unscored"),
        ("dirty", "incomparable"),
    ],
)
def test_unconfirmed_changes_stay_open(scenario: str, expected: str) -> None:
    """冻结、待核、缺失或工作树不明确时保持未决。"""

    source = "frozen_replay" if scenario == "frozen" else "synthetic"
    before = _package(1, "failed", pending=scenario == "pending", changes={"source": source})
    after = _package(
        2,
        {"missing": "missing_unknown", "skipped": "skipped"}.get(scenario, "passed"),
        changes={"source": source},
    )
    if scenario == "omitted":
        after[1]["agent-state"]["groups"].clear()
    if scenario == "dirty":
        after[0]["git"]["dirty"] = True
    [record] = trace_cases([before, after])["cases"]
    assert record["transition"] == expected
    if scenario == "frozen":
        assert not record["unresolved"]  # 真实脚本组不能被重新声明为冻结来源。
    else:
        assert record["unresolved"][0] == "tool"


@pytest.mark.parametrize(
    "fault",
    [
        "reverse",
        "duplicate",
        "stale",
        "missing_task",
        "no_evidence",
        "duplicate_group",
        "anonymous",
        "wrong_trial",
        "invalid_at",
    ],
)
def test_unbound_history_is_rejected(fault: str) -> None:
    """缺少证据或顺序不可确定时不给结论。"""

    first, second = _package(1, "failed"), _package(2, "passed")
    groups = first[1]["agent-state"]["groups"]
    row = groups[0]["ledger"]["rows"][0]
    packages = [first, second]
    if fault == "reverse":
        packages.reverse()
    elif fault == "duplicate":
        packages = [first, first]
    elif fault == "stale":
        packages[1] = (second[0], first[1])
    elif fault == "duplicate_group":
        groups.extend(groups[:])
    elif fault == "missing_task":
        row["task_id"] = ""
    elif fault == "no_evidence":
        row["failure"]["evidence_sha256"] = ""
    elif fault == "wrong_trial":
        row["trial_id"] = "c" * 64
    elif fault == "anonymous":
        first[0]["git"]["commit"] = "unknown"
    with pytest.raises(ValueError, match=r"^[a-z_]+$"):
        trace_cases(packages, at=0 if fault == "invalid_at" else None)


def test_cli_reads_and_rechecks_attachments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """真实 QA 包篡改后再次查看必须报错。"""

    code, report = execute_plan(
        build_plan(SelectionRequest(evals=("agent-state",))), out_root=tmp_path
    )
    assert_state_rejections(code, report)
    run = Path(report["report_dir"])
    args = ["badcases", "--json", "--summary", str(run / "summary.json")]
    assert main(args) == 0
    cases = json.loads(capsys.readouterr().out)["cases"]
    assert len(cases) == 2
    assert {item["task_sha256"] for item in cases} == {digest(task) for task in BLOCKED_NOTES}
    assert all(item["unresolved"] == ["other", "grading"] for item in cases)
    (run / "artifacts/1/cases.json").write_text('{"private":"polluted"}')
    assert main(args) == 2
    output = capsys.readouterr()
    assert json.loads(output.out) == {"error": "invalid_evidence"}
    assert not output.err


def test_cli_rejects_unknown_values_without_echo(capsys: pytest.CaptureFixture[str]) -> None:
    """未登记案例不回显输入。"""
    assert main(["badcases", "--case", "private_question", "--json"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "unknown_case"}


def test_before_regression_only_exposes_the_earlier_pass() -> None:
    """尚未失败的题次不出现在失败清单，已知索引可单查先前的判决。"""
    runs = [_package(1, "passed"), _package(2, "failed")]
    [index] = trace_cases(runs)["cases"]
    assert not trace_cases(runs, at=1)["cases"]
    earlier = trace_cases(runs, case=index["case"], at=1)
    assert earlier["history"][0]["status"] == "passed"
    assert earlier["transition"] == "initial"
    assert earlier["unresolved"] == []


def test_fix_scope_and_probe_integrity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """保护、归因、任务判决分开，替换一条原件时拒绝生成结论。"""
    args = ["badcases", "--case", "swapped-refs", "--json"]
    assert main(args) == 0
    rows = json.loads(capsys.readouterr().out)["history"]
    assert [r["fix_scope"] for r in rows] == [None, "write_guard", None, "diagnosis"]
    (tmp_path / "39-before.json").write_text('{"status":"passed","note":"polluted"}')
    monkeypatch.setattr("qa_lib.recurrence._PROBES", tmp_path)
    assert main(args) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "probe_mismatch"}


def test_unknown_judgment_preserves_previous_failure() -> None:
    """暂缓评分与失败待核分开列示。"""
    runs = [_package(1, "failed"), _package(2, "unknown_judgment")]
    [record] = trace_cases(runs)["cases"]
    latest = trace_cases(runs, case=record["case"])["history"][-1]
    assert latest["reason"] == "unknown_judgment"
    assert latest["failure"] is None
    assert latest["transition"] == "unscored"


def test_repeated_fabricated_task_is_not_a_fix() -> None:
    """两次相同的伪造身份也不能互证。"""
    runs = [_package(1, "failed", spoof=True), _package(2, "passed", spoof=True)]
    [record] = trace_cases(runs)["cases"]
    assert record["transition"] == "incomparable"
    assert not record["unresolved"]
    assert trace_cases(runs, case=record["case"])["history"][0]["failure"] is None
