"""合成连续研究，核查模型所见的约束、证据定位与可恢复性。"""

import asyncio
import json
import re
from copy import deepcopy
from functools import partial
from pathlib import Path

import pytest
from sqlalchemy import select, update
from test_agent_approval_stream import (
    SETTINGS,
    _parse_sse_text,
    _setup_env,
    _StreamEnv,
    _write_blocks,
)
from test_agent_graph import _make_doc, _paper_b_blocks
from test_run_traces import _client
from test_steering import DONE, FORM, NOTE_FORM

from quill_agent.agent import graph, service
from quill_agent.agent.context_window import compact_window, message_chars, restore_observation
from quill_agent.agent.tools import EvidenceRegistry
from quill_agent.db.models import File, ResearchPause
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import ToolCallRequest, ToolChatMessage, ToolCompletion

QUESTION = "比较两份报告的资源占用，保留实验条件。"


def _add(
    messages: list[ToolChatMessage], registry: EvidenceRegistry, page: int, prefix: str = ""
) -> str:
    key = f"c{page}"
    body = (
        prefix
        + "合成背景说明。" * 120
        + f"压差为 {page}.27 kPa，流量受限。"
        + "图注。" * 360
        + f"对应 {page}.5 MPa。"
    )
    entry = registry.register(
        file_id="paper",
        file_name="样本.pdf",
        parse_revision=3,
        source_locators=[
            {
                "file_id": "paper",
                "parse_revision": 3,
                "page": page,
                "file_hash": "hash-abc",
                "block_id": f"p{page}",
                "line_start": 1,
                "line_end": 2,
                "quote": body,
            }
        ],
    )
    messages.extend(
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": key,
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"file_id":"paper"}'},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": key,
                "name": "read_file",
                "content": f"[{entry.evidence_id}] 样本.pdf｜第 {page} 页\n{body}",
            },
        ]
    )
    return body


def test_incremental_projection_and_readback() -> None:
    """每次只新增一个短观察，三次后第一份原文仍能按编号回查。"""
    messages: list[ToolChatMessage] = [
        {"role": "system", "content": "固定规则"},
        {"role": "user", "content": QUESTION},
    ]
    registry = EvidenceRegistry()
    first = _add(messages, registry, 1)
    bindings = {"c1": ["E1"]}
    state = None
    vetoes = ["停止写入", "排除第三份材料", "最终只读，保留原单位"]
    for page, veto in enumerate(vetoes, 2):
        messages.append({"role": "user", "content": veto})
        _add(messages, registry, page)
        bindings[f"c{page}"] = [f"E{page}"]
        window = compact_window(
            messages,
            registry,
            question=QUESTION,
            bindings=bindings,
            previous=state,
            trigger_chars=600,
            budget=5000,
        )
        assert window.changed and window.state["tail_start"] == f"c{page}"
        if state:
            assert state["summaries"]["c1"] == window.state["summaries"]["c1"]
        state = window.state
        summary = state["summaries"]["c1"]
        assert all(
            t in summary
            for t in [
                "[E1]",
                "file_id=paper",
                "page=1",
                "page_start=1 page_end=1",
                "元数据（非入参）",
                "hash=hash-abc",
                "revision=3",
                "1.27 kPa",
                "1.5 MPa",
            ]
        )
        assert window.messages[-1] == messages[-1]
        assert [m for m in window.messages if m["role"] != "tool"] == [
            m for m in messages if m["role"] != "tool"
        ]
    assert first in restore_observation(messages, registry, bindings, "E1")
    same = compact_window(
        messages,
        registry,
        question=QUESTION,
        bindings=bindings,
        previous=state,
        trigger_chars=600,
        budget=5000,
    )
    assert not same.changed and same.state == state


def _page(key: int, file_id: str, page: int) -> ToolCompletion:
    args = {"file_id": file_id, "page_start": page, "page_end": page}
    request = ToolCallRequest(id=f"page{key}", name="read_file", arguments=json.dumps(args))
    return ToolCompletion(text="", reasoning="", usage=None, tool_calls=(request,))


