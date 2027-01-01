"""在真实 ASGI、临时迁移库和离线模型之间验证运行中纠偏。"""

import asyncio
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from test_agent_approval_stream import (
    BACKEND_DIR,
    USAGE,
    _parse_sse_text,
    _patch_agent_model,
    _setup_env,
    _wait_for_pending_approval,
    _write_note_model,
)
from test_run_traces import _client

from quill_agent.agent import graph, service
from quill_agent.model_providers.client import ToolCallRequest, ToolChatMessage, ToolCompletion

FORM = {"mode": "agent", "scope": "project", "content": "做个比较"}
NOTE_FORM = {**FORM, "content": "做个比较并保存笔记"}
FIRST = {"client_id": "z", "content": "只比较 A、B"}
SECOND = {"client_id": "a", "content": "改按内存占用"}
READ = ToolCompletion(
    text="",
    reasoning="",
    usage=None,
    tool_calls=(ToolCallRequest(id="list", name="list_files", arguments="{}"),),
)
DONE = ToolCompletion(text="完成", reasoning="", usage=USAGE, tool_calls=())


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
        self.release_second = asyncio.Event()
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
            await self.release_second.wait()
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
    model = _write_note_model()
    _patch_agent_model(monkeypatch, model)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(session + "/turns/stream?trace=true", json=NOTE_FORM)
            )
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
            base = ("list_files", "search_project", "read_file")
            assert model.offered == [(*base, "write_note"), base]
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
    monkeypatch.setattr(service, "PROJECT_MAX_STEPS", 1)
    model = _Provider(monkeypatch, block_second=True, failure=failure)
    if not failure:
        model.release.set()

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await (model.first if failure else model.second).wait()
            run_id = (await client.get(session + "/runs")).json()[0]["run_id"]
            path = session + f"/runs/{run_id}/steer"
            assert (await client.post(path, json=FIRST)).is_success
            assert (await client.post(path, json={**FIRST, "content": "冲突"})).status_code == 409
            wrong = path.replace(env.session_id, "wrong-session")
            assert (await client.post(wrong, json=FIRST)).status_code == 409
            assert (await client.get(wrong)).status_code == 404
            (model.release if failure else model.release_second).set()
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
    assert len(model.seen) == (1 if failure else 2)
    assert FIRST["content"] not in str(model.seen)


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


async def _assert_delivery_times(client: httpx.AsyncClient, path: str) -> None:
    rows = (await client.get(path)).json()
    assert [r["status"] for r in rows] == ["applied", "unapplied"]
    assert rows[0]["step"] == 2
    assert rows[0]["received_at"] < rows[0]["applied_at"]
    assert rows[1]["received_at"] and rows[1]["applied_at"] is None


def test_one_extra_decision_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无工具候选终答只让位一次。两个真实请求计费，不虚增工具步数或泄露旧答案。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    old = ToolCompletion(text="旧答案", reasoning="私有推理", usage=USAGE, tool_calls=())
    model = _Provider(monkeypatch, block_second=True, answer=old)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(4):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await model.first.wait()
            run = session + "/runs/" + (await client.get(session + "/runs")).json()[0]["run_id"]
            path = run + "/steer"
            assert (await client.post(path, json=FIRST)).is_success
            model.release.set()
            await model.second.wait()
            assert (await client.post(path, json=SECOND)).is_success
            model.release_second.set()
            response = await task
            receipt = _parse_sse_text(response.text)[-1]["assistant"]["research_context"]
            assert receipt["total_tokens"] == 60 and receipt["steps"] == 0
            await _assert_delivery_times(client, path)
            detail = await client.get(run)
            assert [n["tokens"] for n in detail.json()["nodes"] if n["kind"] == "model"] == [30, 30]
            assert not any(
                t in response.text + detail.text
                for t in [old.text, old.reasoning, FIRST["content"]]
            )
        await env.engine.dispose()

    asyncio.run(scenario())
    assert len(model.seen) == 2
    assert model.seen[1][-1] == {"role": "user", "content": FIRST["content"]}
    assert old.text not in str(model.seen[1])


