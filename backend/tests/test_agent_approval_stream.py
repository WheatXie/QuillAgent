"""Ticket 13-BE：研究 Agent 流式 SSE、人工审批暂停/恢复接口与 Stage 2 向后兼容端到端测试。"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from helpers import block, line
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from quill_agent import config as app_config
from quill_agent.agent import graph as agent_graph
from quill_agent.agent import service
from quill_agent.agent import tools as agent_tools
from quill_agent.agent.graph import ResearchGraph, build_research_graph
from quill_agent.agent.tools import EvidenceRegistry, ToolContext, ToolOutput
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.engine import build_engine
from quill_agent.db.models import File as FileRow
from quill_agent.db.models import Message, Project, Session, new_id
from quill_agent.errors import ErrorCode
from quill_agent.main import app
from quill_agent.model_providers.client import (
    Completion,
    ProviderError,
    TokenUsage,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.model_providers.settings import ModelSettings
from quill_agent.retrieval.hybrid import PgHybridRetriever

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"

SETTINGS = ModelSettings(base_url="http://upstream.test/v1", model="mock-llm", api_key="k")
USAGE: TokenUsage = {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}
CHUNK_ID_RE = re.compile(r"块编号\s+(\S+?)｜")


@dataclass(slots=True)
class _StreamEnv:
    """隔离的端到端测试环境：临时 SQLite、派生目录、项目目录与默认会话。"""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    derived_dir: Path
    projects_dir: Path
    project_id: str
    session_id: str
    file_a_id: str
    file_b_id: str


class _ScriptedModel:
    """按轮次返回预置工具调用或最终文本的离线假模型。"""

    def __init__(
        self,
        steps: Sequence[
            ToolCompletion
            | Callable[[Sequence[ToolChatMessage], Sequence[ToolDefinition] | None], ToolCompletion]
        ],
    ) -> None:
        self._steps = list(steps)
        self.call_count = 0
        self.offered: list[tuple[str, ...]] = []

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """按调用序号返回当前步的离线模型补全。"""
        self.offered.append(tuple(t["function"]["name"] for t in tools or ()))
        idx = self.call_count
        self.call_count += 1
        step = self._steps[idx] if idx < len(self._steps) else self._steps[-1]
        return step(messages, tools) if callable(step) else step


def _mock_embed_vector(text: str) -> list[float]:
    """确定性离线向量：按论文主题词映射到 4 维特征空间。"""
    low = text.lower()
    return [
        1.0 if ("flashattention" in low or "sram" in low or "tiling" in low) else 0.1,
        1.0 if ("pagedattention" in low or "vllm" in low or "throughput" in low) else 0.1,
        1.0 if ("attention" in low or "kv" in low or "加速" in low) else 0.1,
        0.5,
    ]


async def _mock_embed(texts: Sequence[str]) -> list[list[float]]:
    """离线 mock Embedding。"""
    return [_mock_embed_vector(text) for text in texts]


async def _mock_rerank(
    _query: str,
    docs: Sequence[str],
    top_n: int,
) -> list[RerankItem]:
    """离线 mock Reranker，保持召回原序并给递减正分。"""
    limit = min(len(docs), top_n)
    return [RerankItem(index=idx, score=1.0 - idx * 0.05) for idx in range(limit)]


def _offline_retriever() -> PgHybridRetriever:
    """构造离线混合检索器。"""
    return PgHybridRetriever(
        embed_fn=_mock_embed,
        rerank_fn=_mock_rerank,
        embedding_model_id="mock-embed-v1",
    )


def _make_doc(file_id: str, blocks: list[Block], *, parse_revision: int) -> BlocksDoc:
    """构造含页面元信息与精确行框的 BlocksDoc。"""
    return {
        "file_id": file_id,
        "parse_revision": parse_revision,
        "engine": "hybrid",
        "page_count": 2,
        "pages": [
            {
                "page": 1,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            },
            {
                "page": 2,
                "width": 612.0,
                "height": 792.0,
                "rotation": 0,
                "coordinate_space": "page_pt_top_left",
            },
        ],
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 8,
    }


def _write_blocks(derived_dir: Path, file_id: str, doc: BlocksDoc) -> None:
    """将 BlocksDoc 写入隔离派生目录的 blocks.json。"""
    out_dir = derived_dir / file_id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "blocks.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _paper_a_doc(file_id: str) -> BlocksDoc:
    """构造论文 A（FlashAttention）块文档。"""
    return _make_doc(
        file_id,
        [
            block(
                id="fa_sram",
                page=1,
                source_order=0,
                reading_order=0,
                type="text",
                text="FlashAttention tiles attention inside GPU SRAM and achieves 3.2x speedup.",
                lines=[
                    line(70.0, 84.0, "FlashAttention tiles attention inside GPU SRAM"),
                    line(86.0, 100.0, "and achieves 3.2x speedup."),
                ],
                section_path=["1 Overview"],
                parse_revision=2,
            )
        ],
        parse_revision=2,
    )


def _paper_b_doc(file_id: str) -> BlocksDoc:
    """构造论文 B（PagedAttention）块文档。"""
    return _make_doc(
        file_id,
        [
            block(
                id="pa_vllm",
                page=2,
                source_order=0,
                reading_order=0,
                type="text",
                text="vLLM uses PagedAttention KV cache blocks to boost throughput by 2.4x.",
                lines=[
                    line(110.0, 124.0, "vLLM uses PagedAttention KV cache blocks"),
                    line(126.0, 140.0, "to boost throughput by 2.4x."),
                ],
                section_path=["2 Evaluation"],
                parse_revision=3,
            )
        ],
        parse_revision=3,
    )


async def _seed_env_db(env: _StreamEnv, doc_a: BlocksDoc, doc_b: BlocksDoc) -> None:
    """写入项目、会话、两篇论文元数据并构建离线混合检索索引。"""
    retriever = _offline_retriever()
    async with env.session_factory() as db:
        db.add(
            Project(
                id=env.project_id,
                name="Agent 测试项目",
                path=str(env.projects_dir / env.project_id),
            )
        )
        db.add(Session(id=env.session_id, project_id=env.project_id, title="新会话"))
        db.add(
            FileRow(
                id=env.file_a_id,
                project_id=env.project_id,
                name="flash_attention.pdf",
                content_hash="hash_fa",
                status="done",
                parse_revision=2,
                index_status="ready",
            )
        )
        db.add(
            FileRow(
                id=env.file_b_id,
                project_id=env.project_id,
                name="paged_attention.pdf",
                content_hash="hash_pa",
                status="done",
                parse_revision=3,
                index_status="ready",
            )
        )
        await db.commit()
        await retriever.index_document(
            db,
            project_id=env.project_id,
            file_id=env.file_a_id,
            blocks_doc=doc_a,
            file_hash="hash_fa",
            doc_title="FlashAttention",
        )
        await retriever.index_document(
            db,
            project_id=env.project_id,
            file_id=env.file_b_id,
            blocks_doc=doc_b,
            file_hash="hash_pa",
            doc_title="PagedAttention",
        )


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _StreamEnv:
    """初始化带 Alembic 迁移的临时 SQLite 库、两篇已建索引文献与测试会话。"""
    db_file = tmp_path / "approval_stream.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setattr(app_config, "DATABASE_URL", db_url)
    command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")

    derived_dir = tmp_path / "derived"
    projects_dir = tmp_path / "projects"
    derived_dir.mkdir(parents=True, exist_ok=True)
    projects_dir.mkdir(parents=True, exist_ok=True)

    engine = build_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(service, "SessionFactory", factory)
    monkeypatch.setattr(service, "DERIVED_DIR", derived_dir)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "_build_retriever", _offline_retriever)
    monkeypatch.setattr(agent_tools, "PROJECTS_DIR", projects_dir)

    env = _StreamEnv(
        engine=engine,
        session_factory=factory,
        derived_dir=derived_dir,
        projects_dir=projects_dir,
        project_id=new_id(),
        session_id=new_id(),
        file_a_id=new_id(),
        file_b_id=new_id(),
    )
    doc_a = _paper_a_doc(env.file_a_id)
    doc_b = _paper_b_doc(env.file_b_id)
    _write_blocks(derived_dir, env.file_a_id, doc_a)
    _write_blocks(derived_dir, env.file_b_id, doc_b)
    asyncio.run(_seed_env_db(env, doc_a, doc_b))
    return env


def _patch_agent_model(
    monkeypatch: pytest.MonkeyPatch,
    model: _ScriptedModel,
) -> None:
    """接管 service._build_agent_graph，注入离线脚本模型与 subprocess 沙箱。"""

    def factory(tool_ctx: ToolContext, settings: ModelSettings) -> ResearchGraph:
        ctx = replace(tool_ctx, sandbox_mode="subprocess")
        return build_research_graph(tool_ctx=ctx, settings=settings, model_caller=model)

    monkeypatch.setattr(service, "_build_agent_graph", factory)


def _parse_sse_text(raw_text: str) -> list[dict[str, Any]]:
    """解析 SSE 文本中的所有 data JSON 事件。"""
    events: list[dict[str, Any]] = []
    for raw_line in raw_text.splitlines():
        if raw_line.startswith("data:"):
            events.append(json.loads(raw_line.removeprefix("data:").strip()))
    return events


async def _wait_for_pending_approval(session_id: str) -> str:
    """等待指定会话进入人工审批挂起状态并返回对应 approval_id。"""
    async with asyncio.timeout(3.0):
        while True:
            for sid, aid in list(service._PENDING_APPROVALS):
                if sid == session_id:
                    return aid
            await asyncio.sleep(0.01)


def _multitool_model() -> _ScriptedModel:
    """构造 list_files → search_project → 引用 E1 的离线假模型。"""
    return _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="先列举项目文献目录",
                tool_calls=(ToolCallRequest(id="c1", name="list_files", arguments="{}"),),
                usage=USAGE,
            ),
            ToolCompletion(
                text="",
                reasoning="检索 FlashAttention 加速数据",
                tool_calls=(
                    ToolCallRequest(
                        id="c2",
                        name="search_project",
                        arguments=json.dumps({"query": "FlashAttention SRAM speedup", "top_k": 1}),
                    ),
                ),
                usage=USAGE,
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": "FlashAttention 在 GPU SRAM 中分块实现 3.2x 加速 [E1]。",
                        "citations": ["E1"],
                        "evidence_insufficient": False,
                    },
                    ensure_ascii=False,
                ),
                reasoning="证据充分，生成带引用回答",
                tool_calls=(),
                usage=USAGE,
            ),
        ]
    )


def _run_python_model() -> _ScriptedModel:
    """构造触发 run_python 审批与复算收尾的离线假模型。"""
    return _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="用沙箱 Python 复算两篇论文平均加速比",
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
                usage=USAGE,
            ),
            ToolCompletion(
                text=json.dumps(
                    {
                        "answer": "复算得到平均加速比为 2.8x。",
                        "citations": [],
                        "evidence_insufficient": False,
                    },
                    ensure_ascii=False,
                ),
                reasoning="",
                tool_calls=(),
                usage=USAGE,
            ),
        ]
    )


def _write_note_model() -> _ScriptedModel:
    """构造触发 write_note 审批与拒绝后降级文字回答的离线假模型。"""
    return _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="准备将研究要点写入项目笔记",
                tool_calls=(
                    ToolCallRequest(
                        id="note_1",
                        name="write_note",
                        arguments=json.dumps(
                            {
                                "filename": "comparison_notes",
                                "content": "# Comparison\n- FlashAttention\n- PagedAttention\n",
                            }
                        ),
                    ),
                ),
                usage=USAGE,
            ),
            ToolCompletion(
                text="好的，未写入磁盘文件，以下直接以文字列出两篇论文的对比要点。",
                reasoning="",
                tool_calls=(),
                usage=USAGE,
            ),
        ]
    )


def test_agent_mode_multitool_sse_and_line_locators_persisted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 1：mode='agent' 多工具 SSE 流（tool_call → tool_result → text → done）且精确行级引用落库。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _multitool_model())

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    f"/api/sessions/{env.session_id}/turns/stream",
                    json={
                        "content": "FlashAttention 加速比是多少？",
                        "scope": "project",
                        "mode": "agent",
                    },
                )
            assert resp.status_code == 200
            events = _parse_sse_text(resp.text)
            types = [e["type"] for e in events]
            assert "tool_call" in types and "tool_result" in types
            assert types[-2:] == ["text", "done"]
            assert [e["name"] for e in events if e["type"] == "tool_call"] == [
                "list_files",
                "search_project",
            ]
            assert "3.2x" in events[-2]["delta"]
            location = next(
                e for e in events if e["type"] == "tool_result" and e["name"] == "search_project"
            )["locations"][0]
            assert (location["file_id"], location["page"], location["evidence_id"]) == (
                env.file_a_id,
                1,
                "E1",
            )

            ref = events[-1]["assistant"]["refs"][0]
            assert (ref["file_id"], ref["block_id"], ref["page"]) == (env.file_a_id, "fa_sram", 1)
            assert (ref["line_start"], ref["line_end"], ref["locatable"]) == (0, 1, True)

            async with env.session_factory() as db:
                rows = (
                    await db.scalars(
                        select(Message)
                        .where(Message.session_id == env.session_id)
                        .order_by(Message.created_at, Message.id)
                    )
                ).all()
            assert [row.role for row in rows] == ["user", "assistant"]
            assert (rows[1].refs[0]["line_start"], rows[1].refs[0]["line_end"]) == (0, 1)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def _spy_execute_tools(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """监听 agent_graph.execute_tool 的实际执行列表，用于确认审批前未偷跑。"""
    executed: list[str] = []
    real_execute = agent_graph.execute_tool

    async def spy(
        name: str,
        arguments: str | dict[str, Any],
        ctx: ToolContext,
        registry: EvidenceRegistry,
    ) -> ToolOutput:
        executed.append(name)
        return await real_execute(name, arguments, ctx, registry)

    monkeypatch.setattr(agent_graph, "execute_tool", spy)
    return executed


async def _reject_studio_selection(client: httpx.AsyncClient, session: str, approval: str) -> None:
    response = await client.post(
        f"/api/sessions/{session}/approvals/{approval}",
        json={"approved": True, "accepted_steps": [0]},
    )
    assert response.status_code == 400


def test_agent_mode_approval_pause_and_approve_resumes_same_stream(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 2：approval_required 暂停 → 并发 POST 批准 → 同连接输出 approval_resolved → tool_call → tool_result → done。"""
    env = _setup_env(tmp_path, monkeypatch)
    executed_tools = _spy_execute_tools(monkeypatch)
    _patch_agent_model(monkeypatch, _run_python_model())

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                stream_task = asyncio.create_task(
                    client.post(
                        f"/api/sessions/{env.session_id}/turns/stream",
                        json={
                            "content": "帮我计算 3.2 和 2.4 的均值",
                            "scope": "project",
                            "mode": "agent",
                        },
                    )
                )
                approval_id = await _wait_for_pending_approval(env.session_id)
                assert approval_id.startswith("apr_") and not executed_tools
                await _reject_studio_selection(client, env.session_id, approval_id)
                assert not executed_tools, "审批通过前绝不能提前执行工具"
                decide_resp = await client.post(
                    f"/api/sessions/{env.session_id}/approvals/{approval_id}",
                    json={"approved": True},
                )
                assert decide_resp.status_code == 200 and decide_resp.json() == {
                    "ok": True,
                    "approval_id": approval_id,
                    "approved": True,
                }
                stream_resp = await stream_task
            assert stream_resp.status_code == 200
            events = _parse_sse_text(stream_resp.text)
            assert [e["type"] for e in events] == [
                "approval_required",
                "approval_resolved",
                "tool_call",
                "tool_result",
                "text",
                "done",
            ]
            assert events[0]["approval_id"] == events[1]["approval_id"] == approval_id
            assert len({e["call_id"] for e in events[:4]}) == 1 and events[1]["approved"] is True
            assert "print" in events[0]["arguments"]["code"] and json.loads(
                events[0]["arguments"]["data_json"]
            ) == {"ratios": [3.2, 2.4]}
            assert events[2]["name"] == "run_python" and events[3]["ok"] is True
            assert "output" not in events[3] and "2.8" in events[-1]["assistant"]["content"]
            assert executed_tools == ["run_python"]
            assert (env.session_id, approval_id) not in service._PENDING_APPROVALS
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_agent_mode_approval_reject_skips_note_write_and_degrades_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 3：拒绝 write_note 审批后磁盘绝不生成笔记文件，模型优雅降级为文字作答并 done。"""
    env = _setup_env(tmp_path, monkeypatch)
    _patch_agent_model(monkeypatch, _write_note_model())

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                stream_task = asyncio.create_task(
                    client.post(
                        f"/api/sessions/{env.session_id}/turns/stream",
                        json={
                            "content": "把两篇论文对比写成笔记",
                            "scope": "project",
                            "mode": "agent",
                        },
                    )
                )
                approval_id = await _wait_for_pending_approval(env.session_id)
                assert approval_id.startswith("apr_")

                decide_resp = await client.post(
                    f"/api/sessions/{env.session_id}/approvals/{approval_id}",
                    json={"approved": False},
                )
                assert decide_resp.status_code == 200
                assert decide_resp.json() == {
                    "ok": True,
                    "approval_id": approval_id,
                    "approved": False,
                }
                stream_resp = await stream_task
            assert stream_resp.status_code == 200
            events = _parse_sse_text(stream_resp.text)
            note_path = env.projects_dir / env.project_id / "notes" / "comparison_notes.md"
            assert not note_path.exists(), "拒绝 write_note 审批后磁盘绝不能生成笔记文件"

            resolved = next(e for e in events if e["type"] == "approval_resolved")
            tool_result = next(e for e in events if e["type"] == "tool_result")
            assert (
                resolved["approval_id"] == approval_id
                and resolved["call_id"] == tool_result["call_id"]
            )
            assert resolved["approved"] is False
            assert tool_result["ok"] is False and tool_result["error"] == "user_rejected"
            assert events[-1]["type"] == "done"
            assert "文字列出" in events[-1]["assistant"]["content"]
            assert (env.session_id, approval_id) not in service._PENDING_APPROVALS
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_missing_approval_returns_40407_and_duplicate_returns_40908(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 4：不存在的 approval_id 返回 404（code=40407），已处理的审批再次提交返回 409（code=40908）。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        key = (env.session_id, "apr_already_done")
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                missing_resp = await client.post(
                    f"/api/sessions/{env.session_id}/approvals/apr_nonexistent",
                    json={"approved": True},
                )
                assert missing_resp.status_code == 404
                assert missing_resp.json()["code"] == int(ErrorCode.APPROVAL_MISSING)

                future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
                service._PENDING_APPROVALS[key] = future
                first_resp = await client.post(
                    f"/api/sessions/{env.session_id}/approvals/apr_already_done",
                    json={"approved": True},
                )
                assert first_resp.status_code == 200
                dup_resp = await client.post(
                    f"/api/sessions/{env.session_id}/approvals/apr_already_done",
                    json={"approved": False},
                )
                assert dup_resp.status_code == 409
                assert dup_resp.json()["code"] == int(ErrorCode.APPROVAL_RESOLVED)
        finally:
            service._PENDING_APPROVALS.pop(key, None)
            await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode_value", [None, "rag"])
def test_backward_compatible_rag_mode_uses_stage2_hybrid_retrieval(
    mode_value: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """场景 5：mode 省略或 mode='rag' 保持 100% 向后兼容，仍走 Stage 2 混合检索而不触碰研究 Agent。"""
    env = _setup_env(tmp_path, monkeypatch)

    def forbid_agent_graph(_tool_ctx: ToolContext, _settings: ModelSettings) -> ResearchGraph:
        raise AssertionError("mode 省略或为 rag 时不应进入研究 Agent 分支")

    async def fake_complete(
        _settings: ModelSettings,
        messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        chunk_ids = CHUNK_ID_RE.findall(messages[1]["content"])
        return Completion(
            text=json.dumps(
                {
                    "answer": "Stage 2 混合检索命中了 FlashAttention 与 PagedAttention。",
                    "citations": chunk_ids,
                    "evidence_insufficient": False,
                },
                ensure_ascii=False,
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "_build_agent_graph", forbid_agent_graph)
    monkeypatch.setattr(service, "complete", fake_complete)

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        payload: dict[str, object] = {
            "content": "对比 FlashAttention SRAM 与 PagedAttention vLLM",
            "scope": "project",
        }
        if mode_value is not None:
            payload["mode"] = mode_value
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    f"/api/sessions/{env.session_id}/turns/stream",
                    json=payload,
                )
            assert resp.status_code == 200
            events = _parse_sse_text(resp.text)
            assert [e["type"] for e in events] == ["text", "done"]
            refs = events[-1]["assistant"]["refs"]
            assert {ref["file_id"] for ref in refs} == {env.file_a_id, env.file_b_id}
            assert all(ref["locatable"] is True for ref in refs)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_agent_stream_cancel_cleans_pending_approval_and_provider_error_no_half_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """补充护栏：审批挂起期间客户端断开立即清理表项与锁；上游 ProviderError 发 error 且不落半轮。"""
    env = _setup_env(tmp_path, monkeypatch)
    pause_model = _ScriptedModel(
        [
            ToolCompletion(
                text="",
                reasoning="",
                tool_calls=(
                    ToolCallRequest(
                        id="py_cancel",
                        name="run_python",
                        arguments=json.dumps({"code": "print(1)"}),
                    ),
                ),
                usage=USAGE,
            )
        ]
    )
    _patch_agent_model(monkeypatch, pause_model)

    async def scenario() -> None:
        try:
            gen = service.stream_turn(
                env.session_id,
                "运行 Python 测试中断清理",
                scope="project",
                mode="agent",
            )
            first = await gen.__anext__()
            assert first["type"] == "approval_required"
            approval_id = str(first["approval_id"])
            assert (env.session_id, approval_id) in service._PENDING_APPROVALS
            await gen.aclose()
            assert (env.session_id, approval_id) not in service._PENDING_APPROVALS
            assert not service._lock_for(env.session_id).locked()

            def boom_model(
                _messages: Sequence[ToolChatMessage],
                _tools: Sequence[ToolDefinition] | None,
            ) -> ToolCompletion:
                raise ProviderError("上游连接重置 sk-PRIVATE_TEST")

            _patch_agent_model(monkeypatch, _ScriptedModel([boom_model]))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    f"/api/sessions/{env.session_id}/turns/stream",
                    json={"content": "触发上游报错", "scope": "project", "mode": "agent"},
                )
            assert resp.status_code == 200
            events = _parse_sse_text(resp.text)
            assert events == [
                {"type": "error", "message": "回答未完成，请检查模型设置与网络连接后重试"}
            ]

            async with env.session_factory() as db:
                rows = (
                    await db.scalars(select(Message).where(Message.session_id == env.session_id))
                ).all()
            assert rows == []
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())
