"""Stage 3 底座回归测试：Docker 六重隔离沙箱、5 个科研工具、防伪证据注册表与 Tool Calling 客户端。"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from helpers import block, line
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from quill_agent import config as app_config
from quill_agent.agent.sandbox import run_python_sandbox
from quill_agent.agent.tools import (
    APPROVAL_REQUIRED_TOOLS,
    MAX_NOTE_BYTES,
    READ_ONLY_TOOLS,
    TOOL_DEFINITIONS,
    EvidenceRegistry,
    ToolContext,
    execute_tool,
)
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.engine import build_engine
from quill_agent.db.models import File as FileRow
from quill_agent.db.models import Project, new_id, utcnow
from quill_agent.model_providers.client import (
    ProviderResponseError,
    ToolCallRequest,
    ToolChatMessage,
    complete_with_tools,
)
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.model_providers.settings import ModelSettings
from quill_agent.reading_doc import SourceLocator
from quill_agent.retrieval.hybrid import PgHybridRetriever

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"


@dataclass(slots=True)
class _ToolEnv:
    """隔离的工具测试环境：临时 SQLite 库、派生目录、项目目录与两个项目。"""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    derived_dir: Path
    projects_dir: Path
    project_id: str
    other_project_id: str


def _make_doc(
    file_id: str,
    blocks: list[Block],
    *,
    page_count: int = 3,
    parse_revision: int = 2,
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
        "elapsed_ms": 8,
    }


def _mock_embed_vector(text: str) -> list[float]:
    """确定性离线特征向量，用于离线混合检索测试。"""
    low = text.lower()
    return [
        1.0 if ("testbed" in low or "latency" in low or "throughput" in low) else 0.1,
        1.0 if ("attention" in low or "sram" in low or "flash" in low) else 0.1,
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
    """离线 mock Reranker。"""
    limit = min(len(docs), top_n)
    return [RerankItem(index=idx, score=1.0 - idx * 0.1) for idx in range(limit)]


def _offline_retriever() -> PgHybridRetriever:
    """构造离线混合检索器。"""
    return PgHybridRetriever(
        embed_fn=_mock_embed,
        rerank_fn=_mock_rerank,
        embedding_model_id="mock-embed",
    )


def _setup_tool_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _ToolEnv:
    """初始化经 Alembic 迁移的隔离 SQLite 库及主/副两个测试项目。"""
    db_file = tmp_path / "tools_test.db"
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
    other_project_id = new_id()

    async def seed_projects() -> None:
        async with factory() as db:
            db.add(Project(id=project_id, name="主项目", path=str(projects_dir / project_id)))
            db.add(
                Project(
                    id=other_project_id,
                    name="其他项目",
                    path=str(projects_dir / other_project_id),
                )
            )
            await db.commit()

    asyncio.run(seed_projects())
    return _ToolEnv(
        engine=engine,
        session_factory=factory,
        derived_dir=derived_dir,
        projects_dir=projects_dir,
        project_id=project_id,
        other_project_id=other_project_id,
    )


def _write_blocks(derived_dir: Path, file_id: str, doc: BlocksDoc) -> None:
    """把 BlocksDoc 写入测试派生目录的 blocks.json。"""
    out_dir = derived_dir / file_id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "blocks.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _build_ctx(env: _ToolEnv, *, project_id: str | None = None) -> ToolContext:
    """构造隔离的 ToolContext。"""
    return ToolContext(
        project_id=project_id or env.project_id,
        session_factory=env.session_factory,
        derived_dir=env.derived_dir,
        projects_dir=env.projects_dir,
        retriever_factory=_offline_retriever,
        sandbox_mode="subprocess",
    )


def _sample_blocks() -> list[Block]:
    """构造 3 页示例论文块，含标题 4.4.2 Experimental Testbed 与精确行框。"""
    return [
        block(
            id="b_title1",
            page=1,
            source_order=0,
            reading_order=0,
            type="title",
            level=1,
            text="1 Introduction",
            lines=[line(40.0, 56.0, "1 Introduction")],
            section_path=["1 Introduction"],
            parse_revision=2,
        ),
        block(
            id="b_intro",
            page=1,
            source_order=1,
            reading_order=1,
            type="text",
            text="FlashAttention tiles attention blocks inside GPU SRAM.",
            lines=[line(70.0, 86.0, "FlashAttention tiles attention blocks inside GPU SRAM.")],
            section_path=["1 Introduction"],
            parse_revision=2,
        ),
        block(
            id="b_method",
            page=2,
            source_order=2,
            reading_order=2,
            type="text",
            text="Tiling avoids materializing the quadratic attention matrix in HBM.",
            lines=[
                line(
                    60.0, 76.0, "Tiling avoids materializing the quadratic attention matrix in HBM."
                )
            ],
            section_path=["2 Method"],
            parse_revision=2,
        ),
        block(
            id="b_title4",
            page=3,
            source_order=3,
            reading_order=3,
            type="title",
            level=3,
            text="4.4.2 Experimental Testbed",
            lines=[line(40.0, 56.0, "4.4.2 Experimental Testbed")],
            section_path=["4 Evaluation", "4.4.2 Experimental Testbed"],
            parse_revision=2,
        ),
        block(
            id="b_testbed",
            page=3,
            source_order=4,
            reading_order=4,
            type="text",
            text="Our testbed uses 8 A100 GPUs and achieves 3.2x throughput with lower latency.",
            lines=[
                line(72.0, 86.0, "Our testbed uses 8 A100 GPUs and"),
                line(88.0, 102.0, "achieves 3.2x throughput with lower latency."),
            ],
            section_path=["4 Evaluation", "4.4.2 Experimental Testbed"],
            parse_revision=2,
        ),
    ]


# ==================== 1. Docker 沙箱与 Subprocess 降级测试 ====================


def test_docker_sandbox_compute_and_data_injection() -> None:
    """Docker 沙箱能正确计算并从 DATA 读取注入的 JSON 数据。"""
    code = "print(sum(DATA['values']) / len(DATA['values']))"
    result = asyncio.run(
        run_python_sandbox(code, data_json='{"values": [2, 4, 6, 8]}', mode="docker")
    )
    assert result.ok is True
    assert result.backend == "docker"
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.truncated is False
    assert result.stdout.strip() == "5.0"


def test_docker_sandbox_blocks_network_and_readonly_root_allows_tmp() -> None:
    """Docker 沙箱严格落齐断网、根文件系统只读与 /tmp 可写三项边界。"""
    net_code = "import socket\ns = socket.socket()\ns.settimeout(1)\ns.connect(('1.1.1.1', 80))\n"
    net_res = asyncio.run(run_python_sandbox(net_code, mode="docker", timeout_seconds=5.0))
    assert net_res.ok is False
    assert net_res.backend == "docker"
    assert net_res.exit_code != 0

    ro_code = "from pathlib import Path\nPath('/escape_root.txt').write_text('no')\n"
    ro_res = asyncio.run(run_python_sandbox(ro_code, mode="docker"))
    assert ro_res.ok is False
    assert ro_res.backend == "docker"
    assert "Read-only" in ro_res.stderr or "Permission" in ro_res.stderr

    tmp_code = (
        "from pathlib import Path\n"
        "p = Path('/tmp/ok.txt')\n"
        "p.write_text('hello-tmp')\n"
        "print(p.read_text())\n"
    )
    tmp_res = asyncio.run(run_python_sandbox(tmp_code, mode="docker"))
    assert tmp_res.ok is True
    assert tmp_res.stdout.strip() == "hello-tmp"


def test_docker_sandbox_timeout_kill_and_output_truncation() -> None:
    """Docker 沙箱超时立刻强杀容器并标 timed_out，超长输出按字节截断并标 truncated。"""
    timeout_res = asyncio.run(
        run_python_sandbox("import time\ntime.sleep(30)\n", mode="docker", timeout_seconds=1.5)
    )
    assert timeout_res.ok is False
    assert timeout_res.timed_out is True
    assert timeout_res.backend == "docker"

    trunc_res = asyncio.run(
        run_python_sandbox("print('A' * 5000)", mode="docker", max_output_bytes=256)
    )
    assert trunc_res.ok is True
    assert trunc_res.truncated is True
    assert len(trunc_res.stdout.encode("utf-8")) <= 256


def test_subprocess_sandbox_isolation_timeout_and_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Subprocess 降级模式支持 DATA 注入、剥离宿主机密钥环境变量、超时强杀与截断。"""
    monkeypatch.setenv("QUILL_SANDBOX_MODE", "subprocess")
    monkeypatch.setenv("QUILL_SECRET_TOKEN", "should-not-leak")

    code = "import os\nprint(os.environ.get('QUILL_SECRET_TOKEN'))\nprint(DATA['k'] * 3)\n"
    res = asyncio.run(run_python_sandbox(code, data_json='{"k": 7}', mode="auto"))
    assert res.ok is True
    assert res.backend == "subprocess"
    assert res.stdout.splitlines() == ["None", "21"]

    timeout_res = asyncio.run(
        run_python_sandbox("import time\ntime.sleep(10)\n", mode="subprocess", timeout_seconds=0.5)
    )
    assert timeout_res.ok is False
    assert timeout_res.timed_out is True
    assert timeout_res.backend == "subprocess"

    trunc_res = asyncio.run(
        run_python_sandbox("print('B' * 2048)", mode="subprocess", max_output_bytes=128)
    )
    assert trunc_res.ok is True
    assert trunc_res.truncated is True
    assert len(trunc_res.stdout.encode("utf-8")) <= 128


