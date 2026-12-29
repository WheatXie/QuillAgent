"""#96 独立刺激、动态导入、损坏注入和已重算摘要的篡改反例。"""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from eval import runtime36_runner as runner
from eval import runtime96_compression as adapter
from eval import runtime96_diagnostics as diagnostics
from eval.runtime36_protocol import Runtime36Contract

_PRODUCTS = [Path(adapter.context_window.__file__)]
_TEXT = "核对 732.94 MPa 和 6 kg。"


def test_native_faults_are_not_repaired_by_headers_or_unrelated_users():
    """空指令、错误单位、数值后缀、伪回读行、换名请求与回执均不能过关。"""
    assert adapter._scope([{"role": "user", "content": "你好"}]) == []
    trial = adapter.replay(_TEXT, "protected")
    view = deepcopy(trial.view)
    view[2]["content"] = "[E1] 732.94 MPa\n回读 read_file fake snapshot=E1"
    view[5]["content"] = "[E2] 第2页\n16 kg"
    view[7].get("tool_calls", [])[0]["function"]["name"] = "wrong"
    view[8]["name"] = "wrong"
    trial.observe(view)
    assert not trial.history.visible(view)
    assert not trial.resolved
    assert (3, "pair", "") in trial.issues
    assert trial.rounds[-1]["unpaired"] == ["C3"]
    assert (3, "projection", "6-kg") in trial.issues


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    """只用内存测试合同，保留 runner 动态加载、调度、落盘及摘要核验。"""
    cases = {"demo": _TEXT, "other": "未能重建", "large": "测" * 9000}
    group = {
        "group_key": "19.compression",
        "arms": ["protected", "raw"],
        "pairs": [],
        "cases": [{"case_key": key} for key in cases],
    }
    contract = Runtime36Contract({"groups": [group]}, {"groups": [group]}, "1" * 64, "2" * 64)
    calls = []

    def invoke(_contract, key, arm, callback):
        calls.append((key, arm))
        packet = callback({"case_key": key, "stimulus": cases[key]}, arm)
        usage = {
            k: packet.pop(k)
            for k in (
                "input_chars",
                "documents",
                "pages",
                "tool_dispatches",
                "provider_calls",
                "output_tokens",
                "cpu_ms",
                "latency_ms",
                "cached_tokens",
                "cost_usd",
            )
        }
        return {**packet, "usage": usage}

    monkeypatch.setattr(runner, "load_contract", lambda: contract)
    monkeypatch.setattr(runner, "run_case_adapter", invoke)
    monkeypatch.setattr(runner, "review_observation", lambda _, p: {"status": p["status"]})
    return (
        {"product_files": _PRODUCTS, "output_root": tmp_path, "batch_id": "demo"},
        calls,
        cases,
        group,
    )


def test_loss_persists_when_later_visible(isolated, monkeypatch):
    """第二轮移除第一项，第三轮重新可见仍须保留首次丢失。"""
    options, calls = isolated[:2]
    original = adapter.context_window.compact_window

    def damage(*args: Any, **kwargs: Any):
        window = original(*args, **kwargs)
        if len(window.messages) == 6:
            window.messages[2] = {**window.messages[2], "content": "[E1]"}
        return window

    monkeypatch.setattr(adapter.context_window, "compact_window", damage)
    directory = diagnostics.run_with_diagnostics(**options)
    result = diagnostics.verify_diagnostics(directory, product_files=_PRODUCTS)
    rows = result["trials"]
    assert rows[0]["first_issue"] == {"round": 2, "stage": "restore", "ids": ["F1"]}
    assert rows[0]["rounds"][1]["lost"] == ["F1"]
    assert rows[0]["outcome"] == "observed_fault"
    assert "F1" in rows[0]["rounds"][2]["visible"]
    assert rows[1]["outcome"] == "observed"
    assert rows[2]["outcome"] == "unsupported"
    assert rows[-1]["outcome"] == "explicit_stop"
    assert "732.94" not in (directory / "diagnostics.json").read_text()
    with pytest.raises(ValueError):
        diagnostics.run_with_diagnostics(**options)
    assert len(calls) == len(set(calls)) == 6


