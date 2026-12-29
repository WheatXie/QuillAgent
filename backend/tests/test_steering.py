"""在真实 ASGI、临时迁移库和离线模型之间验证运行中纠偏。"""

import asyncio
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from test_agent_approval_stream import (
    BACKEND_DIR,
    _parse_sse_text,
    _patch_agent_model,
    _setup_env,
    _wait_for_pending_approval,
    _write_note_model,
)
from test_run_traces import _client

from quill_agent.agent import graph
from quill_agent.model_providers.client import ToolCallRequest, ToolChatMessage, ToolCompletion

FORM = {"mode": "agent", "scope": "project", "content": "做个比较"}
FIRST = {"client_id": "z", "content": "只比较 A、B"}
SECOND = {"client_id": "a", "content": "改按内存占用"}
READ = ToolCompletion(
    text="",
    reasoning="",
    usage=None,
    tool_calls=(ToolCallRequest(id="list", name="list_files", arguments="{}"),),
)
DONE = ToolCompletion(text="完成", reasoning="", usage=None, tool_calls=())


class _Provider:
    """以事件屏障控制模型请求到达、结算和取消顺序。"""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        block_second: bool = False,
        answer: ToolCompletion = READ,
        failure: bool = False,
    ):
        self.seen: list[list[ToolChatMessage]] = []
        self.first, self.second, self.release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.block_second = block_second
        self.answer = answer
        self.failure = failure
        monkeypatch.setattr(graph, "complete_with_tools", self)

    async def __call__(
        self, _settings: object, messages: list[ToolChatMessage], **_kw: object
    ) -> ToolCompletion:
        self.seen.append(list(messages))
        if len(self.seen) == 1:
            self.first.set()
            await self.release.wait()
            if self.failure:
                raise RuntimeError("sensitive_failure")
            return self.answer
        if self.block_second and len(self.seen) == 2:
            self.second.set()
            await asyncio.Event().wait()
        return DONE


def test_received_before_applied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """并发重发只占一个序号，下一次请求按接收顺序恰好带一次，公开数据不含原文。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _Provider(monkeypatch)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await model.first.wait()
            run_id = (await client.get(session + "/runs")).json()[0]["run_id"]
            path = session + f"/runs/{run_id}/steer"
            requests = await asyncio.gather(*(client.post(path, json=FIRST) for _ in range(3)))
            assert [r.json() for r in requests] == [
                {"sequence": 1, "run_id": run_id, "status": "received", "step": None}
            ] * 3
            assert (await client.post(path, json=SECOND)).json()["sequence"] == 2
            assert [r["status"] for r in (await client.get(path)).json()] == ["received"] * 2
            model.release.set()
            response = await task
            events = _parse_sse_text(response.text)
            assert events[-1]["type"] == "done"
            assert [
                (e["sequence"], e["status"], e["step"]) for e in events if e["type"] == "steering"
            ] == [
                (1, "received", None),
                (2, "received", None),
                (1, "applied", 2),
                (2, "applied", 2),
            ]
            assert [r["content"] for r in (await client.get(path)).json()] == [
                FIRST["content"],
                SECOND["content"],
            ]
            assert (
                FIRST["content"]
                not in response.text
                + (await client.get(path.removesuffix("/steer") + "/export")).text
            )
        await env.engine.dispose()

    asyncio.run(scenario())
    assert len(model.seen) == 2
    assert [m["content"] for m in model.seen[1] if m["role"] == "user"] == [
        FORM["content"],
        FIRST["content"],
        SECOND["content"],
    ]


def test_steer_revokes_waiting_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """纠偏立即停下旧提议，即使旧窗口尝试放行。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    _patch_agent_model(monkeypatch, _write_note_model())

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            approval = await _wait_for_pending_approval(env.session_id)
            run_id = (await client.get(session + "/runs")).json()[0]["run_id"]
            path = session + f"/runs/{run_id}/steer"
            assert (await client.post(path, json=FIRST)).json()["status"] == "received"
            old = await client.post(session + f"/approvals/{approval}", json={"approved": True})
            assert old.status_code in {404, 409}
            events = _parse_sse_text((await task).text)
            assert events[-1]["type"] == "done"
            assert [e["approved"] for e in events if e["type"] == "approval_resolved"] == [False]
            assert (await client.get(path)).json()[0]["step"] == 2
            assert not list(env.projects_dir.rglob("*.md"))
        await env.engine.dispose()

    asyncio.run(scenario())