# ==================== 2. 5 个科研工具与权限分级测试 ====================


def test_tool_permission_tiers_cover_all_definitions() -> None:
    """只读与需审批工具集合互不相交，且完整覆盖全部 5 个工具定义。"""
    defined = {tool["function"]["name"] for tool in TOOL_DEFINITIONS}
    assert READ_ONLY_TOOLS.isdisjoint(APPROVAL_REQUIRED_TOOLS)
    assert defined == READ_ONLY_TOOLS | APPROVAL_REQUIRED_TOOLS
    assert len(TOOL_DEFINITIONS) == 5


async def _seed_pair_files(
    env: _ToolEnv,
    *,
    f_mine: str,
    f_other: str,
    mine_name: str,
    mine_hash: str,
) -> None:
    """向主项目与跨项目各写入一条已解析文件记录，复用在检索与精读越权测试里。"""
    async with env.session_factory() as db:
        db.add_all(
            [
                FileRow(
                    id=f_mine,
                    project_id=env.project_id,
                    name=mine_name,
                    content_hash=mine_hash,
                    status="ready",
                    index_status="pending",
                    parse_revision=2,
                ),
                FileRow(
                    id=f_other,
                    project_id=env.other_project_id,
                    name="secret_other.pdf",
                    content_hash="hash-other",
                    status="ready",
                    parse_revision=1,
                ),
            ]
        )
        await db.commit()