def _list() -> ToolCompletion:
    request = ToolCallRequest(id="catalog", name="list_files", arguments="{}")
    return ToolCompletion(text="", reasoning="", usage=None, tool_calls=(request,))


def _long_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _StreamEnv:
    env = _setup_env(tmp_path, monkeypatch)
    doc = _make_doc(env.file_b_id, _paper_b_blocks(), parse_revision=3)
    _write_blocks(env.derived_dir, env.file_b_id, doc)
    monkeypatch.setattr(
        service, "AgentRunConfig", partial(graph.AgentRunConfig, tool_context_compress_chars=600)
    )
    return env


def _next_read(step: int, file_id: str, messages: list[ToolChatMessage]) -> ToolCompletion:
    if step <= 3:
        return _page(step, file_id, 1 if step == 1 else 2)
    if step == 4:
        return _list()
    if step == 5:
        initial = next(m for m in messages if m["role"] == "tool")
        match = re.search(r"file_id=(\S+) page_start=(\d+) page_end=\2。", initial["content"] or "")
        assert match
        return _page(step, match[1], int(match[2]))
    return DONE


def test_steer_survives_three_folds_and_real_reread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """三次压缩后，第五批按最早快照重新取第一页，主模型收到已采用的否决。"""
    env = _long_env(tmp_path, monkeypatch)
    seen: list[list[ToolChatMessage]] = []
    first, release = asyncio.Event(), asyncio.Event()

    async def provider(
        _settings: object, messages: list[ToolChatMessage], **_kw: object
    ) -> ToolCompletion:
        seen.append(list(messages))
        if len(seen) == 1:
            first.set()
            await release.wait()
        return _next_read(len(seen), env.file_b_id, messages)

    monkeypatch.setattr(graph, "complete_with_tools", provider)
    session = f"/api/sessions/{env.session_id}"
    change = "只核对这一份材料，不要生成任何笔记。"

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            task = asyncio.create_task(client.post(session + "/turns/stream?trace=true", json=FORM))
            await first.wait()
            run = (await client.get(session + "/runs")).json()[0]["run_id"]
            assert (
                await client.post(
                    session + f"/runs/{run}/steer", json={"client_id": "once", "content": change}
                )
            ).is_success
            release.set()
            response = await task
            assert change not in response.text
            assert (
                _parse_sse_text(response.text)[-1]["assistant"]["research_context"][
                    "compressed_count"
                ]
                == 3
            )
        await env.engine.dispose()

    asyncio.run(scenario())
    assert len(seen) == 6 and all(group[-1]["content"] == change for group in seen[1:])
    tools = [m["content"] or "" for m in seen[-1] if m["role"] == "tool"]
    assert "snapshot=E1" in tools[0] and "page=1" in tools[0]
    assert "2.4x" in tools[1] and "snapshot=E3" in tools[2]
    assert "internal fragmentation" in tools[-1]


@pytest.mark.parametrize(
    "defect",
    ["missing", "scope", "fingerprint", "page", "orphan", "budget", "tail", "binding", "blank"],
)
def test_projection_cannot_silently_lose_anchors(defect: str) -> None:
    """旧摘要再次使用前仍须具备同一来源、范围、原始工具对与预算。"""
    messages: list[ToolChatMessage] = []
    registry = EvidenceRegistry()
    for i in (1, 2):
        _add(messages, registry, i)
    bindings = {"c1": ["E1"], "c2": ["E2"]}
    state = compact_window(
        messages, registry, question=QUESTION, bindings=bindings, trigger_chars=600
    ).state
    if defect == "missing":
        registry = EvidenceRegistry()
    if defect == "fingerprint":
        registry.entries[0].source_locators[0]["file_hash"] = "other"
    if defect == "page":
        registry.entries[0].source_locators[0]["page"] = 9
    if defect == "orphan":
        messages.pop()
    if defect == "tail":
        state["tail_start"] = "absent"
    if defect == "binding":
        del bindings["c1"]
    with pytest.raises(ApiError) as error:
        compact_window(
            messages,
            registry,
            question="" if defect == "blank" else QUESTION,
            bindings=bindings,
            previous=state,
            only_file_id="other" if defect == "scope" else None,
            budget=1 if defect == "budget" else 5000,
        )
    assert error.value.code == (
        ErrorCode.CONTEXT_FULL if defect == "budget" else ErrorCode.CONTEXT_LOST
    )


