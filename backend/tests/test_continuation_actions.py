"""离线演练。研究暂停后只接回已完成的工作，旧授权不能批准新的操作。"""

import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_agent_approval_stream import (
    USAGE,
    _patch_agent_model,
    _ScriptedModel,
    _setup_env,
    _StreamEnv,
)

from quill_agent.agent import pauses, service
from quill_agent.agent.tools import EvidenceRegistry, ToolContext, execute_tool
from quill_agent.db.engine import build_engine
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


async def _retry_note(env: _StreamEnv, task_id: str, *, approve: bool) -> None:
    """恢复时模型重新提议同名笔记。第二次审批期间另一个窗口编辑了文件。"""
    async with aclosing(_turn(env, task_id)) as stream:
        first = await anext(stream)
        assert first["type"] == "approval_required" and "同名" in str(first["reason"])
        if not approve:
            return
        note = env.projects_dir / env.project_id / "notes" / "draft.md"
        note.write_text("另一窗口的人工修订")
        service.submit_approval_decision(env.session_id, str(first["approval_id"]), approved=True)
        async for event in stream:
            if event["type"] == "tool_result":
                assert not event["ok"] and event["error"] == "note_exists"
                assert "未改动" in str(event["summary"])
                break
        else:
            pytest.fail("同名笔记必须报告冲突")
    assert note.read_text() == "另一窗口的人工修订"


async def _finish_after_conflict(
    env: _StreamEnv, task_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """即使模型误把最早的成功用在最后一次，恢复后的回复仍以实际冲突为准。"""
    stale = ToolCompletion(text="已覆盖笔记。", reasoning="", tool_calls=(), usage=USAGE)
    _patch_agent_model(monkeypatch, _ScriptedModel([stale]))
    events = [event async for event in _turn(env, task_id)]
    assert [event["type"] for event in events] == ["text", "done"]
    assert "原文件未改动" in str(events[0]["delta"])
    assert not await service.pending_research(env.session_id)


def test_note_conflict_after_restart_and_multiple_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首次成功后重开 SQLite，两次恢复均重新审批，原件和新的断点都要保留。"""
    env = _setup_env(tmp_path, monkeypatch)
    retry = replace(_note("旧稿"), id="repeat")
    _patch_agent_model(monkeypatch, _ScriptedModel([_propose(_note("已核对")), _propose(retry)]))

    async def scenario() -> None:
        try:
            await _stop_on_result(env)
            (first,) = await service.pending_research(env.session_id)
        finally:
            await env.engine.dispose()
        engine = build_engine(str(env.engine.url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(service, "SessionFactory", factory)
        try:
            await _retry_note(env, first["id"], approve=False)
            (second,) = await service.pending_research(env.session_id)
            assert second["id"] != first["id"] and second["steps"] == 1
            await _retry_note(env, second["id"], approve=True)
            (last,) = await service.pending_research(env.session_id)
            assert last["id"] != second["id"] and last["steps"] == 2 and last["resumable"]
            async with factory() as db:
                payload = await db.scalar(select(ResearchPause.payload))
                assert payload and payload["step"]["tool_trace"][-1]["error"] == "note_exists"
                assert await db.scalar(select(Message)) is None
            await _finish_after_conflict(env, last["id"], monkeypatch)
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_first_write_cannot_replace_a_manual_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """纯手写文件从未出现在断点里，首次批准同名写入也必须保留原件。"""
    env = _setup_env(tmp_path, monkeypatch)
    note = env.projects_dir / env.project_id / "notes" / "draft.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    original = "手工笔记\r\n".encode()
    note.write_bytes(original)
    answer = ToolCompletion(text="同名冲突。", reasoning="", tool_calls=(), usage=USAGE)
    _patch_agent_model(monkeypatch, _ScriptedModel([_propose(_note("新稿")), answer]))

    async def scenario() -> None:
        try:
            async with aclosing(_turn(env)) as stream:
                first = await anext(stream)
                assert first["type"] == "approval_required"
                service.submit_approval_decision(
                    env.session_id, str(first["approval_id"]), approved=True
                )
                events = [event async for event in stream]
            assert events[-1]["type"] == "done" and "同名笔记已存在" in str(events[-2]["delta"])
            assert note.read_bytes() == original and list(note.parent.iterdir()) == [note]
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_simultaneous_note_creation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """两个互不共享会话锁的请求都已写好草稿，只能发布其中一份完整的内容。"""
    ctx = ToolContext(project_id="paper", projects_dir=tmp_path)
    target = tmp_path / "paper" / "notes" / "read.md"
    ready = Barrier(2, timeout=5)
    publish = Path.hardlink_to

    def together(dest: Path, source: str) -> None:
        assert dest == target and not dest.exists()
        ready.wait()
        publish(dest, source)

    monkeypatch.setattr(Path, "hardlink_to", together)

    async def scenario() -> None:
        proposals = [("read", "第一份" * 100), ("read.md", "第二份" * 200)]
        results = await asyncio.gather(
            *(
                execute_tool(
                    "write_note", {"filename": name, "content": body}, ctx, EvidenceRegistry()
                )
                for name, body in proposals
            )
        )
        (winner,) = [i for i, result in enumerate(results) if result.ok]
        assert results[1 - winner].error == "note_exists"
        assert target.read_text() == proposals[winner][1]
        assert list(target.parent.iterdir()) == [target]

    asyncio.run(scenario())


def test_note_publish_failure_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不支持硬链接时停止写入，避免留下空笔记，也不向模型发送本机错误。"""
    ctx = ToolContext(project_id="paper", projects_dir=tmp_path)

    def fail(_dest: Path, _source: str) -> None:
        raise OSError("private-local-path")

    monkeypatch.setattr(Path, "hardlink_to", fail)
    args = {"filename": "read", "content": "第一份"}
    result = asyncio.run(execute_tool("write_note", args, ctx, EvidenceRegistry()))
    assert not result.ok and result.error == "note_unavailable"
    assert "private-local-path" not in result.content
    assert not list((tmp_path / "paper" / "notes").iterdir())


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