def test_list_files_returns_outline_and_excludes_deleted_or_other_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """list_files 返回活跃文件页数与章节大纲，并严格排除软删文件与跨项目文件。"""
    env = _setup_tool_env(tmp_path, monkeypatch)
    f_active = new_id()
    f_deleted = new_id()
    f_other = new_id()
    _write_blocks(env.derived_dir, f_active, _make_doc(f_active, _sample_blocks()))

    async def run_case() -> None:
        async with env.session_factory() as db:
            db.add_all(
                [
                    FileRow(
                        id=f_active,
                        project_id=env.project_id,
                        name="flash_attention.pdf",
                        content_hash="hash-active",
                        status="ready",
                        index_status="ready",
                        parse_revision=2,
                    ),
                    FileRow(
                        id=f_deleted,
                        project_id=env.project_id,
                        name="deleted.pdf",
                        status="ready",
                        deleted_at=utcnow(),
                    ),
                    FileRow(
                        id=f_other,
                        project_id=env.other_project_id,
                        name="other_project.pdf",
                        status="ready",
                    ),
                ]
            )
            await db.commit()

        registry = EvidenceRegistry()
        out = await execute_tool("list_files", {}, _build_ctx(env), registry)
        assert out.ok is True
        assert f_active in out.content
        assert "flash_attention.pdf" in out.content
        assert "3 页" in out.content
        assert "4.4.2 Experimental Testbed" in out.content
        assert "deleted.pdf" not in out.content
        assert "other_project.pdf" not in out.content
        await env.engine.dispose()

    asyncio.run(run_case())


