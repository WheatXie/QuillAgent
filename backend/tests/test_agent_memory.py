"""会话研究记忆离线回归：近期两轮、范围隔离、版本失效、召回、约定回执与 SSE 一致性。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import test_agent_approval_stream as fixtures
from sqlalchemy import update

from quill_agent import schemas
from quill_agent.agent import memory_selector
from quill_agent.agent.memory import PastTurn, plan_memory
from quill_agent.db import engine as db_engine
from quill_agent.db.models import File as FileRow
from quill_agent.db.models import Message, new_id, utcnow
from quill_agent.errors import ErrorCode
from quill_agent.main import app
from quill_agent.model_providers.client import Completion, ToolCallRequest, ToolCompletion

USAGE = fixtures.USAGE


class _TwoStepModel:
    """每轮先调用 list_files，再输出预置正文，并记录模型实际收到的消息。"""

    def __init__(self, answers: Sequence[str]) -> None:
        self._answers = iter(answers)
        self._calls = 0
        self.sent: list[list[dict[str, Any]]] = []

    async def __call__(
        self, _settings: object, messages: Sequence[dict[str, Any]], **_: object
    ) -> ToolCompletion:
        """按奇偶调用返回工具调用或最终文本。"""
        self._calls += 1
        if self._calls % 2:
            self.sent.append([dict(msg) for msg in messages])
            call = ToolCallRequest(id=f"list_{self._calls}", name="list_files", arguments="{}")
            return ToolCompletion(text="", reasoning="", tool_calls=(call,), usage=USAGE)
        payload = json.dumps(
            {"answer": next(self._answers), "citations": [], "evidence_insufficient": False},
            ensure_ascii=False,
        )
        return ToolCompletion(text=payload, reasoning="", tool_calls=(), usage=USAGE)


def _turn_data(question: str, answer: str, **extra: Any) -> dict[str, Any]:
    """构造历史回合种子。"""
    return {"question": question, "answer": answer, **extra}


def _evidence_ref(file_id: str, revision: int) -> dict[str, Any]:
    """构造记忆范围校验关心的版本引用。"""
    return {"file_id": file_id, "parse_revision": revision}


def _pairs(sent: Sequence[dict[str, Any]]) -> list[str]:
    """断言系统消息、成对历史与当前用户消息，返回中间消息正文。"""
    assert sent[0]["role"] == "system" and sent[-1]["role"] == "user"
    middle = sent[1:-1]
    assert [msg["role"] for msg in middle] == ["user", "assistant"] * (len(middle) // 2)
    return [str(msg["content"]) for msg in middle]


async def _seed(env: fixtures._StreamEnv, turns: Sequence[dict[str, Any]]) -> list[tuple[str, str]]:
    """按顺序写入完整问答轮，返回对应的 (user_id, assistant_id)。"""
    ids: list[tuple[str, str]] = []
    base = utcnow() - timedelta(hours=1)
    async with env.session_factory() as db:
        for index, turn in enumerate(turns):
            user_id, answer_id = new_id(), new_id()
            file_id = turn.get("file_id")
            created_at = base + timedelta(seconds=index * 2)
            db.add(
                Message(
                    id=user_id,
                    session_id=env.session_id,
                    role="user",
                    content=turn["question"],
                    refs=[{"kind": "file", "file_id": file_id}] if file_id else [],
                    created_at=created_at,
                )
            )
            db.add(
                Message(
                    id=answer_id,
                    session_id=env.session_id,
                    role="assistant",
                    content=turn["answer"],
                    refs=turn.get("refs", []),
                    research_context=turn.get("context", {"enabled": True}),
                    created_at=created_at + timedelta(microseconds=1),
                )
            )
            ids.append((user_id, answer_id))
        await db.commit()
    return ids


async def _turn(
    client: httpx.AsyncClient,
    session_id: str,
    content: str,
    *,
    scope: str = "project",
    file_id: str | None = None,
) -> dict[str, Any]:
    """跑一轮 Agent SSE，返回 done 事件。"""
    body: dict[str, object] = {"content": content, "scope": scope, "mode": "agent"}
    if file_id is not None:
        body["file_id"] = file_id
    resp = await client.post(f"/api/sessions/{session_id}/turns/stream", json=body)
    assert resp.status_code == 200, resp.text
    events = fixtures._parse_sse_text(resp.text)
    assert events[-1]["type"] == "done"
    return events[-1]


async def _history(client: httpx.AsyncClient, session_id: str) -> list[dict[str, Any]]:
    """读取会话完整消息历史。"""
    resp = await client.get(f"/api/sessions/{session_id}/messages")
    assert resp.status_code == 200
    return resp.json()


async def _update_file(env: fixtures._StreamEnv, file_id: str, **values: Any) -> None:
    """更新隔离库中的文献状态。"""
    async with env.session_factory() as db:
        await db.execute(update(FileRow).where(FileRow.id == file_id).values(**values))
        await db.commit()


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: Sequence[str]
) -> tuple[fixtures._StreamEnv, _TwoStepModel]:
    """创建隔离环境、写入单条会话并接管离线模型与路由数据库依赖。"""
    env = fixtures._setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(db_engine, "SessionFactory", env.session_factory)
    model = _TwoStepModel(answers)
    fixtures._patch_agent_model(monkeypatch, model)
    return env, model


def _run(env: fixtures._StreamEnv, scenario: Callable[[], Awaitable[None]]) -> None:
    """运行异步场景并在结束时释放引擎。"""

    async def wrapper() -> None:
        try:
            await scenario()
        finally:
            await env.engine.dispose()

    asyncio.run(wrapper())


def test_memory_api_contract_sse_history_and_title(  # noqa: PLR0915  在同一会话按序验证修改、清空与暂停
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """默认开启、更新/清空/关闭约定真实改变模型输入，首轮命名且 SSE done 与历史一致。"""
    env, model = _setup(
        tmp_path,
        monkeypatch,
        ["第一轮回答", "第二轮回答", "第三轮回答", "第四轮回答", "第五轮回答"],
    )

    async def scenario() -> None:  # noqa: PLR0915  在同一会话按序验证修改、清空与暂停
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            q1 = "第一个问题 alpha"
            dones = [await _turn(client, env.session_id, q1)]
            first = dones[0]
            assert first["session"]["title"] == q1
            assert first["session"]["memory"] == {"enabled": True, "brief": ""}
            rc1 = first["assistant"]["research_context"]
            assert rc1 is not None and rc1["enabled"] is True
            assert rc1["searches"] == rc1["reads"] == rc1["registered"] == rc1["tool_errors"] == 0
            assert (rc1["used_brief"], rc1["history_chars"]) == (False, 0)
            assert rc1["recent_ids"] == rc1["recalled_ids"] == []
            assert _pairs(model.sent[0]) == [] and model.sent[0][-1]["content"] == q1

            put = await client.put(
                f"/api/sessions/{env.session_id}/memory",
                json={"enabled": True, "brief": "  回答先给结论。  "},
            )
            assert put.status_code == 200
            assert put.json()["memory"] == {"enabled": True, "brief": "回答先给结论。"}
            q2 = "第二个问题 beta"
            dones.append(await _turn(client, env.session_id, q2))
            second = dones[1]
            rc2 = second["assistant"]["research_context"]
            assert second["session"]["title"] == q1
            assert second["session"]["memory"] == {"enabled": True, "brief": "回答先给结论。"}
            assert rc2 is not None and rc2["used_brief"] is True
            assert rc2["recent_ids"] == [first["user"]["id"]]
            assert rc2["history_chars"] == len("回答先给结论。") + len(q1) + len("第一轮回答")
            assert _pairs(model.sent[1]) == [q1, "第一轮回答"]
            assert "回答先给结论。" in model.sent[1][-1]["content"]

            cleared = await client.put(
                f"/api/sessions/{env.session_id}/memory",
                json={"enabled": True, "brief": ""},
            )
            assert cleared.json()["memory"] == {"enabled": True, "brief": ""}
            q3 = "第三个问题 gamma"
            dones.append(await _turn(client, env.session_id, q3))
            rc3 = dones[2]["assistant"]["research_context"]
            assert rc3 is not None and rc3["used_brief"] is False
            assert rc3["recent_ids"] == [first["user"]["id"], second["user"]["id"]]
            assert _pairs(model.sent[2]) == [q1, "第一轮回答", q2, "第二轮回答"]
            assert model.sent[2][-1]["content"] == q3
            assert "回答先给结论。" not in json.dumps(model.sent[2], ensure_ascii=False)

            disabled = await client.put(
                f"/api/sessions/{env.session_id}/memory",
                json={"enabled": False, "brief": "停用后仍保留约定"},
            )
            assert disabled.json()["memory"] == {"enabled": False, "brief": "停用后仍保留约定"}
            q4 = "第四个问题 delta"
            dones.append(await _turn(client, env.session_id, q4))
            fourth = dones[3]
            assert fourth["session"]["title"] == q1
            assert fourth["session"]["memory"] == {"enabled": False, "brief": "停用后仍保留约定"}
            rc4 = fourth["assistant"]["research_context"]
            assert rc4["enabled"] is False and rc4["used_brief"] is False
            assert rc4["recent_ids"] == rc4["recalled_ids"] == [] and rc4["history_chars"] == 0
            assert _pairs(model.sent[3]) == [] and model.sent[3][-1]["content"] == q4
            assert "停用后仍保留约定" not in json.dumps(model.sent[3], ensure_ascii=False)

            enabled = await client.put(
                f"/api/sessions/{env.session_id}/memory",
                json={"enabled": True, "brief": ""},
            )
            assert enabled.json()["memory"] == {"enabled": True, "brief": ""}
            q5 = "第五个问题 epsilon"
            dones.append(await _turn(client, env.session_id, q5))
            rc5 = dones[4]["assistant"]["research_context"]
            assert rc5["recent_ids"] == [dones[1]["user"]["id"], dones[2]["user"]["id"]]
            assert _pairs(model.sent[4]) == [q2, "第二轮回答", q3, "第三轮回答"]
            assert all(
                text not in json.dumps(model.sent[4], ensure_ascii=False)
                for text in ("第四轮回答", "停用后仍保留约定")
            )

            brief400 = "字" * 400
            ok = await client.put(
                f"/api/sessions/{env.session_id}/memory",
                json={"enabled": True, "brief": brief400},
            )
            assert ok.status_code == 200 and ok.json()["memory"]["brief"] == brief400
            too_long = await client.put(
                f"/api/sessions/{env.session_id}/memory",
                json={"enabled": True, "brief": "字" * 401},
            )
            assert too_long.status_code == 422
            missing = await client.put(
                "/api/sessions/missing-session/memory",
                json={"enabled": True, "brief": ""},
            )
            assert missing.status_code == 404
            assert missing.json()["code"] == int(ErrorCode.SESSION_MISSING)

            history = await _history(client, env.session_id)
            expected = [item for done in dones for item in (done["user"], done["assistant"])]
            assert history == expected

    _run(env, scenario)


def test_recent_two_rounds_scope_isolation_and_old_refs_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同会话单篇/全项目互不串，各范围保留最近两轮完整问答并移除旧轮 E 编号。"""
    env, model = _setup(tmp_path, monkeypatch, ["文件A新回答", "项目新回答"])

    async def scenario() -> None:
        ids = await _seed(
            env,
            [
                _turn_data(
                    "文件A问题一 [E1]",
                    "文件A回答一 E2",
                    file_id=env.file_a_id,
                    context={"enabled": True, "file_revision": 2},
                ),
                _turn_data("项目问题一", "项目回答一"),
                _turn_data("文件B问题一", "文件B回答一", file_id=env.file_b_id),
                _turn_data(
                    "文件A问题二",
                    "文件A回答二",
                    file_id=env.file_a_id,
                    refs=[_evidence_ref(env.file_a_id, 2)],
                ),
                _turn_data("项目问题二", "项目回答二"),
                _turn_data("版本未知的问题", "无法核实的旧回答", file_id=env.file_a_id),
            ],
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            file_done = await _turn(
                client, env.session_id, "文件A当前问题", scope="file", file_id=env.file_a_id
            )
            file_rc = file_done["assistant"]["research_context"]
            assert file_rc["recent_ids"] == [ids[0][0], ids[3][0]]
            assert file_rc["recalled_ids"] == []
            assert _pairs(model.sent[0]) == [
                "文件A问题一",
                "文件A回答一",
                "文件A问题二",
                "文件A回答二",
            ]
            dumped = json.dumps(model.sent[0][1:], ensure_ascii=False)
            assert all(x not in dumped for x in ("项目问题一", "文件B问题一", "[E1]", "E2"))

            project_done = await _turn(client, env.session_id, "项目当前问题")
            project_rc = project_done["assistant"]["research_context"]
            assert project_rc["recent_ids"] == [ids[1][0], ids[4][0]]
            assert project_rc["recalled_ids"] == []
            assert _pairs(model.sent[1]) == ["项目问题一", "项目回答一", "项目问题二", "项目回答二"]
            dumped = json.dumps(model.sent[1][1:], ensure_ascii=False)
            assert all(x not in dumped for x in ("文件A", "文件A新回答"))

    _run(env, scenario)


def test_long_history_recalls_question_term_without_replaying_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """长历史只按术语召回较早提问，不重放旧回答，近期两轮仍完整且旧 E 已清理。"""
    env, model = _setup(tmp_path, monkeypatch, ["本轮新回答"])

    async def scenario() -> None:
        older = [
            _turn_data("ResNet 残差连接", "OLD_ANSWER_RESNET"),
            _turn_data("Quantum QUBIT 量子", "OLD_ANSWER_QUBIT"),
            _turn_data("StyleGAN 样式生成", "OLD_ANSWER_STYLE"),
            _turn_data("PagedAttention 的吞吐提升 [E6]", "OLD_RECALLED_ANSWER [E7]"),
            _turn_data("图神经网络消息传递", "OLD_ANSWER_GNN"),
            _turn_data("中文摘要抽取", "OLD_ANSWER_SUMMARY"),
        ]
        recent = [
            _turn_data("最近一轮问题", "RECENT_ANSWER_1 [E8]"),
            _turn_data("最近二轮问题", "RECENT_ANSWER_2 E9"),
        ]
        ids = await _seed(env, [*older, *recent])
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            done = await _turn(client, env.session_id, "PagedAttention 吞吐")
            receipt = done["assistant"]["research_context"]
            assert receipt["recent_ids"] == [ids[-2][0], ids[-1][0]]
            assert receipt["recalled_ids"] == [ids[3][0]]
            sent = model.sent[0]
            assert _pairs(sent) == [
                "最近一轮问题",
                "RECENT_ANSWER_1",
                "最近二轮问题",
                "RECENT_ANSWER_2",
            ]
            current = sent[-1]["content"]
            assert current.endswith("当前提问\nPagedAttention 吞吐")
            assert json.loads(current.splitlines()[1]) == {
                "研究约定": "",
                "较早的提问": ["PagedAttention 的吞吐提升"],
            }
            dumped = json.dumps(sent[1:], ensure_ascii=False)
            for absent in ("OLD_ANSWER_", "OLD_RECALLED_ANSWER", "[E6]", "[E7]", "[E8]", "E9"):
                assert absent not in dumped

    _run(env, scenario)


def test_reparse_and_soft_delete_drop_stale_citations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重解析换版或软删文献后，带旧引用的历史回合不再进入模型上下文与回执。"""
    env, model = _setup(tmp_path, monkeypatch, ["检查一", "检查二", "检查三"])

    async def scenario() -> None:
        ids = await _seed(
            env,
            [
                _turn_data("旧论文A问题", "A 的旧回答", refs=[_evidence_ref(env.file_a_id, 2)]),
                _turn_data("旧论文B问题", "B 的旧回答", refs=[_evidence_ref(env.file_b_id, 3)]),
            ],
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            first = await _turn(client, env.session_id, "检查一")
            assert first["assistant"]["research_context"]["recent_ids"] == [ids[0][0], ids[1][0]]
            assert "A 的旧回答" in json.dumps(model.sent[0][1:], ensure_ascii=False)

            await _update_file(env, env.file_a_id, parse_revision=3)
            second = await _turn(client, env.session_id, "检查二")
            rc2 = second["assistant"]["research_context"]
            assert ids[0][0] not in rc2["recent_ids"] + rc2["recalled_ids"]
            dumped = json.dumps(model.sent[1][1:], ensure_ascii=False)
            assert "A 的旧回答" not in dumped and "B 的旧回答" in dumped

            await _update_file(env, env.file_b_id, deleted_at=utcnow())
            third = await _turn(client, env.session_id, "检查三")
            rc3 = third["assistant"]["research_context"]
            stale_ids = [ids[0][0], ids[1][0]]
            assert all(item not in rc3["recent_ids"] + rc3["recalled_ids"] for item in stale_ids)
            dumped = json.dumps(model.sent[2][1:], ensure_ascii=False)
            assert all(x not in dumped for x in ("A 的旧回答", "B 的旧回答"))
            assert "检查一" in dumped and "检查二" in dumped

    _run(env, scenario)


def test_uncited_file_turn_depends_on_the_selected_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单篇只列出文件而没有最终引用，别篇更新仍能接话，本篇重解析则忘记旧结论。"""
    env, model = _setup(tmp_path, monkeypatch, ["旧版说明", "旧版提醒", "新版说明"])

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

            async def ask(question: str) -> dict[str, Any]:
                return await _turn(
                    client, env.session_id, question, scope="file", file_id=env.file_a_id
                )

            first = await ask("对这篇文章写下说明")
            assert not first["assistant"]["refs"]
            assert first["assistant"]["research_context"]["file_revision"] == 2
            await _update_file(env, env.file_b_id, parse_revision=4)
            await ask("上次写了什么？")
            assert "旧版说明" in _pairs(model.sent[1])
            await _update_file(env, env.file_a_id, parse_revision=3)
            current = fixtures._paper_a_doc(env.file_a_id)
            current["parse_revision"] = current["blocks"][0]["parse_revision"] = 3
            fixtures._write_blocks(env.derived_dir, env.file_a_id, current)
            fresh = await ask("再看看这篇")
            assert _pairs(model.sent[2]) == []
            assert fresh["assistant"]["research_context"]["recent_ids"] == []
            assert fresh["assistant"]["research_context"]["file_revision"] == 3

    _run(env, scenario)


def test_memory_excerpt_boundaries_and_round_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """精确 400 字不截断；超长保留尾部并清理旧 E；历史只读取最近 40 轮。"""
    settings = {"enabled": True, "brief": ""}
    exact = plan_memory("问题", [PastTurn("x", "[E1] " + "甲" * 400, "答")], settings)
    assert exact.recent[0].question == "甲" * 400
    long_question = "[E12] " + "甲" * 300 + " 中间 E34 " + "乙" * 300 + " 尾部锚点END"
    shortened = (
        plan_memory("问题", [PastTurn("x", long_question, "答")], settings).recent[0].question
    )
    assert len(shortened) <= 400 and "…" in shortened and shortened.endswith("尾部锚点END")
    assert "E12" not in shortened and "E34" not in shortened
    old_question = "ALPHA_TERM [E7] " + "丙" * 300 + " 老问题尾部"
    recalled = plan_memory(
        "ALPHA_TERM",
        [
            PastTurn("n1", "最近一问", "答"),
            PastTurn("n2", "上一轮", "答"),
            PastTurn("old", old_question, "答"),
        ],
        settings,
    ).recalled
    assert len(recalled) == 1 and len(recalled[0].question) <= 240
    assert recalled[0].question.endswith("老问题尾部") and "E7" not in recalled[0].question

    env, _model = _setup(tmp_path, monkeypatch, ["边界回答"])

    async def scenario() -> None:
        turns = [_turn_data("ALPHA_EDGE_OLD", "答")] + [
            _turn_data("BETA_EDGE_KEEP" if index == 1 else f"普通问题{index}", "答")
            for index in range(1, 41)
        ]
        ids = await _seed(env, turns)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            done = await _turn(client, env.session_id, "ALPHA_EDGE_OLD BETA_EDGE_KEEP")
            receipt = done["assistant"]["research_context"]
            assert receipt["recent_ids"] == [ids[-2][0], ids[-1][0]]
            assert ids[0][0] not in receipt["recalled_ids"] + receipt["recent_ids"]
            assert ids[1][0] in receipt["recalled_ids"]

    _run(env, scenario)


def test_deep_effort_and_hidden_reasoning_stay_local_to_one_turn(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """deep 指令只进本轮 system，原文与历史不污染，两轮均不公开私有思维。"""
    env = fixtures._setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(db_engine, "SessionFactory", env.session_factory)
    sent: list[list[dict[str, Any]]] = []
    calls = 0

    def scripted(messages: Sequence[Any], _tools: object) -> ToolCompletion:
        nonlocal calls
        calls += 1
        if calls % 2:
            sent.append([dict(msg) for msg in messages])
            call = ToolCallRequest(id=f"list_{calls}", name="list_files", arguments="{}")
            return ToolCompletion(
                text="", reasoning="SECRET_REASONING", tool_calls=(call,), usage=USAGE
            )
        payload = json.dumps(
            {"answer": f"回答{calls // 2}", "citations": [], "evidence_insufficient": False},
            ensure_ascii=False,
        )
        return ToolCompletion(
            text=payload, reasoning="SECRET_REASONING", tool_calls=(), usage=USAGE
        )

    fixtures._patch_agent_model(monkeypatch, fixtures._ScriptedModel([scripted]))

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            q1, q2 = "第一轮问题原文 alpha", "第二轮问题原文 beta"
            r1 = await client.post(
                f"/api/sessions/{env.session_id}/turns/stream",
                json={
                    "content": q1,
                    "scope": "project",
                    "mode": "agent",
                    "effort": "deep",
                    "show_reasoning": False,
                },
            )
            assert r1.status_code == 200, r1.text
            e1 = fixtures._parse_sse_text(r1.text)
            assert all(event["type"] != "reasoning" for event in e1)
            d1 = e1[-1]
            assert (d1["type"], d1["assistant"]["content"]) == ("done", "回答1")
            assert (d1["user"]["content"], d1["session"]["title"]) == (q1, q1)
            assert "关键依据与适用条件" in sent[0][0]["content"]
            assert sent[0][-1]["content"] == q1
            assert all("关键依据与适用条件" not in m["content"] for m in sent[0][1:])

            r2 = await client.post(
                f"/api/sessions/{env.session_id}/turns/stream",
                json={"content": q2, "scope": "project", "mode": "agent"},
            )
            assert r2.status_code == 200, r2.text
            e2 = fixtures._parse_sse_text(r2.text)
            assert all(e["type"] != "reasoning" for e in e2)
            assert "SECRET_REASONING" not in r1.text + r2.text
            assert any(e["type"] == "tool_result" and "篇" in e["summary"] for e in e2)
            d2 = e2[-1]
            assert (d2["type"], d2["user"]["content"], d2["assistant"]["content"]) == (
                "done",
                q2,
                "回答2",
            )
            assert _pairs(sent[1]) == [q1, "回答1"]
            assert "关键依据与适用条件" not in json.dumps(sent[1], ensure_ascii=False)
            history = await _history(client, env.session_id)
            assert "SECRET_REASONING" not in json.dumps(history)
            assert [m["content"] for m in history] == [q1, "回答1", q2, "回答2"]
            assert "关键依据与适用条件" not in json.dumps(history, ensure_ascii=False)

    _run(env, scenario)


def test_older_recall_needs_a_reference_not_just_the_same_topic():
    """相同术语不足以带回旧问，显式回指可带回，近期问答始终保留。"""
    turns = [
        PastTurn("new", "读摘要", "摘要"),
        PastTurn("recent", "读引言", "引言"),
        PastTurn("old", "ImageNet 的分类精度", "历史回答"),
    ]
    independent = plan_memory(
        "ImageNet 数据集是怎样标注的？", turns, {"enabled": True, "brief": ""}
    )
    followup = plan_memory("之前的 ImageNet 分类精度呢？", turns, {"enabled": True, "brief": ""})
    assert not independent.recalled
    assert independent.recent == followup.recent and len(independent.recent) == 2
    assert [t.message_id for t in followup.recalled] == ["old"]
    assert followup.recalled[0].answer == ""


def test_independent_question_and_decimal_reference() -> None:
    """完整问题中的指示词与真正依赖旧设定的小数追问需要不同处理。"""
    recent = [PastTurn(str(i), "阅读摘要", "答") for i in range(2)]
    old = [
        PastTurn("distractor", "温度保持 1.02。", ""),
        PastTurn("source", "实验用的是温度 0.02。", ""),
    ]
    settings: schemas.MemoryOut = {"enabled": True, "brief": ""}
    independent = plan_memory("温度变化对这个实验设计有什么影响？", recent + old, settings)
    assert not independent.recalled
    query = "那从 0.02 再降到 0.01 呢？"
    plan = plan_memory(query, recent + old, settings)
    assert [t.message_id for t in plan.recalled] == ["source"]
    ambiguous = [*recent, *old, PastTurn("another", "优化器的学习率取 0.02", "")]
    assert not plan_memory(query, ambiguous, settings).recalled


def test_opt_in_selector_uses_only_scoped_questions_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """额外请求不含旧答案和约定。非法编号、超时都回到本地，关闭后不再访问选择器。"""
    env, model = _setup(tmp_path, monkeypatch, ["一", "二", "三", "四"])
    calls: list[dict[str, Any]] = []

    async def select(_: object, messages: list[dict[str, Any]], **_kwargs: Any) -> Completion:
        calls.append(json.loads(messages[-1]["content"]))
        if len(calls) == 3:
            raise TimeoutError
        return Completion("[0]" if len(calls) == 1 else "[-1]", USAGE)

    monkeypatch.setattr(memory_selector, "complete", select)

    async def scenario() -> None:
        ids = await _seed(
            env,
            [
                _turn_data("多头注意力 [E8]", "OLD_PRIVATE"),
                _turn_data("AlphaTest 吞吐", "旧回答"),
                _turn_data("别的文件", "无关", file_id="outside"),
                _turn_data("暂停时问的", "无关", context={"enabled": False}),
                _turn_data("最近一问", "答"),
                _turn_data("最近二问", "答"),
            ],
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            path = f"/api/sessions/{env.session_id}/memory"
            data = {"enabled": True, "strategy": "model", "brief": "研究约定保密"}
            assert (await client.put(path, json=data)).json()["memory"] == data
            first = await _turn(client, env.session_id, "怎么分头？")
            receipt = first["assistant"]["research_context"]
            assert receipt["selection"] == "model" and receipt["recalled_ids"] == [ids[0][0]]
            assert receipt["selection_tokens"] == USAGE["total_tokens"]
            assert calls == [{"query": "怎么分头？", "older": ["多头注意力", "AlphaTest 吞吐"]}]
            assert "OLD_PRIVATE" not in str(model.sent[0])
            for _ in range(2):
                reply = await _turn(client, env.session_id, "之前的 AlphaTest 呢？")
                usage = reply["assistant"]["research_context"]
                assert usage["selection"] == "fallback"
                assert ids[1][0] in usage["recalled_ids"]
            await client.put(path, json={**data, "enabled": False})
            disabled = await _turn(client, env.session_id, "再试")
            assert "selection" not in disabled["assistant"]["research_context"]
            assert len(calls) == 3

    _run(env, scenario)
