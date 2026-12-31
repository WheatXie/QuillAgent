"""离线演进索引的边界及脱敏聚合锚点。"""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from scripts import study_history as history
from scripts import study_luna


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
        {"verification": "得分从 614→716"},
        {"reason": "泄漏 16 组"},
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


def test_luna_projection_is_allowlisted_and_preserves_missing() -> None:
    """学习评测读数只投影登记字段和来源摘要，缺值不补零。"""
    spec = {
        "node": "helium-one",
        "label": "合成练习观察",
        "scope": "只描述本次离线练习。",
        "fields": ("planned", "completed", "passed"),
        "relations": (("passed", "<=", "completed"), ("completed", "<=", "planned")),
        "readings": [
            {"label": "完成 / 计划", "fields": ["completed", "planned"], "note": "按次计"},
            {"label": "通过", "fields": ["passed"], "note": "题"},
        ],
        "series": [{"label": "通过题数", "field": "passed", "unit": "题"}],
    }
    report = {
        "schema": "luna-study.v1",
        "id": "helium-one",
        "sources": {"eval": "a" * 64},
        "values": {"planned": 3, "completed": None, "passed": None},
    }
    projected = study_luna.project(spec, report)
    assert projected == {"sources": {"eval": "a" * 64}, "values": report["values"]}
    view = study_luna.render(spec, projected)
    assert view["readings"] == [
        {"label": "完成 / 计划", "value": "未测", "note": "按次计"},
        {"label": "通过", "value": "未测", "note": "题"},
    ]
    assert view["series"] == []
    filled = study_luna.render(
        spec, {"sources": {}, "values": {"planned": 3, "completed": 2, "passed": 1}}
    )
    assert filled["readings"][0]["value"] == "2 / 3"
    assert filled["series"] == [{"label": "通过题数", "value": 1, "unit": "题"}]
    budget_spec = {
        **spec,
        "fields": ("passed", "budget_denominator"),
        "relations": (),
        "readings": [
            {
                "label": "开发题",
                "fields": ["passed"],
                "note": "找齐题数",
                "budget_tokens": 1500,
                "denominator": "budget_denominator",
            }
        ],
        "series": [],
    }
    budget_report = report | {"values": {"passed": 1, "budget_denominator": None}}
    budget_view = study_luna.render(budget_spec, study_luna.project(budget_spec, budget_report))
    assert budget_view["readings"][0] == {
        "label": "开发题 · 1500 token",
        "value": "1",
        "note": "预算 1500 token。分母未测。找齐题数",
    }
    for bad in (
        report | {"values": report["values"] | {"extra": 1}},
        report | {"values": {"planned": True, "completed": 1, "passed": 1}},
        report | {"values": {"planned": 3, "completed": -1, "passed": 0}},
        report | {"values": {"planned": 2, "completed": 1, "passed": 2}},
        report | {"sources": {"../../private": "a" * 64}},
    ):
        with pytest.raises(ValueError):
            study_luna.project(spec, bad)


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


def test_registered_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """断开所有原件，完整恢复读数；未知分母、费用和未执行均不填零。"""
    monkeypatch.setattr(history, "ROOT", tmp_path)
    data = json.loads(history.build_registered())
    history.validate(data)
    assert len(data["nodes"]) >= 11
    assert data["display"].keys() == history.snapshot().keys() == data["evidence"].keys()
    for key, view in data["display"].items():
        assert view["label"] and view["scope"]
        assert all(row["label"] and row["value"] and row["note"] for row in view["readings"])
        assert all(row["label"] and row["unit"] and row["value"] >= 0 for row in view["series"])
        if key.startswith("archive-"):
            assert view["series"] == view["readings"] == []
    assert next(n for n in data["nodes"] if n["id"] == "memory-learning")["status"] == "not_run"
    pilot = data["evidence"]["pilot35-a94cdb3"]["result"]
    assert pilot["cost"] is pilot["usage"] is None
    assert pilot["unique_cases"] == pilot["trials"] == 12
    assert pilot["metrics"]["controls"] == {"hits": 4, "eligible": 4}
    assert pilot["attempt"] == 1 and pilot["retries"] == 0
    assert not any(
        k in json.dumps(pilot) for k in ("suggestion", "note_sha256", "prompt", '"cases"')
    )


