"""线上跨文献混合检索问答测试：全项目检索、单篇隔离、伪造引用拦截、SSE 端点与无索引平滑回退。"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from alembic import command
from alembic.config import Config
from helpers import block, line
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from quill_agent import config as app_config
from quill_agent.agent import service
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.engine import build_engine
from quill_agent.db.models import File as FileRow
from quill_agent.db.models import Message, Project, Session, new_id
from quill_agent.main import app
from quill_agent.model_providers.client import Completion, TokenUsage
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.model_providers.settings import ModelSettings
from quill_agent.retrieval.hybrid import PgHybridRetriever

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"

SETTINGS = ModelSettings(base_url="http://upstream.test/v1", model="mock-llm", api_key="k")
USAGE: TokenUsage = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}
CHUNK_ID_RE = re.compile(r"块编号\s+(\S+?)｜")


@dataclass(slots=True)
class _TestEnv:
    """单测隔离环境：临时 SQLite 引擎、会话工厂、派生目录、项目与默认会话 ID。"""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    derived_dir: Path
    project_id: str
    session_id: str


def _make_doc(file_id: str, blocks: list[Block], *, parse_revision: int) -> BlocksDoc:
    """构造最小合法 BlocksDoc，带页面元信息与行框以生成精确 SourceLocator。"""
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
        "elapsed_ms": 10,
    }


def _mock_embed_vector(text: str) -> list[float]:
    """确定性离线向量：按主题关键词映射到 4 维单位特征空间。"""
    low = text.lower()
    return [
        1.0 if ("attention" in low or "多头" in low or "注意力" in low) else 0.1,
        1.0 if ("sram" in low or "tiling" in low or "显存" in low) else 0.1,
        1.0 if ("parallel" in low or "heads" in low or "transformer" in low) else 0.1,
        0.5,
    ]


async def _mock_embed(texts: Sequence[str]) -> list[list[float]]:
    """离线 mock Embedding 函数。"""
    return [_mock_embed_vector(text) for text in texts]


async def _mock_rerank(
    _query: str,
    docs: Sequence[str],
    top_n: int,
) -> list[RerankItem]:
    """离线 mock Reranker：保持原序并给出递减正分。"""
    limit = min(len(docs), top_n)
    return [RerankItem(index=idx, score=1.0 - idx * 0.05) for idx in range(limit)]


def _offline_retriever() -> PgHybridRetriever:
    """构造不连外网的离线混合检索器。"""
    return PgHybridRetriever(
        embed_fn=_mock_embed,
        rerank_fn=_mock_rerank,
        embedding_model_id="mock-embed-v1",
    )


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _TestEnv:
    """初始化经 Alembic 迁移的隔离 SQLite 库，并接管 service 的数据库与配置入口。"""
    db_file = tmp_path / "hybrid_qa.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setattr(app_config, "DATABASE_URL", db_url)

    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(alembic_cfg, "head")

    derived_dir = tmp_path / "derived"
    derived_dir.mkdir(parents=True, exist_ok=True)

    engine = build_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    monkeypatch.setattr(service, "SessionFactory", factory)
    monkeypatch.setattr(service, "DERIVED_DIR", derived_dir)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "_build_retriever", _offline_retriever)

    project_id = new_id()
    session_id = new_id()

    async def seed() -> None:
        async with factory() as db:
            db.add(Project(id=project_id, name="RAG 研究", path=str(tmp_path / project_id)))
            db.add(Session(id=session_id, project_id=project_id, title="新会话"))
            await db.commit()

    asyncio.run(seed())
    return _TestEnv(
        engine=engine,
        session_factory=factory,
        derived_dir=derived_dir,
        project_id=project_id,
        session_id=session_id,
    )


async def _seed_two_indexed_papers(env: _TestEnv) -> tuple[str, str]:
    """向测试项目写入并索引 2 篇带精确行框的文献，返回 (file_id_1, file_id_2)。"""
    f1 = new_id()
    f2 = new_id()
    doc1 = _make_doc(
        f1,
        [
            block(
                id="blk_attn_heads",
                page=1,
                type="text",
                text="We employ h = 8 parallel attention layers.\nEach attention head uses dk = 64.",
                lines=[
                    line(100, 114, "We employ h = 8 parallel attention layers."),
                    line(118, 132, "Each attention head uses dk = 64."),
                ],
                section_path=["3. Model Architecture", "3.2 Multi-Head Attention"],
                parse_revision=2,
            )
        ],
        parse_revision=2,
    )
    doc2 = _make_doc(
        f2,
        [
            block(
                id="blk_flash_sram",
                page=2,
                type="text",
                text=(
                    "FlashAttention uses SRAM tiling for IO-aware attention.\n"
                    "This avoids materializing the quadratic attention matrix in HBM."
                ),
                lines=[
                    line(200, 214, "FlashAttention uses SRAM tiling for IO-aware attention."),
                    line(
                        218,
                        232,
                        "This avoids materializing the quadratic attention matrix in HBM.",
                    ),
                ],
                section_path=["2. Method", "2.1 Tiling"],
                parse_revision=3,
            )
        ],
        parse_revision=3,
    )
    retriever = _offline_retriever()
    async with env.session_factory() as db:
        db.add(
            FileRow(
                id=f1,
                project_id=env.project_id,
                name="transformer.pdf",
                content_hash="hash_f1",
                status="ready",
                parse_revision=2,
                index_status="ready",
            )
        )
        db.add(
            FileRow(
                id=f2,
                project_id=env.project_id,
                name="flash_attn.pdf",
                content_hash="hash_f2",
                status="ready",
                parse_revision=3,
                index_status="ready",
            )
        )
        await db.commit()
        await retriever.index_document(
            db,
            project_id=env.project_id,
            file_id=f1,
            blocks_doc=doc1,
            file_hash="hash_f1",
            doc_title="Attention Is All You Need",
        )
        await retriever.index_document(
            db,
            project_id=env.project_id,
            file_id=f2,
            blocks_doc=doc2,
            file_hash="hash_f2",
            doc_title="FlashAttention",
        )
    return f1, f2


def _parse_sse_events(raw_chunks: Sequence[bytes]) -> list[dict[str, Any]]:
    """解析 SSE 字节分片中的 data JSON 事件列表。"""
    text = b"".join(raw_chunks).decode("utf-8")
    events: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        if raw_line.startswith("data:"):
            item = raw_line[5:].strip()
            if item:
                events.append(json.loads(item))
    return events


def _assert_ref_matches(ref: dict[str, Any], expected: dict[str, Any]) -> None:
    """核验一条落库的精确行级引用字段。"""
    assert ref["kind"] == "evidence"
    assert ref["parse_revision"] == expected["parse_revision"]
    assert ref["file_hash"] == expected["file_hash"]
    assert ref["block_id"] == expected["block_id"]
    assert ref["page"] == expected["page"]
    assert (ref["line_start"], ref["line_end"]) == (0, 1)
    assert str(expected["snippet_substr"]) in ref["snippet"]
    assert ref["locatable"] is True


async def _post_sse(path: str, payload: dict[str, object]) -> tuple[int, list[dict[str, Any]]]:
    """经由 FastAPI ASGI 应用发起 POST 请求并解析 SSE data 事件流。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sent_body = False
    finished = asyncio.Event()
    status = 0
    raw_chunks: list[bytes] = []

    async def receive() -> dict[str, object]:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        await finished.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, object]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = int(cast(int, message["status"]))
        elif message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            if isinstance(chunk, bytes) and chunk:
                raw_chunks.append(chunk)
            if not message.get("more_body", False):
                finished.set()

    scope: dict[str, object] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    await app(scope, receive, send)
    return status, _parse_sse_events(raw_chunks)


