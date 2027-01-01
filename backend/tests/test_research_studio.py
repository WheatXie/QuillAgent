"""合成 PDF 通过会话、研究图与工作台往返。仅替换模型边界并封锁外网。"""

import asyncio
import json
from collections.abc import Sequence
from functools import partial
from typing import Any

import httpx
import pytest
from helpers import block, line
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Message, Receive, Scope, Send
from test_agent_approval_stream import (
    USAGE,
    _parse_sse_text,
    _patch_agent_model,
    _ScriptedModel,
    _StreamEnv,
    _write_blocks,
)
from test_agent_graph import _make_doc, _paper_b_blocks
from test_paper_studio import _client as _studio_client
from test_paper_studio import desk as paper_desk
from test_reading_context import _save
from test_reading_context import offline as block_network
from test_studio_assistant import _mock, _tool
from test_visual_reading import _paper
from test_visual_reading import requests_seen as vision_requests

from quill_agent.agent import graph, pauses, service, studio_tools, tracing
from quill_agent.db.models import PaperLayer, utcnow
from quill_agent.main import app
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.studio import store
from quill_agent.studio.types import Content, CreatedBy, Snapshot

desk = paper_desk
offline = block_network
requests_seen = vision_requests


def _call(name: str, **args: object) -> ToolCompletion:
    return ToolCompletion(
        "", "不公开推理", (ToolCallRequest("untrusted", name, json.dumps(args)),), USAGE
    )


def _client(env: _StreamEnv) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=f"http://test/api/sessions/{env.session_id}/",
    )


def _body(env: _StreamEnv, question: str) -> dict[str, Any]:
    return {
        "content": question,
        "scope": "project",
        "mode": "agent",
        "active_file_id": env.file_a_id,
    }


@pytest.mark.parametrize("forged", [False, True])
def test_read_annotations_bound_to_active_file(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, forged: bool
) -> None:
    """只读不触发审批，工具可见性和执行权限都由宿主限定。"""
    calls: list[Sequence[ToolChatMessage]] = []
    offered: list[set[str]] = []

    def respond(
        messages: Sequence[ToolChatMessage], tools: Sequence[ToolDefinition] | None
    ) -> ToolCompletion:
        calls.append(messages)
        offered.append({item["function"]["name"] for item in tools or ()})
        if len(calls) == 1:
            return _call("read_annotations", **({"file_id": desk.file_b_id} if forged else {}))
        return ToolCompletion(
            '{"answer":"右边是第二处标记","evidence_insufficient":false}', "", (), USAGE
        )

    _patch_agent_model(monkeypatch, _ScriptedModel([respond]))

    async def run() -> None:
        async with _client(desk) as api:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as studio:
                await _save(studio, desk)
            result = await api.post("turns/stream", json=_body(desk, "看看右边那几笔"))
            events = _parse_sse_text(result.raise_for_status().text)
            assert "read_annotations" in offered[0] and "propose_studio" not in offered[0]
            assert "私密" not in str(calls[0])
            assert ("私密左侧" in str(calls[1])) is not forged
            assert "私密" not in result.text and "不公开推理" not in result.text
            event = next(e for e in events if e["type"] == "tool_result")
            assert event["name"] == "read_annotations" and event["ok"] is not forged
            assert not any(e["type"] == "approval_required" for e in events)
            assert ("右边是第二处标记" in result.text) is not forged
        await desk.engine.dispose()

    asyncio.run(run())


def _streaming_client(env: _StreamEnv, queue: asyncio.Queue[dict[str, Any]]) -> httpx.AsyncClient:
    """在真实 ASGI send 边界读取审批卡，HTTP 客户端仍等待完整 SSE。"""

    async def pipe(scope: Scope, receive: Receive, send: Send) -> None:
        async def capture(message: Message) -> None:
            if message["type"] == "http.response.body":
                for event in _parse_sse_text(message.get("body", b"").decode()):
                    if event["type"] == "approval_required":
                        queue.put_nowait(event)
            await send(message)

        await app(scope, receive, capture)

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=pipe),
        base_url=f"http://test/api/sessions/{env.session_id}/",
    )


async def _preview(
    api: httpx.AsyncClient,
    queue: asyncio.Queue[dict[str, Any]],
    body: dict[str, Any],
    *,
    resumable: bool = False,
) -> tuple[asyncio.Task[httpx.Response], dict[str, Any]]:
    task = asyncio.create_task(
        api.post("turns/stream", params={"trace": True, "resumable": resumable}, json=body)
    )
    waiting = asyncio.create_task(queue.get())
    completed, _ = await asyncio.wait(
        [waiting, task], return_when=asyncio.FIRST_COMPLETED, timeout=4
    )
    if waiting not in completed:
        waiting.cancel()
        if not task.done():
            task.cancel()
            pytest.fail("未收到审批")
        pytest.fail(f"未收到审批 {task.result().text[-800:]}")
    return task, waiting.result()


@pytest.mark.parametrize("approved", [True, False])
def test_review_before_commit(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, approved: bool
) -> None:
    """Studio 实际预演先到 HTTP，再按唯一审批号确认或拒绝。"""
    _patch_agent_model(
        monkeypatch, _ScriptedModel([_call("propose_studio", action="annotate", page=1)])
    )
    sent = _mock(
        monkeypatch, _tool({"op": "annotate", "line": 1, "quote": "Original", "text": "术语说明"})
    )

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            body = _body(desk, "请给第1页的 Original 添加一条批注")
            task, event = await _preview(api, queue, body)
            preview = event["preview"]
            assert preview["file_id"] == desk.file_a_id and preview["version"] == 1
            step = preview["steps"][0]
            assert (
                step["page"] == 1
                and step["after"] == "术语说明"
                and step["before"] == "Original"
                and step["box"]
            )
            assert "image_png_base64" not in str(sent)
            pending = (await paper.get("notes/archive")).json()
            assert pending["busy"] and pending["content"]["items"] == []
            url = "approvals/" + event["approval_id"]
            (await api.post(url, json={"approved": approved})).raise_for_status()
            result = await asyncio.wait_for(task, 4)
            assert "lease" not in result.text and "不公开推理" not in result.text
            events = _parse_sse_text(result.text)
            assert not [e for e in events if e["type"] == "error"], result.text[-350:]
            assert next(e for e in events if e["type"] == "tool_result")["ok"] is approved
            done = next(e for e in events if e["type"] == "done")
            assert ("已采纳" if approved else "未采纳") in done["assistant"]["content"]
            saved = (await paper.get("notes/archive")).json()
            assert not saved["busy"] and saved["version"] == 1 + approved
            assert len(saved["content"]["items"]) == int(approved)
            assert (await api.post(url, json={"approved": True})).status_code in (404, 409)
        await desk.engine.dispose()

    asyncio.run(run())


