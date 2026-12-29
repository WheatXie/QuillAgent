"""只用自造计划和替身评审，经过真实批次复核和台账校验。"""

import json
from pathlib import Path
from typing import Any

import pytest
from eval import case_ledger as ledger
from eval import runtime36_runner as runner
from eval.runtime36_ledger import build_ledgers

_FAILURES = {("one", "a"): "context", ("two", "a"): ("other", ["tool", "approval"])}
_STATUS = [
    "failed",
    "passed",
    "abstained_wrong",
    "abstained_correct",
    "skipped",
    "missing_unknown",
    "adapter_error",
    "not_run",
]


@pytest.fixture
def sample(tmp_path, monkeypatch):
    """最后一题两臂均没有投影，负控属性仍取自注册。"""
    cases = [
        {"case_key": k, "negative_control": k == "four"} for k in ("one", "two", "three", "four")
    ]
    group = {"group_key": "test", "cases": cases, "arms": ["a", "b"], "pairs": []}
    data = {"groups": [group]}
    contract = runner.Runtime36Contract(data, data, "1" * 64, "2" * 64)
    monkeypatch.setattr(runner, "load_contract", lambda: contract)
    monkeypatch.setattr(runner, "review_observation", lambda _, p: {"status": p["reviewed"]})
    monkeypatch.setattr(runner, "_load_adapter_file", lambda _: pytest.fail("adapter executed"))

    def write(name="demo", layer="synthetic", adapter=Path(__file__)):
        folder = tmp_path / name
        folder.mkdir()
        products = [Path(__file__).resolve()]
        fp = {
            "protocol_sha256": contract.registration_sha256,
            "dataset_sha256": contract.dataset_sha256,
            "adapter_sha256": runner._file_sha256(adapter),
            "product_sha256": runner._product_fingerprint(products),
        }
        keys = [c["case_key"] for c in cases]
        order = [{"case_key": k, "arm": a} for k in keys for a in group["arms"]]
        observations = []
        for identity, status in zip(order, _STATUS, strict=True):
            state = status if status in ("adapter_error", "not_run") else "projected"
            projection = identity | {
                "execution_source": layer,
                "status": "passed",
                "reviewed": status,
                "evidence_sha256": runner._json_sha256(identity),
                "usage": {"latency_ms": 7, "cost_usd": None, "output_tokens": 0},
            }
            observations.append(
                identity
                | {
                    "attempt_state": state,
                    "error_code": "interrupted" if state == "adapter_error" else None,
                    "projection": projection if state == "projected" else None,
                }
            )
        artifact = runner._make_artifact(
            contract, name, "test", layer, "interrupted", fp, order, observations, [], keys
        )
        runner._write_artifact(folder, artifact)
        return folder, adapter, products, layer

    return write


def test_reviewed_cells_and_gaps(sample):
    """按复算状态归因，未知成本不补零，失败逐项绑定。"""
    args = sample()
    path = args[0] / "batch.json"
    before = path.read_bytes()
    reports = build_ledgers(*args, revision="r1", failures=_FAILURES)
    assert before == path.read_bytes()
    assert reports.keys() == {"a", "b"}
    for report in reports.values():
        ledger.validate_ledger(report)
        assert report["total_trials"] == 4 and report["rows"][-1]["negative_control"]
        assert all(r["tokens"] is r["cost_usd"] is None for r in report["rows"])
        assert [r["latency_ms"] for r in report["rows"]] == [7, 7, None, None]
    a, b = reports["a"], reports["b"]
    assert a["run"]["run_id"] != b["run"]["run_id"]
    assert [r["status"] for r in a["rows"]] == [
        "failed",
        "abstained_wrong",
        "skipped",
        "missing_unknown",
    ]
    assert [r["status"] for r in b["rows"]] == [
        "passed",
        "abstained_correct",
        "missing_unknown",
        "not_run",
    ]
    assert (
        a["rows"][0]["failure"]["evidence_sha256"]
        == json.loads(before)["observations"][0]["projection"]["evidence_sha256"]
    )
    assert a["rows"][1]["failure"]["category"] == "UNKNOWN_PENDING"


@pytest.mark.parametrize(
    "change",
    [
        {},
        {("one", "a"): "numeric"},
        _FAILURES | {("one", "b"): "tool"},
        _FAILURES | {("four", "b"): "tool"},
        _FAILURES | {("absent", "a"): "tool"},
        _FAILURES | {("one", "a"): "other"},
        _FAILURES | {("one", "a"): "unknown"},
    ],
)
def test_attribution_must_match_failure_set(sample, change):
    """多、漏、未知阶段与未列待查项的 other 均拒绝。"""
    with pytest.raises(ValueError):
        build_ledgers(*sample(), revision="r1", failures=change)


def test_comparison_and_tamper(sample):
    """同口径可复测，变更适配器或证据来源不可比较，篡改先被 runner 拒绝。"""
    args = sample()
    a = build_ledgers(*args, revision="r1", failures=_FAILURES)["a"]
    b = build_ledgers(*sample("again"), revision="r2", failures=_FAILURES)["a"]
    assert len(ledger.pair_ledgers(a, b)["persistent_failure"]) == 2
    for other in (
        sample("local", "local_execution"),
        sample("changed", adapter=Path(runner.__file__)),
    ):
        c = build_ledgers(*other, revision="r2", failures=_FAILURES)["a"]
        with pytest.raises(ValueError, match="incomparable"):
            ledger.pair_ledgers(a, c)
    path = args[0] / "batch.json"
    data = json.loads(path.read_bytes())
    data["counts"]["planned_trial_count"] += 1
    path.write_text(json.dumps(data))
    with pytest.raises(runner.Runtime36RunnerError, match="batch_hash_mismatch"):
        build_ledgers(*args, revision="r1", failures={})


def test_changed_batch_is_rejected(sample, monkeypatch):
    """复算后被换掉的批次不能给原复算结果提供来源。"""
    args = sample()
    verify = runner.verify_batch
    path = args[0] / "batch.json"

    def replace(*params: Any):
        result = verify(*params)
        path.write_bytes(b"{}")
        return result

    monkeypatch.setattr(runner, "verify_batch", replace)
    with pytest.raises(ValueError, match="batch changed"):
        build_ledgers(*args, revision="r1", failures=_FAILURES)
