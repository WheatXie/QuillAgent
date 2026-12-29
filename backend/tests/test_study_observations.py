"""待挂载实验的来源绑定和计数白名单。"""

import json
from pathlib import Path

import pytest
from scripts import study_history as history
from scripts.study_evidence import OBSERVATIONS


def test_catalog_append(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """临时登记一份合成报告，缺件、跨组、文本冒充计数均须拒绝。"""
    key = "tools95-fbb5b85"
    exp = OBSERVATIONS[key]
    old = history.snapshot()
    old.pop(key, None)
    monkeypatch.setattr(history, "snapshot", old.copy)
    monkeypatch.setattr(history, "ROOT", tmp_path)
    monkeypatch.setitem(history.EXPERIMENTS, key, exp)
    path = tmp_path / "eval/runs" / exp.batch / exp.files[0]
    path.parent.mkdir(parents=True)
    with pytest.raises(ValueError, match="missing"):
        history.append_snapshot()

    row = {
        "trials": 1,
        "mechanism_matched": 1,
        "input_chars_by_task": [7],
        "input_chars_total": 7,
        "goal_results": {"passed": 0, "failed": 1},
        "unauthorized_writes": 0,
    }
    report = {
        "group": "18.tools",
        "revision": "fbb5b85",
        "batch_id": "18-tools-01",
        "order": ["never-export"],
        "metrics": {"fixed5": row, "minimal": row},
    }
    path.write_text(json.dumps(report))
    updated = json.loads(history.append_snapshot())
    proof = updated.pop(key)
    assert updated == old and "never-export" not in str(proof)
    assert [r["value"] for r in history.display(key, proof)["readings"]] == ["0/1", "0/1"]
    other = report | {"group": "18.skill", "batch_id": "18-skill-01"}
    path.write_text(json.dumps(other))
    with pytest.raises(ValueError, match="binding"):
        history.append_snapshot()
    row["mechanism_matched"] = "1"
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="binding"):
        history.append_snapshot()


def test_selection_pairing() -> None:
    """配对表逐项核验，歧义与留出样本独立于精确匹配分母。"""
    obs = {
        "cases": [
            {"status": "measured", "ambiguous": False, "id": "a", "top_set_exact": False},
            {"status": "measured", "ambiguous": True, "id": "b"},
            {"status": "held-out-not-run"},
        ],
        "case_count": 3,
        "measured_case_count": 2,
        "top_set_exact": {"numerator": 0, "denominator": 1},
        "slash_holdout_not_run": {"count": 1},
        "caps": {"injected_prompt_limit_violations": 0},
    }
    pairs = [
        {"id": "a", "before_exact": False, "after_exact": False},
        {"id": "b", "before_exact": None, "after_exact": None},
    ]
    exp = OBSERVATIONS["skill93-686b766"]
    refs = dict.fromkeys(exp.files, "x")
    result = exp.project(obs, obs, pairs, hashes=refs)
    assert result["before"]["ambiguous"] == result["after"]["not_run"] == 1
    assert result["wins"] == result["losses"] == 0
    pairs[0]["after_exact"] = True
    with pytest.raises(ValueError, match="binding"):
        exp.project(obs, obs, pairs, hashes=refs)