def test_search_project_hybrid_fallback_and_cross_project_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """search_project 支持混合检索与无索引 blocks.json 回退，并拦截跨项目 file_ids。"""
    env = _setup_tool_env(tmp_path, monkeypatch)
    f_indexed, f_other = new_id(), new_id()
    doc = _make_doc(f_indexed, _sample_blocks())
    _write_blocks(env.derived_dir, f_indexed, doc)

    async def run_case() -> None:
        await _seed_pair_files(
            env,
            f_mine=f_indexed,
            f_other=f_other,
            mine_name="flash_attention.pdf",
            mine_hash="hash-abc",
        )
        ctx = _build_ctx(env)

        # 1) 尚无 chunks 时平滑回退 blocks.json
        reg_fb = EvidenceRegistry()
        fb_out = await execute_tool(
            "search_project",
            {"query": "Experimental Testbed A100 throughput", "top_k": 3},
            ctx,
            reg_fb,
        )
        assert fb_out.ok is True and "[E1]" in fb_out.content
        fb_refs, fb_invalid = reg_fb.resolve_citations(fb_out.evidence_ids)
        assert fb_invalid == [] and fb_refs[0]["file_hash"] == "hash-abc"
        assert fb_refs[0]["line_start"] == 0

        # 2) 建 chunks 索引后优先走 PgHybridRetriever
        async with env.session_factory() as db:
            await _offline_retriever().index_document(
                db,
                project_id=env.project_id,
                file_id=f_indexed,
                blocks_doc=doc,
                file_hash="hash-abc",
                doc_title="flash_attention.pdf",
            )
        reg_hy = EvidenceRegistry()
        hy_out = await execute_tool(
            "search_project",
            {"query": "A100 testbed throughput latency", "file_ids": [f_indexed], "top_k": 2},
            ctx,
            reg_hy,
        )
        assert hy_out.ok is True and "[E1] flash_attention.pdf" in hy_out.content
        refs, invalid = reg_hy.resolve_citations(hy_out.evidence_ids)
        assert invalid == []
        assert any(r.get("block_id") == "b_testbed" and r.get("page") == 3 for r in refs)
        assert all(r.get("locatable") is True and r.get("file_hash") == "hash-abc" for r in refs)

        # 3) 跨项目 file_ids 越权拦截
        denied = await execute_tool(
            "search_project", {"query": "anything", "file_ids": [f_other]}, ctx, reg_hy
        )
        assert denied.ok is False and denied.error == "forbidden_file"
        await env.engine.dispose()

    asyncio.run(run_case())


async def _seed_indexed_mine(env: _ToolEnv, f_mine: str, f_other: str) -> None:
    """写入样例 blocks 并完成单文献离线 chunks 索引。"""
    doc = _make_doc(f_mine, _sample_blocks())
    _write_blocks(env.derived_dir, f_mine, doc)
    await _seed_pair_files(
        env, f_mine=f_mine, f_other=f_other, mine_name="flash.pdf", mine_hash="hash-m"
    )
    async with env.session_factory() as db:
        await _offline_retriever().index_document(
            db,
            project_id=env.project_id,
            file_id=f_mine,
            blocks_doc=doc,
            file_hash="hash-m",
            doc_title="flash.pdf",
        )


