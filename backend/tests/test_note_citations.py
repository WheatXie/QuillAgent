"""写前核对的两个外部入口。只读合成定位器，只写临时项目。"""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from quill_agent.agent.graph import AgentRunConfig, build_research_graph, stream_agent_run
from quill_agent.agent.tools import EvidenceRegistry, ToolContext, execute_tool
from quill_agent.db.models import File
from quill_agent.model_providers.client import ToolCallRequest, ToolCompletion
from quill_agent.model_providers.settings import ModelSettings


def _sources(*quotes: str) -> EvidenceRegistry:
    registry = EvidenceRegistry()
    for i, quote in enumerate(quotes):
        registry.register(
            file_id=str(i),
            file_name=f"{i}.md",
            parse_revision=1,
            snippet="摘要不作为核对依据",
            source_locators=[
                {
                    "file_id": str(i),
                    "parse_revision": 1,
                    "file_hash": "a" * 64,
                    "page": 1,
                    "block_id": "block",
                    "line_start": None,
                    "line_end": None,
                    "quote": quote,
                }
            ],
        )
    return registry


async def _preview(
    ctx: ToolContext, registry: EvidenceRegistry, args: dict[str, str]
) -> list[dict[str, Any]]:
    request = ToolCallRequest(
        id="save", name="write_note", arguments=json.dumps(args, ensure_ascii=False)
    )
    replies = iter(
        [
            ToolCompletion(text="", reasoning="", tool_calls=(request,), usage=None),
            ToolCompletion(text="请重新核对", reasoning="", tool_calls=(), usage=None),
        ]
    )

    async def model(*_args: object, **_kwargs: object) -> ToolCompletion:
        return next(replies)

    # 断点中的合成来源也要经过实际的版本和摘要复核。
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine)
    async with engine.begin() as connection:
        await connection.run_sync(File.__table__.create)
    async with factory.begin() as db:
        for entry in registry.entries:
            db.add(
                File(
                    id=entry.file_id,
                    project_id=ctx.project_id,
                    name=entry.file_name,
                    content_hash="a" * 64,
                    parse_revision=1,
                )
            )
    graph = build_research_graph(
        tool_ctx=replace(ctx, session_factory=factory),
        settings=ModelSettings(base_url="http://localhost", api_key="offline", model="script"),
        model_caller=model,
    )
    state = AgentRunConfig(project_id="main", session_id="demo").build_initial_state("写入笔记")
    state["completed_step"] = {"evidence_registry": registry.to_dict(), "step_count": 1}
    try:
        return [
            event async for event in stream_agent_run(graph, thread_id="test", initial_input=state)
        ]
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "text",
    [
        "延迟 30 ms [E1]",
        "延迟 10 s [E1]",
        "延迟 10 MB [E1]",
        "使用多级缓存。[E1]",
        "延迟 10 ms [E2]",
        "延迟 10 ms [E2]；使用多级缓存 [E1]",
        "[E2] 延迟 10 ms；[E1] 使用多级缓存",
        "延迟 0.01 秒 [E2]",
        "延迟 30 ms [E1]，使用多级缓存 [E2]",
        "1.md：使用多级缓存 [E1]",
        "得分为 0.63 [E4]",
        "训练 45 轮 [E4]",
        "Latency is 200 ms [E5]",
        "延迟 0.010 s [E2]",
        "延迟 10 ms [E2]，使用多级缓存 [E1]",
        "延迟 20 ms [E1]，未使用缓存",
        "延迟 30 ms [E1]，若改进则另测",
        "30 ms [E6]",
        "得分为0.63 [E4]",
        "训练45轮 [E4]",
        "延迟 20 ms [E7]",
        "使用归一化，延迟 10 ms [E1]",
        "载荷：30 MB [E9]",
        "延迟 10 ms [E1][E10]",
        "延迟 10 ms [E1,E10]",
        "延迟 10 ms（[E10]）",
        "延迟 10 ms ([E10])",
        "东区：延迟 10 ms [E12]",
    ],
)
def test_conflict_blocks_preview_and_independent_publication(tmp_path: Path, text: str) -> None:
    """直接冲突不能获得审批或绕过预览执行写入。"""
    sources = _sources(
        "延迟 10 ms。",
        "使用多级缓存。",
        "延迟 0.01 秒",
        "训练 15 轮，得分为 0.72。",
        "Latency 100 ms.",
        "10 ms",
        "原始结果：延迟 10 ms，功率 20 W",
        "使用归一化，延迟 10 ms",
        "载荷：10 MB",
        "延迟 20 ms。",
        "东区：延迟 10 ms。",
        "西区：延迟 10 ms。",
    )
    ctx = ToolContext(project_id="main", projects_dir=tmp_path)
    args = {"filename": "note.md", "content": text}
    result = asyncio.run(execute_tool("write_note", args, ctx, sources))
    assert not result.ok and result.error == "citation_conflict"
    events = asyncio.run(_preview(ctx, sources, args))
    assert not any(
        e["type"] in {"approval_required", "approval_resolved", "tool_call"} for e in events
    )
    assert any(e["type"] == "tool_result" and e["error"] == "citation_conflict" for e in events)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("content", "unverified"),
    [
        ("随手记录，周四再查 10 ms。", []),
        ("延迟为 0.01 s [E1]", [1]),
        ("延迟 0.01 秒 [E1]", [1]),
        ("延迟 10 ms [E1]；吞吐 200 QPS [E2]", []),
        ("吞吐 200 QPS [E2]\n延迟 10 ms [E1]", []),
        ("延迟 10 ms，吞吐 200 QPS [E2、E1]", [1]),
        ("延迟 10 ms，吞吐 200 QPS [E2][E1]", [1]),
        ("版本 2027，图 3 中的延迟 10 ms [E1]", [1]),
        ("记录\n延迟不是 30 ms [E1]\n\n若负载翻倍，延迟 30 ms [E1]", [2, 4]),
        ("尚未证明有收益 [E2]\n内存 40 MB [E1]", [1, 2]),
        ("据此推算，延迟 20 ms [E1]", [1]),
        ("在高负载下，延迟 40 ms [E1]", [1]),
        ("不能证明，延迟 40 ms [E1]", [1]),
        ("[E1] 延迟为 0.010 s", [1]),
        ("延迟 0.010 s [E1]，吞吐 200 QPS [E2]", [1]),
        ("延迟 10 ms，吞吐 200 QPS [E2,E1]", [1]),
        ("得到 30 ms 的可能原因 [E1]", [1]),
        ("延迟 10 ms [E1][E2]", [1]),
        ("延迟 10 ms [E1][E4]", [1]),
        ("延迟 10 ms [E1][E5]", [1]),
        ("延迟 10 ms，吞吐 200 QPS [E7][E5]", [1]),
        ("延迟 10 ms [E1]，吞吐 200 QPS [E2]", []),
        ("延迟 10 ms，吞吐 200 QPS [E1][E2]", [1]),
        ("延迟 10 ms 和 20 ms [E1][E6]", [1]),
        ("延迟 10 ms，延迟 20 ms [E1][E6]", [1]),
        ("延迟 20 ms（若负载翻倍）[E1]", [1]),
    ],
)
def test_only_uncertain_lines_are_flagged_before_approval(
    tmp_path: Path, content: str, unverified: list[int]
) -> None:
    """不把未证实的语义、换算或推算当成直接冲突。"""
    sources = _sources(
        "延迟 10 ms。",
        "吞吐 200 QPS。",
        "延迟 0.01 秒",
        "延迟 20 ms。延迟 10 ms。",
        "若开启调试，延迟 30 ms。",
        "延迟 20 ms。",
        "延迟 10 ms，吞吐 200 QPS",
    )
    ctx = ToolContext(project_id="main", projects_dir=tmp_path)
    args = {"filename": "note.md", "content": content}
    events = asyncio.run(_preview(ctx, sources, args))
    preview = events[-1]
    assert preview["type"] == "approval_required" and preview["arguments"] == args
    assert preview.get("unverified_lines", []) == unverified
    if unverified:
        assert "未核" in preview["reason"]
    assert not list(tmp_path.iterdir())
    result = asyncio.run(execute_tool("write_note", args, ctx, sources))
    assert result.ok
    assert (tmp_path / "main/notes/note.md").read_text() == content


