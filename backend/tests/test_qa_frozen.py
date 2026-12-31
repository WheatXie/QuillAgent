"""只复核四套冻结归档，报告由原始离线 CLI 在内存中传递。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "eval")]
from eval.case_ledger import pair_ledgers  # noqa: E402

from qa_lib.case_registry import project_cases  # noqa: E402
from qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from qa_lib.control_evidence import _check, _frozen_refusal  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def _report(suite: str) -> bytes:
    spec = EVAL_BY_ID[suite]
    return subprocess.check_output(
        [sys.executable, "-B", spec.script, *spec.args],
        cwd=ROOT,
        env={"PATH": os.defpath, "PYTHON_DOTENV_DISABLED": "1"},
    )


def _groups(suite: str) -> dict[str, Any]:
    detail = project_cases(suite, _report(suite))
    assert detail["reason"] is None
    groups = detail["groups"]
    assert all(g["ledger"]["run"]["source"] == "frozen_replay" for g in groups)
    return {g["ledger"]["run"]["variant"]: g for g in groups}


def test_q11_keeps_attempts_and_pending_cause() -> None:
    """q11 的三次尝试保留原顺序与定位失败的待核项。"""
    groups = _groups("agent-reliability")
    assert len(groups) == 2
    for version, passed, failed in (("c4ae3db", 22, [3]), ("208dbaa", 21, [1, 3])):
        group = groups[f"reliability.{version}"]
        run = group["ledger"]["run"]
        assert run["scope"] == "eight-by-three"
        assert run["version"] == version
        assert run["comparability_key"] == "locator-or-abstain.v1"
        assert group["grading_source"] == "local_execution"
        s = group["summary"]
        assert s["unique_cases"] == 8 and s["eligible"] == s["total_trials"] == 24
        assert group["controls"] == {"q22": "no_evidence", "q23": "no_evidence"}
        assert s["regular"]["eligible"] == 18 and s["regular"]["passed"] == passed - 6
        assert s["negative_controls"] == {"total": 6, "eligible": 6, "passed": 6, "failed": 0}
        assert s["counts"]["abstained_correct"] == 6
        assert s["categories"] == {"UNKNOWN_PENDING": 24 - passed}
        trials = [r for r in group["ledger"]["rows"] if r["task_id"] == "q11"]
        assert sorted(r["attempt"] for r in trials if r["status"] == "failed") == failed
        for row in trials:
            if "failure" in row:
                assert row["failure"]["earliest_stage"] == "locator"
                assert row["failure"]["unknown_items"] == ["retrieval", "parse", "grading"]


def test_reject_changed_or_absent_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    """缺件和只有字节不一致都不能凭汇总补出明细。"""
    suite = "agent-reliability"
    report = _report(suite)
    read = Path.read_bytes
    target = ROOT / "eval/baselines/agent-reliability.v1.json"

    def changed(path: Path) -> bytes:
        if path == target:
            return read(path) + b" "
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", changed)
    detail = project_cases(suite, report)
    assert not detail["groups"] and detail["reason"] == "fingerprint_mismatch"

    def missing(path: Path) -> bytes:
        if path == target:
            raise FileNotFoundError
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", missing)
    detail = project_cases(suite, report)
    assert not detail["groups"] and detail["reason"] == "missing_resource"


def test_frozen_refusal_controls_recompute_from_bound_signals() -> None:
    """拒答只按锁定的原判据读取冻结观测，缺项不推断。"""
    for suite, expected in (("agent-reliability", 12), ("industry", 16)):
        findings = []
        for group in _groups(suite).values():
            observations = {o["trial_id"]: o for o in group["observations"]}
            for row in group["ledger"]["rows"]:
                if not row["negative_control"]:
                    continue
                obs = observations[row["trial_id"]]
                findings.append(_check(suite, group, row, obs, {}))
        assert len(findings) == expected
        assert all(evidence == "frozen_refusal" for evidence, _ in findings)
        assert all(finding in {"satisfied", "failed"} for _, finding in findings)

    group = _groups("agent-reliability")["reliability.c4ae3db"]
    row = next(r for r in group["ledger"]["rows"] if r["task_id"] == "q22")
    obs = next(o for o in group["observations"] if o["trial_id"] == row["trial_id"])
    assert _frozen_refusal("agent-reliability", row, {}) == ("frozen_refusal", "unverified")
    assert _frozen_refusal("agent-reliability", row, {"forged": 1, "refs": 0, "refusal": 1}) == (
        "frozen_refusal",
        "contradiction",
    )
    group["ledger"]["run"]["source"] = "synthetic"
    assert _check("agent-reliability", group, row, obs, {}) == ("frozen_refusal", "unverified")


def test_forged_judgment_and_boolean_counts_are_rejected() -> None:
    """报告的判据、归因或计数无法用自由字段或同值布尔替换。"""
    suite = "agent-reliability"
    raw = _report(suite)
    for change in ("judgment", "boolean", "extra"):
        report = json.loads(raw)
        if change == "judgment":
            report["before"]["by_task"]["q11"][2] = "pass"
        elif change == "boolean":
            assert report["before"]["forged"] == 0
            report["before"]["forged"] = False
        else:
            report["failure"] = {"earliest_stage": "retrieval", "secret": "sk-test"}
        detail = project_cases(suite, json.dumps(report).encode())
        assert not detail["groups"] and detail["reason"] == "invalid_report"
        assert "sk-test" not in str(detail)


def test_h47_preserves_crop_protocol_and_split() -> None:
    """原窗、原协议两种裁剪及追加两种裁剪可单独对照。"""
    groups = _groups("rag-transfer")
    assert len(groups) == 38
    for name, group in groups.items():
        n = 16 if name.startswith("D16.") else 32
        s = group["summary"]
        assert s["unique_cases"] == s["total_trials"] == s["eligible"] == n
        assert group["grading_source"] == "local_execution"
    for strategy, passed in {
        "full": 9,
        "prefix": 1,
        "query": 1,
        "center": 6,
        "semantic": 7,
    }.items():
        ledger = groups["H32.convex." + strategy]["ledger"]
        assert ledger["counts"]["passed"] == passed
        row = next(r for r in ledger["rows"] if r["task_id"] == "H47")
        if strategy in {"full", "center"}:
            assert row["status"] == "passed"
        else:
            assert row["status"] == "failed" and row["failure"]["category"] == "CROP"
    prefix = groups["H32.convex.prefix"]["ledger"]
    for name in ("H32.convex.full", "H32.convex.center", "D16.convex.query"):
        with pytest.raises(ValueError, match="incomparable"):
            pair_ledgers(prefix, groups[name]["ledger"])
    pair_ledgers(prefix, groups["H32.convex.query"]["ledger"])


def test_industry_disputes_stay_failed_and_rewrites_stay_paired() -> None:
    """两个争议判分不改为缺测，原题全集、配对子集、改写分母互不替代。"""
    groups = _groups("industry")
    assert len(groups) == 13
    strict = groups["industry.strict"]
    assert strict["grading_source"] == "frozen_replay"
    summary = strict["summary"]
    assert summary["eligible"] == 128
    assert strict["controls"] == {
        f"N{i:03d}{s}": "no_evidence" for i in range(1, 86, 12) for s in ("a", "b")
    }
    assert summary["regular"]["eligible"] == 112
    assert summary["negative_controls"] == {"total": 16, "eligible": 16, "passed": 16, "failed": 0}
    assert summary["counts"]["abstained_correct"] == 16
    assert summary["counts"]["passed"] == 108 and summary["counts"]["failed"] == 4
    assert summary["categories"] == {"UNKNOWN_PENDING": 2, "CITATION": 2}
    assert {
        r["task_id"] for r in strict["ledger"]["rows"] if r.get("failure", {}).get("unknown_items")
    } == {"Q022", "X013b"}
    for mode in ("bm25", "vector", "rrf", "rrf_rerank"):
        for label, n in (("original", 112), ("paired", 32), ("rewrite", 32)):
            group = groups[f"industry.{label}.{mode}"]
            assert group["grading_source"] == "local_execution"
            assert group["controls"] == {}
            assert group["summary"]["eligible"] == n
            passed = {"original": 106, "paired": 32, "rewrite": 0}[label] if mode == "bm25" else n
            assert group["summary"]["counts"]["passed"] == passed


def test_scifact_selection_and_confirmation_have_distinct_evidence() -> None:
    """选型九权重与确认五系统分开，二元诊断不能替代主指标。"""
    groups = _groups("rag-scifact")
    assert len(groups) == 14
    for i, passed in enumerate([647, 658, 669, 676, 677, 669, 655, 644, 626], 1):
        group = groups[f"scifact.selection.bm25_0.{i}"]
        assert group["summary"]["eligible"] == 809
        assert group["summary"]["counts"]["passed"] == passed
        assert group["ledger"]["run"]["scope"] == "selection"
    for name, passed in {
        "bm25": 227,
        "dense": 238,
        "equal_rrf": 243,
        "rrf": 238,
        "convex": 248,
    }.items():
        group = groups[f"scifact.{name}"]
        assert group["summary"]["eligible"] == 300
        assert group["summary"]["counts"]["passed"] == passed
        assert group["ledger"]["run"]["scope"] == "confirmation"
        assert group["ledger"]["run"]["comparability_key"] == "complete.at10"
    for name, expected in (("scifact.selection.bm25_0.5", 0.728348), ("scifact.convex", 0.714147)):
        obs = groups[name]["observations"]
        assert sum(o["measurements"]["ndcg_at_10"] for o in obs) / len(obs) == pytest.approx(
            expected, abs=0.000001
        )


@pytest.mark.parametrize("reason", ["fingerprint_mismatch", "missing_resource"])
def test_unavailable_parent_snapshot_keeps_only_original_metrics(
    reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """脚本复算后父进程看到归档损坏或丢失时，保留原指标且无模拟行。"""
    suite = "industry"
    target = ROOT / "eval/baselines/industry.v1.json"
    read = Path.read_bytes

    def unavailable(path: Path) -> bytes:
        if path != target:
            return read(path)
        if reason == "missing_resource":
            raise FileNotFoundError
        return b'{"question":"sk-fake-frozen","cases":[]}'

    monkeypatch.setattr(Path, "read_bytes", unavailable)
    code, result = execute_plan(build_plan(SelectionRequest(evals=(suite,))), out_root=tmp_path)
    (step,) = result["steps"]
    assert code == 0 and step["metrics"]
    assert not result["coverage"][suite]["per_case_available"]
    index = step["case_summary"]
    assert index["reason"] == reason and index["groups"] == []
    detail = json.loads((Path(result["report_dir"]) / index["path"]).read_bytes())
    assert detail["reason"] == reason and detail["groups"] == []
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"sk-fake-frozen" not in path.read_bytes()
