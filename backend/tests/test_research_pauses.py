"""事务落库的进度需要能跨连接、跨图恢复，授权却不能跨连接。"""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_agent_approval_stream import (
    USAGE,
    _parse_sse_text,
    _patch_agent_model,
    _ScriptedModel,
    _setup_env,
    _StreamEnv,
)

from quill_agent.agent import graph, pauses, service
from quill_agent.agent.memory import MemoryPlan, PastTurn
from quill_agent.db.engine import build_engine
from quill_agent.db.models import File, Message, ResearchPause
from quill_agent.main import app
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)

QUESTION = "FlashAttention 在哪种内存分块？请写入笔记。"


async def _pause(env: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> str:
    """先完成一轮查询，下一轮写笔记等待批准时断开。"""
    search = ToolCallRequest(
        id="lookup",
        name="search_project",
        arguments=json.dumps({"query": "FlashAttention SRAM speedup", "top_k": 1}),
    )
    note = ToolCallRequest(
        id="draft",
        name="write_note",
        arguments=json.dumps({"filename": "pending.md", "content": "FOR_APPROVAL_ONLY"}),
    )
    model = _ScriptedModel(
        [
            ToolCompletion(text="", reasoning="NEVER_PERSIST", tool_calls=(call,), usage=USAGE)
            for call in (search, note)
        ]
    )
    _patch_agent_model(monkeypatch, model)
    gen = service.stream_turn(env.session_id, QUESTION, scope="project", mode="agent")
    async for event in gen:
        if event["type"] == "approval_required":
            break
    assert event["type"] == "approval_required"
    await gen.aclose()
    pending = await service.pending_research(env.session_id)
    assert len(pending) == 1 and pending[0]["steps"] == 1 and pending[0]["evidence"] == 1
    assert pending[0]["resumable"]
    async with env.session_factory() as db:
        payload = await db.scalar(select(ResearchPause.payload))
        stored = json.dumps(payload)
        assert payload and "recalled" not in payload
        assert stored.count("FlashAttention SRAM speedup") == 1
        assert "arguments" not in payload["step"]["tool_trace"][0]
        assert graph._search_queries(payload["step"]["messages"]) == {
            "lookup": "FlashAttention SRAM speedup"
        }
        assert "NEVER_PERSIST" not in stored and "FOR_APPROVAL_ONLY" not in stored
        assert await db.scalar(select(Message)) is None
    return pending[0]["id"]


def _answer(
    messages: Sequence[ToolChatMessage], _tools: Sequence[ToolDefinition] | None
) -> ToolCompletion:
    assert messages[-1]["role"] == "tool" and messages[-1]["tool_call_id"] == "lookup"
    assert "E1" in messages[-1]["content"]
    return ToolCompletion(
        text=json.dumps({"answer": "GPU SRAM [E1]", "citations": ["E1"]}),
        reasoning="",
        tool_calls=(),
        usage=USAGE,
    )


async def _resume_and_repeat(sid: str, task: str, model: _ScriptedModel) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        path = f"/api/sessions/{sid}"
        body = {"content": QUESTION, "mode": "agent", "scope": "project", "resume_id": task}
        body["model"] = "glm-4.6"
        assert (await client.get(path + "/paused")).json()[0]["id"] == task
        events = _parse_sse_text((await client.post(path + "/turns/stream", json=body)).text)
        assert events[-1]["type"] == "done"
        msg = events[-1]["assistant"]
        assert msg["model_id"] == "glm-4.6"
        assert msg["refs"][0]["locatable"]
        assert msg["research_context"]["resumed_steps"] == 1
        assert (await client.get(path + "/paused")).json() == []
        stale = _parse_sse_text((await client.post(path + "/turns/stream", json=body)).text)
        assert stale[0]["type"] == "error" and model.call_count == 1


def test_continue_after_reopening_returns_existing_citation_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """丢弃数据库连接和图，确认新模型只需一个步骤即可引用旧进度内的原句。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            task = await _pause(env, monkeypatch)
        finally:
            await env.engine.dispose()
        new_engine = build_engine(str(env.engine.url))
        factory = async_sessionmaker(new_engine, expire_on_commit=False)
        monkeypatch.setattr(service, "SessionFactory", factory)

        model = _ScriptedModel([_answer])
        _patch_agent_model(monkeypatch, model)
        try:
            await _resume_and_repeat(env.session_id, task, model)
            async with factory() as db:
                assert len((await db.scalars(select(Message))).all()) == 2
            assert not (env.projects_dir / env.project_id / "notes" / "pending.md").exists()
        finally:
            await new_engine.dispose()

    asyncio.run(scenario())


def test_changed_source_or_scope_never_restores_stale_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """篡改范围或换版均失效，允许手动放弃且不写半轮。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            task = await _pause(env, monkeypatch)
            wrong = [
                ev
                async for ev in service.stream_turn(
                    env.session_id, QUESTION, file_id=env.file_a_id, mode="agent", resume_id=task
                )
            ]
            assert wrong[0]["type"] == "error"
            async with env.session_factory() as db:
                file = await db.get(File, env.file_a_id)
                assert file
                file.parse_revision += 1
                await db.commit()
            assert not (await service.pending_research(env.session_id))[0]["resumable"]
            events = [
                ev
                async for ev in service.stream_turn(
                    env.session_id, QUESTION, scope="project", mode="agent", resume_id=task
                )
            ]
            assert events[0]["type"] == "error"
            await service.forget_research(env.session_id, task)
            assert not await service.pending_research(env.session_id)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_oversized_step_reports_last_complete_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """超限时仍能用上次完整进度，下一次正常写入会清掉提示。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            task_id = await _pause(env, monkeypatch)
            async with env.session_factory() as db:
                task = await db.get(ResearchPause, task_id)
                assert task is not None
                receipt = task.payload["receipt"]
                step = task.payload["step"]
            # 模拟开头拿到的旧对象，超长的第 2 轮不能让第 1 轮丢失。
            task.payload = {"format": pauses.VERSION}
            async with env.session_factory() as db:
                with monkeypatch.context() as patch:
                    patch.setattr(pauses, "MAX_BYTES", 64)
                    await pauses.save(db, task, receipt, {**step, "step_count": 2})
            (item,) = await service.pending_research(env.session_id)
            assert item["resumable"] and item["limited"] and item["steps"] == item["evidence"] == 1
            async with env.session_factory() as db:
                await pauses.save(db, task, receipt, {**step, "step_count": 3})
            (item,) = await service.pending_research(env.session_id)
            assert not item["limited"] and item["steps"] == 3
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_restore_recalled_questions_by_id() -> None:
    """历史选择按原顺序从同一范围的候选集取回，未选提问和回答不进背景。"""
    a, b, c = (PastTurn(k, "问题" + k, "答案" + k) for k in ("a", "b", "c"))
    memory = MemoryPlan(enabled=True, recalled=(a,), candidates=(b, c))
    assert service._restore_questions(memory, ["c", "a"]) == ["问题c", "问题a"]