def test_unknown_id_is_flagged_then_rejected(tmp_path: Path) -> None:
    """沿用未知编号批准后拦截的协议，预览仍需提示用户。"""
    ctx = ToolContext(project_id="main", projects_dir=tmp_path)
    args = {"filename": "note.md", "content": "说明\n结论 [E1、E91]"}
    sources = _sources("结论")
    preview = asyncio.run(_preview(ctx, sources, args))[-1]
    assert preview["type"] == "approval_required" and preview["unverified_lines"] == [2]
    result = asyncio.run(execute_tool("write_note", args, ctx, sources))
    assert not result.ok and result.error == "invalid_citation"
    assert not list(tmp_path.iterdir())


def test_oversized_note_is_rejected_before_preview(tmp_path: Path) -> None:
    """多字节内容以实际字节数为限。"""
    ctx = ToolContext(project_id="main", projects_dir=tmp_path)
    args = {"filename": "note.md", "content": "段" * 22000 + "[E1]"}
    sources = _sources("片段")
    events = asyncio.run(_preview(ctx, sources, args))
    assert not any(e["type"] == "approval_required" for e in events)
    assert any(e["type"] == "tool_result" and e["error"] == "content_too_large" for e in events)
    result = asyncio.run(execute_tool("write_note", args, ctx, sources))
    assert not result.ok and result.error == "content_too_large"
    assert not list(tmp_path.iterdir())