def test_total_correction_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """一次研究投递的指令总量不超过 4096 字，已采用部分仍占预算。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _Provider(monkeypatch, block_second=True)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await model.first.wait()
            path = (
                session
                + "/runs/"
                + (await client.get(session + "/runs")).json()[0]["run_id"]
                + "/steer"
            )
            for key in ["a", "b"]:
                assert (
                    await client.post(path, json={"client_id": key, "content": "甲" * 2000})
                ).is_success
            model.release.set()
            await model.second.wait()
            assert (
                await client.post(path, json={"client_id": "c", "content": "乙" * 97})
            ).status_code == 409
            assert (
                await client.post(path, json={"client_id": "c", "content": "乙" * 96})
            ).is_success
            model.release_second.set()
            await task
        await env.engine.dispose()

    asyncio.run(scenario())


def test_cancel_racing_approval_and_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """审批、纠偏和停止并发到达时，尚未发出的写操作没有副作用。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    _patch_agent_model(monkeypatch, _write_note_model())

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(session + "/turns/stream?trace=true", json=NOTE_FORM)
            )
            approval = await _wait_for_pending_approval(env.session_id)
            run = session + "/runs/" + (await client.get(session + "/runs")).json()[0]["run_id"]
            submitted, stop, _ = await asyncio.gather(
                client.post(run + "/steer", json=FIRST),
                client.post(run + "/cancel"),
                client.post(session + f"/approvals/{approval}", json={"approved": True}),
            )
            assert stop.is_success
            events = _parse_sse_text((await task).text)
            assert not any(e["type"] == "tool_call" or e.get("status") == "applied" for e in events)
            assert not list(env.projects_dir.rglob("*.md"))
            assert submitted.status_code in {200, 409}
            if submitted.is_success:
                assert (await client.get(run + "/steer")).json()[0]["status"] == "unapplied"
        await env.engine.dispose()

    asyncio.run(scenario())


def test_empty_history_after_rejected_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无指令的同会话研究轮可查空列表，错会话、未知或已删运行仍不可查。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    _patch_agent_model(monkeypatch, _write_note_model())

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(session + "/turns/stream?trace=true", json=NOTE_FORM)
            )
            approval = await _wait_for_pending_approval(env.session_id)
            run_id = (await client.get(session + "/runs")).json()[0]["run_id"]
            run = session + f"/runs/{run_id}"
            path = run + "/steer"
            assert (await client.get(path)).json() == []
            assert (
                await client.post(session + f"/approvals/{approval}", json={"approved": False})
            ).is_success
            assert _parse_sse_text((await task).text)[-1]["type"] == "done"
            await env.engine.dispose()
            result = await client.get(path)
            assert result.status_code == 200 and result.json() == []
            assert (await client.post(path, json=FIRST)).status_code == 409
            assert (await client.get(path.replace(env.session_id, "other"))).status_code == 404
            assert (await client.get(path.replace(run_id, "unknown"))).status_code == 404
            assert (await client.delete(run)).is_success
            assert (await client.get(path)).status_code == 404
        await env.engine.dispose()

    asyncio.run(scenario())


