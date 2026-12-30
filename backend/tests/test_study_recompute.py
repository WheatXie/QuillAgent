"""用合成页面验证离线复算，测试不依赖旧稿或本地评测记录。"""

import json
from pathlib import Path

import pytest
from scripts import study_archive as archive
from scripts import study_recompute as core
from scripts import study_recompute_rag as rag
from scripts import study_recompute_studio as studio


def test_snapshot_and_output_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """自洽但陌生的输入、向备份写入、覆盖均拒绝。"""
    with pytest.raises(ValueError, match="snapshot"):
        core._verify(dict.fromkeys(archive.PAGES, "synthetic"))
    root = tmp_path / "backup"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(core, "build", lambda _: {"count": 1})
    with pytest.raises(ValueError, match="private"):
        core.write(root, root / "copy")
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    output = private / "snapshot"
    core.write(root, output)
    assert output.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        core.write(root, output)
    assert json.loads(output.read_bytes()) == {"count": 1}


def test_binary_agreement_and_displayed_deltas() -> None:
    """二元一致率须扣除偶然一致概率。小数差保留表内精度。"""
    tables = [
        {"cells": [[None, "0.1", "0.2"], [None, "0.35", "0.72"]]},
        {"cells": [[None, "0.100", "0.430"], [None, "0.090", "0.570"]]},
        {"cells": [[], [None, "5/10", "5/10", "8/10", "0.6000"]]},
    ]
    assert rag.derive(tables) == {
        "bestColumn": 2,
        "weight": "0.2",
        "score": "0.72",
        "lastMinusPrevious": ["-0.010", "0.140"],
        "kappa": ["0.6000"],
    }
    tables[-1]["cells"][1][-1] = "0.8000"
    with pytest.raises(ValueError, match="agreement"):
        rag.derive(tables)


@pytest.mark.parametrize(
    "inputs",
    [["2/2", "2/2", "2/2"], ["1/2", "1/2", "1/2"], ["2/3", "1/4", "1/3"], ["7/3", "1/3", "1/3"]],
)
def test_undefined_or_impossible_agreement(inputs: list[str]) -> None:
    """拒绝无定义或不可能的边际组合。"""
    with pytest.raises(ValueError):
        rag.kappa(inputs)


def test_chart_joins_use_the_same_split() -> None:
    """分组内按两个方法交替，裁切末组回指检索表，任何漂移均中止。"""
    tables = [
        {"cells": [[str(t * 100 + r * 10 + c) for c in range(5)] for r in range(9)]}
        for t in range(8)
    ]
    panels = [{"tables": [7], "meters": list(range(10))}]
    meters = [{"numerator": v} for v in (712, 752, 722, 762, 732, 772, 742, 782, 433, 453)]
    rag._bind_meters(tables, panels, meters)
    assert meters[-1]["cell"] == [4, 5, 3]
    meters[-1]["numerator"] = 253
    with pytest.raises(ValueError, match="chart source"):
        rag._bind_meters(tables, panels, meters)


def test_anonymous_filter_and_link_types() -> None:
    """显式链接与提及分开，拒绝悬空引用。不向契约传递任意正文。"""
    html = (
        '<details id="Q001" data-domain="energy" data-kind="fact" class="fail">'
        '<a href="#P003">private</a>P004</details>'
    )
    node = archive._parse("links", html).children[0]
    row = core._item(node, {"P003", "P004"})
    assert row["refs"] == ["P003"] and row["mentions"] == ["P004"]
    assert "private" not in json.dumps(row)
    data = {"items": [row]}
    assert core.filter_ids(data, domain="energy", kind="fact", result="fail", text=" p003 ") == [
        "Q001"
    ]
    assert not core.filter_ids(data, result="pass")
    assert not core.filter_ids(data, text="private")
    with pytest.raises(ValueError, match="reference"):
        core._item(node, {"P003"})
    with pytest.raises(ValueError, match="filter"):
        core.filter_ids(data, result="invalid")


def test_studio_numeric_projection_and_rejections() -> None:
    """只读取 JSON 数字，忽略额外内容，拒绝表达式和非法计数。"""
    example = {
        "exact_sets": 4,
        "matched": 2,
        "selected": 5,
        "false_alarms": 1,
        "expected": 33,
        "negative": 15,
        "ignored": "private",
    }
    data = {"count": 40, "blind": dict.fromkeys(studio.MEMORY, example)}
    parsed = studio._evidence("const evidence = " + json.dumps(data) + "; ignored();")
    result = studio._memory(parsed)
    assert len(result["rows"]) == 8
    assert result["rows"][0] == ["previous", 4, 2, 3, 1]
    assert result["states"]["noise"]["max"] == 15
    assert "private" not in json.dumps(result)
    with pytest.raises(ValueError):
        studio._evidence('const evidence = {"x": compute()};')
    with pytest.raises(ValueError):
        studio._evidence("const evidence = {} + payload;")
    for value in (True, "2", -1, 0, 1):
        example["selected"] = value
        with pytest.raises(ValueError):
            studio._memory(data)


def test_budget_comparison_is_holdout_only() -> None:
    """变动预算时，对比条与四行排名取同一留出集。"""
    score = {
        "answers": 8,
        "tool_complete": 3,
        "complete": 4,
        "mrr": 0.1234,
        "ndcg@3": 0.45,
        "ndcg@10": 0.49,
        "tokens": 1200.5,
    }
    states = {
        "holdout/1500/current": score,
        "holdout/1500/prefix": dict(score, tool_complete=2),
        "dev/1500/current": {},
    }
    result = studio._budget(dict.fromkeys(studio.RANK, states), "1500")
    assert result["bars"] == {"values": {"prefix": 2, "current": 3}, "max": 8, "unit": "count"}
    assert len(result["rows"]) == 4
    assert result["rows"][0] == ["bm25", 4, 3, 0.1234, 0.45, 0.49]
    score["mrr"] = float("nan")
    with pytest.raises(ValueError):
        studio._budget(dict.fromkeys(studio.RANK, states), "1500")
