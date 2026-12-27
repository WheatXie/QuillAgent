"""离线演练。研究暂停后只接回已完成的工作，旧授权不能批准新的操作。"""

import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update
from test_agent_approval_stream import (
    USAGE,
    _patch_agent_model,
    _ScriptedModel,
    _setup_env,
    _StreamEnv,
)

from quill_agent.agent import pauses, service
from quill_agent.db.models import File, Message, ResearchPause, Session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)

QUESTION = "将已核对的结论写入笔记。"


def _note(content: str, call_id: str = "draft") -> ToolCallRequest:
    return ToolCallRequest(
        id=call_id,
        name="write_note",
        arguments=json.dumps({"filename": call_id + ".md", "content": content}),
    )


def _propose(*calls: ToolCallRequest) -> ToolCompletion:
    return ToolCompletion(text="", reasoning="", tool_calls=calls, usage=USAGE)


def _turn(env: _StreamEnv, resume_id: str | None = None) -> AsyncGenerator[dict[str, object]]:
    return service.stream_turn(
        env.session_id, QUESTION, mode="agent", scope="project", resume_id=resume_id
    )


def test_old_approval_cannot_authorize_another_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模型在两次连接中都使用 draft，旧窗口的确认不能作用到新的正文。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(
        monkeypatch, _ScriptedModel([_propose(_note("旧稿")), _propose(_note("新稿"))])
    )

    async def scenario() -> None:
        try:
            async with aclosing(_turn(env)) as stream:
                before = await anext(stream)
                assert before["type"] == "approval_required"
            (task,) = await service.pending_research(env.session_id)
            async with aclosing(_turn(env, task["id"])) as stream:
                after = await anext(stream)
                assert after["type"] == "approval_required"
                assert before["arguments"] != after["arguments"]
                with pytest.raises(ApiError) as caught:
                    service.submit_approval_decision(
                        env.session_id, str(before["approval_id"]), approved=True
                    )
                assert caught.value.code == ErrorCode.APPROVAL_MISSING
                assert before["approval_id"] != after["approval_id"]
                service.submit_approval_decision(
                    env.session_id, str(after["approval_id"]), approved=False
                )
            assert not (env.projects_dir / env.project_id / "notes" / "draft.md").exists()
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _stop_on_result(env: _StreamEnv) -> None:
    """用户刚看到成功便点停止，不等主模型再次开始回答。"""
    async with aclosing(_turn(env)) as stream:
        async for event in stream:
            if event["type"] == "approval_required":
                service.submit_approval_decision(
                    env.session_id, str(event["approval_id"]), approved=True
                )
            if event["type"] == "tool_result":
                assert event["ok"]
                break
    assert (env.projects_dir / env.project_id / "notes" / "draft.md").read_text() == "已核对"


def _after_note(
    messages: Sequence[ToolChatMessage], _tools: Sequence[ToolDefinition] | None
) -> ToolCompletion:
    assert messages[-1].get("tool_call_id") == "draft"
    assert "已写入笔记" in (messages[-1].get("content") or "")
    return ToolCompletion(text="已保存研究笔记。", reasoning="", tool_calls=(), usage=USAGE)


def test_stop_on_completed_note_retains_tool_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实文件已写且用户看到成功，重开时必须能从结果处接续。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _ScriptedModel([_propose(_note("已核对"))]))

    async def scenario() -> None:
        try:
            await _stop_on_result(env)
            (task,) = await service.pending_research(env.session_id)
            assert task["resumable"] and task["steps"] == 1
            async with env.session_factory() as db:
                payload = await db.scalar(select(ResearchPause.payload))
                assert payload and payload["step"]["messages"][-1]["tool_call_id"] == "draft"
                assert "approval_id" not in json.dumps(payload)
                assert await db.scalar(select(Message)) is None
            note = env.projects_dir / env.project_id / "notes" / "draft.md"
            note.write_text("人工修订")
            _patch_agent_model(monkeypatch, _ScriptedModel([_after_note]))
            events = [event async for event in _turn(env, task["id"])]
            assert [event["type"] for event in events] == ["text", "done"]
            assert note.read_text() == "人工修订"
            assert not await service.pending_research(env.session_id)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("interruption", ["oversized", "cancelled"])
def test_pause_cannot_rewind_past_unconfirmed_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interruption: str
) -> None:
    """已落盘的笔记如因超限或进程中断未存入断点，用户可以核对后放弃，不得回退。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _ScriptedModel([_propose(_note("已核对"))]))

    async def scenario() -> None:
        try:
            if interruption == "oversized":
                monkeypatch.setattr(pauses, "MAX_BYTES", 64)
                await _stop_on_result(env)
            else:
                monkeypatch.setattr(pauses, "save", AsyncMock(side_effect=asyncio.CancelledError))
                with pytest.raises(asyncio.CancelledError):
                    await _stop_on_result(env)
            note = env.projects_dir / env.project_id / "notes" / "draft.md"
            assert note.read_text() == "已核对"
            (task,) = await service.pending_research(env.session_id)
            assert task["limited"] == (interruption == "oversized")
            assert not task["resumable"] and task.get("action_unconfirmed")
            async with aclosing(_turn(env, task["id"])) as stream:
                assert (await anext(stream))["type"] == "error"
            await service.forget_research(env.session_id, task["id"])
            assert not await service.pending_research(env.session_id)
            assert note.read_text() == "已核对"
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("memory", [True, False])
def test_source_changed_while_waiting_for_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory: bool
) -> None:
    """用户校对期间项目原文已换版，旧版写作提议不能继续落盘。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _ScriptedModel([_propose(_note("旧稿"))]))

    async def scenario() -> None:
        try:
            if not memory:
                async with env.session_factory() as db:
                    await db.execute(
                        update(Session)
                        .where(Session.id == env.session_id)
                        .values(memory={"enabled": False, "brief": ""})
                    )
                    await db.commit()
            async with aclosing(_turn(env)) as stream:
                first = await anext(stream)
                async with env.session_factory() as db:
                    await db.execute(
                        update(File)
                        .where(File.id == env.file_a_id)
                        .values(parse_revision=File.parse_revision + 1)
                    )
                    await db.commit()
                service.submit_approval_decision(
                    env.session_id, str(first["approval_id"]), approved=True
                )
                async for event in stream:
                    if event["type"] in {"tool_result", "error"}:
                        assert event["type"] == "error"
                        break
                else:
                    pytest.fail("换版后的操作应中止")
            assert not (env.projects_dir / env.project_id / "notes" / "draft.md").exists()
            tasks = await service.pending_research(env.session_id)
            assert len(tasks) == int(memory)
            assert not any(item["resumable"] for item in tasks)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_single_file_approval_ignores_unrelated_reparse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单篇 A 的操作不因同项目 B 重新解析被无故拦截。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _ScriptedModel([_propose(_note("已核对")), _after_note]))

    async def scenario() -> None:
        try:
            run = service.stream_turn(env.session_id, QUESTION, mode="agent", file_id=env.file_a_id)
            async with aclosing(run) as stream:
                first = await anext(stream)
                async with env.session_factory() as db:
                    await db.execute(
                        update(File)
                        .where(File.id == env.file_b_id)
                        .values(parse_revision=File.parse_revision + 1)
                    )
                    await db.commit()
                service.submit_approval_decision(
                    env.session_id, str(first["approval_id"]), approved=True
                )
                events = [event async for event in stream]
                assert events[-1]["type"] == "done"
            note = env.projects_dir / env.project_id / "notes" / "draft.md"
            assert note.read_text() == "已核对"
            assert not await service.pending_research(env.session_id)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())