@pytest.mark.parametrize("bad_mode", ["bogus", None, ["hybrid"]])
def test_search_project_rejects_invalid_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_mode: object,
) -> None:
    """非法 mode（含 None 与列表）应返回 invalid_arguments 且不登记证据。"""
    env = _setup_tool_env(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            reg = EvidenceRegistry()
            out = await execute_tool(
                "search_project", {"query": "A100", "mode": bad_mode}, _build_ctx(env), reg
            )
            assert out.ok is False and out.error == "invalid_arguments"
            assert out.evidence_ids == () and reg.resolve_citations(["E1"]) == ([], ["E1"])
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_search_project_unindexed_modes_and_scope_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无索引时 semantic 不走 blocks、keyword 正常，并验证跨项目与 only_file_id 防护。"""
    env = _setup_tool_env(tmp_path, monkeypatch)
    f_mine, f_sib, f_other = new_id(), new_id(), new_id()
    _write_blocks(env.derived_dir, f_mine, _make_doc(f_mine, _sample_blocks()))

    async def scenario() -> None:
        try:
            await _seed_pair_files(
                env, f_mine=f_mine, f_other=f_other, mine_name="flash.pdf", mine_hash="hash-m"
            )
            async with env.session_factory() as db:
                db.add(
                    FileRow(
                        id=f_sib,
                        project_id=env.project_id,
                        name="sib.pdf",
                        status="done",
                        content_hash="hash-s",
                        parse_revision=1,
                    )
                )
                await db.commit()
            scoped = replace(_build_ctx(env), only_file_id=f_mine)
            reg_sem, reg_kw, reg_bad = EvidenceRegistry(), EvidenceRegistry(), EvidenceRegistry()
            sem = await execute_tool(
                "search_project", {"query": "A100 testbed", "mode": "semantic"}, scoped, reg_sem
            )
            assert sem.ok is False and sem.error == "semantic_unavailable"
            assert sem.search_route == "语义不可用" and sem.evidence_ids == ()
            assert "keyword" in sem.content and reg_sem.resolve_citations(["E1"]) == ([], ["E1"])

            kw = await execute_tool(
                "search_project",
                {"query": "A100 testbed throughput", "mode": "keyword", "top_k": 2},
                scoped,
                reg_kw,
            )
            assert kw.ok is True and kw.search_route == "原文块关键词"
            assert kw.content.startswith("[E1]") and "原文块关键词" in kw.content
            refs, invalid = reg_kw.resolve_citations(kw.evidence_ids)
            assert invalid == [] and refs and all(r["file_hash"] == "hash-m" for r in refs)

            for bad_id in (f_other, f_sib):
                denied = await execute_tool(
                    "search_project", {"query": "A100", "file_ids": [bad_id]}, scoped, reg_bad
                )
                assert denied.ok is False and denied.error == "forbidden_file"
            assert reg_bad.resolve_citations(["E1"]) == ([], ["E1"])
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_search_project_indexed_modes_and_call_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已索引项目：keyword 零向量/重排调用，semantic 纯向量，默认与显式 hybrid 兼容。"""
    env = _setup_tool_env(tmp_path, monkeypatch)
    f_mine, f_other = new_id(), new_id()
    counts = {"embed": 0, "rerank": 0}

    async def count_embed(texts: Sequence[str]) -> list[list[float]]:
        counts["embed"] += 1
        return await _mock_embed(texts)

    async def count_rerank(query: str, docs: Sequence[str], top_n: int) -> list[RerankItem]:
        counts["rerank"] += 1
        return await _mock_rerank(query, docs, top_n)

    async def scenario() -> None:
        try:
            await _seed_indexed_mine(env, f_mine, f_other)
            ctx = replace(
                _build_ctx(env),
                retriever_factory=lambda: PgHybridRetriever(
                    embed_fn=count_embed, rerank_fn=count_rerank, embedding_model_id="mock-embed"
                ),
            )
            cases: tuple[tuple[dict[str, Any], str, int, int | None], ...] = (
                ({"mode": "keyword"}, "关键词检索", 0, 0),
                ({"mode": "semantic"}, "语义检索", 1, 0),
                ({}, "混合检索", 2, None),
                ({"mode": "hybrid"}, "混合检索", 3, None),
            )
            for extra, route, exp_embed, exp_rerank in cases:
                reg = EvidenceRegistry()
                out = await execute_tool(
                    "search_project",
                    {"query": "A100 testbed latency throughput", "top_k": 2, **extra},
                    ctx,
                    reg,
                )
                assert out.ok is True and out.error is None and out.search_route == route
                assert out.content.startswith("[E1]") and route in out.content
                assert counts["embed"] == exp_embed
                assert exp_rerank is None or counts["rerank"] == exp_rerank
                refs, invalid = reg.resolve_citations(out.evidence_ids)
                assert invalid == [] and refs
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_search_project_vector_failure_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """向量 ProviderResponseError：semantic 安全无证据不泄露，hybrid 降级 BM25 不冒充语义。"""
    env = _setup_tool_env(tmp_path, monkeypatch)
    f_mine, f_other = new_id(), new_id()
    secret = "upstream-secret-token-999"

    async def broken_embed(_texts: Sequence[str]) -> list[list[float]]:
        raise ProviderResponseError(secret)

    async def scenario() -> None:
        try:
            await _seed_indexed_mine(env, f_mine, f_other)
            ctx = replace(
                _build_ctx(env),
                retriever_factory=lambda: PgHybridRetriever(
                    embed_fn=broken_embed, rerank_fn=_mock_rerank, embedding_model_id="mock-embed"
                ),
            )
            reg_sem, reg_hy = EvidenceRegistry(), EvidenceRegistry()
            sem = await execute_tool(
                "search_project",
                {"query": "A100 testbed throughput", "mode": "semantic", "top_k": 2},
                ctx,
                reg_sem,
            )
            assert sem.ok is False and sem.error == "semantic_unavailable"
            assert sem.search_route == "语义不可用" and sem.evidence_ids == ()
            assert secret not in sem.content and "keyword" in sem.content
            assert reg_sem.resolve_citations(["E1"]) == ([], ["E1"])

            hy = await execute_tool(
                "search_project",
                {"query": "A100 testbed throughput", "mode": "hybrid", "top_k": 2},
                ctx,
                reg_hy,
            )
            assert hy.ok is True and hy.error is None and hy.search_route == "关键词检索"
            assert hy.content.startswith("[E1]") and "关键词检索" in hy.content
            assert "混合检索" not in hy.content and "语义检索" not in hy.content
            refs, invalid = reg_hy.resolve_citations(hy.evidence_ids)
            assert invalid == [] and refs and refs[0]["file_hash"] == "hash-m"
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_read_file_page_section_filter_and_cross_project_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """read_file 支持默认页码、章节关键词筛选、精确行级定位登记与跨项目拦截。"""
    env = _setup_tool_env(tmp_path, monkeypatch)
    f_mine, f_other = new_id(), new_id()
    _write_blocks(env.derived_dir, f_mine, _make_doc(f_mine, _sample_blocks()))
    _write_blocks(env.derived_dir, f_other, _make_doc(f_other, _sample_blocks()))

    async def run_case() -> None:
        await _seed_pair_files(
            env, f_mine=f_mine, f_other=f_other, mine_name="paper.pdf", mine_hash="hash-paper"
        )
        ctx = _build_ctx(env)
        registry = EvidenceRegistry()

        # 默认无筛选读第 1~2 页，并提示第 3 页余页信息
        default_out = await execute_tool("read_file", {"file_id": f_mine}, ctx, registry)
        assert default_out.ok is True and default_out.evidence_ids == ("E1",)
        assert "FlashAttention tiles" in default_out.content
        assert "A100 GPUs" not in default_out.content and "共 3 页" in default_out.content

        # 不区分大小写章节筛选并登记精确行级定位
        sec_out = await execute_tool(
            "read_file",
            {"file_id": f_mine, "section_query": "experimental testbed"},
            ctx,
            registry,
        )
        assert sec_out.ok is True and sec_out.evidence_ids == ("E2",)
        assert "3.2x throughput" in sec_out.content
        refs, invalid = registry.resolve_citations(["E2"])
        assert invalid == []
        testbed_refs = [r for r in refs if r.get("block_id") == "b_testbed"]
        assert len(testbed_refs) == 1
        assert testbed_refs[0]["line_start"] == 0 and testbed_refs[0]["line_end"] == 1
        assert testbed_refs[0]["file_hash"] == "hash-paper"

        # 跨项目越权拦截
        denied = await execute_tool("read_file", {"file_id": f_other}, ctx, registry)
        assert denied.ok is False and denied.error == "forbidden_file"
        await env.engine.dispose()

    asyncio.run(run_case())


def test_write_note_and_run_python_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """write_note 正常落盘与路径穿越/符号链接/超限拦截；run_python 经统一入口正常执行。"""
    env = _setup_tool_env(tmp_path, monkeypatch)
    ctx = _build_ctx(env)
    registry = EvidenceRegistry()

    async def run_case() -> None:
        # 1) 正常落盘并自动补 .md
        ok_out = await execute_tool(
            "write_note",
            {"filename": "experiment_summary", "content": "# 结论\n吞吐提升 3.2x。"},
            ctx,
            registry,
        )
        assert ok_out.ok is True
        assert "notes/experiment_summary.md" in ok_out.content
        note_path = env.projects_dir / env.project_id / "notes" / "experiment_summary.md"
        assert note_path.read_text(encoding="utf-8") == "# 结论\n吞吐提升 3.2x。"

        # 2) 路径穿越、绝对路径、空名、空字节全部拦截
        for bad_name in ("../escape.md", "sub/a.md", "sub\\a.md", "/etc/passwd", "  ", "a\x00b"):
            bad_out = await execute_tool(
                "write_note",
                {"filename": bad_name, "content": "x"},
                ctx,
                registry,
            )
            assert bad_out.ok is False
            assert bad_out.error == "invalid_path"

        # 3) 符号链接覆盖拦截
        outside = tmp_path / "outside.txt"
        outside.write_text("original", encoding="utf-8")
        symlink_note = env.projects_dir / env.project_id / "notes" / "trap.md"
        symlink_note.symlink_to(outside)
        sym_out = await execute_tool(
            "write_note",
            {"filename": "trap.md", "content": "overwritten"},
            ctx,
            registry,
        )
        assert sym_out.ok is False
        assert sym_out.error == "invalid_path"
        assert outside.read_text(encoding="utf-8") == "original"

        # 4) 超 64 KB 拦截
        big_out = await execute_tool(
            "write_note",
            {"filename": "too_big.md", "content": "x" * (MAX_NOTE_BYTES + 1)},
            ctx,
            registry,
        )
        assert big_out.ok is False
        assert big_out.error == "content_too_large"

        # 5) run_python 统一入口
        py_out = await execute_tool(
            "run_python",
            json.dumps({"code": "print(DATA['a'] + DATA['b'])", "data_json": '{"a": 19, "b": 23}'}),
            ctx,
            registry,
        )
        assert py_out.ok is True
        assert "42" in py_out.content
        await env.engine.dispose()

    asyncio.run(run_case())


# ==================== 3. EvidenceRegistry 序列化与防伪测试 ====================


def test_evidence_registry_roundtrip_and_forged_citation_detection() -> None:
    """EvidenceRegistry 支持 JSON 往返恢复，并能准确识别伪造的 [E99] 编号。"""
    loc1: SourceLocator = {
        "file_id": "f1",
        "parse_revision": 3,
        "file_hash": "sha-f1",
        "page": 4,
        "block_id": "blk-1",
        "line_start": 2,
        "line_end": 5,
        "quote": "Throughput reaches 3.2x on A100.",
    }
    loc2: SourceLocator = {
        "file_id": "f2",
        "parse_revision": 1,
        "file_hash": "sha-f2",
        "page": 2,
        "block_id": "blk-9",
        "line_start": 0,
        "line_end": 0,
        "quote": "SRAM bandwidth dominates IO.",
    }

    reg = EvidenceRegistry()
    e1 = reg.register(
        file_id="f1",
        file_name="a.pdf",
        parse_revision=3,
        source_locators=[loc1],
        section_path=("4 Eval",),
    )
    e2 = reg.register(
        file_id="f2",
        file_name="b.pdf",
        parse_revision=1,
        source_locators=[loc2],
    )
    assert (e1.evidence_id, e2.evidence_id) == ("E1", "E2")

    serialized = json.dumps(reg.to_dict(), ensure_ascii=False)
    restored = EvidenceRegistry.from_dict(json.loads(serialized))
    assert len(restored) == 2
    assert "E1" in restored
    assert "E2" in restored

    # 恢复后再登记从 E3 续号，避免覆盖
    e3 = restored.register(
        file_id="f1",
        file_name="a.pdf",
        parse_revision=3,
        source_locators=[loc1],
    )
    assert e3.evidence_id == "E3"

    refs, invalid = restored.resolve_citations(["E1", "E99", "E2", "E1", "E3", "E99"])
    assert invalid == ["E99"]
    assert len(refs) == 2
    assert refs[0]["file_id"] == "f1"
    assert refs[0]["evidence_ids"] == ["E1", "E3"]
    assert refs[1]["evidence_ids"] == ["E2"]
    assert refs[0]["file_hash"] == "sha-f1"
    assert refs[0]["line_start"] == 2
    assert refs[0]["line_end"] == 5
    assert refs[0]["locatable"] is True
    assert refs[1]["file_id"] == "f2"


# ==================== 4. complete_with_tools 离线 Mock 测试 ====================


class _MockToolServer(ThreadingHTTPServer):
    """按队列顺序返回预设 ChatCompletion JSON 的本地假上游。"""

    daemon_threads = True
    responses: list[dict[str, Any]]
    requests: list[dict[str, Any]]


class _MockToolHandler(BaseHTTPRequestHandler):
    """处理 POST /chat/completions 并记录请求体。"""

    protocol_version = "HTTP/1.1"
    server: _MockToolServer

    def log_message(self, format: str, *args: object) -> None:
        """测试里静默访问日志。"""

    def do_POST(self) -> None:
        """读取请求 JSON 并弹出队列首条预设响应。"""
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.requests.append(json.loads(body.decode("utf-8")))
        payload = self.server.responses.pop(0)
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


@pytest.fixture
def mock_tool_server() -> Iterator[tuple[_MockToolServer, ModelSettings]]:
    """启动本地假 OpenAI 上游，测试结束关闭。"""
    server = _MockToolServer(("127.0.0.1", 0), _MockToolHandler)
    server.responses = []
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    settings = ModelSettings(
        base_url=f"http://{host}:{port}/v1",
        model="mock-agent-model",
        api_key="test-key",
    )
    try:
        yield server, settings
    finally:
        server.shutdown()
        server.server_close()


def test_complete_with_tools_parses_tool_calls_text_and_empty_error(
    mock_tool_server: tuple[_MockToolServer, ModelSettings],
) -> None:
    """complete_with_tools 正确解析工具调用、纯文本回复，并在两者皆空时抛 ProviderResponseError。"""
    server, settings = mock_tool_server
    server.responses = [
        {
            "id": "cmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "mock-agent-model",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "reasoning_content": "先查项目里的文献列表",
                        "tool_calls": [
                            {
                                "id": "call_01",
                                "type": "function",
                                "function": {
                                    "name": "search_project",
                                    "arguments": '{"query": "FlashAttention"}',
                                },
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 12, "total_tokens": 62},
        },
        {
            "id": "cmpl-2",
            "object": "chat.completion",
            "created": 2,
            "model": "mock-agent-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "结论来自 [E1]。"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 80, "completion_tokens": 10, "total_tokens": 90},
        },
        {
            "id": "cmpl-3",
            "object": "chat.completion",
            "created": 3,
            "model": "mock-agent-model",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "   "},
                    "finish_reason": "stop",
                }
            ],
        },
    ]

    first_msgs: list[ToolChatMessage] = [
        {"role": "system", "content": "你是科研助手"},
        {"role": "user", "content": "总结 FlashAttention"},
    ]
    res1 = asyncio.run(
        complete_with_tools(settings, first_msgs, tools=TOOL_DEFINITIONS, tool_choice="auto")
    )
    assert res1.text == ""
    assert res1.reasoning == "先查项目里的文献列表"
    assert res1.tool_calls == (
        ToolCallRequest(
            id="call_01",
            name="search_project",
            arguments='{"query": "FlashAttention"}',
        ),
    )
    assert res1.usage == {"prompt_tokens": 50, "completion_tokens": 12, "total_tokens": 62}
    assert len(server.requests[0]["tools"]) == 5
    assert server.requests[0]["tool_choice"] == "auto"

    second_msgs: list[ToolChatMessage] = [
        *first_msgs,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_01",
                    "type": "function",
                    "function": {
                        "name": "search_project",
                        "arguments": '{"query": "FlashAttention"}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_01",
            "name": "search_project",
            "content": "[E1] paper.pdf｜第 1 页\nFlashAttention tiles inside SRAM.",
        },
    ]
    res2 = asyncio.run(complete_with_tools(settings, second_msgs, tools=TOOL_DEFINITIONS))
    assert res2.text == "结论来自 [E1]。"
    assert res2.tool_calls == ()
    assert server.requests[1]["messages"][-1]["role"] == "tool"
    assert server.requests[1]["messages"][-1]["tool_call_id"] == "call_01"

    with pytest.raises(ProviderResponseError, match="空回复"):
        asyncio.run(complete_with_tools(settings, first_msgs, tools=TOOL_DEFINITIONS))
