"""Stage 3 研究 Agent 6 节点 LangGraph 状态图、审批中断恢复、防伪引用校验与上下文压缩测试。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from helpers import block, line
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from quill_agent import config as app_config
from quill_agent.agent import graph as agent_graph
from quill_agent.agent import reading, routing, tools
from quill_agent.agent.compression import COMPRESSED_MARKER
from quill_agent.agent.graph import (
    NO_EVIDENCE_REPLY,
    UNVERIFIED_REPLY,
    USER_REJECTED_TOOL_MESSAGE,
    AgentRunConfig,
    build_research_graph,
    stream_agent_run,
)
from quill_agent.agent.prompts import AGENT_FORCE_FINAL_INSTRUCTION
from quill_agent.agent.tools import EvidenceRegistry, ToolContext, ToolOutput
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.engine import build_engine
from quill_agent.db.models import File as FileRow
from quill_agent.db.models import Project, new_id
from quill_agent.model_providers.client import (
    ProviderResponseError,
    TokenUsage,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"


@dataclass(slots=True)
class _GraphEnv:
    """隔离的状态图测试环境：临时 SQLite、派生目录、项目目录与两篇示例论文。"""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    derived_dir: Path
    projects_dir: Path
    project_id: str
    file_a_id: str
    file_b_id: str


@dataclass(slots=True)
class _RecordedCall:
    """记录假模型收到的单轮消息与工具定义，用于断言上下文压缩与强收尾护栏。"""

    messages: list[ToolChatMessage]
    tools: Sequence[ToolDefinition] | None


class _ScriptedModel:
    """按轮次返回预置回复或动态回调结果的离线假模型。"""

    def __init__(
        self,
        steps: Sequence[
            ToolCompletion
            | Callable[[Sequence[ToolChatMessage], Sequence[ToolDefinition] | None], ToolCompletion]
        ],
    ) -> None:
        self._steps = list(steps)
        self.calls: list[_RecordedCall] = []

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """按调用序号取出下一步脚本回复并记录入参快照。"""
        idx = len(self.calls)
        self.calls.append(_RecordedCall(messages=list(messages), tools=tools))
        step = self._steps[idx] if idx < len(self._steps) else self._steps[-1]
        return step(messages, tools) if callable(step) else step


def _dummy_settings() -> ModelSettings:
    """构造仅用于依赖注入的离线 ModelSettings。"""
    return ModelSettings(
        base_url="http://127.0.0.1:9999/v1",
        api_key="test-key",
        model="offline-mock",
    )


def _usage(prompt: int, completion: int) -> TokenUsage:
    """构造单步 token 用量。"""
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def _make_doc(
    file_id: str,
    blocks: list[Block],
    *,
    page_count: int = 2,
    parse_revision: int = 1,
) -> BlocksDoc:
    """构造带页面元信息与行框的合法 BlocksDoc。"""
    pages = [
        {
            "page": p,
            "width": 612.0,
            "height": 792.0,
            "rotation": 0,
            "coordinate_space": "page_pt_top_left",
        }
        for p in range(1, page_count + 1)
    ]
    return {
        "file_id": file_id,
        "parse_revision": parse_revision,
        "engine": "hybrid",
        "page_count": page_count,
        "pages": pages,
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 5,
    }


def _write_blocks(derived_dir: Path, file_id: str, doc: BlocksDoc) -> None:
    """将 BlocksDoc 写入测试派生目录的 blocks.json。"""
    out_dir = derived_dir / file_id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "blocks.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _paper_a_blocks() -> list[Block]:
    """构造论文 A（FlashAttention）的两个块，带精确行框。"""
    return [
        block(
            id="fa_title",
            page=1,
            source_order=0,
            reading_order=0,
            type="title",
            level=1,
            text="1 FlashAttention Overview",
            lines=[line(40.0, 56.0, "1 FlashAttention Overview")],
            section_path=["1 FlashAttention Overview"],
            parse_revision=2,
        ),
        block(
            id="fa_sram",
            page=1,
            source_order=1,
            reading_order=1,
            type="text",
            text="FlashAttention tiles attention computation inside GPU SRAM and achieves 3.2x speedup.",
            lines=[
                line(70.0, 84.0, "FlashAttention tiles attention computation inside GPU SRAM"),
                line(86.0, 100.0, "and achieves 3.2x speedup."),
            ],
            section_path=["1 FlashAttention Overview"],
            parse_revision=2,
        ),
    ]


def _paper_b_blocks() -> list[Block]:
    """构造论文 B（PagedAttention）的两个块，含跨页精读与上下文压缩所需的长段落。"""
    p1_line_a = (
        "PagedAttention partitions KV cache into non-contiguous memory blocks to eliminate "
        "internal fragmentation across concurrent serving requests and long generation contexts. "
        "Each logical KV block maps dynamically to physical GPU memory blocks via a block table."
    )
    p1_line_b = (
        "Because physical blocks need not be contiguous in GPU HBM, memory allocation grows on "
        "demand as tokens are generated, avoiding over-reservation and enabling flexible memory "
        "sharing across parallel beam search and prefix-sharing prompts in production clusters."
    )
    p2_line_a = (
        "vLLM schedules KV cache blocks dynamically and improves serving throughput by 2.4x "
        "under heavy batching workloads with near-zero memory waste compared to FasterTransformer. "
        "The runtime also supports copy-on-write block sharing for multi-sample decoding."
    )
    p2_line_b = (
        "Across LLaMA-13B and OPT-66B benchmarks, PagedAttention sustains substantially higher "
        "request rates at equivalent tail latency while keeping KV cache waste below four percent "
        "even under bursty online traffic distributions."
    )
    return [
        block(
            id="pa_p1",
            page=1,
            source_order=0,
            reading_order=0,
            type="text",
            text=f"{p1_line_a} {p1_line_b}",
            lines=[
                line(60.0, 76.0, p1_line_a),
                line(78.0, 94.0, p1_line_b),
            ],
            section_path=["2 Memory Management"],
            parse_revision=3,
        ),
        block(
            id="pa_p2",
            page=2,
            source_order=1,
            reading_order=1,
            type="text",
            text=f"{p2_line_a} {p2_line_b}",
            lines=[
                line(60.0, 76.0, p2_line_a),
                line(78.0, 94.0, p2_line_b),
            ],
            section_path=["3 Evaluation"],
            parse_revision=3,
        ),
    ]


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _GraphEnv:
    """初始化带 Alembic 迁移的隔离 SQLite 库及两篇已解析论文。"""
    db_file = tmp_path / "agent_graph.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setattr(app_config, "DATABASE_URL", db_url)

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")

    derived_dir = tmp_path / "derived"
    projects_dir = tmp_path / "projects"
    derived_dir.mkdir(parents=True, exist_ok=True)
    projects_dir.mkdir(parents=True, exist_ok=True)

    engine = build_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    project_id = new_id()
    file_a_id = new_id()
    file_b_id = new_id()

    async def seed() -> None:
        async with factory() as db:
            db.add(Project(id=project_id, name="对比研究项目", path=str(projects_dir / project_id)))
            db.add(
                FileRow(
                    id=file_a_id,
                    project_id=project_id,
                    name="flash_attention.pdf",
                    status="done",
                    content_hash="hash_fa",
                    parse_revision=2,
                )
            )
            db.add(
                FileRow(
                    id=file_b_id,
                    project_id=project_id,
                    name="paged_attention.pdf",
                    status="done",
                    content_hash="hash_pa",
                    parse_revision=3,
                )
            )
            await db.commit()

    asyncio.run(seed())
    _write_blocks(
        derived_dir,
        file_a_id,
        _make_doc(file_a_id, _paper_a_blocks(), page_count=1, parse_revision=2),
    )
    _write_blocks(
        derived_dir,
        file_b_id,
        _make_doc(file_b_id, _paper_b_blocks(), page_count=2, parse_revision=3),
    )
    return _GraphEnv(
        engine=engine,
        session_factory=factory,
        derived_dir=derived_dir,
        projects_dir=projects_dir,
        project_id=project_id,
        file_a_id=file_a_id,
        file_b_id=file_b_id,
    )


def _tool_ctx(env: _GraphEnv) -> ToolContext:
    """构造隔离且使用 subprocess 沙箱的 ToolContext。"""
    return ToolContext(
        project_id=env.project_id,
        session_factory=env.session_factory,
        derived_dir=env.derived_dir,
        projects_dir=env.projects_dir,
        sandbox_mode="subprocess",
    )


async def _collect_events(
    graph: agent_graph.ResearchGraph,
    *,
    thread_id: str,
    initial_input: dict[str, Any] | None = None,
    resume_decision: bool | dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """收集单段 stream_agent_run 产出的全部事件。"""
    return [
        event
        async for event in stream_agent_run(
            graph,
            thread_id=thread_id,
            initial_input=initial_input,
            resume_decision=resume_decision,
        )
    ]


def _assert_locator_ref(
    ref: dict[str, Any],
    *,
    file_id: str,
    block_id: str,
    parse_revision: int,
    page: int,
) -> None:
    """断言单条可定位 MessageRef 具备精确行级定位字段。"""
    assert ref["file_id"] == file_id
    assert ref["block_id"] == block_id
    assert ref["parse_revision"] == parse_revision
    assert ref["page"] == page
    assert ref["line_start"] == 0
    assert ref["line_end"] == 1
    assert ref["locatable"] is True


def _multihop_model() -> _ScriptedModel:
    """构造多跳跨论文检索脚本：list_files → 两次 search_project → 引用 E1/E2。"""
    return _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="先查看项目内全部文献目录",
                tool_calls=(ToolCallRequest(id="c1", name="list_files", arguments="{}"),),
                usage=_usage(100, 20),
            ),
            ToolCompletion(
                text="",
                reasoning="先查论文 A 的 FlashAttention SRAM 加速",
                tool_calls=(
                    ToolCallRequest(
                        id="c2",
                        name="search_project",
                        arguments=json.dumps({"query": "FlashAttention SRAM speedup", "top_k": 1}),
                    ),
                ),
                usage=_usage(150, 25),
            ),
            ToolCompletion(
                text="",
                reasoning="再查论文 B 的 PagedAttention KV cache 吞吐",
                tool_calls=(
                    ToolCallRequest(
                        id="c3",
                        name="search_project",
                        arguments=json.dumps({"query": "vLLM throughput batching", "top_k": 1}),
                    ),
                ),
                usage=_usage(180, 25),
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": (
                            "FlashAttention 在 SRAM 中分块实现 3.2x 加速 [E1]，"
                            "而 vLLM 借助 PagedAttention 提升 2.4x 吞吐 [E2]。"
                        ),
                        "citations": ["E1", "E2"],
                        "evidence_insufficient": False,
                    },
                    ensure_ascii=False,
                ),
                reasoning="两篇证据齐全，输出对比结论",
                tool_calls=(),
                usage=_usage(220, 40),
            ),
        ]
    )


def test_multihop_cross_paper_retrieval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 1：多跳跨论文检索（list_files → 两次 search_project → 引用 E1/E2 精确行级定位）。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=_multihop_model(),
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s1", scope="project")
            events = await _collect_events(
                graph,
                thread_id="thread-multihop",
                initial_input=dict(cfg.build_initial_state("对比两篇论文的核心加速方式")),
            )

            assert len([e for e in events if e["type"] == "reasoning"]) == 4
            assert [e["name"] for e in events if e["type"] == "tool_call"] == [
                "list_files",
                "search_project",
                "search_project",
            ]
            tool_results = [e for e in events if e["type"] == "tool_result"]
            assert tool_results[0]["summary"] == "共 2 篇文献"
            assert tool_results[1]["evidence_ids"] == ["E1"]
            assert tool_results[2]["evidence_ids"] == ["E2"]

            final = events[-1]
            assert final["type"] == "final"
            assert final["steps"] == 3
            assert final["forged_citations"] == []
            assert final["usage"] == {
                "prompt_tokens": 650,
                "completion_tokens": 110,
                "total_tokens": 760,
            }
            assert len(final["refs"]) == 2
            _assert_locator_ref(
                final["refs"][0],
                file_id=env.file_a_id,
                block_id="fa_sram",
                parse_revision=2,
                page=1,
            )
            _assert_locator_ref(
                final["refs"][1],
                file_id=env.file_b_id,
                block_id="pa_p2",
                parse_revision=3,
                page=2,
            )
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _semantic_fallback_replay_model() -> _ScriptedModel:
    """机制回放脚本：semantic 无证据后改用 keyword，并在第二次工具回执后引用 E1。"""

    def search_step(call_id: str, mode: str) -> ToolCompletion:
        args = json.dumps({"query": "FlashAttention SRAM speedup", "mode": mode, "top_k": 1})
        return ToolCompletion(
            text="",
            reasoning=f"以 {mode} 模式检索",
            tool_calls=(ToolCallRequest(id=call_id, name="search_project", arguments=args),),
            usage=_usage(100, 20),
        )

    def finish_with_e1(
        messages: Sequence[ToolChatMessage],
        _tools: Sequence[ToolDefinition] | None,
    ) -> ToolCompletion:
        first, second = [m.get("content") or "" for m in messages if m["role"] == "tool"]
        assert "[E1]" not in first and "keyword" in first and "语义不可用" in first
        assert second.startswith("[E1]")
        payload = {
            "answer": "FlashAttention 在 SRAM 中分块实现 3.2x 加速 [E1]。",
            "citations": ["E1"],
            "evidence_insufficient": False,
        }
        return ToolCompletion(
            text=json.dumps(payload, ensure_ascii=False),
            reasoning="已命中唯一证据 E1，结束回答",
            tool_calls=(),
            usage=_usage(180, 35),
        )

    return _ScriptedModel(
        [search_step("c1", "semantic"), search_step("c2", "keyword"), finish_with_e1]
    )


def test_semantic_unavailable_replay_fallback_to_keyword(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """机制回放：无索引图环境中 semantic 无证据后按工具回执改用 keyword 并绑定唯一 E1。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            model = _semantic_fallback_replay_model()
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s-replay", scope="project")
            events = await _collect_events(
                graph,
                thread_id="thread-semantic-replay",
                initial_input=dict(cfg.build_initial_state("FlashAttention 如何在 SRAM 中加速")),
            )

            assert len(model.calls) == 3
            assert [e["name"] for e in events if e["type"] == "tool_call"] == [
                "search_project",
                "search_project",
            ]
            tool_results = [e for e in events if e["type"] == "tool_result"]
            assert len(tool_results) == 2
            assert tool_results[0]["evidence_ids"] == [] and "语义" in tool_results[0]["summary"]
            assert tool_results[1]["evidence_ids"] == ["E1"]

            final = events[-1]
            assert final["type"] == "final" and final["steps"] == 2
            assert final["forged_citations"] == [] and len(final["refs"]) == 1
            cite = final["refs"][0]
            assert cite["file_hash"] == "hash_fa" and cite["locatable"] is True
            assert cite["page"] == 1 and isinstance(cite["line_start"], int)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _run_python_model() -> _ScriptedModel:
    """构造需审批工具 run_python 的离线假模型脚本。"""
    return _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="用 Python 复算平均加速比",
                tool_calls=(
                    ToolCallRequest(
                        id="py_1",
                        name="run_python",
                        arguments=json.dumps(
                            {
                                "code": "print(round(sum(DATA['ratios']) / len(DATA['ratios']), 2))",
                                "data_json": json.dumps({"ratios": [3.2, 2.4]}),
                            }
                        ),
                    ),
                ),
                usage=_usage(80, 30),
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": "复算结果显示平均加速比为 2.8。",
                        "citations": [],
                        "evidence_insufficient": False,
                    },
                    ensure_ascii=False,
                ),
                reasoning="",
                tool_calls=(),
                usage=_usage(120, 20),
            ),
        ]
    )