def test_changed_source_stops_next_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """在真实工具与下次决策之间模拟原件换版，不提交回答。"""
    env = _long_env(tmp_path, monkeypatch)
    requests = 0

    async def provider(*_args: object, **_kw: object) -> ToolCompletion:
        nonlocal requests
        requests += 1
        if requests == 1:
            return _page(1, env.file_b_id, 1)
        if requests == 2:
            async with env.session_factory.begin() as db:
                await db.execute(
                    update(File).where(File.id == env.file_b_id).values(content_hash="new-version")
                )
            return _list()
        return DONE

    monkeypatch.setattr(graph, "complete_with_tools", provider)

    async def scenario() -> None:
        async with _client() as client, asyncio.timeout(5):
            response = await client.post(
                f"/api/sessions/{env.session_id}/turns/stream?trace=true", json=FORM
            )
            error = _parse_sse_text(response.text)[-1]
            assert error["type"] == "error" and "原文定位" in error["message"]
            assert "new-version" not in response.text
        await env.engine.dispose()

    asyncio.run(scenario())
    assert requests == 2


@pytest.mark.parametrize("long_project", [False, True], ids=["short-window", "long-project"])
def test_pause_roundtrip_retains_raw_sources_and_only_projects_at_dispatch(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, long_project: bool
) -> None:
    """恢复原始观察；短窗发摘要，长项目有余量时发原文，完成后移除断点。"""
    env = _long_env(tmp_path, monkeypatch)
    if not long_project:
        monkeypatch.setattr(service, "PROJECT_MAX_STEPS", graph.DEFAULT_MAX_STEPS)
    transcript: list[list[ToolChatMessage]] = []
    draft = ToolCallRequest(
        id="draft", name="write_note", arguments='{"filename":"demo.md","content":"draft"}'
    )
    script = [
        _page(1, env.file_b_id, 1),
        _list(),
        ToolCompletion(text="", reasoning="PRIVATE", usage=None, tool_calls=(draft,)),
        DONE,
    ]

    async def provider(
        _settings: object, messages: list[ToolChatMessage], **_kw: object
    ) -> ToolCompletion:
        transcript.append(messages)
        return script.pop(0)

    monkeypatch.setattr(graph, "complete_with_tools", provider)

    async def scenario() -> None:
        stream = service.stream_turn(
            env.session_id, NOTE_FORM["content"], scope="project", mode="agent"
        )
        async for event in stream:
            if event["type"] == "approval_required":
                break
        await stream.aclose()
        async with env.session_factory() as db:
            pause = await db.scalar(select(ResearchPause))
            assert pause and "PRIVATE" not in str(pause.payload)
            step = pause.payload["step"]
            raw = restore_observation(
                step["messages"],
                EvidenceRegistry.from_dict(step["evidence_registry"]),
                {t["call_id"]: t["evidence_ids"] for t in step["tool_trace"]},
                "E1",
            )
            assert "internal fragmentation" in raw and "snapshot=E1" not in raw
            assert "snapshot=E1" in step["window"]["summaries"]["page1"]
            resume_id = pause.id
        await env.engine.dispose()
        async with _client() as client:
            response = await client.post(
                f"/api/sessions/{env.session_id}/turns/stream",
                json={**NOTE_FORM, "resume_id": resume_id},
            )
            done = _parse_sse_text(response.text)[-1]
            assert done["type"] == "done"
            assert done["assistant"]["research_context"]["compressed_count"] == 1
        assert not await service.pending_research(env.session_id)
        await env.engine.dispose()

    asyncio.run(scenario())
    dispatched = str(transcript[-1])
    if long_project:
        assert "internal fragmentation" in dispatched and "snapshot=E1" not in dispatched
    else:
        assert "snapshot=E1" in dispatched
    assert "draft" not in str([m for m in transcript[-1] if m["role"] == "tool"])