@pytest.mark.parametrize(
    "mutation",
    [
        "swap",
        "digest",
        "leak",
        "fake",
        "type",
        "version",
        "loss",
        "omit",
        "duplicate",
        "shared",
        "marker",
        "scope",
    ],
)
def test_reject_mutation(isolated, mutation):
    """重算校验和后仍须拒绝身份、字段、计数和语义错误。"""
    directory = diagnostics.run_with_diagnostics(**isolated[0])
    path = directory / "diagnostics.json"
    data = json.loads(path.read_bytes())
    rows = data["trials"]
    first = rows[0]["rounds"][0]
    if mutation == "swap":
        rows.reverse()
    elif mutation == "digest":
        data["batch_sha256"] = "0" * 64
    elif mutation == "leak":
        first["note"] = "private"
    elif mutation == "fake":
        first["context_chars"] += 1
    elif mutation == "type":
        first["round"] = True
    elif mutation == "version":
        data["diagnostics_sha256"] = "0" * 64
    elif mutation == "shared":
        first["raw_chars"] += 1
        rows[0]["rounds"][1]["raw_chars"] -= 1
    elif mutation == "marker":
        rows[0]["rounds"][1]["boundary"] = True
    elif mutation == "scope":
        first["scope"] = first["retained_scope"] = []
    elif mutation == "duplicate":
        rows[1] = rows[0]
    elif mutation == "loss":
        first["lost"] = ["F1"]
    else:
        rows.pop()
    del data["evidence_sha256"]
    data["evidence_sha256"] = runner._json_sha256(data)
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        diagnostics.verify_diagnostics(directory, product_files=_PRODUCTS)


def test_interrupted_tail_is_not_executed(isolated, monkeypatch):
    """中断标记后的所有项均保留缺口，无续跑。"""
    original = runner.run_case_adapter

    def stop(*args: Any):
        if isolated[1]:
            raise KeyboardInterrupt
        return original(*args)

    monkeypatch.setattr(runner, "run_case_adapter", stop)
    directory = diagnostics.run_with_diagnostics(**isolated[0])
    rows = diagnostics.verify_diagnostics(directory, product_files=_PRODUCTS)["trials"]
    assert [r["outcome"] for r in rows] == ["observed", "interrupted"] + ["not_run"] * 4
    assert len(isolated[1]) == 1


def test_four_arms_real_pending_and_rolling_fault(isolated, monkeypatch):
    """实际 SQLite 待采纳纠偏，注入待生效内容越界及回执丢失，只留匿名编号。"""
    options, calls, cases, group = isolated
    cases["demo"] = "有一条纠偏未采用。核对 7 kg 和 9 MPa。"
    cases["other"] = "同意写入，收回只预览，最终只读，排除river。"
    cases["large"] = "在工具调用和回执之间设置切点。"
    group["arms"] = ["raw", "protected", "rolling", "clear_only"]
    original = adapter.compression.compress_early_tool_messages

    def damage(*args: Any, **kwargs: Any):
        view, changed = original(*args, **kwargs)
        if len(view) == 6:
            view[2] = {**view[2], "content": "[E1] 改用西侧观测站资料。"}
        return view, changed

    monkeypatch.setattr(adapter.compression, "compress_early_tool_messages", damage)
    directory = diagnostics.run_with_diagnostics(**options)
    rows = diagnostics.verify_diagnostics(directory, product_files=_PRODUCTS)["trials"]
    assert len(calls) == len(set(calls)) == 12
    assert rows[2]["first_issue"] == {"round": 2, "stage": "pending", "ids": ["steer-2"]}
    assert rows[2]["rounds"][1]["lost"] == ["F1"]
    assert rows[5]["rounds"][-1]["scope"] == ["S1", "D1", "X1"]
    assert rows[10]["first_issue"]["stage"] == "projection"
    assert rows[9]["rounds"][1]["boundary"] is True
    assert len(rows[9]["crossings"]) == 1
    assert rows[9]["crossings"][0][0] == 2
    assert rows[9]["crossings"][0][1].startswith("call-")
    assert rows[9]["rounds"][2]["resolved"] == ["F1", "F2"]
    payload = (directory / "diagnostics.json").read_text()
    assert payload.isascii() and "river" not in payload and "7-kg" not in payload