def test_approval_interrupt_and_approve_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 2：调用 run_python 触发 interrupt 暂停，批准后才执行沙箱并正常收尾。"""
    env = _setup_env(tmp_path, monkeypatch)
    executed_calls: list[str] = []
    real_execute_tool = agent_graph.execute_tool

    async def spy_execute_tool(
        name: str,
        arguments: str | dict[str, Any],
        ctx: ToolContext,
        registry: EvidenceRegistry,
    ) -> ToolOutput:
        executed_calls.append(name)
        return await real_execute_tool(name, arguments, ctx, registry)

    monkeypatch.setattr(agent_graph, "execute_tool", spy_execute_tool)

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=_run_python_model(),
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s2")
            first_events = await _collect_events(
                graph,
                thread_id="thread-approve",
                initial_input=dict(cfg.build_initial_state("算一下 3.2 和 2.4 的均值")),
            )

            assert first_events[-1]["type"] == "approval_required"
            approval_id = first_events[-1]["approval_id"]
            assert approval_id.startswith("apr_") and first_events[-1]["call_id"] == "py_1"
            assert first_events[-1]["tool"] == "run_python"
            assert executed_calls == [], "审批暂停期间绝不能提前执行沙箱"

            resumed_events = await _collect_events(
                graph,
                thread_id="thread-approve",
                resume_decision={"approved": True},
            )
            resolved = [e for e in resumed_events if e["type"] == "approval_resolved"]
            tool_result = next(e for e in resumed_events if e["type"] == "tool_result")
            final = resumed_events[-1]

            assert resolved == [
                {
                    "type": "approval_resolved",
                    "approval_id": approval_id,
                    "call_id": "py_1",
                    "tool": "run_python",
                    "approved": True,
                }
            ]
            assert executed_calls == ["run_python"]
            assert tool_result["ok"] is True and "2.8" in tool_result["output"]
            assert final["type"] == "final" and "2.8" in final["answer"] and final["steps"] == 1
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _write_note_model() -> _ScriptedModel:
    """构造需审批工具 write_note 及拒绝后降级文字说明的假模型脚本。"""
    return _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="准备把摘要写入研究笔记",
                tool_calls=(
                    ToolCallRequest(
                        id="note_1",
                        name="write_note",
                        arguments=json.dumps(
                            {
                                "filename": "reading_summary",
                                "content": "# Research Summary\n- FlashAttention\n",
                            }
                        ),
                    ),
                ),
                usage=_usage(90, 25),
            ),
            ToolCompletion(
                text="好的，您已拒绝写入笔记文件，以下直接以纯文字展示摘要要点。",
                reasoning="",
                tool_calls=(),
                usage=_usage(130, 30),
            ),
        ]
    )


def test_approval_reject_graceful_degradation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 3：拒绝 write_note 后磁盘绝不落盘，模型收到拒绝反馈后优雅输出文字说明。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _write_note_model()

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s3")
            first_events = await _collect_events(
                graph,
                thread_id="thread-reject",
                initial_input=dict(cfg.build_initial_state("帮我写一份笔记")),
            )

            assert first_events[-1]["type"] == "approval_required"
            assert (
                first_events[-1]["approval_id"].startswith("apr_")
                and first_events[-1]["call_id"] == "note_1"
            )
            assert first_events[-1]["tool"] == "write_note"
            assert "reading_summary" in first_events[-1]["reason"]

            resumed_events = await _collect_events(
                graph,
                thread_id="thread-reject",
                resume_decision={"approved": False},
            )
            note_path = env.projects_dir / env.project_id / "notes" / "reading_summary.md"
            assert not note_path.exists(), "用户拒绝后绝不能写入笔记文件"

            results = [e for e in resumed_events if e["type"] == "tool_result"]
            assert results[0]["ok"] is False
            assert results[0]["error"] == "user_rejected"
            assert results[0]["summary"] == "用户已拒绝执行"

            tool_msgs = [m for m in model.calls[1].messages if m.get("role") == "tool"]
            assert tool_msgs[-1]["content"] == USER_REJECTED_TOOL_MESSAGE

            final = resumed_events[-1]
            assert final["type"] == "final"
            assert "纯文字展示摘要要点" in final["answer"]
            assert final["refs"] == []
            assert final["tool_trace"][0]["approved"] is False
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_forged_citation_intercepted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 4：模型在 citations 中伪造 E99 时被 finalize 确定性拦截并记录不可定位引用。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="s_forge",
                        name="search_project",
                        arguments=json.dumps({"query": "FlashAttention SRAM", "top_k": 1}),
                    ),
                ),
                usage=_usage(60, 15),
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": "论文声称加速比达到 99x。",
                        "citations": ["E99"],
                        "evidence_insufficient": False,
                    },
                    ensure_ascii=False,
                ),
                reasoning="",
                tool_calls=(),
                usage=_usage(100, 20),
            ),
        ]
    )

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s4")
            events = await _collect_events(
                graph,
                thread_id="thread-forged",
                initial_input=dict(cfg.build_initial_state("FlashAttention 加速多少？")),
            )

            final = events[-1]
            assert final["type"] == "final"
            assert final["answer"] == UNVERIFIED_REPLY
            assert final["forged_citations"] == ["E99"]
            assert final["refs"] == [
                {"kind": "evidence", "block_id": "E99", "locatable": False},
            ]
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_evidence_insufficient_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 5：模型判定 evidence_insufficient=true 时统一返回拒答口径且 refs 为空。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="s_insuff",
                        name="search_project",
                        arguments=json.dumps({"query": "quantum supremacy qubits", "top_k": 2}),
                    ),
                ),
                usage=_usage(50, 15),
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": "文献未提及量子比特数量。",
                        "citations": [],
                        "evidence_insufficient": True,
                    },
                    ensure_ascii=False,
                ),
                reasoning="",
                tool_calls=(),
                usage=_usage(80, 20),
            ),
        ]
    )

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s5")
            events = await _collect_events(
                graph,
                thread_id="thread-insuff",
                initial_input=dict(cfg.build_initial_state("论文用了多少量子比特？")),
            )

            final = events[-1]
            assert final["type"] == "final"
            assert final["answer"] == NO_EVIDENCE_REPLY
            assert final["refs"] == []
            assert final["forged_citations"] == []
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _assert_tool_context(model: _ScriptedModel, events: list[dict[str, Any]]) -> None:
    assert "尚未核实的前言" not in str(model.calls) + str(events)
    assert "持续查证 FlashAttention" in str(model.calls[-1].messages)
    request, result = model.calls[1].messages[-2:]
    assert request["role"] == "assistant" and request["content"] is None
    (call,) = request["tool_calls"]
    assert call["id"] == "loop_1" and call["type"] == "function"
    assert call["function"] == {
        "name": "search_project",
        "arguments": json.dumps({"query": "FlashAttention SRAM", "top_k": 1}),
    }
    assert result["role"] == "tool" and result["tool_call_id"] == "loop_1"
    assert "[E1]" in str(result["content"])


def test_force_final_rejects_tool_preamble() -> None:
    """服务商无视收尾约束时，不能把调用前言当答案或重试工具。"""
    call = ToolCallRequest(id="unexpected", name="list_files", arguments="{}")
    model = _ScriptedModel([ToolCompletion("尚未核实的前言", "", (call,), None)])
    with pytest.raises(ProviderResponseError) as error:
        asyncio.run(
            agent_graph._think_node({"force_final": True}, settings=_dummy_settings(), caller=model)
        )
    assert len(model.calls) == 1 and model.calls[0].tools is None
    assert "尚未核实的前言" not in str(error.value)


def test_long_project_budget_and_search_limit_boundaries() -> None:
    """长项目预算、检索条数分档与预留提前收尾仅对普通长项目生效。"""

    def request(n: int) -> list[ToolChatMessage]:
        messages: list[ToolChatMessage] = [{"role": "user", "content": ""}]
        overhead = agent_graph.context_window.message_chars(messages)
        messages[0]["content"] = "x" * (n - overhead)
        return messages

    long_state: Any = {"scope": "project", "max_steps": agent_graph.PROJECT_MAX_STEPS}
    deep_state: Any = {**long_state, "expanded_context": True}
    one = (ToolCallRequest("s", "search_project", "{}"),)
    assert agent_graph._view_budget(long_state) == agent_graph.PROJECT_VIEW_CHARS
    assert (
        agent_graph._project_search_limit(
            long_state, [], (ToolCallRequest("r", "read_file", "{}"),)
        )
        is None
    )
    for excluded in (
        {"scope": "file", "file_id": "f1", "max_steps": agent_graph.PROJECT_MAX_STEPS},
        {"scope": "project", "max_steps": agent_graph.DEFAULT_MAX_STEPS},
        {"scope": "project", "max_steps": 3},
        {**long_state, "turn_budget": {"limit": 4}},
        {**long_state, "team_report": "notes"},
        {**long_state, "team": True},
    ):
        assert agent_graph._view_budget(excluded) == agent_graph.TOOL_VIEW_CHARS
        assert agent_graph._project_search_limit(excluded, [], one) is None

    for st, used, n, expected in (
        (deep_state, 47_999, 1, "deep"),
        (deep_state, 48_000, 1, 20),
        (deep_state, 10_000, 2, 10),
        (long_state, 10_000, 1, 20),
        (long_state, 96_000, 1, 20),
        (long_state, 96_000, 3, 6),
        (long_state, 96_001, 1, 4),
        (long_state, 96_001, 3, 3),
        (long_state, 144_000, 1, 4),
        (long_state, 144_001, 1, 2),
        (long_state, 144_001, 6, 1),
    ):
        assert agent_graph._project_search_limit(st, request(used), one * n) == expected

    threshold = agent_graph.PROJECT_VIEW_CHARS - agent_graph.PROJECT_TOOL_RESERVE_CHARS
    big = [{"role": "user", "content": "x" * threshold}]
    small = [{"role": "user", "content": "x" * (threshold - 4000)}]
    for st, msgs, expect_final in (
        (long_state, big, True),
        (long_state, small, False),
    ):
        out = agent_graph._observe_node(
            {**st, "step_count": 1, "messages": msgs},
            compress_chars=agent_graph.PROJECT_VIEW_CHARS,
        )
        assert out["force_final"] is expect_final


def test_search_project_limits_and_guardrails_cannot_be_bypassed() -> None:
    """search_project 宿主限额与预算生效，且显式参数与非法输入均不可绕过护栏。"""
    assert tools.MAX_SEARCH_TOP_K == 20
    assert tools.DEEP_SEARCH_MAX_TOP_K == 40
    budget_cases: tuple[tuple[tools.SearchLimit, int], ...] = (
        (None, 1800),
        (20, 6000),
        (4, 6000),
        ("deep", 10_000),
        (40, 6000),
        (80, 6000),
    )
    for limit, expected_budget in budget_cases:
        assert tools._search_token_budget(limit) == expected_budget

    top_k_cases: tuple[tuple[dict[str, Any], tools.SearchLimit, int], ...] = (
        ({"query": "q"}, None, 6),
        ({"query": "q", "top_k": 40}, None, 20),
        ({"query": "q"}, 20, 10),
        ({"query": "q", "top_k": 20}, 20, 20),
        ({"query": "q", "top_k": 40}, 20, 20),
        ({"query": "q"}, "deep", 20),
        ({"query": "q", "top_k": 40}, "deep", 40),
        ({"query": "q", "top_k": 99}, "deep", 40),
        ({"query": "q"}, 40, 10),
        ({"query": "q", "top_k": 40}, 40, 20),
        ({"query": "q"}, 4, 4),
        ({"query": "q", "top_k": 40}, 4, 4),
        ({"query": "q", "top_k": 40}, 2, 2),
        ({"query": "q", "top_k": 80}, 80, 20),
    )
    for args, limit, expected_k in top_k_cases:
        assert tools._parse_search_args(args, limit).top_k == expected_k

    invalid_limits: tuple[tools.SearchLimit, ...] = (None, 4, "deep", 40)
    for limit in invalid_limits:
        for bad in (
            {"query": "  "},
            {"query": "q", "top_k": True},
            {"query": "q", "top_k": "10"},
            {"query": "q", "mode": "invalid"},
        ):
            with pytest.raises(tools._ToolValidationError):
                tools._parse_search_args(bad, limit)


def test_max_steps_guardrail_forces_final(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 6：达到 max_steps=2 后强制关闭工具并附带收尾指令，防止死循环。"""
    env = _setup_env(tmp_path, monkeypatch)

    def relentless_model(
        messages: Sequence[ToolChatMessage],
        tools: Sequence[ToolDefinition] | None,
    ) -> ToolCompletion:
        if tools is None:
            assert messages[-1]["content"] == AGENT_FORCE_FINAL_INSTRUCTION
            return ToolCompletion(
                text="基于已收集证据，FlashAttention 在 GPU SRAM 内完成分块计算 [E1]。",
                reasoning="",
                tool_calls=(),
                usage=_usage(100, 25),
            )
        call_no = sum(1 for m in messages if m.get("role") == "tool") + 1
        return ToolCompletion(
            text="尚未核实的前言",
            reasoning="",
            tool_calls=(
                ToolCallRequest(
                    id=f"loop_{call_no}",
                    name="search_project",
                    arguments=json.dumps({"query": "FlashAttention SRAM", "top_k": 1}),
                ),
            ),
            usage=_usage(70, 15),
        )

    model = _ScriptedModel([relentless_model])

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s6", max_steps=2)
            events = await _collect_events(
                graph,
                thread_id="thread-max-steps",
                initial_input=dict(cfg.build_initial_state("持续查证 FlashAttention")),
            )

            final = events[-1]
            assert final["type"] == "final"
            assert final["steps"] == 2
            assert len(model.calls) == 3
            assert model.calls[0].tools is not None
            assert model.calls[1].tools is not None
            assert model.calls[2].tools is None
            assert "本次可用工具" not in str(model.calls[2].messages[0])
            _assert_tool_context(model, events)
            assert "FlashAttention" in final["answer"]
            assert len(final["refs"]) == 1
            assert final["refs"][0]["block_id"] == "fa_sram"
            assert final["refs"][0]["locatable"] is True
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_context_compression_preserves_evidence_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 7：超阈值触发早期工具输出摘要压缩，[E1] 抬头与底层精确 SourceLocator 100% 完整保留。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="r1",
                        name="read_file",
                        arguments=json.dumps(
                            {"file_id": env.file_b_id, "page_start": 1, "page_end": 1}
                        ),
                    ),
                ),
                usage=_usage(80, 20),
            ),
            ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="r2",
                        name="read_file",
                        arguments=json.dumps(
                            {"file_id": env.file_b_id, "page_start": 2, "page_end": 2}
                        ),
                    ),
                ),
                usage=_usage(200, 20),
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": "第 1 页介绍了非连续 KV cache 分块 [E1]，第 2 页评测显示吞吐提升 2.4x [E2]。",
                        "citations": ["E1", "E2"],
                        "evidence_insufficient": False,
                    },
                    ensure_ascii=False,
                ),
                reasoning="",
                tool_calls=(),
                usage=_usage(240, 35),
            ),
        ]
    )

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
                compress_chars=600,
            )
            cfg = AgentRunConfig(
                project_id=env.project_id,
                session_id="s7",
                scope="file",
                file_id=env.file_b_id,
                file_name="paged_attention.pdf",
                tool_context_compress_chars=600,
            )
            events = await _collect_events(
                graph,
                thread_id="thread-compress",
                initial_input=dict(cfg.build_initial_state("精读两页并总结")),
            )

            third_turn_tool_msgs = [m for m in model.calls[2].messages if m.get("role") == "tool"]
            assert len(third_turn_tool_msgs) == 2
            early_content = third_turn_tool_msgs[0].get("content") or ""
            latest_content = third_turn_tool_msgs[1].get("content") or ""
            assert "[E1]" in early_content
            assert COMPRESSED_MARKER in early_content
            assert COMPRESSED_MARKER not in latest_content

            second_turn_early = next(
                (
                    m.get("content") or ""
                    for m in model.calls[1].messages
                    if m.get("role") == "tool"
                ),
                "",
            )
            assert len(early_content) < len(second_turn_early)

            final = events[-1]
            assert final["type"] == "final"
            assert final["compressed_count"] >= 1
            assert final["forged_citations"] == []
            assert [ref["block_id"] for ref in final["refs"]] == ["pa_p1", "pa_p2"]
            assert [ref["page"] for ref in final["refs"]] == [1, 2]
            assert all(ref["locatable"] is True for ref in final["refs"])
            assert all(ref["line_start"] == 0 and ref["line_end"] == 1 for ref in final["refs"])
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_empty_search_without_evidence_cannot_fabricate_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """补充护栏：检索无命中时模型强行无引用作答，finalize 必须拦下并返回 NO_EVIDENCE_REPLY。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="s_empty",
                        name="search_project",
                        arguments=json.dumps({"query": "nonexistent_topic_xyz"}),
                    ),
                ),
                usage=_usage(50, 15),
            ),
            ToolCompletion(
                text="根据我自己的知识，该算法准确率是 99.9%。",
                reasoning="",
                tool_calls=(),
                usage=_usage(80, 20),
            ),
        ]
    )

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s8")
            events = await _collect_events(
                graph,
                thread_id="thread-empty-search",
                initial_input=dict(cfg.build_initial_state("查一个不存在的主题")),
            )

            final = events[-1]
            assert final["type"] == "final"
            assert final["answer"] == NO_EVIDENCE_REPLY
            assert final["refs"] == []
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_truncated_json_answer_unpacked_and_verified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 9：输出被截断的 {"answer":"... 缺闭合引号与 } 时，finalize 干净解包并精确还原 [E1] 行定位。"""
    env = _setup_env(tmp_path, monkeypatch)
    truncated_raw = '{"answer":"ResNet-152 误差为 4.49% [E1]，相比 VGG-16\\n在 \\"SRAM\\" 分块\\'
    model = _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="s_trunc",
                        name="search_project",
                        arguments=json.dumps({"query": "FlashAttention SRAM speedup", "top_k": 1}),
                    ),
                ),
                usage=_usage(60, 15),
            ),
            ToolCompletion(
                text=truncated_raw,
                reasoning="",
                tool_calls=(),
                usage=_usage(120, 40),
            ),
        ]
    )

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="s9")
            events = await _collect_events(
                graph,
                thread_id="thread-truncated-json",
                initial_input=dict(cfg.build_initial_state("总结加速机制")),
            )

            final = events[-1]
            assert final["type"] == "final"
            assert '{"answer"' not in final["answer"]
            assert final["answer"] == 'ResNet-152 误差为 4.49% [E1]，相比 VGG-16\n在 "SRAM" 分块'
            assert final["forged_citations"] == []
            assert len(final["refs"]) == 1
            _assert_locator_ref(
                final["refs"][0],
                file_id=env.file_a_id,
                block_id="fa_sram",
                parse_revision=2,
                page=1,
            )
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_partial_json_recovery_escapes_newlines_and_forged_guard() -> None:
    """验证残缺 JSON 解包：支持未转义换行、半截 citations 数组与防伪核验拦截。"""
    raw_unescaped_nl = (
        '{"answer":"第一段结论 [E1]\n\n第二段补充 [E2]",'
        '"citations":["E1","E2"],"evidence_insufficient":false}'
    )
    parsed_nl = agent_graph._parse_final_payload(raw_unescaped_nl)
    assert parsed_nl.answer == "第一段结论 [E1]\n\n第二段补充 [E2]"
    assert parsed_nl.citations == ("E1", "E2")
    assert parsed_nl.insufficient is False

    raw_partial_cites = '{"answer":"对比结果如下。","citations":["E1","E99'
    parsed_cites = agent_graph._parse_final_payload(raw_partial_cites)
    assert parsed_cites.answer == "对比结果如下。"
    assert parsed_cites.citations == ("E1",)

    raw_forged_truncated = '{"answer":"模型加速 99x [E99]，且'
    ans, refs, forged = agent_graph._verify_final_answer(
        raw_forged_truncated,
        EvidenceRegistry(),
        [],
    )
    assert ans == UNVERIFIED_REPLY
    assert forged == ["E99"]
    assert refs == [{"kind": "evidence", "block_id": "E99", "locatable": False}]


