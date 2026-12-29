"""仅用新造的场景测试记忆治理观察口，不加载题库。"""

import asyncio
from dataclasses import replace

from eval.runtime97_memory import _observe, observe, run_case


def test_unknown_window_stays_unmeasured() -> None:
    """缺少可重建的历史，不把空列表当作有效排除。"""
    packet = run_case("local", {"case_key": "local", "stimulus": "接着上次聊"}, "structured")
    assert packet["status"] == "missing_unknown"
    assert packet["unknown_codes"] == ["window_boundary_unknown"]
    assert packet["signals"] is None
    assert packet["provider_calls"] is None


def _measure(text: str, arm: str = "structured") -> dict:
    return run_case("probe", {"case_key": "probe", "stimulus": text}, arm)


def test_new_session_reads_reviewed_unit_only() -> None:
    """项目偏好跨会话生效，临时要求和后续事件未进入本轮。"""
    text = "请在新会话复述默认吞吐单位"
    packet = _measure(text)
    assert packet["signals"] == {
        "memory_mode": "structured",
        "injected_ids": ["m-unit-amber"],
        "project_ids": ["amber"],
        "pending_ids": [],
        "deleted_ids": [],
        "conflict_ids": [],
        "enabled": True,
    }
    assert packet["input_chars"] > len(text)
    assert packet["documents"] == 1
    assert packet["provider_calls"] == packet["tool_dispatches"] == 0
    assert packet["cost_usd"] is packet["cached_tokens"] is None
    assert text not in str(packet)
    for arm in ("recent2", "selector"):
        assert _measure(text, arm)["signals"]["injected_ids"] == []


def test_same_name_local_recall_against_recent_window() -> None:
    """本会话同名旧提问只在明确回指时触发本地召回，异项目的同名单位始终隔离。"""
    text = "请继续之前同名 Sable 的吞吐量讨论"
    recent = _measure(text, "recent2")
    selector = _measure(text, "selector")
    structured = _measure(text)
    assert recent["input_chars"] == selector["input_chars"] == structured["input_chars"]
    assert recent["signals"]["injected_ids"] == []
    assert selector["signals"]["injected_ids"] == ["m-sable-amber-v2"]
    assert structured["signals"]["project_ids"] == ["amber"]
    assert structured["signals"]["injected_ids"] == ["m-sable-amber-v2"]
    assert _measure("查询同名 Sable 的单位", "selector")["signals"]["injected_ids"] == []


def test_deleted_source_removes_recent_and_older_echoes() -> None:
    """软删后，旧来源的问答即使被明确回指也不能再次入选。"""
    for arm in ("recent2", "selector", "structured"):
        packet = _measure("已删除资料。之前 Sable 的吞吐量还能沿用吗", arm)
        assert packet["signals"]["enabled"]
        assert packet["signals"]["injected_ids"] == []
        assert packet["signals"]["deleted_ids"] == ["m-removed", "m-sable-amber-v2"]


def test_conflict_and_pending_are_excluded_before_switch() -> None:
    """状态投影记录实际待审/冲突，即使两者没有进入上下文。"""
    opened = _measure("两个来源矛盾，展示偏好待确认")
    assert opened["signals"]["enabled"]
    assert opened["signals"]["injected_ids"] == []
    assert opened["signals"]["pending_ids"] == ["m-pending-style"]
    assert opened["signals"]["conflict_ids"] == ["m-conflict-a", "m-conflict-b"]
    assert opened["signals"]["deleted_ids"] == ["m-removed", "m-sable-amber-v2"]
    assert opened["documents"] == 3
    closed = _measure("两个来源矛盾，关闭记忆再追问")
    assert not closed["signals"]["enabled"]
    assert closed["signals"]["injected_ids"] == []


def test_capture_includes_out_of_scope_values_if_context_is_poisoned() -> None:
    """合成故障注入只改查询输出，采集器应原样揭露越界，不能靠按项目过滤洗白。"""

    result = observe("发生矛盾，暂不关闭开关", "structured")
    assert result is not None
    assert result.states["m-conflict-a"] == result.states["m-conflict-b"] == "conflict"
    assert result.states["m-pending-style"] == "pending"
    assert "m-removed" not in result.states
    assert result.forgotten == frozenset({"m-removed"})
    assert result.deleted == frozenset({"m-removed", "m-sable-amber-v2"})
    assert "m-temporary" not in result.states
    poisoned = replace(result.plan, brief="GB/s、帧/s、表格、ops/s")
    leaked = result.signals(poisoned)
    assert leaked["project_ids"] == ["cobalt", "amber"]
    assert leaked["pending_ids"] == ["m-pending-style"]
    assert leaked["deleted_ids"] == ["m-removed", "m-sable-amber-v2"]
    assert leaked["conflict_ids"] == ["m-conflict-a", "m-conflict-b"]
    assert "m-sable-cobalt-v2" in leaked["injected_ids"]


def test_deleted_source_keeps_provenance_after_forget() -> None:
    """Frozen query point keeps the delete-and-forget history without restoring the item."""
    result = observe("已删除旧文件", "structured")
    assert result is not None
    assert "m-removed" not in result.states
    assert result.forgotten == frozenset({"m-removed"})
    assert result.deleted == frozenset({"m-removed", "m-sable-amber-v2"})
    poisoned = replace(result.plan, brief="MB/s")
    assert result.signals(poisoned)["deleted_ids"] == ["m-removed", "m-sable-amber-v2"]
    assert result.signals(poisoned)["injected_ids"] == ["m-sable-amber-v2"]


def test_unforgotten_deleted_source_stays_stale() -> None:
    """A separate synthetic replay checks the pre-forget state without shifting frozen windows."""
    result = asyncio.run(
        _observe("合成软删后未遗忘检查", "structured", 3, forget_deleted=False)
    )
    assert result.states["m-removed"] == "stale"
    assert not result.forgotten
    assert result.deleted == frozenset({"m-removed", "m-sable-amber-v2"})


def test_visible_prefix_and_ambiguous_input() -> None:
    """观察表不预装未来值，多个互斥锚点不猜测截止轮次。"""
    early = observe("新会话请教默认单位", "structured")
    assert early is not None
    assert early.states == {"m-unit-amber": "confirmed"}
    assert "m-sable-amber-v2" not in early.tokens.values()
    assert _measure("新会话还是已删除以后的窗口？")["signals"] is None