def test_paired_denominators() -> None:
    """保留两臂退步、合成检查的分母与历史包独立结论。"""
    data = json.loads(history.build_registered())
    evidence = data["evidence"]
    parent = evidence["parent64-1c8b21e"]["result"]
    assert parent["trials_paired"] == 2593
    assert parent["eligible"] == 2027
    assert parent["paired"] == {"losses_1800": 114, "ties": 1697, "wins_1800": 216}
    assert parent["eligible_transitions"]["strict->window"] == 109
    assert parent["diagnostic_group_delta"]["negative"] == 25
    assert [r["value"] for r in data["display"]["parent64-1c8b21e"]["series"]] == [614, 716]
    route = evidence["route-privacy-df19645"]["result"]
    assert [route[k]["leak_sse"] for k in ("before", "after")] == [16, 0]
    assert all(route[k]["public"] == route[k]["cases"] == 24 for k in ("before", "after"))
    assert route["approval"]["cleared"] == route["approval"]["cases"] == 4
    runs = evidence["acceptance-a94cdb3"]["result"]["history"]
    assert len(runs) == 4
    assert all(
        r["execution"] and r["coverage"] and not r["quality"] and not r["product"] for r in runs
    )
    assert all(r["failures"] == 5689 and r["regressed"] for r in runs)


def test_reject_rebinding() -> None:
    """同日同主题换绑、档案对调或把待测改作已测也必须拦截。"""
    for key, evidence in [
        ("wrong-citation", "archive-32"),
        ("isolated-agent", "acceptance-a94cdb3"),
        ("parent-budget", "h47-convex"),
        ("memory-learning", "archive-31"),
    ]:
        with pytest.raises(ValueError, match="binding"):
            history.build([_node(key, evidence=evidence)])


def test_reject_payload_drift() -> None:
    """离线读者拿到的展示、来源、节点均须与锁定版逐项相符。"""
    source = history.build_registered()
    for mutate in [
        lambda data: data["nodes"].pop(),
        lambda data: data["evidence"].pop("archive-31"),
        lambda data: data["display"]["pilot35-a94cdb3"]["readings"].pop(),
        lambda data: data["display"]["parent64-1c8b21e"]["series"][0].update(value=716),
        lambda data: data["evidence"]["route-privacy-df19645"]["result"]["after"].update(
            leak_sse=False
        ),
        lambda data: data["evidence"]["pilot35-a94cdb3"].update(grading_source="human"),
    ]:
        data = json.loads(source)
        mutate(data)
        with pytest.raises(ValueError):
            history.validate(data)


def test_review_copy_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """所有节点均有题解，不能少题或从题解绕开手抄成绩检查。"""
    nodes = json.loads(history.build_registered())["nodes"]
    copy = history.review_copy(nodes)
    path = tmp_path / "review.json"
    monkeypatch.setattr(history, "REVIEW", path)
    copy["quiz"]["public-events"]["answer"] = "通过 24/24"
    path.write_text(json.dumps(copy))
    with pytest.raises(ValueError, match="text"):
        history.review_copy(nodes)
    del copy["quiz"]["public-events"]
    path.write_text(json.dumps(copy))
    with pytest.raises(ValueError, match="copy"):
        history.review_copy(nodes)