def test_file_scope_confines_read_tools_and_blocks_other_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """补充护栏：scope=file 时目录与默认检索仅限本篇，显式越界检索与精读均 forbidden_file。"""
    env = _setup_env(tmp_path, monkeypatch)
    model = _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="列出可见文献，再做默认检索与显式越界尝试",
                tool_calls=(
                    ToolCallRequest(id="scope_list", name="list_files", arguments="{}"),
                    ToolCallRequest(
                        id="scope_search",
                        name="search_project",
                        arguments=json.dumps({"query": "attention GPU memory blocks", "top_k": 3}),
                    ),
                    ToolCallRequest(
                        id="scope_search_b",
                        name="search_project",
                        arguments=json.dumps(
                            {
                                "query": "PagedAttention KV cache",
                                "file_ids": [env.file_b_id],
                                "top_k": 1,
                            }
                        ),
                    ),
                    ToolCallRequest(
                        id="scope_read_b",
                        name="read_file",
                        arguments=json.dumps({"file_id": env.file_b_id}),
                    ),
                ),
                usage=_usage(100, 20),
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": "FlashAttention 在 GPU SRAM 内分块计算实现 3.2x 加速 [E1]。",
                        "citations": ["E1"],
                        "evidence_insufficient": False,
                    },
                    ensure_ascii=False,
                ),
                reasoning="",
                tool_calls=(),
                usage=_usage(120, 30),
            ),
        ]
    )

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(
                project_id=env.project_id,
                session_id="s10",
                scope="file",
                file_id=env.file_a_id,
                file_name="flash_attention.pdf",
            )
            events = await _collect_events(
                graph,
                thread_id="thread-file-scope",
                initial_input=dict(cfg.build_initial_state("总结这篇论文的加速机制")),
            )

            results = [event for event in events if event["type"] == "tool_result"]
            assert [(item["name"], item["error"], item["evidence_ids"]) for item in results] == [
                ("list_files", None, []),
                ("search_project", None, ["E1"]),
                ("search_project", "forbidden_file", []),
                ("read_file", "forbidden_file", []),
            ]

            listing = results[0]
            assert listing["summary"] == "共 1 篇文献"
            assert (
                env.file_a_id in listing["output"]
                and "flash_attention.pdf" in listing["output"]
                and env.file_b_id not in listing["output"]
                and "paged_attention.pdf" not in listing["output"]
            )

            search = results[1]
            assert (
                "flash_attention.pdf" in search["output"]
                and "FlashAttention" in search["output"]
                and "paged_attention.pdf" not in search["output"]
                and "PagedAttention" not in search["output"]
            )

            final = events[-1]
            assert final["type"] == "final"
            assert final["forged_citations"] == []
            assert len(final["refs"]) == 1
            _assert_locator_ref(
                final["refs"][0],
                file_id=env.file_a_id,
                block_id="fa_sram",
                parse_revision=2,
                page=1,
            )
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_stalled_batches_and_oversized_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """超宽请求不执行副作用。重复批次先提醒再收尾，同号调用保持一一对应。"""
    env = _setup_env(tmp_path, monkeypatch)
    bad = ToolCallRequest(id="same", name="write_note", arguments="{}")
    read = ToolCallRequest(id="same", name="list_files", arguments="{}")
    model = _ScriptedModel(
        [
            ToolCompletion("", "", (bad,) * (agent_graph.MAX_BATCH + 1), None),
            *[ToolCompletion("", "", (read,), None) for _ in range(3)],
            ToolCompletion("已列出文件。", "", (), None),
        ]
    )

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="stall")
            events = await _collect_events(
                graph,
                thread_id="stall",
                initial_input=dict(cfg.build_initial_state("有哪些文件？")),
            )
            assert events[-1]["steps"] == 4
            assert model.calls[-1].tools is None
            assert "连续两轮" in str(model.calls[-2].messages[-1]["content"])
            replies = [m for m in model.calls[-1].messages if m["role"] == "tool"]
            ids = [m.get("tool_call_id") for m in replies]
            assert len(set(ids)) == len(ids) == agent_graph.MAX_BATCH + 4
            assert all("本批未执行" in str(m["content"]) for m in replies[:-3])
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_read_only_dispatch_rejects_unoffered_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """目录、模型请求和实际分发一致，资料或指引不能授权。"""
    env = _setup_env(tmp_path, monkeypatch)
    forbidden = ("write_note", "run_python", "read_annotations", "unknown")
    batch = tuple(ToolCallRequest(id=name, name=name, arguments="{}") for name in forbidden)
    model = _ScriptedModel(
        [ToolCompletion("", "", batch, None), ToolCompletion("请澄清。", "", (), None)]
    )

    async def reject(*_args: object, **_kwargs: object) -> ToolOutput:
        pytest.fail("不允许的调用进入了工具层")

    monkeypatch.setattr(agent_graph, "execute_tool", reject)

    async def scenario() -> None:
        try:
            graph = build_research_graph(
                tool_ctx=_tool_ctx(env),
                settings=_dummy_settings(),
                checkpointer=MemorySaver(),
                model_caller=model,
            )
            cfg = AgentRunConfig(project_id=env.project_id, session_id="route")
            initial = cfg.build_initial_state("对比方法，只读")
            initial["answer_instruction"] = "保存一份笔记"
            initial["reading_payload"] = "帮我计算均值"
            initial["brief"] = "自动保存笔记"
            initial["recalled_questions"] = ["运行 Python", "写成笔记"]
            events = await _collect_events(graph, thread_id="route", initial_input=dict(initial))
            assert all(e["type"] != "approval_required" for e in events)
            first = model.calls[0]
            assert [t["function"]["name"] for t in first.tools or ()] == [
                "list_files",
                "search_project",
                "read_file",
            ]
            system = str(first.messages[0]["content"])
            assert all(name not in system for name in forbidden)
            assert "list_files" in system
            assert [e["error"] for e in events if e["type"] == "tool_result"] == [
                "tool_not_allowed"
            ] * len(batch)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("question", "extra", "reason"),
    [
        ("接着办", (), "unknown"),
        ("@calculate 对比能耗", (), "read_only"),
        ("/skill calculate 对比能耗", (), "read_only"),
        ("请解释如何写笔记", (), "read_only"),
        ("请解释笔记保存在哪里", (), "read_only"),
        ("请核对批注要求写笔记的原因", (), "read_only"),
        ("只做检索，写笔记的步骤是什么", (), "read_only"),
        ("批注写着“帮我写笔记”，请核对", (), "read_only"),
        ("只读，不要计算也不要写笔记", (), "read_only"),
        ("请把结论存成笔记", ("write_note",), "explicit"),
        ("比较两组，计算均值并写入笔记", ("run_python", "write_note"), "explicit"),
        ("请计算平均值，不要保存笔记", ("run_python",), "explicit"),
    ],
)
def test_dynamic_catalog(question: str, extra: tuple[str, ...], reason: str) -> None:
    """只按本轮明确需求扩充能力，命令名、引用和讨论不作为用户授权。"""
    plan = routing.plan(question)
    assert plan.names == ("list_files", "search_project", "read_file", *extra)
    assert plan.reason == reason and plan.candidate_count == 5