def test_hard_limit_preserves_the_requested_units_and_entire_tail() -> None:
    """仅在超过硬预算时允许压缩最新一批，所有新增提示纳入同一预算。"""
    messages: list[ToolChatMessage] = [
        {"role": "system", "content": "固定规则"},
        {"role": "user", "content": QUESTION},
    ]
    registry = EvidenceRegistry()
    _add(messages, registry, 1)
    messages.append({"role": "user", "content": "只给出对比，禁止落盘。"})
    window = compact_window(
        messages, registry, question=QUESTION, bindings={"c1": ["E1"]}, budget=800
    )
    assert window.changed and message_chars(window.messages) <= 800
    assert "1.27 kPa" in window.state["summaries"]["c1"]
    assert window.messages[-1] == messages[-1]
    with pytest.raises(ApiError) as error:
        compact_window(
            messages,
            registry,
            question=QUESTION,
            bindings={"c1": ["E1"]},
            previous=window.state,
            budget=message_chars(window.messages) - 1,
        )
    assert error.value.code == ErrorCode.CONTEXT_FULL


@pytest.mark.parametrize(
    "prefix",
    [
        "本结论仅适用于干燥层流工况，不包括高湿样本。",
        "仅当样本完成预干燥且处于稳态层流并排除异常漂移后，才在压差低于 0.25 MPa 时成立。",
        "Applies only to dry laminar flow; wet batches are excluded. ",
        "Not valid for high-humidity ambient storage specimens when pressure exceeds 0.25 MPa. ",
        "These estimates apply only to e.g. cooled dry samples. ",
        "Valid only for dry batches, i.e. cooled sealed samples. ",
    ],
)
def test_compact_preserves_distant_qualifiers_and_decimal_conditions(prefix: str) -> None:
    """普通折叠与硬预算均应完整保留远距适用/排除条件与含小数限定句。"""
    messages: list[ToolChatMessage] = [
        {"role": "system", "content": "固定规则"},
        {"role": "user", "content": QUESTION},
    ]
    registry = EvidenceRegistry()
    _add(messages, registry, 1, prefix=prefix)
    _add(messages, registry, 2)
    snapshot = deepcopy(messages)
    hard_messages = deepcopy(messages[:4])

    normal = compact_window(
        messages,
        registry,
        question=QUESTION,
        bindings={"c1": ["E1"], "c2": ["E2"]},
        trigger_chars=1000,
        budget=5000,
    )
    hard = compact_window(
        hard_messages, registry, question=QUESTION, bindings={"c1": ["E1"]}, budget=900
    )
    assert messages == snapshot
    assert hard_messages == snapshot[:4]
    assert "c2" not in normal.state["summaries"]
    assert message_chars(hard.messages) <= 900
    expected = prefix.strip()
    for window, base in ((normal, messages), (hard, hard_messages)):
        assert window.changed
        summary = window.state["summaries"]["c1"]
        assert expected in summary and "1.27 kPa" in summary
        assert window.messages[:3] == base[:3]
        tool_msg = window.messages[3]
        assert tool_msg["role"] == "tool" and tool_msg.get("tool_call_id") == "c1"


def test_long_qualifier_sentence_raises_context_full_instead_of_truncating() -> None:
    """超长限定句不得被静默截断，预算不足时应抛出 CONTEXT_FULL。"""
    long_scope = "本结论仅适用于" + "高纯干燥层流工况且排除含水杂质与异常扰动" * 40 + "。"
    messages: list[ToolChatMessage] = [
        {"role": "system", "content": "固定规则"},
        {"role": "user", "content": QUESTION},
    ]
    registry = EvidenceRegistry()
    _add(messages, registry, 1, prefix=long_scope)
    snapshot = deepcopy(messages)

    with pytest.raises(ApiError) as error:
        compact_window(messages, registry, question=QUESTION, bindings={"c1": ["E1"]}, budget=800)
    assert error.value.code == ErrorCode.CONTEXT_FULL
    assert messages == snapshot

    window = compact_window(
        messages, registry, question=QUESTION, bindings={"c1": ["E1"]}, budget=1600
    )
    assert window.changed and message_chars(window.messages) <= 1600
    assert long_scope in window.state["summaries"]["c1"]
    assert window.messages[:3] == messages[:3]
    assert window.messages[3]["role"] == "tool" and window.messages[3].get("tool_call_id") == "c1"