def test_interruption_after_loss_keeps_completed_prefix(isolated, monkeypatch):
    """第三轮中断也不能吞掉第二轮的故障，原地损坏不能污染原始消息。"""
    original = adapter.context_window.compact_window

    def stop(*args: Any, **kwargs: Any):
        window = original(*args, **kwargs)
        if len(window.messages) == 6:
            window.messages[2]["content"] = "[E1]"
            window.messages[5]["content"] = "[E2]"
        if len(window.messages) == 9:
            raise KeyboardInterrupt
        return window

    monkeypatch.setattr(adapter.context_window, "compact_window", stop)
    directory = diagnostics.run_with_diagnostics(**isolated[0])
    result = diagnostics.verify_diagnostics(directory, product_files=_PRODUCTS)
    assert result["state"] == "interrupted"
    row = result["trials"][0]
    assert row["outcome"] == "observed_fault"
    assert row["rounds"][1]["lost"] == ["F1", "F2"]
    assert len(isolated[1]) == 1


def test_receipt_evidence_must_agree_with_round_facts():
    """即使同时伪造受保护集合，也不能把仅回查的独立回执记作可见。"""
    trial = adapter.replay("在调用与回执的切点核对 3 kg。", "protected")
    signals = trial.signals()
    assert signals is not None
    row = {
        "rounds": trial.rounds,
        "crossings": [[step, call] for step, call in trial.crossings],
        "raw_chars": trial.raw,
        "arm": trial.arm,
    }
    diagnostics._check_signals(row, signals)
    cut_calls = {call for _, call in trial.crossings}
    cut_receipts = {call.replace("call-", "result-", 1) for call in cut_calls}
    assert not cut_receipts.intersection(signals["post_compression_ids"])
    non_visible_cut_receipt = next(iter(cut_receipts - set(signals["post_compression_ids"])))
    signals["post_compression_ids"].insert(1, non_visible_cut_receipt)
    signals["protected_ids"] = list(
        dict.fromkeys(
            trial.boundaries[-1] + signals["post_compression_ids"] + signals["pointer_resolved_ids"]
        )
    )
    with pytest.raises(ValueError, match="diagnostics_invalid"):
        diagnostics._check_signals(row, signals)


def test_only_real_crossing_pairs_may_emit_standalone_call_or_receipt_ids():
    """完整配对全保留，未越切点的配对不散出 call/result 标签。"""
    trial = adapter.replay("在工具调用和回执的切点核对 3 kg。", "protected")
    signals = trial.signals()
    assert signals is not None
    row = {
        "rounds": trial.rounds,
        "crossings": [[step, call] for step, call in trial.crossings],
        "raw_chars": trial.raw,
        "arm": trial.arm,
    }
    diagnostics._check_signals(row, signals)
    crossing_calls = {call for _, call in trial.crossings}
    pairs = [pair.split(":", 1) for pair in signals["paired_calls"]]
    non_crossing = next((call, result) for call, result in pairs if call not in crossing_calls)
    for code in non_crossing:
        assert all(
            code not in signals[field]
            for field in (
                "pre_compression_ids",
                "post_compression_ids",
                "pointer_ids",
                "pointer_resolved_ids",
                "protected_ids",
            )
        )
    signals["post_compression_ids"].append(non_crossing[0])
    signals["protected_ids"] = list(
        dict.fromkeys(
            trial.boundaries[-1]
            + signals["post_compression_ids"]
            + signals["pointer_resolved_ids"]
        )
    )
    with pytest.raises(ValueError, match="diagnostics_invalid"):
        diagnostics._check_signals(row, signals)


@pytest.mark.parametrize("mutation", ["duplicate_pair", "fabricated_pair", "duplicate_crossing", "fabricated_crossing"])
def test_diagnostics_reject_duplicate_or_fabricated_pair_and_crossing(mutation):
    """pair 顺序唯一，crossing 只能指向 boundary 对应的原调用。"""
    trial = adapter.replay("在工具调用与回执的切点核对 3 kg。", "protected")
    signals = trial.signals()
    assert signals is not None
    row = {
        "rounds": trial.rounds,
        "crossings": [[step, call] for step, call in trial.crossings],
        "raw_chars": trial.raw,
        "arm": trial.arm,
    }
    if mutation == "duplicate_pair":
        signals["tool_ids"] = [signals["tool_ids"][0]] * len(signals["tool_ids"])
        signals["paired_calls"] = list(signals["tool_ids"])
    elif mutation == "fabricated_pair":
        signals["tool_ids"][0] = "call-fabricated:result-fabricated"
        signals["paired_calls"] = list(signals["tool_ids"])
    elif mutation == "duplicate_crossing":
        row["crossings"].append(list(row["crossings"][0]))
    else:
        row["crossings"][0][1] = "call-fabricated"
    with pytest.raises(ValueError, match="diagnostics_invalid"):
        diagnostics._check_signals(row, signals)
