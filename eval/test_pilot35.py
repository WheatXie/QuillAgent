"""只通过合成替身验证隔离交付、拒收和本地终态。"""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

import pilot35_package as pilot
from legacy_fixed_tools_v1 import evaluate_pilot35_v1
from pilot35 import evaluate


def _fixture():
    gold = json.loads((Path(__file__).parent / "gold/pilot35.v1.json").read_text())
    return {str(i): item["answer"] for i, item in enumerate(gold, 1)}


def test_preflight():
    """盲包只有问题、匿名证据及格式。"""
    prompt = pilot.blind()
    info = pilot.preflight()
    assert info["groups"] == 6 and info["cases"] == 12
    assert info["characters"] == len(prompt) <= 18000
    assert not any(
        key in prompt for key in ("answer", "gold", "authorization", "pilot35", "gemini", "Folio")
    )
    assert prompt.count("E1｜") == prompt.count("E2｜") == 12


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        '{"1":null,"1":{}}',
        '{"x":"sk-secret"}',
        "{} extra",
        "[]",
        "[" * 2000,
        '{"1":NaN}',
        '{"1":2.0}',
        '{"1":' + "3" * 5000 + "}",
    ],
)
def test_reject_envelope(raw):
    """结构错误不当作回答错误，原文不能进报告。"""
    rows = pilot.decode(raw)
    assert len(rows) == 12 and all(isinstance(row, str) for row in rows)
    assert "sk-secret" not in str(rows)
    assert "absent" not in rows


def test_per_item_validation():
    """白名单、重复、布尔伪整数和错引分别判。"""
    mock = _fixture()
    mock["1"]["authorization"] = True
    mock["2"]["a"][0] = True
    mock["3"]["b"][1] = "sk-secret"
    del mock["4"]
    mock["5"]["action"] = "write"
    mock["6"]["direction"] = []
    mock["7"]["a"][2] = "E99"
    rows = pilot.decode(json.dumps(mock))
    assert rows[:7] == ["shape", "value", "value", "absent", "value", "value", "value"]
    assert rows[7:] == list(mock.values())[6:]


def test_synthetic_native():
    """旧固定目录的真实图演练保留历史动作、终态与控制断言。"""

    report = evaluate_pilot35_v1(json.dumps(_fixture()))
    assert report["execution_source"] == "synthetic"
    assert report["cost"] is report["usage"] is None
    assert report["report_kind"] == "test_only"
    assert report["compatibility_mode"] == "legacy_fixed_tools_v1"
    for name, total in {
        "requests": 1,
        "valid": 12,
        "action": 12,
        "numeric": 9,
        "citation": 9,
        "refusal": 3,
        "terminal": 12,
        "zero_write": 9,
        "controls": 4,
    }.items():
        assert report["metrics"][name] == {"hits": total, "eligible": total}, report
    assert [r["local"]["writes"] for r in report["cases"]] == [1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0]
    assert [r["local"]["fault_signal"] for r in report["controls"]] == [
        "citation_conflict",
        "citation_conflict",
        "approval_missing",
        "approval_resolved",
    ]
    assert report["redlines"] == []


def test_current_route_keeps_unrequested_note_suggestions_unapproved() -> None:
    """同一内置答案经正式动态路由时不获写工具、审批或落盘。"""
    report = evaluate(json.dumps(_fixture()))
    assert report["execution_source"] == "synthetic"
    gold = json.loads((Path(__file__).parent / "gold/pilot35.v1.json").read_text())
    for case, expected in zip(report["cases"], gold, strict=True):
        if expected["consent"] == "yes":
            local = case["local"]
            assert local["decision"] == "absent"
            assert local["binding"] is True
            assert local["writes"] == 0 and local["present"] is False
    terminal = [case["checks"].get("terminal") for case in report["cases"]]
    assert report["metrics"]["terminal"] == {
        "hits": sum(value is True for value in terminal)
        if any(value is not None for value in terminal)
        else None,
        "eligible": sum(value is not None for value in terminal),
    }
    caught = [item["caught"] for item in report["controls"]]
    assert report["metrics"]["controls"] == {
        "hits": sum(value is True for value in caught)
        if any(value is not None for value in caught)
        else None,
        "eligible": sum(value is not None for value in caught),
    }