def _gate_commit(
    monkeypatch: pytest.MonkeyPatch, *, committed: bool
) -> tuple[asyncio.Event, asyncio.Event]:
    reached, release = asyncio.Event(), asyncio.Event()
    original = store.commit

    async def gated(
        db: AsyncSession, row: PaperLayer, content: Content, actor: CreatedBy
    ) -> Snapshot:
        if actor != "agent":
            return await original(db, row, content, actor)
        snapshot = await original(db, row, content, actor) if committed else None
        reached.set()
        await asyncio.wait_for(release.wait(), 3)
        return snapshot if snapshot is not None else await original(db, row, content, actor)

    monkeypatch.setattr(store, "commit", gated)
    return reached, release


async def _run_cancel_at_commit_boundary(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, *, committed: bool
) -> None:
    reached, release = _gate_commit(monkeypatch, committed=committed)
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    try:
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            task, event = await _preview(
                api, queue, _body(desk, "请给第1页的 Original 添加一条批注")
            )
            assert not reached.is_set()
            run_id = (await api.get("runs")).json()[0]["run_id"]
            url = f"approvals/{event['approval_id']}"
            (await api.post(url, json={"approved": True})).raise_for_status()
            await asyncio.wait_for(reached.wait(), 3)
            cancel = await api.post(f"runs/{run_id}/cancel")
            release.set()
            result = await asyncio.wait_for(task, 3)
            events = _parse_sse_text(result.text)
            if committed:
                assert cancel.status_code == 409 and cancel.json()["code"] == 40945
                assert next(e for e in events if e["type"] == "tool_result")["ok"] is True
                assert sum(e["type"] == "done" for e in events) == 1
            else:
                assert cancel.status_code == 200
                assert not any(e["type"] == "done" for e in events)
                assert not any(e["type"] == "tool_result" and e.get("ok") for e in events)
            saved = (await paper.get("notes/archive")).json()
            assert not saved["busy"] and saved["version"] == 1 + committed
            assert len(saved["content"]["items"]) == int(committed)
    finally:
        release.set()
        await desk.engine.dispose()


@pytest.mark.parametrize("committed", [False, True])
def test_studio_cancel_at_commit_boundary(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, committed: bool
) -> None:
    """验证提交前取消可撤销落盘，提交后取消返回结算中并完整收尾。"""
    _patch_agent_model(
        monkeypatch, _ScriptedModel([_call("propose_studio", action="annotate", page=1)])
    )
    _mock(
        monkeypatch, _tool({"op": "annotate", "line": 1, "quote": "Original", "text": "术语说明"})
    )
    asyncio.run(_run_cancel_at_commit_boundary(desk, monkeypatch, committed=committed))


@pytest.mark.parametrize(
    ("action", "prompt", "operation"),
    [
        (
            "draw",
            "在第1页加个红框",
            {"op": "draw", "shape": "box", "points": [[0.4, 0.4], [0.6, 0.6]], "ink": "rose"},
        ),
        (
            "illustrate",
            "在第1页手绘一只猫",
            {"op": "illustrate", "motif": "cat", "ink": "jade", "center": [0.5, 0.5]},
        ),
        (
            "edit",
            "把草稿的 FlashAttention 润色为 Fast attention",
            {"op": "replace", "old": "FlashAttention", "text": "Fast attention"},
        ),
    ],
)
def test_natural_studio_actions(
    desk: _StreamEnv,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    prompt: str,
    operation: dict[str, Any],
) -> None:
    """图形、手绘和草稿都先生成实际差异，不默认发送整页。"""
    offered: list[set[str]] = []

    def choose(
        _messages: Sequence[ToolChatMessage], tools: Sequence[ToolDefinition] | None
    ) -> ToolCompletion:
        assert "私密左侧" not in str(_messages)
        offered.append({t["function"]["name"] for t in tools or ()})
        return _call("propose_studio", action=action, page=1)

    _patch_agent_model(monkeypatch, _ScriptedModel([choose]))

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as studio:
                await _save(studio, desk)
            kind = "draft" if action == "edit" else "notes"
            if kind == "draft":
                base = (await paper.post("draft/open")).raise_for_status().json()
                operation["id"] = base["content"]["blocks"][0]["id"]
            sent = _mock(monkeypatch, _tool(operation))
            body = _body(desk, prompt)
            body.pop("mode")
            task, event = await _preview(api, queue, body)
            assert "propose_studio" in offered[0] and len(offered) == 1
            step = event["preview"]["steps"][0]
            assert step["operation"] == operation["op"]
            assert "Original page" not in str(sent) and "image_png_base64" not in str(sent)
            assert step["box"] if kind == "notes" else step["after"] == "Fast attention"
            await api.post("approvals/" + event["approval_id"], json={"approved": True})
            assert "已采纳" in (await asyncio.wait_for(task, 4)).text
            saved = (await paper.get(kind + "/archive")).json()
            assert saved["version"] == (2 if kind == "draft" else 3) and not saved["busy"]
        await desk.engine.dispose()

    asyncio.run(run())


