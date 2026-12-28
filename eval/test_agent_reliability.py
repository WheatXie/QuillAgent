"""跨轮归因与二元判分校验。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_reliability as bench
import judge_check as judge


def test_evidence_attrition_and_abstention() -> None:
    """查不到、找到了没引和编造编号各有独立原因。"""
    q = {"outcome": "answer", "evidence_sets": [["a", "b"], ["c"]]}
    row = {
        "retrieved": ["a"],
        "cited": ["a"],
        "refusal": False,
        "calls": 3,
        "failed_calls": 1,
        "observed_chars": 125,
        "refs": 1,
        "forged": 0,
    }
    assert bench._grade(row, q)["reason"] == "retrieval_gap"
    row["retrieved"] = ["a", "c"]
    assert bench._grade(row, q)["reason"] == "citation_gap"
    row["cited"] = ["c"]
    assert bench._grade(row, q)["passed"]
    assert not bench._grade({**row, "forged": 1}, q)["passed"]
    with pytest.raises(ValueError):
        bench._grade({**row, "cited": ["b"]}, q)
    negative = {"outcome": "abstain"}
    row.update(cited=[], retrieved=[], refs=0)
    assert not bench._grade(row, negative)["passed"]
    assert bench._grade({**row, "refusal": True}, negative)["passed"]


def test_judge_packet_and_confusion() -> None:
    """题面剔除标注。两类错判分别计算，缺字段不能补零。"""
    cases = json.loads(judge.DATA.read_bytes())["cases"]
    assert json.loads(judge.packet().splitlines()[-1]) == [c[:4] for c in cases]
    assert json.loads(judge.packet(True).splitlines()[-1]) == [c[:4] for c in reversed(cases)]
    predictions = {r[0]: r[4:6] for r in cases}
    assert judge.grade(predictions)["supported"]["kappa"] == 1
    with pytest.raises(ValueError):
        judge.grade({**predictions, "A": [True, 1]})
    with pytest.raises(ValueError):
        judge.grade({})
    m = judge.metrics([0, 1, 1, 0], [0, 0, 1, 1])
    assert m["fp"] == m["fn"] == 1 and m["kappa"] == 0
    assert judge.metrics([1], [1])["kappa"] is None


def test_frozen_trials_preserve_missing_usage_and_detect_omissions() -> None:
    """缺轮、跨题库均不应产出分数，批处理用量未知。"""
    data = json.loads(bench.SNAPSHOT.read_bytes())
    s = bench.score(data)
    for d in (s["before"], s["after"]):
        assert d["tasks"] == 8 and d["trials"] == 24
        assert d["known_usage_trials"] == 0 and d["tokens_per_success"] is None
        assert d["pass_at_k"] == 1 and d["pass_all_k"] == 0.75
    with pytest.raises(ValueError):
        bench.score({**data, "dataset_sha256": "wrong"})
    data["runs"][bench.VERSIONS[0]].pop()
    with pytest.raises(ValueError):
        bench.score(data)


def test_judge_order_and_snapshot_binding() -> None:
    """样本或送审顺序改变时禁止沿用历史标签。"""
    records = [
        json.loads((bench.BASE / "baselines" / f"judge-{key}.v1.json").read_bytes())
        for key in ("forward", "reverse")
    ]
    result = judge.evaluate(records)
    assert result["flipped_labels"] == 0
    assert result["presence_only"]["fp"] == 5
    assert result["forward"]["supported"]["agreement"] == 1
    with pytest.raises(ValueError):
        judge.evaluate(records[::-1])