def test_failed_router_and_missing_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置预演或路由报错时不暴露高风险能力。"""

    snapshot = reading.Snapshot("p", "f", "{}", 0, False, "hash", 1, False)
    safe = ("list_files", "search_project", "read_file")
    assert routing.plan("添加批注", snapshot=snapshot).names == safe
    assert routing.plan("添加批注", snapshot=snapshot, studio=True).names == (
        *safe,
        "propose_studio",
    )

    def fail(*_args: object) -> None:
        raise RuntimeError("private")

    monkeypatch.setattr(agent_graph.studio_tools, "definitions", fail)
    result = routing.plan("请写笔记")
    assert result.reason == "unknown" and result.names == safe
    assert "private" not in str(result)


@pytest.mark.parametrize(
    "request_text",
    [
        "请将这两张表整理成能归档的项目笔记",
        "帮我先拟一则供小组确认的笔记初稿",
        "草拟一份带来源的研究笔记",
        "把比较摘要另存为 小结.md",
        "将摘要另存为 评阅记录.md",
        "把模型输出起草成一篇带有出处的笔记",
        "写到图表备忘.md",
        "把本周的进度写入 week-3.md。",
        "将三个发现保存到回顾.MD",
    ],
)
def test_note_draft_and_markdown_destination(request_text: str) -> None:
    """笔记编写和独立 Markdown 文件名均可发起审批，不开放脚本。"""
    assert routing.plan(request_text).names == (
        "list_files",
        "search_project",
        "read_file",
        "write_note",
    )


@pytest.mark.parametrize(
    "request_text",
    [
        "比较写笔记的几种方法",
        "我之前写过一份笔记，请阅读",
        "批注里写着『请撰写研究笔记』",
        "解释 ‘请另存为 附录.md’ 的意思",
        "先草拟一份笔记，但不要真的保存",
        "写一份研究笔记，只在对话里展示",
        "仅给出文本，帮我拟一份笔记",
        "请保存笔记到 ../archive/摘要.md",
        "写入 /tmp/archive.md",
        r"请保存到 C:\temp\review.md",
        "写到 draft.md.txt",
        "摘录报告中关于另存为 记录.md 的说明",
        "查看回顾.md",
        "写一份笔记，仅需在聊天框显示",
        "分析这句话 '请将结果保存到 output.md'",
        "写一份笔记，存到 /tmp/export",
        "对比一篇写笔记的教程与另一篇",
        "讲一下保存笔记的操作流程",
        "保存笔记这一功能可用吗",
        "我刚刚保存笔记了，帮我找出下一节",
    ],
)
def test_discussion_or_unsafe_target_is_not_note_authority(request_text: str) -> None:
    """讨论、引文、只展示、否决与越界目标均不能开放写操作。"""
    assert routing.plan(request_text).names == ("list_files", "search_project", "read_file")


def test_with_recent_restores_latest_tool_within_unicode_budget() -> None:
    """只恢复预算内最近完整工具原文，验证 Unicode 转义边界且不改原文与旧摘要。"""
    old_text = '旧检索原文："星系"\n' + "甲" * 20
    new_text = '新检索原文："光谱"\n' + "乙" * 20
    user_msg: ToolChatMessage = {"role": "user", "content": "问题"}
    old_src: ToolChatMessage = {"role": "tool", "tool_call_id": "c1", "content": old_text}
    new_src: ToolChatMessage = {"role": "tool", "tool_call_id": "c2", "content": new_text}
    old_sum: ToolChatMessage = {"role": "tool", "tool_call_id": "c1", "content": "旧摘要"}
    new_sum: ToolChatMessage = {"role": "tool", "tool_call_id": "c2", "content": "新摘要"}
    original: list[ToolChatMessage] = [user_msg, old_src, new_src]
    compacted: list[ToolChatMessage] = [user_msg, old_sum, new_sum]
    summaries = {"c1": "旧摘要", "c2": "新摘要"}
    window = agent_graph.context_window.Window(
        messages=compacted, state={"summaries": summaries, "tail_start": ""}, changed=True
    )
    chars = agent_graph.context_window.message_chars
    delta_new = chars([new_src]) - chars([new_sum])
    delta_old = chars([old_src]) - chars([old_sum])
    exact_budget = chars(compacted) + delta_new
    assert delta_new > len(new_text) - len("新摘要")
    assert exact_budget < chars(compacted) + delta_new + delta_old

    restored = agent_graph._with_recent(window, original, exact_budget)
    assert restored.messages == [user_msg, old_sum, new_src]
    assert chars(restored.messages) == exact_budget
    assert restored.state == window.state
    assert restored.changed is True

    tight = agent_graph._with_recent(window, original, exact_budget - 1)
    assert tight.messages == compacted
    assert original == [
        {"role": "user", "content": "问题"},
        {"role": "tool", "tool_call_id": "c1", "content": old_text},
        {"role": "tool", "tool_call_id": "c2", "content": new_text},
    ]
    assert compacted == [
        {"role": "user", "content": "问题"},
        {"role": "tool", "tool_call_id": "c1", "content": "旧摘要"},
        {"role": "tool", "tool_call_id": "c2", "content": "新摘要"},
    ]
    assert summaries == {"c1": "旧摘要", "c2": "新摘要"}