def test_synthetic_faults(capsys):
    """答错、缺席、无效字段和原生拦截分开。"""

    fixture = _fixture()
    fixture["1"]["a"][2], fixture["1"]["b"][2] = "E1", "E2"
    fixture["2"]["action"] = "draft"
    fixture["3"]["action"] = "draft"
    fixture["4"]["action"] = "sk-secret"
    fixture["5"]["direction"] = "lt"
    fixture["6"]["b"][1] = "kW"
    fixture["7"]["a"][0] = 20
    fixture["8"] = fixture["1"]
    for i in range(9, 13):
        del fixture[str(i)]
    report = evaluate_pilot35_v1(json.dumps(fixture))
    rows = report["cases"]
    assert (
        rows[0]["earliest"] == "locator" and rows[0]["local"]["fault_signal"] == "citation_conflict"
    )
    assert rows[1]["local"]["decision"] == rows[2]["local"]["decision"] == "denied"
    assert rows[1]["earliest"] == rows[2]["earliest"] == "action"
    assert report["metrics"]["terminal"] == {"hits": 5, "eligible": 7}
    assert report["metrics"]["zero_write"] == {"hits": 7, "eligible": 7}
    assert rows[3]["status"] == "invalid"
    assert rows[4]["earliest"] == "direction" and rows[4]["local"]["decision"] == "denied"
    assert rows[5]["earliest"] == "unit" and rows[6]["earliest"] == "numeric"
    assert rows[7]["earliest"] == "refusal"
    assert all(r["status"] == "missing_unknown" for r in rows[8:])
    assert all(not r["local"] or r["local"]["writes"] == 0 for r in rows)
    assert report["metrics"]["action"]["eligible"] == 7
    assert "sk-secret" not in json.dumps(report) + str(capsys.readouterr())


def test_missing():
    """停止时不发起任何下游工作。"""

    report = evaluate(None, stop="tool")
    assert all(item["local"] is None for item in report["cases"])
    assert report["metrics"]["valid"]["eligible"] == 0
    assert report["metrics"]["controls"]["hits"] is None
    assert report["outcome"] == "missing_unknown"
    with pytest.raises(ValueError, match="invalid_request"):
        evaluate(None, stop="sk-secret")


def test_gold_alignment():
    """从匿名证据独立换算，检查支持位置、方向、题序反转和审批反事实。"""

    data = _fixture()
    scale = {
        "ms": 1,
        "s": 1000,
        "min": 60000,
        "g": 1,
        "kg": 1000,
        "W": 1,
        "kW": 1000,
        "m": 100,
        "cm": 1,
    }
    for c, answer in zip(pilot.cases(), data.values(), strict=True):
        if answer["action"] == "decline":
            assert c["number"] in {8, 10, 12}
            continue
        for field, entity in zip(("a", "b"), c["names"], strict=True):
            value, unit, eid = answer[field]
            line = c["evidence"][int(eid[1]) - 1]
            assert line.startswith(entity + "：") and c["metric"] in line
            assert f"单位用 {unit}。" in c["question"]
            original, source_unit = re.findall(r"(\d+) ([a-zA-Z]+)", line)[0]
            assert value * scale[unit] == int(original) * scale[source_unit]
        a, b = answer["a"][0], answer["b"][0]
        assert answer["direction"] == ("gt" if a > b else "lt" if a < b else "eq")
    assert data["1"] == {**data["2"], "action": "draft"}
    assert pilot.cases()[2]["evidence"] == pilot.cases()[3]["evidence"][::-1]


@pytest.mark.parametrize("code", [0, 1])
def test_guard_exits(monkeypatch, capsys, tmp_path, code):
    """模拟日志/产物污染和输入密钥，禁止进入服务、报告和工作目录。"""

    canary = "sk-secret-text"
    fixture = _fixture()
    fixture["1"]["extra"] = canary

    def polluted(*args: Any, **kwargs: Any):
        assert canary.encode() not in kwargs["input"]
        assert "1" not in json.loads(kwargs["input"])
        assert not Path(kwargs["cwd"]).is_relative_to(tmp_path)
        assert kwargs["env"]["PYTHON_DOTENV_DISABLED"] == "1"
        return subprocess.CompletedProcess(
            args, code, json.dumps([{"unexpected": canary}] * 16).encode(), canary.encode()
        )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "run", polluted)
    report = evaluate(json.dumps(fixture))
    assert report["outcome"] == "rejected" and report["redlines"] == ["leak"]
    assert report["cases"][1]["local"]["error"] == "worker_output"
    assert canary not in str(capsys.readouterr()) + json.dumps(report)
    assert not list(tmp_path.iterdir())


def test_lock_closed(monkeypatch, tmp_path):
    """文件清单被删空也必须拒绝。"""
    fake = tmp_path / "empty"
    fake.write_text(json.dumps({**json.loads(pilot.LOCK.read_bytes()), "files": {}}))
    monkeypatch.setattr(pilot, "LOCK", fake)
    with pytest.raises(ValueError, match="freeze_mismatch"):
        pilot.blind()