async def _act(
    case: str,
    api: httpx.AsyncClient,
    desk: _StreamEnv,
    approval: str,
    task: asyncio.Task[httpx.Response],
) -> None:
    if case == "reject_tamper":
        response = await api.post(approval, json={"approved": True, "content": {"items": []}})
        assert response.status_code in (400, 422)
        await api.post(approval, json={"approved": False})
    elif case == "disconnect":
        task.cancel()
    elif case == "stop":
        runs = (await api.get("runs")).json()
        (await api.post("runs/" + runs[0]["run_id"] + "/cancel")).raise_for_status()
    else:
        if case == "file_changed":
            (desk.projects_dir / desk.project_id / "flash_attention.pdf").write_bytes(b"changed")
        else:
            async with desk.session_factory() as db:
                await db.execute(
                    update(PaperLayer)
                    .where(PaperLayer.file_id == desk.file_a_id)
                    .values(lease_until=utcnow())
                )
                await db.commit()
        await api.post(approval, json={"approved": True})


@pytest.mark.parametrize("case", ["reject_tamper", "stop", "disconnect", "file_changed", "expired"])
def test_lease_and_terminal_boundaries(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """网络断开、显式停止、超期和换版都只能丢弃预演，不改变纸面。"""
    _patch_agent_model(
        monkeypatch, _ScriptedModel([_call("propose_studio", action="annotate", page=1)])
    )
    _mock(
        monkeypatch, _tool({"op": "annotate", "line": 1, "quote": "Original", "text": "私密候选"})
    )

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            task, event = await _preview(api, queue, _body(desk, "添加批注"))
            approval = "approvals/" + event["approval_id"]
            await _act(case, api, desk, approval, task)
            if case == "disconnect":
                with pytest.raises(asyncio.CancelledError):
                    await task
                async with asyncio.timeout(1):
                    while (await paper.get("notes/archive")).json()["busy"]:  # noqa: ASYNC110  只能通过 HTTP 观察断开后的异步回收
                        await asyncio.sleep(0.01)
            else:
                output = await asyncio.wait_for(task, 4)
                assert "已采纳" not in output.text
            saved = (await paper.get("notes/archive")).json()
            assert saved["version"] == 1 and not saved["busy"] and not saved["content"]["items"]
            assert (await api.post(approval, json={"approved": True})).status_code in (404, 409)
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("prompt", "args", "error"),
    [
        ("给蓝色那个批注补充一句", {"action": "annotate"}, "studio_ambiguous"),
        ("添加批注", {"action": "annotate", "file_id": "foreign"}, "studio_invalid"),
        ("添加批注", {"action": "annotate", "page": 99}, "studio_invalid"),
        ("解释这些指标的变化", {"action": "edit"}, "studio_invalid"),
        ("添加批注", {"action": "annotate"}, "studio_unsafe"),
    ],
)
def test_blocked_proposals(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, prompt: str, args: dict[str, Any], error: str
) -> None:
    """不可靠的目标、超范围和无法安全展示的内容不能进入审批。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", **args)]))
    sent = _mock(
        monkeypatch,
        _tool({"op": "annotate", "line": 1, "quote": "Original", "text": "sk-exampleFakeKey"}),
    )

    async def run() -> None:
        async with (
            _client(desk) as api,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as studio,
        ):
            await _save(studio, desk)
            result = await asyncio.wait_for(api.post("turns/stream", json=_body(desk, prompt)), 4)
            assert "approval_required" not in result.text and "exampleFakeKey" not in result.text
            events = _parse_sse_text(result.text)
            assert next(e for e in events if e["type"] == "tool_result")["error"] == error
            assert len(sent) == int(error == "studio_unsafe")
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["notes", "draft"])
def test_intervening_version_wins(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """批准时即便保留过期租约，旧预演也不得覆盖另一个版本。"""
    action = "annotate" if kind == "notes" else "edit"
    _patch_agent_model(
        monkeypatch, _ScriptedModel([_call("propose_studio", action=action, page=1)])
    )

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            base = (await paper.post(f"{kind}/open")).raise_for_status().json()
            if kind == "draft":
                prompt = "润色草稿"
                args = {
                    "op": "replace",
                    "id": base["content"]["blocks"][0]["id"],
                    "old": "FlashAttention",
                    "text": "another",
                }
            else:
                prompt = "添加批注"
                args = {"op": "annotate", "line": 1, "quote": "Original", "text": "旧提议"}
            _mock(monkeypatch, _tool(args))
            task, event = await _preview(api, queue, _body(desk, prompt))
            async with desk.session_factory() as db:
                await db.execute(
                    update(PaperLayer)
                    .where(PaperLayer.file_id == desk.file_a_id, PaperLayer.kind == kind)
                    .values(version=2)
                )
                await db.commit()
            await api.post("approvals/" + event["approval_id"], json={"approved": True})
            result = await asyncio.wait_for(task, 4)
            assert "studio_conflict" in result.text
            saved = (await paper.get(f"{kind}/archive")).json()
            assert (
                saved["version"] == 2 and saved["content"] == base["content"] and not saved["busy"]
            )
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("tamper", ["content", "targets"])
def test_no_unreviewed_replacement(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, tamper: str
) -> None:
    """即使标识相同，等待期间替换的候选也不属于已看过的差异。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", action="annotate")]))
    _mock(monkeypatch, _tool({"op": "annotate", "line": 1, "quote": "Original", "text": "已展示"}))

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            task, event = await _preview(api, queue, _body(desk, "添加一条批注"))
            async with desk.session_factory() as db:
                row = await db.get(PaperLayer, (desk.file_a_id, "notes"))
                assert row and row.proposal
                item = row.proposal["content"]["items"][0]
                row.proposal = {
                    **row.proposal,
                    tamper: {"kind": "notes", "items": [dict(item, text="未经展示")]}
                    if tamper == "content"
                    else [["changed"]],
                }
                await db.commit()
            response = await api.post(
                "approvals/" + event["approval_id"], json={"approved": True, "accepted_steps": [0]}
            )
            assert response.status_code == 409
            result = await asyncio.wait_for(task, 4)
            assert "studio_conflict" in result.text
            current = (await paper.get("notes/archive")).json()
            assert current["content"]["items"] == [] and not current["busy"]
        await desk.engine.dispose()

    asyncio.run(run())


