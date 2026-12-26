"""工具结果压缩离线约束测试：目录映射、数值可见、分段标头、批次与幂等。"""

from __future__ import annotations

from quill_agent.agent.compression import (
    COMPRESSED_MARKER,
    compress_early_tool_messages,
    split_evidence_sections,
)
from quill_agent.model_providers.client import ToolChatMessage


def _tool(content: str, name: str = "search_project", call_id: str = "c1") -> ToolChatMessage:
    """构造一条 tool 消息。"""
    return {"role": "tool", "tool_call_id": call_id, "name": name, "content": content}


def _assistant() -> ToolChatMessage:
    """构造分隔早期与最新批次的 assistant 消息。"""
    return {"role": "assistant", "content": "继续"}


def _text(msg: ToolChatMessage) -> str:
    """读取 tool 正文。"""
    return msg.get("content") or ""


def test_list_files_keeps_all_file_mappings() -> None:
    """长目录可丢大纲，但每个 file_id 与文件名映射仍可用。"""
    lines = [
        f"- file_id=f{i} | 文件名=论文{i}.pdf | 解析=ready | 索引=ready | 页数=88 页\n"
        "  章节大纲: " + "；".join(f"{j}.{k} 很长的章节标题" for j in range(8) for k in range(4))
        for i in range(8)
    ]
    body = "\n".join(lines)
    messages = [_tool(body, "list_files", "l1"), _assistant(), _tool("最新工具结果")]
    updated, changed = compress_early_tool_messages(messages, 500, question="看看目录", queries={})
    text = _text(updated[0])
    assert changed and len(text) < len(body)
    assert all(f"- file_id=f{i} | 文件名=论文{i}.pdf" in text for i in range(8))
    assert "章节大纲" not in text and "解析=" not in text
    assert COMPRESSED_MARKER in text


def test_run_python_keeps_header_and_tail_number() -> None:
    """run_python 头部状态与尾部数值同时保留。"""
    body = (
        "backend=docker | exit_code=0 | duration_ms=41\nstdout:\n"
        + "debug row\n" * 60
        + "FINAL_RESULT=2.51\n"
    )
    messages = [_tool(body, "run_python", "p1"), _assistant(), _tool("新结果")]
    updated, changed = compress_early_tool_messages(messages, 500, question="", queries={})
    text = _text(updated[0])
    assert changed and len(text) < len(body)
    assert "backend=docker" in text and "FINAL_RESULT=2.51" in text
    assert "…" in text and COMPRESSED_MARKER in text


def test_multisection_keeps_headers_and_deep_numbers() -> None:
    """多段证据每个 E 标头都在，首段及非首段的深处数值都可见。"""
    first = "背景铺垫" * 130 + "关键指标=42.5，尾部说明" + "收尾" * 50
    second = "铺垫材料" * 150 + "关键指标=98.76，比基线低。" + "尾注" * 50
    third = "补充说明" * 120
    body = (
        f"[E1] 论文A｜第1页\n{first}\n\n[E2] 论文B｜第2页\n{second}\n\n[E3] 论文C｜第3页\n{third}"
    )
    assert [h for h, _ in split_evidence_sections(body)] == [
        "[E1] 论文A｜第1页",
        "[E2] 论文B｜第2页",
        "[E3] 论文C｜第3页",
    ]
    messages = [_tool(body, "search_project", "c2"), _assistant(), _tool("最新结果")]
    updated, changed = compress_early_tool_messages(
        messages, 1000, question="关键指标 42.5 98.76", queries={"c2": "关键指标 98.76"}
    )
    text = _text(updated[0])
    assert changed and len(text) < len(body)
    assert all(f"[E{i}]" in text for i in (1, 2, 3))
    assert "关键指标=42.5" in text and "关键指标=98.76" in text


def test_latest_batch_immutable_and_repeat_idempotent() -> None:
    """最新连续多条工具消息不改；原对象不污染；重复观察幂等。"""
    early = "[E1] 论文\n" + "正文" * 300
    latest1 = "最新一\n" + "甲" * 200
    latest2 = "最新二\n" + "乙" * 200
    messages = [_tool(early, "search_project", "c1"), _assistant(), _tool(latest1), _tool(latest2)]
    original = _text(messages[0])
    updated, changed = compress_early_tool_messages(messages, 600, question="问题", queries={})
    assert changed and COMPRESSED_MARKER in _text(updated[0])
    assert _text(messages[0]) == original and updated[0] is not messages[0]
    assert [_text(m) for m in updated[-2:]] == [latest1, latest2]
    assert all(COMPRESSED_MARKER not in _text(m) for m in updated[-2:])
    again, changed_again = compress_early_tool_messages(updated, 600, question="问题", queries={})
    assert not changed_again and again == updated


def test_threshold_off_and_never_bloats() -> None:
    """总长未过阈值不触发；压缩后不变短时保留原正文。"""
    off = [_tool("短" * 450, "run_python", "c1"), _assistant(), _tool("最新")]
    untouched, changed_off = compress_early_tool_messages(off, 2000, question="", queries={})
    assert not changed_off and untouched == off
    assert COMPRESSED_MARKER not in _text(untouched[0])

    early = "[E1]\n" + "甲" * 405
    latest = "乙" * 1100
    messages = [_tool(early, "search_project", "c1"), _assistant(), _tool(latest)]
    updated, changed = compress_early_tool_messages(messages, 1500, question="", queries={})
    assert not changed and _text(updated[0]) == early
    assert COMPRESSED_MARKER not in _text(updated[0])
    assert _text(updated[-1]) == latest