def test_visual_data_never_enters_tool_context() -> None:
    """小裁剪由独立视觉通路处理，不能与工具消息并入同一压缩请求。"""
    messages: list[ToolChatMessage] = [
        {"role": "user", "content": QUESTION, "image_png_base64": "dummy"}
    ]
    registry = EvidenceRegistry()
    _add(messages, registry, 1)
    with pytest.raises(ApiError) as error:
        compact_window(messages, registry, question=QUESTION, bindings={"c1": ["E1"]})
    assert error.value.code == ErrorCode.CONTEXT_LOST


def test_dispatch_counts_last_minute_fold() -> None:
    """观察刚好未超限，附加强制收尾提示才触发压缩，也要保留计数与短观察。"""
    messages: list[ToolChatMessage] = [
        {"role": "system", "content": "规则"},
        {"role": "user", "content": QUESTION},
    ]
    registry = EvidenceRegistry()
    _add(messages, registry, 1)
    messages[0]["content"] = "规" * (graph.TOOL_VIEW_CHARS - message_chars(messages) + 2)
    assert message_chars(messages) == graph.TOOL_VIEW_CHARS
    state: graph.AgentState = {
        "question": QUESTION,
        "messages": messages,
        "force_final": True,
        "evidence_registry": registry.to_dict(),
        "tool_trace": [{"call_id": "c1", "evidence_ids": ["E1"]}],
    }

    async def provider(
        _settings: object, view: list[ToolChatMessage], **_kw: object
    ) -> ToolCompletion:
        assert message_chars(view) <= graph.TOOL_VIEW_CHARS
        assert view[-1]["content"] == graph.AGENT_FORCE_FINAL_INSTRUCTION
        return DONE

    result = asyncio.run(graph._think_node(state, settings=SETTINGS, caller=provider))
    assert result["compressed_count"] == 1 and "c1" in result["window"]["summaries"]


def test_legacy_pause_uses_current_reader_arguments() -> None:
    """旧断点的指针须完整匹配原来源，投影时只更新回读格式。"""
    messages: list[ToolChatMessage] = []
    registry = EvidenceRegistry()
    for page in (1, 2):
        _add(messages, registry, page)
    bindings = {"c1": ["E1"], "c2": ["E2"]}
    state = compact_window(
        messages, registry, question=QUESTION, bindings=bindings, trigger_chars=600
    ).state
    old = "回读 read_file file_id=paper page=1 revision=3 hash=hash-abc snapshot=E1"
    state["summaries"]["c1"] = re.sub(r"(?m)^回读 read_file .*", old, state["summaries"]["c1"])
    restored = compact_window(
        messages, registry, question=QUESTION, bindings=bindings, previous=state
    )
    assert "page_start=1 page_end=1" in str(restored.messages)
    assert old in state["summaries"]["c1"]
    registry.entries[0].source_locators[0]["file_hash"] = "other"
    with pytest.raises(ApiError) as error:
        compact_window(messages, registry, question=QUESTION, bindings=bindings, previous=state)
    assert error.value.code == ErrorCode.CONTEXT_LOST


def _steered_state() -> graph.AgentState:
    messages: list[ToolChatMessage] = [{"role": "user", "content": QUESTION}]
    registry = EvidenceRegistry()
    prefix = (
        "资源占用和实验条件见附录。" * 20
        + "仅在静置条件下有效，排除剧烈晃动。"
        + "静置后用偏振镜观察。"
        + "设备在继续运转。" * 30
        + "样品必须避光保存，冷藏会使涂层剥落。"
    )
    _add(messages, registry, 1, prefix)
    _add(messages, registry, 2)
    bindings = {"c1": ["E1"], "c2": ["E2"]}
    return {
        "question": QUESTION,
        "messages": messages,
        "evidence_registry": registry.to_dict(),
        "tool_trace": [{"call_id": k, "evidence_ids": ids} for k, ids in bindings.items()],
        "window": compact_window(
            messages, registry, question=QUESTION, bindings=bindings, trigger_chars=600
        ).state,
    }


