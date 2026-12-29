"""离线演进索引的边界及脱敏聚合锚点。"""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from scripts import study_history as history


def _node(key: str = "a", **changes: Any) -> dict[str, Any]:
    return {
        "id": key,
        "date": "2026-12-29",
        "topic": "evaluation",
        "parents": [],
        "evidence": "h47-convex",
        "problem": "v3",
        "options": ["甲", "乙"],
        "decision": "甲",
        "reason": "因",
        "verification": "核",
        "failure": "负",
        "retest": None,
        "conclusion": "界",
    } | changes


def test_graph_and_safe_json() -> None:
    """异源前驱可汇合，不跨源合计或将待测判作成功。"""
    nodes = [
        _node(problem="H47 </script> & \u2028"),
        _node("b", evidence="qa-controls-43b64e1"),
        _node("c", evidence="long-evidence09-85ed39d", parents=["a", "b"]),
        _node(
            "d",
            topic="memory",
            evidence=None,
            parents=["c"],
            verification=None,
            failure=None,
            conclusion=None,
        ),
    ]
    out = history.build(nodes)
    assert not any(ch in out for ch in "<>&\u2028")
    data = json.loads(out)
    assert data["nodes"][0]["problem"] == nodes[0]["problem"]
    assert data["nodes"][-1]["status"] == "not_run"
    proof = data["evidence"]
    assert proof["qa-controls-43b64e1"]["result"]["by_finding"]["failed"] == 292
    scores = proof["long-evidence09-85ed39d"]["result"]["full_corpus"]
    assert scores["rrf_03_07"]["complete_spans"] == 1
    assert scores["bm25"]["complete_spans"] == 2
    assert scores["bm25"]["eligible_cases"] == 20


@pytest.mark.parametrize(
    "changes",
    [
        {"parents": ["b"]},
        {"parents": ["x"]},
        {"id": "a"},
        {"date": "2026-12-28", "parents": ["a"]},
        {"evidence": "gone"},
        {"evidence": ["h47-convex", "qa-controls-43b64e1"]},
        {"evidence": None},
        {"evidence": None, "verification": None, "failure": None, "conclusion": "成功"},
        {"topic": "memory"},
        {"topic": "frontend"},
        {"problem": "前端布局"},
        {"problem": "UI 动效"},
        {"reason": "原文：私有内容"},
        {"reason": "负控失败 292"},
        {
            "evidence": None,
            "verification": None,
            "failure": None,
            "conclusion": None,
            "reason": "已证实有效",
        },
        {"evidence": "qa-controls-43b64e1", "verification": "H47"},
        {"status": "passed"},
        {"reason": "命中 2/20"},
        {"reason": "提升 10％"},
        {"reason": "共 1035 题"},
        {"answer": "raw"},
        {"problem": "/Users/example/private"},
        {"id": "../../escape"},
    ],
)
def test_reject(changes: dict[str, Any]) -> None:
    """拒绝断链、倒序、混绑、越界字段及手写成绩。"""
    with pytest.raises(ValueError):
        history.build([_node(), _node("b", **changes)])


def test_frozen() -> None:
    """用 Git 归档核对半开区间，不读题文。"""
    proof = history.snapshot()["h47-convex"]
    history.verify("h47-convex", proof)
    assert proof["result"]["target"] == ["P011:7", 3157, 3289]
    assert proof["result"]["windows"] == {
        "full": [2720, 3620],
        "prefix": [2720, 3170],
        "query": [2757, 3207],
        "semantic": [3170, 3620],
        "center": [2945, 3395],
    }
    proof["result"]["windows"]["query"][0] += 1
    with pytest.raises(ValueError):
        history.verify("h47-convex", proof)


def test_missing_and_tampered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """快照改绑、缺件与链接越界均关闭。"""
    proof = history.snapshot()["h47-convex"]
    monkeypatch.setattr(history, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="missing"):
        history.verify("h47-convex", proof)
    (tmp_path / "eval").symlink_to(Path(__file__).resolve().parents[2] / "eval")
    with pytest.raises(ValueError, match="path"):
        history.verify("h47-convex", proof)
    path = tmp_path / "changed.json"
    path.write_text("{}")
    monkeypatch.setattr(history, "SNAPSHOT", path)
    with pytest.raises(ValueError, match="snapshot"):
        history.build([_node()])


def test_source_path() -> None:
    """不接收调用方注入的路径或替换后的报告。"""
    proof = history.snapshot()["h47-convex"]
    proof["refs"] = {"eval/baselines/not-registered.json": "0" * 64}
    with pytest.raises(ValueError, match="refs"):
        history.verify("h47-convex", proof)


def test_archived() -> None:
    """复盘允许写失败与复测，不附成绩，不推导候选资格。"""
    node = _node(evidence="archive-26", retest="复核", conclusion="未通过准入")
    output = json.loads(history.build([node]))
    assert output["nodes"][0]["status"] == "archived"
    assert output["nodes"][0]["retest"] == "复核"
    assert output["evidence"]["archive-26"]["result"] is None
    for text in ("候选已准入", "通过率 90%", "成功 2 次"):
        with pytest.raises(ValueError):
            history.build([node | {"conclusion": text}])


def test_archive_identity(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """离线复盘只核原字节，引用内容不会进入导出。"""
    records = history.snapshot()
    proof = records["archive-26"]
    name = next(iter(proof["refs"]))
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b"archived-only-marker")
    proof["refs"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(history, "ROOT", tmp_path)
    monkeypatch.setattr(history, "snapshot", lambda: records)
    history.verify("archive-26", proof)
    assert "archived-only-marker" not in history.build([_node(evidence="archive-26")])
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        history.verify("archive-26", proof)