_COMPARE_CIRCLE = "比较我刚标的两处，在有问题的地方画圈并说明"
_BOX = {"op": "draw", "shape": "box", "points": [[0.4, 0.4], [0.6, 0.6]]}
_CIRCLE = _BOX | {"shape": "ellipse"}
_HIGHLIGHT = {"op": "annotate", "line": 1, "quote": "Original", "text": "说明"}


@pytest.mark.parametrize(("selected", "action"), [(False, "draw"), (True, "annotate")])
def test_research_pair_reaches_shape_retry(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, selected: bool, action: str
) -> None:
    """当前页两处或显式选中的旧标记都要抵达规划器。错框只反馈给规划器。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", action=action)]))
    sent = _mock(monkeypatch, _tool(_BOX), _tool(_CIRCLE))

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            other = {"kind": "note", "points": [[0.2, 0.3]], "text": "无关"}
            extras = [other | {"id": "other", "page": 2}]
            if selected:
                extras.extend(other | {"id": f"extra{i}", "page": 1} for i in range(26))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as studio:
                saved = await _save(studio, desk, *extras)
            view: dict[str, Any] = {"page": 1}
            if selected:
                view.update(
                    source_hash=saved["source_hash"],
                    notes_version=saved["version"],
                    selected_ids=["left", "right"],
                )
            body = _body(desk, _COMPARE_CIRCLE) | {"reading_context": view}
            task, event = await _preview(api, queue, body)
            await api.post("approvals/" + event["approval_id"], json={"approved": False})
            assert "未采纳" in (await asyncio.wait_for(task, 4)).text
            assert len(sent) == 2 and "shape=ellipse" in str(sent[1][-1])
            doc = json.loads(sent[0][1].get("content") or "")["document"]
            assert [m["id"] for m in doc["marks"]] == (
                ["left", "right"] if selected else ["right", "left"]
            )
            assert not doc["lines"] and "image_png_base64" not in str(sent)
            assert event["preview"]["steps"][0]["shape"] == "ellipse"
            assert (await paper.get("notes/archive")).json()["content"] == saved["content"]
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("pages", "truncated", "bound"),
    [
        ({}, False, 1),
        ({"a": 1, "b": 2}, False, 1),
        ({"a": 1, "b": 1, "c": 1}, False, 1),
        ({"a": 1, "b": 1}, True, 1),
        ({"a": 1, "b": 1}, False, 2),
    ],
)
def test_ambiguous_pair_blocks_planner(pages: dict[str, int], truncated: bool, bound: int) -> None:
    """不从不完整或跨页的标记列表中猜选。"""
    with pytest.raises(studio_tools.AmbiguousError):
        studio_tools._pair_ids((), pages, 1, bound, truncated)


@pytest.mark.parametrize(
    ("question", "action", "operation"),
    [
        (
            "请画一个红框",
            "draw",
            {"op": "draw", "shape": "note", "points": [[0.4, 0.5]], "text": "错误任务"},
        ),
        ("请画一个红框", "annotate", _CIRCLE),
        ("请画圈", "draw", _BOX),
        ("请画圈", "annotate", _HIGHLIGHT),
    ],
)
def test_research_planner_cannot_change_operation(
    desk: _StreamEnv,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
    action: str,
    operation: dict[str, Any],
) -> None:
    """无论主模型选择绘图或批注，三次提案形状都错则不发布审批。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", action=action)]))
    sent = _mock(monkeypatch, *[_tool(operation)] * 3)

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api:
            task = asyncio.create_task(api.post("turns/stream", json=_body(desk, question)))
            waiting = asyncio.create_task(queue.get())
            await asyncio.wait((task, waiting), return_when=asyncio.FIRST_COMPLETED, timeout=4)
            if waiting.done():
                await api.post(
                    "approvals/" + waiting.result()["approval_id"], json={"approved": False}
                )
            waiting.cancel()
            text = (await asyncio.wait_for(task, 4)).text
            assert len(sent) == 3 and "shape=" in str(sent[-1][-1])
            assert "approval_required" not in text and "studio_invalid" in text
        await desk.engine.dispose()

    asyncio.run(run())