def test_review_titles_are_statements(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """标题禁问句，题解可保留问题，陈述句不因相邻字符被误拦。"""
    path = tmp_path / "review.json"
    monkeypatch.setattr(history, "REVIEW", path)
    quiz = {"a": {"question": "为什么分块？", "answer": "保留上下文。"}}

    def review(title: str) -> dict:
        path.write_text(json.dumps({"titles": {"a": title}, "quiz": quiz, "glossary": []}))
        return history.review_copy([_node()])

    for title in ("无论如何都需核验", "任何时候都保留原件"):
        assert review(title)["quiz"] == quiz
    for title in ("缓存？", "为什么分块", "结果如何核验", "选哪一种索引"):
        with pytest.raises(ValueError, match="title"):
            review(title)


def test_append_and_recheck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """同协议追加只读取新登记，拒绝缺件、错版、旧登记路径漂移。"""
    records = history.snapshot()
    monkeypatch.setattr(history, "ROOT", tmp_path)
    assert json.loads(history.append_snapshot()) == records
    key = "acceptance-abcdef0"
    exp = history.EXPERIMENTS["acceptance-a94cdb3"]._replace(
        node="new-result", files=(f"{key}.json",), day="2026-12-30"
    )
    monkeypatch.setitem(history.EXPERIMENTS, key, exp)
    with pytest.raises(ValueError, match="missing"):
        history.append_snapshot()
    path = tmp_path / "eval/runs/folio-20261229" / exp.files[0]
    path.parent.mkdir(parents=True)
    data = records["acceptance-a94cdb3"]["result"]
    hashes = dict.fromkeys((r["run_id"] for r in data["history"]), "0" * 64)
    path.write_text(json.dumps(data | {"code": "abcdef0", "hashes": hashes, "extra": "omit-me"}))
    output = history.append_snapshot()
    assert "omit-me" not in output
    assert json.loads(output) == records | {key: json.loads(output)[key]}
    assert json.loads(output)[key]["result"] == data
    path.write_text(json.dumps(data | {"code": "misbind", "hashes": hashes}))
    with pytest.raises(ValueError, match="binding"):
        history.append_snapshot()
    monkeypatch.setitem(history.EXPERIMENTS, "acceptance-a94cdb3", exp)
    with pytest.raises(ValueError, match="binding"):
        history.snapshot()


def test_append_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """按约定追加未测研究问题，原有读数保持不变；移除登记文件则失败。"""
    original = json.loads(history.build_registered())
    day = original["nodes"][-1]["date"]
    late = _node(
        "new-node", date=day, evidence=None, verification=None, conclusion=None, failure=None
    )
    for file in history.NODES.glob("*.json"):
        (tmp_path / file.name).write_bytes(file.read_bytes())
    monkeypatch.setattr(history, "NODES", tmp_path)
    (tmp_path / "99-next.json").write_text(json.dumps([late]))
    new = json.loads(history.build_registered())
    assert new.pop("nodes") == [*original.pop("nodes"), late | {"status": "not_run"}]
    assert new == original
    extra = tmp_path / "99-next.json"
    extra.write_text(json.dumps([_node("new-name", date=day, evidence="acceptance-a94cdb3")]))
    with pytest.raises(ValueError, match="binding"):
        history.build_registered()
    extra.unlink()
    # 删除末批，避免后续章节因引用缺失的前驱而先触发 parents 校验。
    max(tmp_path.glob("*.json")).unlink()
    with pytest.raises(ValueError, match="missing"):
        history.build_registered()


def test_acceptance_not_run() -> None:
    """历史包版本使用提交前缀，缺失执行状态不作失败或通过。"""
    key = "acceptance-a94cdb3"
    record = history.snapshot()[key]
    record["result"]["history"][0]["execution"] = None
    rows = history.display(key, record)["readings"]
    assert [r["label"] for r in rows] == ["1573cec", "6f23efb", "e2a12d3", "43b64e1"]
    assert rows[0]["value"] == "未测 / 通过 / 阻断 / 阻断"


def test_parent_projection_cross_checks() -> None:
    """仅用已发布聚合造反例，保持题量不变也不能换分类、迁移边缘或区间。"""
    key = "parent64-1c8b21e"
    proof = history.snapshot()[key]
    r = proof["result"]
    lo, hi = r["recomputed_ci95"]
    audit = r | {
        "schema": "folio.review.parent.v1",
        "registered_decision": {"cost_caps_pass": r["cost_caps_pass"]},
        "metrics": {"paired": r["paired"], "cluster_bootstrap": {"lower_95": lo, "upper_95": hi}},
    }
    replay = {
        "status": "completed",
        "completed_pairs": r["trials_paired"],
        "completed_eligible_rows": r["eligible"],
        "eligible_denominator": r["eligible"],
        "protocol_sha256": r["protocol_sha256"],
        "arms": {
            k: {"successes": v["strict_complete"], "denominator": v["strict_denominator"]}
            for k, v in r["arms"].items()
        },
    }
    project = history.EXPERIMENTS[key].project
    assert project(audit, replay, hashes=proof["refs"]) == r
    with pytest.raises(ValueError, match="binding"):
        project(audit, replay | {"recomputed_ci95": [hi, lo]}, hashes=proof["refs"])
    for path, patch in (
        (
            "by_pair_eligible_only",
            {"win": r["by_pair_eligible_only"]["loss"], "loss": r["by_pair_eligible_only"]["win"]},
        ),
        ("by_pair_eligible_only.win", {"rank_improved_1800": 53.0}),
        (
            "by_pair_eligible_only.win",
            {"rank_improved_1800": True, "top50_reachability_delta": 215},
        ),
        ("by_pair_eligible_only.win", {"rank_improved_1800": -1, "top50_reachability_delta": 217}),
        ("eligible_transitions", {"strict->strict": 499, "outside->outside": 590}),
        (
            "eligible_transitions",
            {
                "strict->strict": 499,
                "outside->outside": 588,
                "strict->outside": 6,
                "outside->strict": 164,
            },
        ),
        ("eligible_transitions", {"window->outside": 12, "window->window": 338}),
        ("metrics.cluster_bootstrap", {"lower_95": hi}),
    ):
        changed = json.loads(json.dumps(audit))
        row = changed
        for field in path.split("."):
            row = row[field]
        row.update(patch)
        with pytest.raises(ValueError, match="binding"):
            project(changed, replay, hashes=proof["refs"])
