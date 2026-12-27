"""只读协作在真实状态图、临时 SQLite 和离线模型上的回归。"""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_agent_approval_stream import (
    USAGE,
    _parse_sse_text,
    _patch_agent_model,
    _ScriptedModel,
    _setup_env,
    _StreamEnv,
)

from quill_agent.agent import graph, service, team
from quill_agent.agent.tools import EvidenceRegistry
from quill_agent.main import app
from quill_agent.model_providers.client import (
    ProviderTimeoutError,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

QUESTION = "对照两篇文章的实验数据。"
FORM = {"content": QUESTION, "mode": "agent", "scope": "project", "team": True}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


class _TeamModel(_ScriptedModel):
    """通过真实工具检索两篇不同论文，子分支本地编号都从 E1 起算。"""

    def __init__(self, env: _StreamEnv, fault: str = "") -> None:
        super().__init__([])
        self.env = env
        self.fault = fault
        self.started: set[str] = set()
        self.planned = asyncio.Event()
        self.child_calls = 0
        self.closed = 0
        self.main_view = ""
        self.tools: list[set[str]] = []

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        role = (messages[0].get("content") or "").split(" · ")[0]
        if role not in {"evidence_scout", "claim_reviewer"}:
            self.main_view = messages[-1].get("content") or ""
            if self.fault == "pause":
                raise ProviderTimeoutError("上游超时")
            answer = "依据 [E1]。" if "[E2]" not in self.main_view else "依据 [E1] 和 [E2]。"
            if self.fault == "forged_parent":
                answer += " [E999]"
            return ToolCompletion(answer, "", (), USAGE)
        self.child_calls += 1
        payload = json.loads(messages[-1].get("content") or "")
        review = role == "claim_reviewer"
        if tools:
            self.tools.append({d["function"]["name"] for d in tools})
            self.started.add(role)
            if len(self.started) == 2:
                self.planned.set()
            await self.planned.wait()
            return await self._plan(review, payload)
        if review and self.fault == "forged_child":
            item = {"id": "E999", "quote": "invented_quote"}
        else:
            item = {"id": "E1", "quote": payload["sources"]["E1"][0][:80]}
        return ToolCompletion(json.dumps({"findings": [item]}), "PRIVATE", (), USAGE)

    async def _plan(self, review: bool, payload: dict[str, Any]) -> ToolCompletion:
        file_id = self.env.file_b_id if review else self.env.file_a_id
        if self.fault == "cancel" or (review and self.fault == "timeout"):
            try:
                await asyncio.Event().wait()
            finally:
                self.closed += 1
        if review and self.fault in {"write_note", "run_python", "delegate"}:
            call = ToolCallRequest("untrusted", self.fault, "{}")
        elif review and self.fault == "outside":
            call = ToolCallRequest("untrusted", "read_file", json.dumps({"file_id": file_id}))
        elif payload.get("file_id"):
            call = ToolCallRequest(
                "search", "search_project", json.dumps({"query": "GPU SRAM", "top_k": 999})
            )
        else:
            call = ToolCallRequest("read", "read_file", json.dumps({"file_id": file_id}))
        return ToolCompletion("", "PRIVATE", (call,), USAGE)


async def _ask(client: httpx.AsyncClient, path: str, form: dict[str, Any]) -> list[dict[str, Any]]:
    async with asyncio.timeout(4):
        response = await client.post(path + "/turns/stream?trace=true", json=form)
        assert response.status_code == 200
        return _parse_sse_text(response.text)


def test_parallel_evidence_merges_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """核对后上游断开，接续跳过两支，保持独立证据位置、正确用量和原问题。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _TeamModel(env, "pause")
    _patch_agent_model(monkeypatch, model)
    path = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        try:
            async with _client() as client:
                events = await _ask(client, path, FORM)
                assert events[-1]["type"] == "error"
                _check_tree(events)
                assert model.tools == [{"read_file", "search_project"}] * 2
                (pause,) = (await client.get(path + "/paused")).json()
                assert pause["team"] and pause["evidence"] == 2 and pause["resumable"]
                model.fault = ""
                resumed = await _ask(
                    client, path, {**FORM, "team": False, "resume_id": pause["id"]}
                )
                assert model.child_calls == 4
                assert resumed[-1]["type"] == "done"
                _check_done(env, resumed[-1])
                _check_provenance(resumed)
                assert (await client.get(path + "/paused")).json() == []
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _check_provenance(events: list[dict[str, Any]]) -> None:
    """续跑不会重派助手，仍能从原登记表回溯两条已采纳的依据。"""
    checks = [e["node"]["citations"] for e in events if "citations" in e.get("node", {})]
    assert checks == [
        {
            "registered": 2,
            "cited": 2,
            "inline": 2,
            "unknown": 0,
            "retained": 2,
            "locators": 2,
            "evidence_scout": [1],
            "claim_reviewer": [2],
            "team_retained": [1, 2],
        }
    ]


def _check_tree(events: list[dict[str, Any]]) -> None:
    nodes = [
        e["node"] for e in events if e["type"] == "trace" and e["node"]["status"] == "completed"
    ]
    assert "PRIVATE" not in json.dumps(events, ensure_ascii=False)
    agents = {n["name"]: n["node_id"] for n in nodes if n["kind"] == "agent"}
    assert set(agents) == {"evidence_scout", "claim_reviewer"}
    for parent in agents.values():
        assert [n["kind"] for n in nodes if n["parent_id"] == parent] == [
            "model",
            "tool",
            "model",
            "verification",
        ]


def _check_done(env: _StreamEnv, event: dict[str, Any]) -> None:
    receipt = event["assistant"]["research_context"]
    assert event["user"]["content"] == event["session"]["title"] == QUESTION
    assert receipt["team"]["tokens"] == 120 and receipt["total_tokens"] == 150
    assert receipt["team"]["registered"] == receipt["registered"] == 2
    assert receipt["team"]["calls"] == 4 and receipt["reads"] == 2
    assert [(r["file_id"], r["evidence_ids"]) for r in event["assistant"]["refs"]] == [
        (env.file_a_id, ["E1"]),
        (env.file_b_id, ["E2"]),
    ]


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("", "completed"),
        ("outside", "failed"),
        ("forged_child", "unverified"),
        ("forged_parent", "completed"),
        ("timeout", "timeout"),
    ],
)
def test_single_file_and_partial_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str, expected: str
) -> None:
    """单篇文献去重，单支越界、伪造或超时不会淹没有效依据。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _TeamModel(env, fault)
    _patch_agent_model(monkeypatch, model)
    if fault == "timeout":
        monkeypatch.setattr(team, "BRANCH_SECONDS", 0.35)
    form = {**FORM, "scope": "file", "file_id": env.file_a_id}

    async def scenario() -> None:
        try:
            async with _client() as client:
                events = await _ask(client, f"/api/sessions/{env.session_id}", form)
                answer = events[-1]["assistant"]
                report = answer["research_context"]["team"]
                assert (
                    report["evidence_scout"] == "completed" and report["claim_reviewer"] == expected
                )
                assert report["registered"] == 1
                _check_single_provenance(events, expected, fault)
                assert (
                    "invented_quote" not in model.main_view and env.file_b_id not in model.main_view
                )
                if fault == "forged_parent":
                    assert answer["content"] == graph.UNVERIFIED_REPLY and not answer["refs"]
                else:
                    assert {ref["file_id"] for ref in answer["refs"]} == {env.file_a_id}
                if fault == "timeout":
                    assert model.closed == 1
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _check_single_provenance(events: list[dict[str, Any]], expected: str, fault: str) -> None:
    check = next(e["node"] for e in events if "citations" in e.get("node", {}))
    assert check["citations"]["evidence_scout"] == [1]
    assert check["citations"]["claim_reviewer"] == ([1] if expected == "completed" else [])
    if fault == "forged_parent":
        assert check["reason"] == "unknown_citation"
        assert check["citations"]["team_retained"] == []


def test_unauthorized_tools_never_dispatched() -> None:
    """模型绕过声明强行提出写入、执行或再委派，都不会到达分发器。"""
    context = team.ToolContext(project_id="only")
    for name in ("run_python", "write_note", "delegate", "list_files"):
        with pytest.raises(ValueError):
            team._arguments(ToolCallRequest("id", name, "{}"), context)


def test_repeated_sources_are_not_independent_evidence() -> None:
    """旧断点的同一句只发一次，同一位置不同摘录仍保留，跨位置不合并。"""
    item = {
        "编号": "[E1]",
        "原句": "同一摘录",
        "文献": "甲",
        "file_id": "a",
        "分工": team._ROLES["evidence_scout"],
    }
    notes = json.dumps(
        [
            item,
            {**item, "分工": team._ROLES["claim_reviewer"]},
            {**item, "原句": "另一句"},
            {**item, "编号": "[E2]", "文献": "乙", "file_id": "b"},
        ]
    )
    data = json.loads(team._material(notes))
    assert [s["摘录"] for s in data] == [["同一摘录", "另一句"], ["同一摘录"]]
    assert [s["编号"] for s in data] == ["[E1]", "[E2]"]
    registry = EvidenceRegistry()
    for fid in ("a", "b"):
        registry.register(file_id=fid, file_name=fid, parse_revision=1, source_locators=[])
    assert team.origins(notes, registry) == ([1, 2], [1])


def test_cancel_releases_both_slots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """两支正在等待上游时停止，不遗留任务、会话占用或并发名额。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _TeamModel(env, "cancel")
    _patch_agent_model(monkeypatch, model)
    path = f"/api/sessions/{env.session_id}"

    async def scenario() -> None:
        try:
            async with _client() as client, asyncio.timeout(4):
                request = asyncio.create_task(_ask(client, path, FORM))
                await model.planned.wait()
                (run,) = (await client.get(path + "/runs")).json()
                assert (
                    await client.post(path + "/runs/" + run["run_id"] + "/cancel")
                ).status_code == 200
                await request
                assert model.closed == 2 and not service._lock_for(env.session_id).locked()
                async with team._SLOTS, team._SLOTS:
                    assert team._SLOTS.locked()
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())
