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
from quill_agent.errors import ApiError
from quill_agent.model_providers import client, settings
from quill_agent.studio import operations as op
from quill_agent.studio import passages
from quill_agent.studio.research_focus import Focus
from quill_agent.studio.types import Draft, Origin, Paragraph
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


def test_select_related_revisions(studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """同一段的替换与插入必须联选，拒绝的版式不会写入或进入历史。"""

    async def check() -> None:
        async with _client(studio) as api:
            base = (await api.post("draft/open")).json()["content"]
            anchor = base["blocks"][0]
            _mock(
                monkeypatch,
                _tool(
                    {"op": "replace", "id": anchor["id"], "old": "FlashAttention", "text": "算法"},
                    {"op": "layout", "fields": {"header": "未采纳"}},
                    {"op": "insert_after", "id": anchor["id"], "text": "核对步骤"},
                ),
            )
            job = (await api.post(_DRAFT + "start", json=_V)).json()
            body = {**job, "page": 1, "instruction": "修订稿件"}
            review = (await api.post(_DRAFT + "plan", json=body)).raise_for_status().json()
            assert [s["group"] for s in review["steps"]] == [0, 1, 0]
            confirm = {**job, "proposal_id": review["proposal_id"]}
            for value in [[], None, ["1"], [True], [1.0], [1, 1], [-1], [3], [0], [2]]:
                failed = await api.post(
                    _DRAFT + "accept", json={**confirm, "accepted_steps": value}
                )
                assert failed.status_code in (400, 409, 422)
            assert (await api.get("draft/archive")).json()["content"] == base
            saved = (
                (await api.post(_DRAFT + "accept", json={**confirm, "accepted_steps": [2, 0]}))
                .raise_for_status()
                .json()
            )
            assert saved["version"] == 2 and saved["content"]["layout"] == base["layout"]
            assert saved["content"]["blocks"] == review["content"]["blocks"]
            assert saved["content"]["blocks"][0]["origin"] == anchor["origin"]
            undo = (await api.post("draft/restore/1", json={"version": 2})).json()
            assert undo["version"] == 3 and undo["content"] == base
            redo = (await api.post("draft/restore/2", json={"version": 3})).json()
            assert redo["content"] == saved["content"]

    asyncio.run(check())


@pytest.mark.parametrize("failure", ["same_version", "expired"])
def test_stale_manual_selection(
    studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """同版异稿、超期都撤销候选。保留原有内容，允许重新发起。"""
    _mock(monkeypatch, _tool({"op": "layout", "fields": {"header": "候选页眉"}}))

    async def check() -> None:
        async with _client(studio) as api:
            opened = (await api.post("draft/open")).json()
            job = (await api.post(_DRAFT + "start", json=_V)).json()
            body = {**job, "page": 1, "instruction": "调整页眉"}
            review = (await api.post(_DRAFT + "plan", json=body)).raise_for_status().json()
            original = opened["content"]
            async with studio.session_factory.begin() as db:
                row = await db.get(PaperLayer, (studio.file_a_id, "draft"))
                assert row
                if failure == "expired":
                    row.lease_until = utcnow()
                else:
                    original["blocks"][0]["text"] = "新稿内容"
                    row.payload = original
            confirm = {**job, "proposal_id": review["proposal_id"], "accepted_steps": [0]}
            assert (await api.post(_DRAFT + "accept", json=confirm)).status_code == 409
            saved = (await api.get("draft/archive")).json()
            assert saved["content"] == original and saved["version"] == 1 and not saved["busy"]
            async with studio.session_factory() as db:
                row = await db.get(PaperLayer, (studio.file_a_id, "draft"))
                assert row and row.proposal is None and row.lease is None

    asyncio.run(check())


def _research_edit(question: str, *texts: str, quote: str = "") -> Workspace:
    rows = [
        Paragraph(
            id=f"p{i}",
            text=text,
            origin=Origin(block_id=f"p{i}", page=1, box=(0, i / 10, 1, (i + 1) / 10)),
        )
        for i, text in enumerate(texts)
    ]
    rows.append(Paragraph(id="elsewhere", text="Elsewhere", origin=Origin(block_id="far", page=2)))
    rows.append(Paragraph(id="unsourced", text="Unanchored"))
    focus = Focus(action="edit", question=question, page=1, quote=quote)
    return Workspace(Draft(blocks=rows), 2, None, focus=focus)


def test_research_edit_page_scope() -> None:
    """只展示指定页的有限段落，选区和单独引句只能交出原句。"""
    space = _research_edit("逐段润色第1页", "Alpha", "Beta", "Gamma")
    assert [b["text"] for b in space.context()["blocks"]] == ["Alpha", "Beta", "Gamma"]
    with pytest.raises(op.RevisionError):
        space.lookup("Elsewhere")
    for question, quote in [
        ("逐段润色第1页", "Beta"),
        ("替换“Beta”为“Alpha”", ""),
        ("把标题里的 ‘Beta’ 改为 ‘Alpha’", ""),
    ]:
        space = _research_edit(question, "Alpha", "Private Beta", "Gamma", quote=quote)
        assert [b["text"] for b in space.context()["blocks"]] == ["Beta"]
    space = _research_edit("润色第1页的选区", "Alpha", "Beta")
    space.focus = Focus(action="edit", question="润色选区", page=1, box=(0, 0.11, 1, 0.19))
    assert [b["text"] for b in space.context()["blocks"]] == ["Beta"]


@pytest.mark.parametrize(
    ("question", "texts"),
    [
        ("逐段润色第1页", ["a", "b", "c", "d", "e"]),
        ("逐段润色第1页", ["a" * 300, "b" * 301]),
        ("修改第1页和第2页的标题和摘要", ["a", "b"]),
        ("逐段润色第1至2页", ["a", "b"]),
        ("逐段润色整篇", ["a", "b"]),
        ("润色第2页的“Alpha”", ["Alpha"]),
        ("润色“Alpha”和“Beta”", ["Alpha Alpha", "Beta"]),
        ("润色“Alpha”和“Beta”", ["Alpha", "Beta", "Beta"]),
        ("润色“Alpha”和“Elsewhere”", ["Alpha"]),
        ("润色“Alpha”和“Unanchored”", ["Alpha"]),
        ("润色“Alpha”和“Missing”", ["Alpha"]),
        ("润色两处", ["Alpha", "Beta", "Gamma"]),
    ],
)
def test_research_edit_needs_clarification(question: str, texts: list[str]) -> None:
    """不唯一或超出指定页和总预算时整批停止，不静默改为首段。"""
    with pytest.raises(ApiError):
        _research_edit(question, *texts).context()


def test_research_edit_requires_complete_visible_text_only() -> None:
    """指定原句不授权换版式、改附近文字、扩大范围或只完成其中一处。"""
    space = _research_edit("润色“Alpha”和“Beta”", "Alpha confidential", "Beta", "Gamma")
    space.context()
    a = op.Replace(op="replace", id="p0", old="Alpha", text="First")
    b = op.Replace(op="replace", id="p1", old="Beta", text="Second")
    layout = op.Typeset(op="layout", fields={"header": "surprise"})
    for actions in [
        [a],
        [a, b, layout],
        [a, b, op.Insert(op="insert_after", id="p1", text="new")],
        [a, b, op.Replace(op="replace", id="p2", old="Gamma", text="Third")],
        [a, b, op.Replace(op="replace", id="p0", old="confidential", text="other")],
    ]:
        with pytest.raises(op.RevisionError):
            space.propose(op.Plan(summary="改稿", actions=actions))
    assert len(space.propose(op.Plan(summary="改稿", actions=[a, b]))[1]) == 2
    single = _research_edit("润色选区", "Alpha confidential", "Beta", quote="Alpha")
    single.context()
    with pytest.raises(op.RevisionError):
        single.propose(op.Plan(summary="改稿", actions=[a, layout]))


def test_research_edit_named_targets_do_not_expand_to_page() -> None:
    """单独命名摘要、题名与摘要正文、指定两段均不得把无关内容带上。"""
    for question, expected in [
        ("逐条修改第1页的摘要", ["Abstract"]),
        ("修改标题和摘要正文", ["Title", "Body"]),
        ("修改标题和 Abstract", ["Title", "Abstract"]),
        ("逐段润色第1页前两段", ["Title", "Authors"]),
    ]:
        space = _research_edit(question, "Title", "Authors", "Abstract", "Body")
        assert isinstance(space.base, Draft)
        space.base.blocks[0].kind = "title"
        space.base.blocks[2].kind = "heading"
        assert [b["text"] for b in space.context()["blocks"]] == expected
