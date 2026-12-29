"""项目指引的匹配、完整篇预算、并发保护、断点一致性和实际模型输入。"""

import asyncio
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest
from test_agent_approval_stream import _patch_agent_model, _ScriptedModel, _setup_env, _StreamEnv
from test_research_pauses import QUESTION, _answer, _pause

from quill_agent import skills
from quill_agent.agent import service
from quill_agent.db import engine
from quill_agent.main import app
from quill_agent.model_providers.client import ToolChatMessage, ToolCompletion, ToolDefinition


def _sample(name: str, **changes: object) -> skills.Skill:
    return skills.Skill.model_validate(
        {
            "name": name,
            "scenes": ["research"],
            "enabled": True,
            "description": "研究",
            "instructions": "先按样本量分组",
        }
        | changes
    )


def test_selection() -> None:
    """明确点名优先于词匹配和常驻指引，禁用或跨范围即使点名也不出现。"""
    library = skills.Library(
        version=1,
        items=[
            _sample("default", always=True, instructions="长" * 5900),
            _sample("table", triggers=["图表"], instructions="表" * 2500),
            _sample("important"),
            _sample("draft", scenes=["draft"]),
            _sample("hidden", enabled=False),
        ],
    )
    match = skills.choose(library, "research", "@important 对比图表 @draft @hidden")
    assert match.names == ("important", "table")
    assert match.skipped == ("default",)
    assert not any(t in match.prompt for t in ("hidden", "draft", "长"))
    assert skills.choose(library, "draft", "@draft 检查图表").names == ("draft",)
    assert skills.choose(library, "research", "a@important.net @table-x").names == ("default",)
    assert skills.choose(library, "notes", "@important") == skills.Selection()


async def _save(api: httpx.AsyncClient, env: _StreamEnv) -> str:
    path = f"/api/projects/{env.project_id}/skills"
    assert (await api.get(path)).json() == {"version": 0, "items": []}
    active = _sample("evidence", triggers=["flashattention"]).model_dump()
    other = _sample("wording", always=True, scenes=["notes"]).model_dump()
    data = {"version": 0, "items": [active, other]}
    assert (await api.put(path, json=data)).json()["version"] == 1
    assert (await api.put(path, json=data)).status_code == 409
    assert (await api.put(path, json={"version": 1, "items": [active, active]})).status_code == 422
    assert (await api.get("/api/projects/missing/skills")).status_code == 404
    return path


async def _resume(env: _StreamEnv, monkeypatch: pytest.MonkeyPatch, task: str) -> None:
    def validate(
        messages: Sequence[ToolChatMessage], tools: Sequence[ToolDefinition] | None
    ) -> ToolCompletion:
        assert (
            "先按样本量分组" in messages[0]["content"] and "wording" not in messages[0]["content"]
        )
        assert messages[1]["content"] == QUESTION
        return _answer(messages, tools)

    _patch_agent_model(monkeypatch, _ScriptedModel([validate]))
    gen = service.stream_turn(
        env.session_id, QUESTION, scope="project", mode="agent", resume_id=task
    )
    events = [ev async for ev in gen]
    assert events[-1]["type"] == "done"
    assert events[-1]["assistant"]["research_context"]["skills"] == ["evidence"]


def test_scope_and_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """批注指引修改不影响研究续跑。当前研究指引变更使续跑失效，恢复原指引后可以继续。"""
    env = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(engine, "SessionFactory", env.session_factory)

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as api:
            path = await _save(api, env)
            task = await _pause(env, monkeypatch)
            saved = (await api.get(path)).json()
            saved["items"][1]["instructions"] = "改成圈画"
            saved = (await api.put(path, json=saved)).json()
            assert (await service.pending_research(env.session_id))[0]["resumable"]
            saved["items"][0]["enabled"] = False
            saved = (await api.put(path, json=saved)).json()
            assert not (await service.pending_research(env.session_id))[0]["resumable"]
            saved["items"][0]["enabled"] = True
            assert (await api.put(path, json=saved)).status_code == 200
            await _resume(env, monkeypatch, task)
        await env.engine.dispose()

    asyncio.run(check())


def test_specific_triggers_and_explicit_skill_commands() -> None:
    """同一处词只取更具体的指引，否定和路径不误选。"""
    library = skills.Library(
        version=1,
        items=[
            _sample("broad", triggers=["表"]),
            _sample("specific", triggers=["对比表"]),
            _sample("notes", triggers=["摘要"]),
            _sample("focus"),
            _sample("hidden", enabled=False),
            _sample("other", scenes=["draft"]),
        ],
    )

    def names(text: str) -> tuple[str, ...]:
        return skills.choose(library, "research", text).names

    assert names("/focus 不要写摘要，请给对比表") == ("focus", "specific")
    assert names("/skill focus 给一份比较表") == ("focus", "specific")
    assert names("/focus/a.txt @notes") == ("notes",)
    assert names("见 /focus 说明") == ()
    assert names("/hidden @other") == ()
    assert names("不要 @notes，只要 @focus") == ("focus",)


def test_complete_skill_prompt_budget() -> None:
    """正文单独能装下，算上头尾和分隔符后需完整跳过。"""
    library = skills.Library(
        version=1,
        items=[
            _sample("first", instructions="甲" * 4000),
            _sample("second", instructions="乙" * 3890),
            *[_sample(name, always=True) for name in ("a", "b", "c", "d")],
        ],
    )
    result = skills.choose(library, "research", "/first @second")
    assert result.names == ("first", "a", "b", "c")
    assert result.skipped == ("second", "d")
    assert len(result.prompt) <= 8000 and "乙" not in result.prompt