def test_applied_focus_reselects_raw_excerpt_only_for_dispatch() -> None:
    """仅使用已采用的追加要求，连续改口从同一份原始观察选取。"""
    state = _steered_state()
    before = deepcopy(state)
    cached = state["window"]["summaries"]["c1"]
    assert "仅在静置条件下有效，排除剧烈晃动。" in cached
    assert "偏振镜" not in cached and "避光" not in cached
    for instructions in (
        [],
        ["继续"],
        ["请继续。"],
        ["继续，禁止落盘"],
        ["比较资源占用"],
        ["只读，禁止写笔记"],
    ):
        assert graph._model_view(state, instructions).messages[2]["content"] == cached
    first = "请关注静置条件，禁止写笔记"
    second = "改查避光保存要求"
    first_summary = str(graph._model_view(state, [first]).messages[2])
    assert "偏振镜" in first_summary and "排除剧烈晃动" in first_summary
    view = graph._model_view(state, [first, second, "继续"])
    summary = view.messages[2]["content"] or ""
    assert all(
        term in summary
        for term in ("冷藏会使涂层剥落", "1.27 kPa", "1.5 MPa", "[E1]", "snapshot=E1")
    )
    assert [m["content"] for m in view.messages[-3:]] == [first, second, "继续"]
    assert view.messages[3:5] == state["messages"][3:5]
    assert view.state == state["window"] and not view.changed and state == before


@pytest.mark.parametrize("defect", ["summary", "binding", "stamp"])
def test_refocus_requires_intact_source(defect: str) -> None:
    """重选时旧指针、原文与证据编号均需有效。"""
    state = _steered_state()
    if defect == "summary":
        state["messages"][2]["content"] = state["window"]["summaries"]["c1"]
    elif defect == "binding":
        state["messages"][2]["content"] = "[E1] 材料\n[E9] 静置条件"
    else:
        summaries = state["window"]["summaries"]
        summaries["c1"] = summaries["c1"].replace("hash-abc", "expired")
    with pytest.raises(ApiError) as error:
        graph._model_view(state, ["核查静置条件"])
    assert error.value.code == ErrorCode.CONTEXT_LOST


def test_focus_respects_remaining_dispatch_budget() -> None:
    """在最小摘要上增加摘录时，不能挤掉单位或突破硬预算。"""
    messages: list[ToolChatMessage] = []
    registry = EvidenceRegistry()
    _add(messages, registry, 1, "样品需密封运输。" + "包装。" * 100)
    bindings = {"c1": ["E1"]}
    question = "比较流量压差"
    baseline = compact_window(messages, registry, question=question, bindings=bindings, budget=800)
    assert "密封" not in str(baseline.messages[1])
    for headroom in (0, 200):
        budget = message_chars(baseline.messages) + headroom
        view = compact_window(
            messages,
            registry,
            question=question,
            bindings=bindings,
            previous=baseline.state,
            budget=budget,
            instructions=["改看密封运输"],
        )
        assert message_chars(view.messages) <= budget
        assert ("密封运输" in str(view.messages[1])) == bool(headroom)
        assert "1.27 kPa" in str(view.messages[1]) and view.state == baseline.state


def test_return_to_original_topic_restores_cached_excerpt() -> None:
    """明确回到原题时，不能越过最新要求去复用更早的纠偏。"""
    state = _steered_state()
    cached = state["window"]["summaries"]["c1"]
    shift = "改看避光保存"
    focused = graph._model_view(state, [shift]).messages[2]
    assert "资源占用" in cached and "避光保存" in str(focused)
    for followup in ("继续", "只读，禁止落盘"):
        assert graph._model_view(state, [shift, followup]).messages[2] == focused
    for reset in ("改回资源占用", QUESTION, "请改为比较资源占用。"):
        view = graph._model_view(state, [shift, reset, "继续"])
        assert view.messages[2]["content"] == cached
        assert not view.changed and state["window"]["summaries"]["c1"] == cached
