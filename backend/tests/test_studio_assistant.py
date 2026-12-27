"""工作台助手。真实 ASGI + SQLite + PDF，只有模型是可控替身。"""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import update
from test_agent_approval_stream import SETTINGS, _StreamEnv
from test_paper_studio import _client
from test_paper_studio import desk as paper_desk

from quill_agent.db.models import PaperLayer, utcnow
from quill_agent.model_providers import client, settings
from quill_agent.studio import operations as op
from quill_agent.studio import passages
from quill_agent.studio.types import Draft, Paragraph
from quill_agent.studio.workspace import Workspace

# 两组 ASGI 测试使用同一份前置环境。
studio = paper_desk
_V = {"version": 1}
_NOTES = "notes/assistant/"
_DRAFT = "draft/assistant/"


def _tool(*actions: dict) -> client.ToolCompletion:
    raw = json.dumps({"summary": "请核对选中的位置。", "actions": actions})
    return client.ToolCompletion(
        "", "", (client.ToolCallRequest("test", "propose_changes", raw),), None
    )


def _mock(
    monkeypatch: pytest.MonkeyPatch, *answers: client.ToolCompletion
) -> list[list[client.ToolChatMessage]]:
    log = []

    async def send(
        _settings: settings.ModelSettings, messages: list[client.ToolChatMessage], **_kwargs: object
    ) -> client.ToolCompletion:
        log.append(messages.copy())
        assert len(log) <= len(answers), messages[-1]
        return answers[len(log) - 1]

    monkeypatch.setattr(settings, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(client, "complete_with_tools", send)
    return log


async def _reply(api: httpx.AsyncClient, target: str, monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"page": 2, "instruction": "补充解释"}
    log = _mock(monkeypatch, _tool({"op": "reply", "id": target, "text": "补充短释"}))
    retry = (await api.post(_NOTES + "start", json={"version": 2})).json()
    r = (
        await api.post(_NOTES + "plan", json={**body, **retry, "selected": target, "vision": True})
    ).json()
    assert r["steps"][0]["after"] == "段落的起点\n\nAgent · 补充短释"
    assert r["vision"] and log[0][1]["image_png_base64"].startswith("iVBOR")
    assert "data:image/png;base64," in str(client._sdk_tool_messages(log[0]))
    assert (await api.post(_NOTES + "cancel", json=retry)).status_code == 204
    restored = (await api.post("notes/restore/1", json={"version": 2})).raise_for_status().json()
    assert restored["version"] == 3 and restored["content"]["items"] == []


def test_preview_commit_and_reply(studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """选中原句、逐字核对、预览、提交、查看说明，再给这条标记追加回复。"""
    call = _tool(
        {
            "op": "annotate",
            "line": 1,
            "quote": "Original",
            "text": "段落的起点",
            "style": "callout",
            "caption": "这里开始",
        },
        {"op": "diagram", "steps": ["定位", "核对", "记录"], "ink": "jade"},
    )
    sent = _mock(monkeypatch, call)

    async def check() -> None:
        async with _client(studio) as api:
            await api.post("notes/open")
            draft = (await api.post("draft/open")).json()
            job = (await api.post(_NOTES + "start", json=_V)).json()
            assert (await api.post(_DRAFT + "start", json=_V)).status_code == 409
            assert (
                await api.put("draft", json={**_V, "content": draft["content"]})
            ).status_code == 409
            body = {**job, "page": 2, "instruction": "标注重点并绘图"}
            preview = (await api.post(_NOTES + "plan", json=body)).raise_for_status().json()
            assert "image_png_base64" not in sent[0][1]
            assert (await api.post(_NOTES + "plan", json=body)).status_code == 409 and len(
                sent
            ) == 1
            assert (await api.get("annotations")).json()["items"] == []
            marks = preview["content"]["items"]
            assert all(m["page"] == 2 and m["author"] == "agent" for m in marks)
            assert [m["group_id"] for m in marks] == [marks[0]["id"]] * 3 + [marks[3]["id"]] * 8
            assert [m["kind"] for m in marks[:3]] == ["highlight", "arrow", "label"]
            assert (
                len(marks) == 11
                and marks[0]["quote"] == "Original"
                and len(marks[0]["regions"]) == 1
            )
            assert (
                await api.post(_NOTES + "accept", json={**job, "proposal_id": "unknown"})
            ).status_code == 409
            confirm = {**job, "proposal_id": preview["proposal_id"]}
            assert (
                await api.post(_NOTES + "accept", json={**confirm, "content": draft["content"]})
            ).status_code in (400, 422)
            result = (await api.post(_NOTES + "accept", json=confirm)).raise_for_status().json()
            assert result["version"] == 2 and result["changed_by"] == "agent" and not result["busy"]
            assert (await api.post(_NOTES + "accept", json=confirm)).status_code == 409
            assert (await api.get("annotations")).json()["items"] == [marks[0]]
            await _reply(api, marks[0]["id"], monkeypatch)

    asyncio.run(check())


def test_cancel_ignores_late_model(studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """故意让被取消的模型仍返回成功。迟到的旧任务不能占用或释放新任务的写入权。"""
    entered = asyncio.Event()
    late = asyncio.Event()

    async def slow(*_args: object, **_kwargs: object) -> client.ToolCompletion:
        entered.set()
        try:
            await asyncio.wait_for(late.wait(), 3)
        except asyncio.CancelledError:
            await asyncio.wait_for(late.wait(), 3)
        return _tool({"op": "annotate", "line": 1, "text": "迟到"})

    monkeypatch.setattr(settings, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(client, "complete_with_tools", slow)

    async def check() -> None:
        async with _client(studio) as api:
            await api.post("notes/open")
            job = (await api.post(_NOTES + "start", json=_V)).json()
            request = asyncio.create_task(
                api.post(_NOTES + "plan", json={**job, "page": 1, "instruction": "标注"})
            )
            await asyncio.wait_for(entered.wait(), 2)
            assert (await api.post(_NOTES + "cancel", json=job)).status_code == 204
            next_job = (await api.post(_NOTES + "start", json=_V)).raise_for_status().json()
            late.set()
            assert (await request).status_code == 409
            await api.post(_NOTES + "cancel", json=job)
            assert (await api.post(_NOTES + "start", json=_V)).status_code == 409
            await api.post(_NOTES + "cancel", json=next_job)
            state = (await api.post("notes/open")).json()
            assert state["version"] == 1 and not state["busy"] and not state["content"]["items"]

    asyncio.run(check())


def test_expiry_and_invalid_plan(studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """过期后能接手；成组操作中第二条错了，第一条也不写回。"""
    invalid = _tool(
        {"op": "annotate", "line": 1, "text": "正确"},
        {"op": "annotate", "quote": "made up", "text": "不存在"},
    )
    sent = _mock(monkeypatch, invalid, invalid, invalid, _tool())

    async def check() -> None:
        async with _client(studio) as api:
            await api.post("notes/open")
            starts = await asyncio.gather(*[api.post(_NOTES + "start", json=_V) for _ in range(2)])
            assert sorted(r.status_code for r in starts) == [200, 409]
            first = next(r.json() for r in starts if r.is_success)
            async with studio.session_factory() as db:
                await db.execute(
                    update(PaperLayer).values(lease_until=utcnow() - timedelta(seconds=1))
                )
                await db.commit()
            job = (await api.post(_NOTES + "start", json=_V)).json()
            body = {"page": 1, "instruction": "说明"}
            assert (await api.post(_NOTES + "plan", json={**first, **body})).status_code == 409
            assert (await api.post(_NOTES + "plan", json={**job, **body})).status_code == 400
            assert len(sent) == 3 and "未逐字匹配" in str(sent[1][-1])
            assert (await api.get("annotations")).json()["items"] == []
            third = (await api.post(_NOTES + "start", json=_V)).raise_for_status().json()
            empty = (await api.post(_NOTES + "plan", json={**third, **body})).json()
            assert empty["steps"] == [] and empty["content"] is None
            assert not (await api.post("notes/open")).json()["busy"]

    asyncio.run(check())


def test_search_and_revise_copy(studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """查找范围只在副本，保留论文数据和初始版本。"""

    async def check() -> None:
        async with _client(studio) as api:
            draft = (await api.post("draft/open")).json()
            row = next(b for b in draft["content"]["blocks"] if "SRAM" in b["text"])
            lookup = client.ToolCallRequest("req1", "draft_lookup", json.dumps({"query": "SRAM"}))
            sent = _mock(
                monkeypatch,
                client.ToolCompletion("", "", (lookup,), None),
                _tool(
                    {"op": "replace", "id": row["id"], "old": "SRAM", "text": "SRAM（片上存储）"},
                    {"op": "insert_after", "id": row["id"], "text": "核对显存开销。"},
                    {"op": "layout", "fields": {"line_height": 1.5, "header": "方法"}},
                ),
            )
            job = (await api.post(_DRAFT + "start", json=_V)).json()
            body = {**job, "instruction": "查找 SRAM 并解释", "page": 1}
            review = (await api.post(_DRAFT + "plan", json=body)).raise_for_status().json()
            assert len(sent) == 2 and "SRAM" in str(sent[-1][-1]) and sent[-1][-1]["role"] == "tool"
            updated = (
                await api.post(
                    _DRAFT + "accept", json={**job, "proposal_id": review["proposal_id"]}
                )
            ).json()
            assert updated["content"]["layout"]["line_height"] == 1.5
            assert "SRAM（片上存储）" in str(updated) and "3.2x" in str(updated)
            assert "片上存储" not in (await api.get("draft/history/1")).text

    asyncio.run(check())


def test_hidden_lines_and_blocks_are_not_editable() -> None:
    """看不到的位置，即使猜出编号和文字也不能改。"""
    space = Workspace(
        Draft(blocks=[Paragraph(id=str(i), text=f"句子编号{i}") for i in range(10)]), 1, None
    )
    space.context()
    plan = op.Plan(
        summary="定位", actions=[op.Replace(op="replace", id="8", old="句子编号8", text="改写")]
    )
    with pytest.raises(op.RevisionError):
        space.propose(plan)
    assert space.lookup("句子编号8")[0]["id"] == "8"
    assert space.propose(plan)[1][0].after == "改写"
    line = passages.Line(1, "甲乙", (0, 0, 1, 1), ((0, 0, 0.5, 1), (0.5, 0, 1, 1)))
    page = passages.Page(1, 500, 800, (line,), ())
    with pytest.raises(passages.AmbiguousError):
        passages.locate(page, "甲乙", shown={1: "甲"})