def test_text_circle_preview(desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """合法的原文圈注按实际轮廓展示，不能只报告底层高亮。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", action="annotate")]))
    _mock(monkeypatch, _tool(_HIGHLIGHT | {"style": "circle"}))

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api:
            task, event = await _preview(api, queue, _body(desk, "请圈出 Original"))
            await api.post("approvals/" + event["approval_id"], json={"approved": False})
            assert "未采纳" in (await asyncio.wait_for(task, 4)).text
            step = event["preview"]["steps"][0]
            assert step["shape"] == "ellipse" and step["operation"] == "annotate"
        await desk.engine.dispose()

    asyncio.run(run())


def _proposal(monkeypatch: pytest.MonkeyPatch) -> _ScriptedModel:
    model = _ScriptedModel([_call("propose_studio", action="annotate", page=1)])
    _patch_agent_model(monkeypatch, model)
    op = _tool({"op": "annotate", "line": 1, "quote": "Original", "text": "待核对"})
    _mock(monkeypatch, op, op)
    return model


def _hold_dispatch(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    checking, release = asyncio.Event(), asyncio.Event()
    original = pauses.prepare_action

    async def pause_dispatch(db: AsyncSession, scope: pauses.RunScope) -> None:
        await original(db, scope)
        checking.set()
        await release.wait()

    monkeypatch.setattr(pauses, "prepare_action", pause_dispatch)

    return checking, release


@pytest.mark.parametrize("after_click", [False, True])
def test_steering_revokes_studio_without_adoption(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, after_click: bool
) -> None:
    """收到纠偏就撤销旧卡。终止写入不意味着已执行用户的新要求。"""
    model = _proposal(monkeypatch)
    checking, release = _hold_dispatch(monkeypatch)

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with (
            _streaming_client(desk, queue) as api,
            _studio_client(desk) as paper,
            asyncio.timeout(6),
        ):
            task, event = await _preview(api, queue, _body(desk, "添加批注"))
            path = "runs/" + (await api.get("runs")).json()[0]["run_id"] + "/steer"
            if after_click:
                (
                    await api.post("approvals/" + event["approval_id"], json={"approved": True})
                ).raise_for_status()
                await checking.wait()
            form = {"client_id": "cancel", "content": "先停止，再仔细核查隐含假设"}
            assert (await api.post(path, json=form)).json()["status"] == "received"
            release.set()
            old = await api.post("approvals/" + event["approval_id"], json={"approved": True})
            assert old.status_code in (404, 409)
            output = (await task).text
            events = _parse_sse_text(output)
            assert [e["approved"] for e in events if e["type"] == "approval_resolved"] == [
                after_click
            ]
            assert (
                next(e for e in events if e["type"] == "tool_result")["error"] == "studio_revoked"
            )
            assert "user_rejected" not in output
            assert "未执行" in events[-1]["assistant"]["content"]
            assert not any(e.get("status") == "applied" for e in events)
            assert form["content"] not in output and model.call_count == 1
            [row] = (await api.get(path)).json()
            assert (
                row["content"] == form["content"]
                and row["status"] == "unapplied"
                and row["step"] is None
            )
            saved = (await paper.get("notes/archive")).json()
            assert not saved["busy"] and saved["version"] == 1 and not saved["content"]["items"]
        await desk.engine.dispose()

    asyncio.run(run())


def test_replay_rechecks_studio_and_excludes_spent_approvals(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """断线再订阅仅恢复当前预演。下一轮待审时不恢复上一轮卡片。"""
    model = _proposal(monkeypatch)

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with (
            _streaming_client(desk, queue) as api,
            _studio_client(desk) as paper,
            asyncio.timeout(8),
        ):
            body = _body(desk, "添加批注")
            task, first = await _preview(api, queue, body, resumable=True)
            path = "runs/" + (await api.get("runs")).json()[0]["run_id"] + "/events"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            resumed = asyncio.create_task(api.get(path))
            assert await queue.get() == first
            old = "approvals/" + first["approval_id"]
            (await api.post(old, json={"approved": False})).raise_for_status()
            assert "未采纳" in (await resumed).text
            next_turn, second = await _preview(api, queue, body, resumable=True)
            assert first["approval_id"] != second["approval_id"]
            assert "approval_required" not in (await api.get(path)).text
            assert (await api.post(old, json={"approved": True})).status_code in (404, 409)
            (
                await api.post("approvals/" + second["approval_id"], json={"approved": True})
            ).raise_for_status()
            done = await next_turn
            assert "已采纳" in done.text and model.call_count == 2
            replay = await api.get("runs/" + done.headers["x-run-id"] + "/events")
            assert "approval_required" not in replay.text and "待核对" not in replay.text
            saved = (await paper.get("notes/archive")).json()
            assert (
                saved["version"] == 2 and not saved["busy"] and len(saved["content"]["items"]) == 1
            )
        await desk.engine.dispose()

    asyncio.run(run())


def test_replay_rejects_intervening_draft(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """草稿换版不会修改批注版本，仍然必须撤销预演并释放旧租约。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", action="edit")]))

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with (
            _streaming_client(desk, queue) as api,
            _studio_client(desk) as paper,
            asyncio.timeout(6),
        ):
            base = (await paper.post("draft/open")).raise_for_status().json()
            _mock(
                monkeypatch,
                _tool(
                    {
                        "op": "replace",
                        "old": "FlashAttention",
                        "text": "另一版",
                        "id": base["content"]["blocks"][0]["id"],
                    }
                ),
            )
            task, event = await _preview(api, queue, _body(desk, "润色草稿"), resumable=True)
            path = "runs/" + (await api.get("runs")).json()[0]["run_id"] + "/events"
            async with desk.session_factory.begin() as db:
                await db.execute(
                    update(PaperLayer)
                    .where(PaperLayer.file_id == desk.file_a_id, PaperLayer.kind == "draft")
                    .values(version=2)
                )
            replay = await api.get(path)
            assert "approval_expired" in replay.text and "另一版" not in replay.text
            assert "studio_conflict" in (await task).text
            old = await api.post("approvals/" + event["approval_id"], json={"approved": True})
            assert old.status_code in (404, 409)
            saved = (await paper.get("draft/archive")).json()
            assert not saved["busy"] and saved["content"] == base["content"]
        await desk.engine.dispose()

    asyncio.run(run())


def test_visual_turn_excludes_studio_and_steering(
    desk: _StreamEnv, requests_seen: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """混合提问即使包含绘图指令，视觉轮也只可解释一次局部。"""

    def forbid(*_args: object) -> None:
        pytest.fail("视觉轮不应开放纠偏")

    monkeypatch.setattr(tracing, "open_inbox", forbid)

    async def run() -> None:
        async with _client(desk) as api:
            body = _paper(desk) | {"content": "这张图里是什么颜色？再画一个红框", "team": True}
            await api.put("memory", json={"enabled": True, "brief": "PRIVATE_BRIEF"})
            result = await api.post("turns/stream?resumable=true", json=body)
            assert "局部" in result.text and "approval_required" not in result.text
            (request,) = requests_seen
            assert "tools" not in request and "PRIVATE_BRIEF" not in str(request)
            assert "image_url" in str(request) and "DO_NOT_COPY" not in str(request)
            previous = await api.get("runs/" + result.headers["x-run-id"] + "/events")
            assert previous.text == result.text and len(requests_seen) == 1
            async with desk.session_factory() as db:
                assert await db.get(PaperLayer, (desk.file_a_id, "notes")) is None
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("long_project", [False, True], ids=["short-window", "long-project"])
def test_studio_gate_after_compaction(  # noqa: PLR0915
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, mixed: bool, long_project: bool
) -> None:
    """两类窗口保留审批门；混发工具不执行，拒绝后不落盘。"""
    _write_blocks(
        desk.derived_dir,
        desk.file_b_id,
        _make_doc(desk.file_b_id, _paper_b_blocks(), parse_revision=3),
    )
    monkeypatch.setattr(
        service, "AgentRunConfig", partial(graph.AgentRunConfig, tool_context_compress_chars=600)
    )
    if not long_project:
        monkeypatch.setattr(service, "PROJECT_MAX_STEPS", graph.DEFAULT_MAX_STEPS)

    def propose(
        messages: Sequence[ToolChatMessage], tools: Sequence[ToolDefinition] | None
    ) -> ToolCompletion:
        if long_project:
            assert "internal fragmentation" in str(messages) and "snapshot=E1" not in str(messages)
        else:
            assert "snapshot=E1" in str(messages)
        assert any(tool["function"]["name"] == "propose_studio" for tool in tools or ())
        request = _call("propose_studio", action="annotate", page=1)
        if not mixed:
            return request
        return ToolCompletion(
            "", "", (*request.tool_calls, ToolCallRequest("other", "list_files", "{}")), USAGE
        )

    model = _ScriptedModel(
        [
            _call("read_file", file_id=desk.file_b_id, page_start=1, page_end=1),
            _call("list_files"),
            propose,
        ]
    )
    _patch_agent_model(monkeypatch, model)
    sent = _mock(
        monkeypatch, _tool({"op": "annotate", "line": 1, "quote": "Original", "text": "术语说明"})
    )

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api:
            body = _body(desk, "请给第1页的 Original 添加一条批注")
            if mixed:
                response = await asyncio.wait_for(api.post("turns/stream", json=body), 4)
                assert not sent and "approval_required" not in response.text
            else:
                task, event = await _preview(api, queue, body)
                assert "snapshot=E1" not in str(event)
                assert "internal fragmentation" not in str(event)
                (
                    await api.post("approvals/" + event["approval_id"], json={"approved": False})
                ).raise_for_status()
                response = await asyncio.wait_for(task, 4)
                assert len(sent) == 1 and "未采纳" in response.text
            events = _parse_sse_text(response.text)
            assert (
                events[-1]["type"] == "done"
                and events[-1]["assistant"]["research_context"]["compressed_count"] == 1
            )
            if mixed:
                assert [e for e in events if e["type"] == "tool_result"][-1][
                    "error"
                ] == "studio_invalid"
            assert model.call_count == 3
        async with desk.session_factory() as db:
            for file_id in (desk.file_a_id, desk.file_b_id):
                layer = await db.get(PaperLayer, (file_id, "notes"))
                assert layer is None or (not layer.payload.get("items") and not layer.lease)
        await desk.engine.dispose()

    asyncio.run(run())


def test_approve_diagram_only(desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """对话只采纳第二项图解。审批重放、最终回执和工作副本均不含未选项正文。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", action="annotate")]))
    _mock(
        monkeypatch,
        _tool(
            {"op": "annotate", "line": 1, "quote": "Original", "text": "不应保存的批注"},
            {"op": "diagram", "steps": ["定位", "核对", "记录"]},
        ),
    )

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            task, event = await _preview(
                api, queue, _body(desk, "添加批注与流程图"), resumable=True
            )
            steps = event["preview"]["steps"]
            assert [s["group"] for s in steps] == [0, 1]
            url = "approvals/" + event["approval_id"]
            form = {"approved": True, "accepted_steps": [1]}
            assert (await api.post("/api/sessions/other/" + url, json=form)).status_code == 404
            for invalid in [
                {"approved": False},
                {"accepted_steps": None},
                {"accepted_steps": [True]},
                {"accepted_steps": [1, 1]},
                {"content": {}},
            ]:
                assert (await api.post(url, json=form | invalid)).status_code in (400, 422)
            assert (await api.post(url, json=form | {"accepted_steps": [2]})).status_code == 409
            (await api.post(url, json=form)).raise_for_status()
            result = await asyncio.wait_for(task, 4)
            events = _parse_sse_text(result.text)
            resolved = next(e for e in events if e["type"] == "approval_resolved")
            assert resolved["accepted_steps"] == [1]
            receipt = next(e for e in events if e["type"] == "tool_result")
            assert receipt["ok"] and "第 2 项" in receipt["summary"] and "1/2" in receipt["summary"]
            assert "第 2 项" in events[-1]["assistant"]["content"]
            replay = await api.get("runs/" + result.headers["x-run-id"] + "/events")
            assert "不应保存的批注" not in replay.text and "approval_required" not in replay.text
            saved = (await paper.get("notes/archive")).json()
            assert saved["version"] == 2 and not saved["busy"]
            assert [m["id"] for m in saved["content"]["items"]] == steps[1]["ids"]
            assert len(saved["content"]["items"]) == 8
        await desk.engine.dispose()

    asyncio.run(run())


def test_reselect_after_split_edit(desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """对话拆组后保留审批，改选版式不会带上文字和插入。"""
    _patch_agent_model(monkeypatch, _ScriptedModel([_call("propose_studio", action="edit")]))

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            base = (await paper.post("draft/open")).json()["content"]
            anchor = base["blocks"][0]["id"]
            _mock(
                monkeypatch,
                _tool(
                    {"op": "replace", "id": anchor, "old": "FlashAttention", "text": "算法"},
                    {"op": "insert_after", "id": anchor, "text": "未采纳的内容"},
                    {"op": "layout", "fields": {"header": "研究方法"}},
                ),
            )
            task, event = await _preview(api, queue, _body(desk, "润色草稿并调整页眉"))
            steps = event["preview"]["steps"]
            assert [step["group"] for step in steps] == [0, 0, 2]
            assert steps[0]["page"] == steps[1]["page"] == 1
            assert steps[0]["ids"][0] == steps[1]["ids"][0] == anchor
            url = "approvals/" + event["approval_id"]
            bad = await api.post(url, json={"approved": True, "accepted_steps": [1, 2]})
            assert bad.status_code == 409 and bad.json()["code"] == 40970
            assert (await paper.get("draft/archive")).json()["content"] == base
            (await api.post(url, json={"approved": True, "accepted_steps": [2]})).raise_for_status()
            result = await asyncio.wait_for(task, 4)
            assert "第 3 项" in result.text
            saved = (await paper.get("draft/archive")).json()
            assert saved["content"]["blocks"] == base["blocks"]
            assert saved["content"]["layout"]["header"] == "研究方法"
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize(
    "question",
    [
        "请把第1页标题里的 “Synthetic paper” 改为 “Heatmap study”，再将 “Abstract” 替换为 “Summary”",
        "逐条修改第1页的标题和摘要",
    ],
)
def test_approve_only_second_paragraph(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, question: str
) -> None:
    """同一页的两条文字修订分别定位，只采纳第二段并按历史撤销。"""
    blocks = [
        block(
            id=f"part{i}",
            page=1,
            source_order=i,
            reading_order=i,
            type="title" if i < 2 else "text",
            level=1,
            text=text,
            lines=[line(80 + i * 30, 95 + i * 30, text)],
            bbox=[60, 80 + i * 30, 480, 95 + i * 30],
            parse_revision=2,
        )
        for i, text in enumerate(
            ["Synthetic paper: attention map review", "Abstract", "Private body"]
        )
    ]
    _write_blocks(
        desk.derived_dir, desk.file_a_id, _make_doc(desk.file_a_id, blocks, parse_revision=2)
    )
    _patch_agent_model(
        monkeypatch, _ScriptedModel([_call("propose_studio", action="edit", page=1)])
    )
    answer = _tool(
        {"op": "replace", "id": "part0", "old": "Synthetic paper", "text": "Heatmap study"},
        {"op": "replace", "id": "part1", "old": "Abstract", "text": "Summary"},
    )
    sent = _mock(monkeypatch, answer, answer, answer)

    async def run() -> None:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with _streaming_client(desk, queue) as api, _studio_client(desk) as paper:
            base = (await paper.post("draft/open")).raise_for_status().json()["content"]
            task, event = await _preview(api, queue, _body(desk, question))
            assert len(sent) == 1 and "Private body" not in str(sent)
            steps = event["preview"]["steps"]
            assert [(s["group"], s["before"], s["after"]) for s in steps] == [
                (0, "Synthetic paper", "Heatmap study"),
                (1, "Abstract", "Summary"),
            ]
            assert all(s["page"] == 1 and s["box"] for s in steps)
            assert (await paper.get("draft/archive")).json()["content"] == base
            url = "approvals/" + event["approval_id"]
            (await api.post(url, json={"approved": True, "accepted_steps": [1]})).raise_for_status()
            assert "第 2 项" in (await asyncio.wait_for(task, 4)).text
            saved = (await paper.get("draft/archive")).json()["content"]
            first, second, *rest = base["blocks"]
            assert saved == base | {"blocks": [first, second | {"text": "Summary"}, *rest]}
            undo = (await paper.post("draft/restore/1", json={"version": 2})).json()
            assert undo["version"] == 3 and undo["content"] == base
        await desk.engine.dispose()

    asyncio.run(run())


def test_edit_cannot_redirect_current_page(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模型选择的页不能取代用户的当前页。"""
    _patch_agent_model(
        monkeypatch, _ScriptedModel([_call("propose_studio", action="edit", page=1)])
    )
    sent = _mock(monkeypatch, _tool())

    async def run() -> None:
        async with _client(desk) as api:
            body = _body(desk, "逐段润色当前页") | {"reading_context": {"page": 2}}
            result = await asyncio.wait_for(api.post("turns/stream", json=body), 4)
            assert not sent and "approval_required" not in result.text
            assert "缩小范围" in result.text
        await desk.engine.dispose()

    asyncio.run(run())


_KEEP_BLUE = "保留蓝色那个，只改另一处"


@pytest.mark.parametrize(
    ("update", "ink"),
    [
        (_KEEP_BLUE, "azure"),
        ("保留蓝色，只改另一处", "azure"),
        ("蓝色的别动，只改另一处", "azure"),
        ("蓝色保留，只改另一处", "azure"),
        ("保留蓝色标记，只改另一处", "azure"),
        ("请只修改另一个，红色那处不要动。", "rose"),
        ("绿色的那个不动；仅改另一处", "jade"),
        ("不要保留蓝色，只改另一处", None),
        ("保留蓝色，不要改另一处", None),
        ("保留蓝色，只改蓝色", None),
        ("保留蓝色，只改另一处吗？", None),
        ("“保留蓝色，只改另一处”", None),
        ("撤销，保留蓝色，只改另一处", None),
        ("保留蓝色，只改另一处并保存笔记", None),
        ("蓝色别动", None),
        ("保留灰色，只改另一处", None),
    ],
)
def test_protected_ink(update: str, ink: str | None) -> None:
    """只有明确保护一种可识别的颜色并限定另一处时才继承绘图请求。"""
    assert studio_tools._protected_ink(update) == ink


async def _colored_marks(desk: _StreamEnv, ink: str) -> None:
    async with _studio_client(desk) as paper:
        layer = (await paper.post("notes/open")).raise_for_status().json()
        items = [
            {
                "kind": "ellipse",
                "page": 1,
                "id": "keep",
                "ink": "azure",
                "points": [[0.1, 0.2], [0.3, 0.4]],
                "text": "保护内容",
            },
            {
                "kind": "box",
                "page": 1,
                "id": "change",
                "ink": ink,
                "points": [[0.5, 0.3], [0.7, 0.5]],
                "text": "目标内容",
            },
        ]
        (
            await paper.put(
                "notes",
                json={"version": layer["version"], "content": {"kind": "notes", "items": items}},
            )
        ).raise_for_status()


def _hold_first_decision(
    monkeypatch: pytest.MonkeyPatch,
    update: str,
    *,
    allowed: bool,
    initial: ToolCompletion | None = None,
    next_action: str = "draw",
) -> tuple[asyncio.Event, asyncio.Event]:
    first, release = asyncio.Event(), asyncio.Event()
    intermediate = next_action in {"list_files", "read_annotations"}

    async def respond(
        _settings: object,
        messages: list[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        nonlocal intermediate
        if not first.is_set():
            first.set()
            await release.wait()
            return initial or (
                _call("list_files") if allowed else ToolCompletion("完成", "", (), USAGE)
            )
        assert messages[-1].get("content") == update
        offered = {item["function"]["name"]: item["function"] for item in tools or ()}
        assert ("propose_studio" in offered) is allowed
        if allowed:
            props = offered["propose_studio"]["parameters"]["properties"]
            assert props["action"]["enum"] == ["draw"]
        if intermediate:
            intermediate = False
            return _call(next_action)
        return _call("propose_studio", action="annotate" if next_action == "annotate" else "draw")

    monkeypatch.setattr(graph, "complete_with_tools", respond)

    return first, release


async def _steer_before_decision(
    api: httpx.AsyncClient,
    body: dict[str, Any],
    update: str,
    first: asyncio.Event,
    release: asyncio.Event,
) -> tuple[asyncio.Task[httpx.Response], str]:
    task = asyncio.create_task(api.post("turns/stream?trace=true", json=body))
    await first.wait()
    path = "runs/" + (await api.get("runs")).json()[0]["run_id"] + "/steer"
    form = {"client_id": "keep", "content": update}
    assert (await api.post(path, json=form)).json()["status"] == "received"
    release.set()
    return task, path


@pytest.mark.parametrize(
    ("ink", "points", "expected"),
    [
        ("rose", [[0.48, 0.28], [0.72, 0.52]], "preview"),
        ("rose", [[0.5, 0.3], [0.7, 0.5]], "box"),
        ("rose", [[0.5, 0.3], [0.7, 0.5]], "annotate"),
        ("rose", [[0.12, 0.21], [0.28, 0.39]], "blocked"),
        ("rose", [[0.8, 0.8], [0.9, 0.9]], "blocked"),
        ("rose", [[0.25, 0.28], [0.95, 0.52]], "blocked"),
        ("azure", [[0.48, 0.28], [0.72, 0.52]], "clarify"),
    ],
)
def test_redirect_only_other_mark(
    desk: _StreamEnv,
    monkeypatch: pytest.MonkeyPatch,
    ink: str,
    points: list[list[float]],
    expected: str,
) -> None:
    """运行中收窄目标，只发送另一处给规划器。实际几何越界或同色时不开放审批。"""
    shape = "box" if expected == "box" else "ellipse"
    question = _COMPARE_CIRCLE.replace("画圈", "画框") if expected == "box" else _COMPARE_CIRCLE
    first, release = _hold_first_decision(
        monkeypatch,
        _KEEP_BLUE,
        allowed=True,
        initial=ToolCompletion("候选", "", (), USAGE) if expected == "box" else None,
        next_action={
            "preview": "list_files",
            "box": "read_annotations",
            "annotate": "annotate",
        }.get(expected, "draw"),
    )
    sent = _mock(monkeypatch, _tool({"op": "draw", "shape": shape, "points": points}))

    async def run() -> None:
        await _colored_marks(desk, ink)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        async with (
            _streaming_client(desk, queue) as api,
            _studio_client(desk) as paper,
            asyncio.timeout(6),
        ):
            body = _body(desk, question) | {"reading_context": {"page": 1}}
            task, path = await _steer_before_decision(api, body, _KEEP_BLUE, first, release)
            if expected in {"preview", "box"}:
                event = await queue.get()
                assert event["preview"]["steps"][0]["shape"] == shape
                await api.post("approvals/" + event["approval_id"], json={"approved": False})
            result = (await task).raise_for_status().text
            assert ("approval_required" in result) == (expected in {"preview", "box"})
            assert (await api.get(path)).json()[0]["status"] == "applied"
            if expected == "clarify":
                assert not sent and "请选中" in result
                nodes = (await api.get(path.removesuffix("/steer"))).json()["nodes"]
                assert sum(n["kind"] == "model" for n in nodes) == 1
            elif expected == "annotate":
                assert not sent and "studio_invalid" in result
            else:
                assert (
                    len(sent) == 1 and "目标内容" in str(sent[0]) and "保护内容" not in str(sent[0])
                )
                assert "image_png_base64" not in str(sent)
            assert (await paper.get("notes/archive")).json()["version"] == 2
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("question", "update"),
    [
        ("比较我刚标的两处", _KEEP_BLUE),
        ("只读，" + _COMPARE_CIRCLE, _KEEP_BLUE),
        ("请修改标题，比较我刚标的两处并画框", _KEEP_BLUE),
        (_COMPARE_CIRCLE, "不要再画圈，只读"),
        (_COMPARE_CIRCLE, "取消，" + _KEEP_BLUE),
        (_COMPARE_CIRCLE, "保留蓝色那个"),
    ],
)
def test_steering_does_not_grant_studio(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch, question: str, update: str
) -> None:
    """没有单一、明确且仍有效的绘图请求，强行调用也不能生成预演。"""
    first, release = _hold_first_decision(monkeypatch, update, allowed=False)
    sent = _mock(monkeypatch)

    async def run() -> None:
        await _colored_marks(desk, "rose")
        async with _client(desk) as api, asyncio.timeout(6):
            body = _body(desk, question) | {"reading_context": {"page": 1}}
            task, path = await _steer_before_decision(api, body, update, first, release)
            result = (await task).raise_for_status().text
            assert "approval_required" not in result and not sent
            assert (await api.get(path)).json()[0]["status"] == "applied"
        await desk.engine.dispose()

    asyncio.run(run())


def test_pending_redirect_blocks_stale_proposal(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧决策返回时收到新指令，撤销旧提议，不启动旧规划或自动采纳新指令。"""
    first, release = _hold_first_decision(
        monkeypatch, _KEEP_BLUE, allowed=True, initial=_call("propose_studio", action="draw")
    )
    sent = _mock(monkeypatch)

    async def run() -> None:
        await _colored_marks(desk, "rose")
        async with _client(desk) as api, asyncio.timeout(6):
            body = _body(desk, _COMPARE_CIRCLE) | {"reading_context": {"page": 1}}
            task, path = await _steer_before_decision(api, body, _KEEP_BLUE, first, release)
            result = (await task).raise_for_status().text
            assert "approval_required" not in result and not sent and "studio_revoked" in result
            assert (await api.get(path)).json()[0]["status"] == "unapplied"
        await desk.engine.dispose()

    asyncio.run(run())