def test_project_scope_cross_paper_qa_persists_exact_line_refs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """跨文献问答（scope='project'）：同时命中两篇论文并落库精确行级 SourceLocator 引用。"""
    env = _setup_env(tmp_path, monkeypatch)
    captured_prompts: list[str] = []

    async def fake_complete(
        _settings: ModelSettings,
        messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        user_prompt = messages[1]["content"]
        captured_prompts.append(user_prompt)
        chunk_ids = CHUNK_ID_RE.findall(user_prompt)
        return Completion(
            text=json.dumps(
                {
                    "answer": "Transformer 使用 8 个并行注意力头，FlashAttention 用 SRAM tiling 减少 HBM 读写。",
                    "citations": chunk_ids,
                    "evidence_insufficient": False,
                },
                ensure_ascii=False,
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "complete", fake_complete)

    async def scenario() -> None:
        try:
            f1, f2 = await _seed_two_indexed_papers(env)
            turn = await service.run_turn(
                env.session_id,
                "对比两篇论文的 attention heads 与 SRAM tiling 显存优化",
                scope="project",
            )
            assert turn.user.refs == []
            assert "FlashAttention" in turn.assistant.content

            assert captured_prompts
            assert "文献 transformer.pdf" in captured_prompts[0]
            assert "文献 flash_attn.pdf" in captured_prompts[0]

            async with env.session_factory() as db:
                rows = list(
                    (
                        await db.scalars(
                            select(Message)
                            .where(Message.session_id == env.session_id)
                            .order_by(Message.created_at, Message.id)
                        )
                    ).all()
                )
            assert len(rows) == 2
            assert rows[0].model_id is None and rows[1].model_id == SETTINGS.model
            by_file = {ref["file_id"]: ref for ref in rows[1].refs}
            assert set(by_file) == {f1, f2}
            _assert_ref_matches(
                by_file[f1],
                {
                    "parse_revision": 2,
                    "file_hash": "hash_f1",
                    "block_id": "blk_attn_heads",
                    "page": 1,
                    "snippet_substr": "parallel attention layers",
                },
            )
            _assert_ref_matches(
                by_file[f2],
                {
                    "parse_revision": 3,
                    "file_hash": "hash_f2",
                    "block_id": "blk_flash_sram",
                    "page": 2,
                    "snippet_substr": "SRAM tiling",
                },
            )
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_file_scope_hybrid_qa_isolates_single_paper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单篇混合检索（file_id=f1, scope='file'）：严格隔离在 f1，绝不串入同项目 f2 的块。"""
    env = _setup_env(tmp_path, monkeypatch)
    captured_prompts: list[str] = []

    async def fake_complete(
        _settings: ModelSettings,
        messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        user_prompt = messages[1]["content"]
        captured_prompts.append(user_prompt)
        chunk_ids = CHUNK_ID_RE.findall(user_prompt)
        return Completion(
            text=json.dumps(
                {
                    "answer": "该论文使用 8 个并行注意力头。",
                    "citations": chunk_ids,
                    "evidence_insufficient": False,
                },
                ensure_ascii=False,
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "complete", fake_complete)

    async def scenario() -> None:
        try:
            f1, f2 = await _seed_two_indexed_papers(env)
            turn = await service.run_turn(
                env.session_id,
                "attention SRAM tiling",
                file_id=f1,
                scope="file",
            )
            assert captured_prompts
            candidates_part = captured_prompts[0].split("问题：", 1)[0]
            assert "文献 transformer.pdf" in candidates_part
            assert "flash_attn.pdf" not in candidates_part
            assert "SRAM tiling" not in candidates_part

            assert turn.user.refs == [{"kind": "file", "file_id": f1}]
            assert turn.assistant.refs
            assert all(ref["file_id"] == f1 for ref in turn.assistant.refs)
            assert all(ref["file_id"] != f2 for ref in turn.assistant.refs)
            assert turn.assistant.refs[0]["line_start"] == 0
            assert turn.assistant.refs[0]["line_end"] == 1
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_hybrid_qa_intercepts_fabricated_citations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """伪造引用拦截：模型返回不在召回集合里的编号时确定性拦截为 UNVERIFIED_REPLY。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def fake_complete(
        _settings: ModelSettings,
        _messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        return Completion(
            text=json.dumps(
                {
                    "answer": "模型声称使用了 128 个注意力头。",
                    "citations": ["fake_chunk_999", "unrecalled_id"],
                    "evidence_insufficient": False,
                },
                ensure_ascii=False,
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "complete", fake_complete)

    async def scenario() -> None:
        try:
            await _seed_two_indexed_papers(env)
            turn = await service.run_turn(
                env.session_id,
                "attention heads",
                scope="project",
            )
            assert turn.assistant.content == service.UNVERIFIED_REPLY
            assert len(turn.assistant.refs) == 2
            assert all(ref["locatable"] is False for ref in turn.assistant.refs)
            assert [ref["block_id"] for ref in turn.assistant.refs] == [
                "fake_chunk_999",
                "unrecalled_id",
            ]
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_stream_endpoint_project_scope_returns_done_with_line_locators(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流式 SSE 接口传入 scope='project' 返回 text + done，且 message.refs 含精确行号。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def fake_complete(
        _settings: ModelSettings,
        messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        chunk_ids = CHUNK_ID_RE.findall(messages[1]["content"])
        return Completion(
            text=json.dumps(
                {
                    "answer": "两篇论文分别提出了多头注意力与 SRAM 分块注意力。",
                    "citations": chunk_ids,
                    "evidence_insufficient": False,
                },
                ensure_ascii=False,
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "complete", fake_complete)

    async def scenario() -> None:
        try:
            f1, f2 = await _seed_two_indexed_papers(env)
            status, events = await _post_sse(
                f"/api/sessions/{env.session_id}/turns/stream",
                {"content": "对比 attention heads 与 SRAM tiling", "scope": "project"},
            )
            assert status == 200
            assert [event["type"] for event in events] == ["text", "done"]
            done = events[-1]
            assert done["assistant"]["model_id"] == SETTINGS.model
            refs = done["assistant"]["refs"]
            assert {ref["file_id"] for ref in refs} == {f1, f2}
            for ref in refs:
                assert ref["locatable"] is True
                assert isinstance(ref["line_start"], int)
                assert isinstance(ref["line_end"], int)
                assert ref["line_start"] <= ref["line_end"]
                assert ref["file_hash"] in {"hash_f1", "hash_f2"}
                assert ref["snippet"]
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_project_scope_without_index_or_blocks_returns_no_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """项目下无任何已建索引文件且无 blocks.json 时，返回 NO_EVIDENCE_REPLY 且不调模型。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def boom(
        _settings: ModelSettings,
        _messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        raise AssertionError("无证据时不该调用生成模型")

    monkeypatch.setattr(service, "complete", boom)

    async def scenario() -> None:
        try:
            async with env.session_factory() as db:
                db.add(
                    FileRow(
                        id=new_id(),
                        project_id=env.project_id,
                        name="unparsed.pdf",
                        status="pending",
                    )
                )
                await db.commit()

            status, events = await _post_sse(
                f"/api/sessions/{env.session_id}/turns/stream",
                {"content": "论文的核心结论是什么？", "scope": "project"},
            )
            assert status == 200
            assert [event["type"] for event in events] == ["text", "done"]
            assert events[0]["delta"] == service.NO_EVIDENCE_REPLY
            assert "model_id" not in events[-1]["assistant"]
            assert events[-1]["assistant"]["content"] == service.NO_EVIDENCE_REPLY
            assert events[-1]["assistant"]["refs"] == []
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_single_file_without_chunks_falls_back_to_blocks_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单篇文件尚无 chunks 索引但磁盘有 blocks.json 时，无缝回退到单篇关键词检索。"""
    env = _setup_env(tmp_path, monkeypatch)

    async def fake_complete(
        _settings: ModelSettings,
        _messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        return Completion(
            text=json.dumps(
                {
                    "answer": "使用了 8 个并行注意力头。",
                    "citations": ["blk_legacy"],
                    "evidence_insufficient": False,
                },
                ensure_ascii=False,
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "complete", fake_complete)

    async def scenario() -> None:
        try:
            fid = new_id()
            doc = _make_doc(
                fid,
                [
                    block(
                        id="blk_legacy",
                        page=1,
                        text="We employ h = 8 parallel attention heads.",
                        parse_revision=4,
                    )
                ],
                parse_revision=4,
            )
            out_dir = env.derived_dir / fid
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "blocks.json").write_text(
                json.dumps(doc, ensure_ascii=False),
                encoding="utf-8",
            )
            async with env.session_factory() as db:
                db.add(
                    FileRow(
                        id=fid,
                        project_id=env.project_id,
                        name="legacy.pdf",
                        status="ready",
                        parse_revision=4,
                        index_status="pending",
                    )
                )
                await db.commit()

            status, events = await _post_sse(
                f"/api/sessions/{env.session_id}/turns/stream",
                {"content": "attention heads", "file_id": fid, "scope": "file"},
            )
            assert status == 200
            assert [event["type"] for event in events] == ["text", "done"]
            refs = events[-1]["assistant"]["refs"]
            assert len(refs) == 1
            assert refs[0]["file_id"] == fid
            assert refs[0]["block_id"] == "blk_legacy"
            assert refs[0]["parse_revision"] == 4
            assert refs[0]["locatable"] is True
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())