def test_only_resume_inherits_adopted_constraints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消后只在明确选择原断点时恢复已采用约束，未采用内容仅供手动取回。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _Provider(monkeypatch, block_second=True)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(6):
            stream = session + "/turns/stream?trace=true"
            task = asyncio.create_task(client.post(stream, json=FORM))
            await model.first.wait()
            path = session + "/runs/" + (await client.get(session + "/runs")).json()[0]["run_id"]
            assert (await client.post(path + "/steer", json=FIRST)).is_success
            model.release.set()
            await model.second.wait()
            assert (await client.post(path + "/steer", json=SECOND)).is_success
            assert (await client.post(path + "/cancel")).is_success
            await task
            assert (await client.post(path + "/steer", json=FIRST)).status_code == 409
            await env.engine.dispose()
            rows = (await client.get(path + "/steer")).json()
            assert [r["status"] for r in rows] == ["applied", "unapplied"]
            assert rows[1]["content"] == SECOND["content"]
            pause = (await client.get(session + "/paused")).json()[0]["id"]
            assert (await client.post(stream, json={**FORM, "resume_id": pause})).is_success
            assert (await client.post(stream, json=FORM)).is_success
        await env.engine.dispose()

    asyncio.run(scenario())
    assert [m["content"] for m in model.seen[2] if m["role"] == "user"] == [
        FORM["content"],
        FIRST["content"],
    ]
    assert FIRST["content"] not in str(model.seen[3])
    assert SECOND["content"] not in str(model.seen[3])


@pytest.mark.parametrize("failure", [False, True])
def test_last_request_never_claims_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: bool
) -> None:
    """最后一次模型调用进行中收到的文字可查，结束和异常均不补算未发生的下一步。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _Provider(monkeypatch, answer=DONE, failure=failure)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await model.first.wait()
            run_id = (await client.get(session + "/runs")).json()[0]["run_id"]
            path = session + f"/runs/{run_id}/steer"
            assert (await client.post(path, json=FIRST)).is_success
            assert (await client.post(path, json={**FIRST, "content": "冲突"})).status_code == 409
            wrong = path.replace(env.session_id, "wrong-session")
            assert (await client.post(wrong, json=FIRST)).status_code == 409
            assert (await client.get(wrong)).status_code == 404
            model.release.set()
            response = await task
            events = _parse_sse_text(response.text)
            assert events[-1]["type"] == ("error" if failure else "done")
            assert [e["status"] for e in events if e["type"] == "steering"] == [
                "received",
                "unapplied",
            ]
            assert "sensitive_failure" not in response.text
            assert (await client.post(path, json=SECOND)).status_code == 409
            assert (await client.get(path)).json()[0]["status"] == "unapplied"
        await env.engine.dispose()

    asyncio.run(scenario())


def test_upgrade_preserves_existing_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """对已含会话数据的临时库执行降级再升级，原会话能继续问答。"""
    env = _setup_env(tmp_path, monkeypatch)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    revision = ScriptDirectory.from_config(cfg).get_revision("21c7cacc5183")
    assert revision and isinstance(revision.down_revision, str)
    asyncio.run(env.engine.dispose())
    command.downgrade(cfg, revision.down_revision)
    command.upgrade(cfg, "head")
    model = _Provider(monkeypatch, answer=DONE)
    model.release.set()

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            response = await client.post(f"/api/sessions/{env.session_id}/turns/stream", json=FORM)
            assert _parse_sse_text(response.text)[-1]["type"] == "done"
        await env.engine.dispose()

    asyncio.run(scenario())


def test_only_bounded_valid_submissions_are_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """拒绝非法正文、过量输入和错轮投递，达到上限仍可重试原指令。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _Provider(monkeypatch, answer=DONE)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await model.first.wait()
            run_id = (await client.get(session + "/runs")).json()[0]["run_id"]
            path = session + f"/runs/{run_id}/steer"
            assert (await client.post(session + "/runs/old/steer", json=FIRST)).status_code == 409
            for text in ("\x00", " ", "x" * 2001):
                assert (await client.post(path, json={**FIRST, "content": text})).status_code == 422
            for i in range(16):
                assert (await client.post(path, json={**FIRST, "client_id": str(i)})).json()[
                    "sequence"
                ] == i + 1
            assert (await client.post(path, json=FIRST)).status_code == 409
            assert (await client.post(path, json={**FIRST, "client_id": "0"})).json()[
                "sequence"
            ] == 1
            model.release.set()
            await task
        await env.engine.dispose()

    asyncio.run(scenario())
