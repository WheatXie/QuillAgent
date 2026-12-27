"""工具结果压缩离线约束测试：目录映射、数值可见、分段标头、批次与幂等。"""

from __future__ import annotations

from copy import deepcopy

from quill_agent.agent.anchors import ANCHOR_NOTE, mark_anchors
from quill_agent.agent.compression import (
    COMPRESSED_MARKER,
    compress_early_tool_messages,
    split_evidence_sections,
)
from quill_agent.agent.context_view import compact_duplicates, limit_tools
from quill_agent.agent.tools import EvidenceRegistry
from quill_agent.model_providers.client import ToolChatMessage
from quill_agent.reading_doc import SourceLocator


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


def _loc(quote: str, *, file_id: str = "f1", parse_revision: int = 1) -> SourceLocator:
    """构造一条最小行级定位。"""
    return {
        "file_id": file_id,
        "parse_revision": parse_revision,
        "file_hash": "h",
        "page": 1,
        "block_id": "b1",
        "line_start": 0,
        "line_end": 1,
        "quote": quote,
    }


def _case(
    specs: list[tuple[str, str]],
    *,
    files: list[str] | None = None,
    revisions: list[int] | None = None,
) -> tuple[list[ToolChatMessage], EvidenceRegistry]:
    """按（引文，正文）登记对应检索结果，返回原消息与注册表。"""
    registry = EvidenceRegistry()
    messages: list[ToolChatMessage] = []
    for i, (quote, body) in enumerate(specs):
        file_id = files[i] if files else "f1"
        revision = revisions[i] if revisions else 1
        entry = registry.register(
            file_id=file_id,
            file_name="paper.pdf",
            parse_revision=revision,
            source_locators=[_loc(quote, file_id=file_id, parse_revision=revision)],
        )
        header = f"[{entry.evidence_id}] paper.pdf｜第 1 页"
        messages.append(_tool(f"{header}\n{body}", "search_project", f"c{i}"))
    return messages, registry


def test_mark_anchors_labels_same_body_and_keeps_originals() -> None:
    """同版本同正文但定位不同：各自原句被标出，原消息、注册表和压缩标记保留。"""
    body = "第一句原话。第二句原话。"
    registry = EvidenceRegistry()
    messages: list[ToolChatMessage] = [{"role": "system", "content": "系统提示"}]
    for i, quote in enumerate(("第一句原话", "第二句原话")):
        entry = registry.register(
            file_id="f1",
            file_name="paper.pdf",
            parse_revision=2,
            source_locators=[_loc(quote, parse_revision=2)],
        )
        suffix = f"\n{COMPRESSED_MARKER}" if i == 0 else ""
        header = f"[{entry.evidence_id}] paper.pdf｜第 1 页"
        messages.append(_tool(f"{header}\n{body}{suffix}", "search_project", f"c{i}"))
    original = deepcopy(messages)
    original_registry = registry.to_dict()
    updated = mark_anchors(messages, registry)

    assert "⟦第一句原话⟧" in _text(updated[1])
    assert "⟦第二句原话⟧" not in _text(updated[1])
    assert "⟦第二句原话⟧" in _text(updated[2])
    assert "⟦第一句原话⟧" not in _text(updated[2])
    assert _text(updated[1]).endswith(COMPRESSED_MARKER)
    assert ANCHOR_NOTE in _text(updated[0])
    assert messages == original and registry.to_dict() == original_registry
    assert updated[1] is not messages[1] and updated[2] is not messages[2]


def test_mark_anchors_skips_duplicate_truncated_cross_and_same_locator() -> None:
    """定位重复、截断、跨文件、跨版本及相同定位都不标注。"""
    body = "第一句。第二句。"
    repeated = "第一句。第二句。第一句。"
    cases = [
        _case([("第一句", repeated), ("第二句", repeated)]),
        _case([("第一句", body), ("被截断的原句", body)]),
        _case([("第一句", body), ("第二句", body)], files=["f1", "f2"]),
        _case([("第一句", body), ("第二句", body)], revisions=[1, 2]),
        _case([("第一句", body), ("第一句", body)]),
    ]
    for messages, registry in cases:
        updated = mark_anchors(messages, registry)
        assert all("⟦" not in _text(m) for m in updated)
        assert updated == messages


def test_compact_only_same_visible_source_and_preserve_cursor() -> None:
    """仅可见原文和定位都一致时允许省略，旧编号仍能定位。"""
    body = "数据点 12.5% 位于第 4 行。" * 15
    messages, registry = _case([(body, body)] * 3)
    first = {
        **messages[0],
        "name": "read_file",
        "content": _text(messages[0]) + "\n\n[本文献共 5 页] next_cursor=abc",
    }
    source: list[ToolChatMessage] = [first, _assistant(), messages[1], _assistant(), messages[2]]
    original = deepcopy(source)
    view = compact_duplicates(source, registry)
    assert source == original and view[-1] == source[-1]
    assert "同 E3" in _text(view[0]) and "同 E3" in _text(view[2])
    assert "[E1]" in _text(view[0]) and "next_cursor=abc" in _text(view[0])
    assert body in _text(view[-1]) and body not in _text(view[0])
    for different, entries in (
        _case([(body, body), (body, "新段落")]),
        _case([(body, body), ("另一个位置", body)]),
        _case([(body, body)] * 2, files=["f1", "f2"]),
        _case([(body, body)] * 2, revisions=[2, 3]),
    ):
        different.insert(1, _assistant())
        assert compact_duplicates(different, entries) == different


def test_long_batch_has_a_finite_tool_budget_and_matching_ids() -> None:
    """极端结果仍保留每个工具的回执和小结果。"""
    messages = [
        _assistant(),
        _tool("短结果", "list_files", "f"),
        _tool("a" * 100000, "read_file", "r"),
        _tool("b" * 90000, "search_project", "s"),
    ]
    limited = limit_tools(messages, 1000)
    assert limited[:2] == messages[:2]
    assert sum(len(_text(m)) for m in limited[1:]) <= 1000
    assert "原文省略" in _text(limited[2])
    assert [m.get("tool_call_id") for m in limited[1:]] == ["f", "r", "s"]
    assert len(_text(messages[2])) == 100000
