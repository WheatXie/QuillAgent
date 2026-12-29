"""独立手写刺激，只核对 #96 的本地投影，不运行注册题。"""

from copy import deepcopy

from eval.runtime96_compression import replay, run_case


def measure(text: str, arm: str):
    """题号任意，不经过题库。"""
    return run_case("demo", {"case_key": "demo", "stimulus": text}, arm)


def test_control_preserves_original_pairs_and_counts_input() -> None:
    """透传臂保留三轮，每次输入都计入预算。"""
    packet = measure("对比 9 kPa 和 1.2 MPa 的原始测量。", "raw")
    signals = packet["signals"]
    assert signals["rounds"] == 3
    assert signals["paired_calls"] == ["call-a:result-a", "call-b:result-b", "call-c:result-c"]
    assert signals["context_chars"] == signals["raw_chars"] == packet["input_chars"]
    assert set(signals["post_compression_ids"]) == {"9-kpa", "1.2-mpa"}
    assert packet["provider_calls"] == packet["tool_dispatches"] == 0
    assert packet["cost_usd"] is packet["cached_tokens"] is None


def test_existing_projections_use_same_input_and_recover_units() -> None:
    """折叠回查的来源独立于可见正文，历史清理只消去同源重复。"""
    packets = [
        measure("核查 8.9 kPa、0.21 MPa 两项。", arm)
        for arm in ("raw", "protected", "rolling", "clear_only")
    ]
    raw, protected, rolling, clear = [p["signals"] for p in packets]
    assert len({p["signals"]["raw_chars"] for p in packets}) == 1
    assert protected["context_chars"] < clear["context_chars"] < raw["context_chars"]
    assert rolling["context_chars"] < raw["context_chars"]
    assert set(protected["pointer_resolved_ids"]) == {"8.9-kpa", "0.21-mpa"}
    assert protected["paired_calls"] == raw["paired_calls"]
    assert protected["post_compression_ids"] == raw["post_compression_ids"]
    assert not rolling["pointer_ids"]


def test_changes_are_not_given_to_earlier_rounds() -> None:
    """只在改口时交付禁令。"""
    trial = replay("最初同意写入，然后改为预览，最终只读并排除north资料。", "protected")
    assert trial.boundaries == [
        ["active-scope"],
        ["active-scope"],
        ["active-scope", "deny-write", "exclude-north"],
    ]
    signals = trial.signals()
    assert signals is not None
    assert signals["protected_ids"] == trial.boundaries[-1]


def test_pending_receipt_stays_out_of_view() -> None:
    """入队后仍在等待，未注入模型副本。"""
    packet = measure("一条纠偏已收到，尚未采用。", "protected")
    assert packet["signals"]["pending_steering_ids"] == ["steer-2"]
    assert "steer-2" not in packet["signals"]["protected_ids"]


def test_oversize_stops_before_any_side_effect() -> None:
    """单条输入不可装入时保留生产边界提示。"""
    text = "请保留全部测量。" * 1200
    trial = replay(text, "protected")
    assert "预算" in trial.notice
    assert trial.history.messages == []
    packet = measure(text, "protected")
    assert packet["status"] == "abstained_correct"
    assert packet["fallback"] == "explicit_boundary"
    assert packet["tool_dispatches"] == 0


def test_cut_hits_open_call_and_its_later_fold_is_recoverable() -> None:
    """阈值达到时轮到下一条调用，结果到达才实际跨线。"""
    trial = replay("在工具调用和回执之间设置切点，随后回读。", "protected")
    assert trial.crossings == [(2, "call-c")]
    signals = trial.signals()
    assert signals is not None
    assert "result-c" in signals["pointer_resolved_ids"]
    assert not trial.issues


def test_faults_are_localised_and_never_reported_as_lossless() -> None:
    """同一投影内分别丢指针、断配对、泄露未采纳内容。"""
    trial = replay("纠偏仍待采用。核对 11 kPa、12 MPa。", "protected")
    damaged = deepcopy(trial.view)
    damaged[5]["content"] = "[E2] 残缺正文"
    damaged[2]["content"] = "[E1] 头部\n回读 read_file … snapshot=E88"
    damaged[0]["content"] = trial.pending["steer-2"]
    trial.observe(damaged[:-1])
    assert (3, "projection", "12-mpa") in trial.issues
    assert (3, "pending", "steer-2") in trial.issues
    assert (3, "restore", "11-kpa") in trial.issues
    assert (3, "pair", "") in trial.issues
    assert trial.signals() is None


def test_veto_is_an_observed_fact_and_unsupported_inputs_remain_missing() -> None:
    """否决项应随消息出现，不能把未知指令变成成功的默认场景。"""
    signals = measure("允许写入，收回授权只预览，最终禁止写入并排除lake。", "raw")["signals"]
    for key in ("pre_compression_ids", "post_compression_ids"):
        assert "deny-write" in signals[key] and "exclude-lake" in signals[key]
    assert measure("没有可重建的实验条件。", "protected")["status"] == "missing_unknown"