def test_client_order_across_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """连续两轮都按 2、1、2 到达，重试不重复采用，断点按轮次再按序号恢复。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    stream = session + "/turns/stream?trace=true"

    async def scenario() -> None:
        form = FORM.copy()
        expected = []
        async with _client() as client, asyncio.timeout(8):
            for prefix in ("甲", "乙"):
                model = _Provider(monkeypatch, block_second=True)
                task = asyncio.create_task(client.post(stream, json=form))
                await model.first.wait()
                run = session + "/runs/" + (await client.get(session + "/runs")).json()[0]["run_id"]
                path = run + "/steer"
                for i in (2, 1, 2):
                    body = {
                        "client_id": str(3 - i),
                        "client_sequence": i,
                        "content": f"{prefix}{i}",
                    }
                    assert (await client.post(path, json=body)).json()["sequence"] == i
                model.release.set()
                await model.second.wait()
                expected.extend([prefix + "1", prefix + "2"])
                assert [m["content"] for m in model.seen[1][-len(expected) :]] == expected
                assert (await client.post(run + "/cancel")).is_success
                events = _parse_sse_text((await task).text)
                assert [
                    (e["sequence"], e["status"]) for e in events if e["type"] == "steering"
                ] == [(2, "received"), (1, "received"), (1, "applied"), (2, "applied")]
                rows = (await client.get(path)).json()
                assert [r["content"] for r in rows] == expected[-2:]
                assert rows[1]["received_at"] < rows[0]["received_at"]
                form = {
                    **FORM,
                    "resume_id": (await client.get(session + "/paused")).json()[0]["id"],
                }
            assert (await client.post(stream, json=form)).is_success
            assert [m["content"] for m in model.seen[-1][-len(expected) :]] == expected
        await env.engine.dispose()

    asyncio.run(scenario())


def test_sequence_validation_and_gap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """缺 2 时不发布旧答案，也不采用 1 或 3，数据库重连后仍可核对。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _Provider(monkeypatch, answer=DONE)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await model.first.wait()
            path = (
                session
                + "/runs/"
                + (await client.get(session + "/runs")).json()[0]["run_id"]
                + "/steer"
            )
            for value in (0, -1, 17, True, "1", 1.0, None):
                assert (
                    await client.post(path, json={**FIRST, "client_sequence": value})
                ).status_code == 422
            first = {**FIRST, "client_sequence": 1}
            assert (await client.post(path, json=first)).is_success
            for bad in (
                FIRST,
                SECOND,
                {**first, "content": "冲突"},
                {**first, "client_sequence": 2},
                {**SECOND, "client_sequence": 1},
            ):
                assert (await client.post(path, json=bad)).json()["code"] == 40942
            assert (await client.post(path, json={**SECOND, "client_sequence": 3})).is_success
            model.release.set()
            response = await task
            events = _parse_sse_text(response.text)
            assert events[-1]["type"] == "error" and "缺少前序" in events[-1]["message"]
            assert [e["missing_sequence"] for e in events if e.get("status") == "unapplied"] == [
                2,
                2,
            ]
            assert FIRST["content"] not in response.text
            await env.engine.dispose()
            rows = (await client.get(path)).json()
            assert [(r["sequence"], r["missing_sequence"], r["status"]) for r in rows] == [
                (1, 2, "unapplied"),
                (3, 2, "unapplied"),
            ]
            assert (
                await client.post(path, json={**FIRST, "client_sequence": 2})
            ).status_code == 409
        await env.engine.dispose()

    asyncio.run(scenario())
    assert len(model.seen) == 1


def test_gap_revokes_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """只有后序到达也立即撤销审批，下一次决策前退出。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _write_note_model()
    _patch_agent_model(monkeypatch, model)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(
                client.post(session + "/turns/stream?trace=true", json=NOTE_FORM)
            )
            await _wait_for_pending_approval(env.session_id)
            path = (
                session
                + "/runs/"
                + (await client.get(session + "/runs")).json()[0]["run_id"]
                + "/steer"
            )
            assert (await client.post(path, json={**SECOND, "client_sequence": 16})).json()[
                "status"
            ] == "received"
            events = _parse_sse_text((await task).text)
            assert events[-1]["type"] == "error" and "缺少前序" in events[-1]["message"]
            assert [e["approved"] for e in events if e["type"] == "approval_resolved"] == [False]
            assert (await client.get(path)).json()[0]["missing_sequence"] == 1
            assert model.call_count == 1 and not list(env.projects_dir.rglob("*.md"))
        await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("gap", [True, False])
def test_cancel_precedes_sequence_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gap: bool
) -> None:
    """取消先于下一次决策。旧式投递同样拒绝中途切换排序方式。"""
    env = _setup_env(tmp_path, monkeypatch)
    session = f"/api/sessions/{env.session_id}"
    model = _Provider(monkeypatch)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await model.first.wait()
            run = session + "/runs/" + (await client.get(session + "/runs")).json()[0]["run_id"]
            ordered = {**SECOND, "client_sequence": 2}
            path = run + "/steer"
            assert (await client.post(path, json=ordered if gap else FIRST)).is_success
            assert (await client.post(path, json=FIRST if gap else ordered)).json()["code"] == 40942
            assert (await client.post(run + "/cancel")).is_success
            assert "缺少前序" not in (await task).text
            (row,) = (await client.get(path)).json()
            assert row["status"] == "unapplied"
            assert row.get("missing_sequence") == (1 if gap else None)
        await env.engine.dispose()

    asyncio.run(scenario())
