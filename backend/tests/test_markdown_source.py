"""Markdown 资料回归。临时 SQLite、离线向量和模拟回答，不访问用户项目与模型。"""

import asyncio
import json
import shutil
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from eval.markdown_grep import rg_search
from fastapi import UploadFile
from sqlalchemy import select
from test_agent_hybrid_qa import CHUNK_ID_RE, USAGE, _offline_retriever, _setup_env, _TestEnv

from quill_agent import main, schemas
from quill_agent.agent import service
from quill_agent.agent.tools import EvidenceRegistry, ToolContext, ToolOutput, execute_tool
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.models import File
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.markdown_source import MAX_BYTES, markdown_sections, parse_markdown
from quill_agent.model_providers.client import Completion
from quill_agent.model_providers.settings import ModelSettings
from quill_agent.parse import load_blocks
from quill_agent.reading_doc import build_reading_doc
from quill_agent.retrieval.protocol import SearchRequest

_SAMPLE = Path(__file__).parent / "fixtures" / "field-notes.md"


def test_markdown_sections_and_locations(tmp_path: Path) -> None:
    """同名小节、围栏内井号、表格、列表、原文切片和稳定段落标识。"""
    parse_markdown(_SAMPLE, tmp_path, "sample", 1)
    doc = load_blocks(tmp_path)
    blocks = doc["blocks"]
    assert doc["engine"] == "markdown"
    assert len(doc["outline"]) == 6
    assert all(b["content_source"] == "markdown" and not b["rects"] for b in blocks)
    assert all(set(b) == set(Block.__annotations__) for b in blocks)
    assert {b["type"] for b in blocks} == {"title", "text", "list", "table"}
    twins = [b for b in blocks if b["text"] == "记录方法"]
    assert len(twins) == 2 and twins[0]["id"] != twins[1]["id"]
    assert twins[1]["section_path"] == ["溪谷晨雾观测笔记", "南坡观测点", "记录方法"]
    reading = build_reading_doc(doc)
    start = reading.markdown.index("青岚标尺")
    (loc,) = reading.index.locate(start, start + 4)
    assert loc["quote"] == "青岚标尺" and loc["block_id"] == blocks[7]["id"]
    assert loc["line_start"] is None and loc["line_end"] is None
    parse_markdown(_SAMPLE, tmp_path, "sample", 2)
    again = load_blocks(tmp_path)
    assert [b["id"] for b in blocks] == [b["id"] for b in again["blocks"]]
    assert all(b["parse_revision"] == 2 for b in again["blocks"])


def test_markdown_bom_setext_and_unclosed_fence() -> None:
    """兼容 UTF-8 BOM 与 CRLF；围栏里的空行和井号不能拆成标题。"""
    data = "标题\r\n===\r\n\r\n~~~py\r\n\r\n# 注释".encode("utf-8-sig")
    assert markdown_sections(data) == [(1, "标题"), (0, "~~~py\n\n# 注释")]


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b" \t\r\n", ErrorCode.MARKDOWN_INVALID),
        (b"hello\x00world", ErrorCode.MARKDOWN_INVALID),
        (b"%PDF-1.4", ErrorCode.MARKDOWN_INVALID),
        (b"\xff\xfe", ErrorCode.MARKDOWN_INVALID),
        (b"a" * (MAX_BYTES + 1), ErrorCode.MARKDOWN_TOO_LARGE),
        (b"x\n\n" * 8193, ErrorCode.MARKDOWN_TOO_LARGE),
    ],
    ids=["empty", "binary", "pdf", "encoding", "bytes", "blocks"],
)
def test_invalid_markdown_never_written(tmp_path: Path, data: bytes, code: ErrorCode) -> None:
    """无效源在落盘前失败，重试同一文件名无需另行清理。"""
    target = tmp_path / "invalid.MD"
    with pytest.raises(ApiError) as err:
        asyncio.run(main._store_upload(target, UploadFile(BytesIO(data), filename=target.name)))
    assert err.value.code is code
    assert not target.exists()


def _isolated(tmp_path: Path, mp: pytest.MonkeyPatch) -> _TestEnv:
    env = _setup_env(tmp_path, mp)
    mp.setattr(main, "SessionFactory", env.session_factory)
    mp.setattr(main, "DERIVED_DIR", env.derived_dir)
    mp.setattr(main, "TRASH_DIR", tmp_path / "trash")
    mp.setattr(main, "_BACKGROUND", set())
    mp.setattr(main, "retriever", _offline_retriever())
    mp.setattr(main, "schedule_purge", lambda _row: None)
    mp.setattr(main, "is_scanned", lambda _path: pytest.fail("Markdown 不应探测 PDF"))
    mp.setattr(main, "run_enrich", lambda _id: pytest.fail("Markdown 不应调 MinerU"))
    return env


async def _drain() -> None:
    while main._BACKGROUND:
        await asyncio.gather(*list(main._BACKGROUND))


async def _upload(env: _TestEnv) -> BlocksDoc:
    data = _SAMPLE.read_bytes()
    async with env.session_factory() as db:
        row = await main.upload_file(
            env.project_id, db, UploadFile(BytesIO(data), filename="观测.MD")
        )
    await _drain()
    async with env.session_factory() as db:
        current = await main.get_file(db, row["id"])
        assert current.status == current.index_status == "ready"
        assert current.content_hash == sha256(data).hexdigest()
        raw = await main.file_raw(current.id, db)
        assert raw.media_type == "text/markdown"
        assert await asyncio.to_thread(Path(raw.path).read_bytes) == data
        return await main.file_blocks(current.id, db)


async def _tools(env: _TestEnv, doc: BlocksDoc) -> None:
    ctx = ToolContext(
        env.project_id,
        env.session_factory,
        env.derived_dir,
        retriever_factory=_offline_retriever,
        only_file_id=doc["file_id"],
    )
    reg = EvidenceRegistry()
    listed = await execute_tool("list_files", {}, ctx, reg)
    assert "段数=" in listed.content and "页" not in listed.content
    args = {"file_id": doc["file_id"], "section_query": "南坡观测点", "contains": "青岚标尺"}
    result = await execute_tool("read_file", args, ctx, reg)
    assert result.ok and "第 8 段" in result.content and "240 米" in result.content
    assert "琥珀标尺" not in result.content and "页" not in result.content
    restored = EvidenceRegistry.from_dict(reg.to_dict())
    refs, invalid = restored.resolve_citations([*result.evidence_ids, "E999"])
    assert invalid == ["E999"] and len(refs) == 1
    assert refs[0]["block_id"] == doc["blocks"][7]["id"]
    assert refs[0]["parse_revision"] == 1 and refs[0]["locatable"]
    wrong = await execute_tool("read_file", {**args, "page_start": 2}, ctx, reg)
    assert not wrong.ok and "没有页码" in wrong.content
    search = await execute_tool("search_project", {"query": "青岚标尺"}, ctx, reg)
    assert search.ok and search.evidence_ids and "青岚标尺" in search.content
    assert "第 1 页" not in search.content


async def _visible(env: _TestEnv, query: str) -> set[str]:
    async with env.session_factory() as db:
        result = await main.retriever.search(db, SearchRequest(env.project_id, query, mode="bm25"))
        return {h.file_id for h in result.hits}


async def _lifecycle(env: _TestEnv, file_id: str) -> None:
    async with env.session_factory() as db:
        with pytest.raises(ApiError) as err:
            await main.move_or_rename_file(file_id, schemas.PatchFile(name="错.pdf"), db)
        assert err.value.code is ErrorCode.FILE_EXTENSION_CHANGED
        await main.move_or_rename_file(file_id, schemas.PatchFile(name="新名.md"), db)
        await main.delete_file(file_id, db)
        with pytest.raises(ApiError):
            await main.file_blocks(file_id, db)
        assert not await _visible(env, "青岚标尺")
        await main.restore_file(file_id, db)
        assert await _visible(env, "青岚标尺") == {file_id}
        indexed = await main.reindex_file(file_id, db)
        assert indexed["index_status"] == "ready"
        raw = await main.file_raw(file_id, db)
        data = "# 新记录\n\nquartzneedle".encode()
        await asyncio.to_thread(Path(raw.path).write_bytes, data)
        queued = await main.reparse_file(file_id, db)
        assert queued["parse_revision"] == 2
    await _drain()
    async with env.session_factory() as db:
        doc = await main.file_blocks(file_id, db)
        assert doc["parse_revision"] == 2
        assert (await db.scalar(select(File.content_hash).where(File.id == file_id))) == sha256(
            data
        ).hexdigest()
        assert not await _visible(env, "青岚标尺")
        assert await _visible(env, "quartzneedle") == {file_id}


def test_markdown_upload_read_cite_delete_restore_reparse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """从原件导入走到精读引用，再删除、撤回、重建索引及重解析替换。"""
    env = _isolated(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            doc = await _upload(env)
            await _tools(env, doc)
            await _lifecycle(env, doc["file_id"])
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_markdown_single_and_project_qa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """离线调用真实问答与引用解析，单篇隔离、项目检索两份 Markdown。"""
    env = _isolated(tmp_path, monkeypatch)

    async def answer(
        _settings: ModelSettings, messages: list[dict[str, str]], **_kwargs: object
    ) -> Completion:
        ids = CHUNK_ID_RE.findall(messages[1]["content"])
        assert ids
        return Completion(
            text=json.dumps(
                {"answer": "记录见原文。", "citations": ids, "evidence_insufficient": False}
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "complete", answer)

    async def scenario() -> None:
        try:
            doc = await _upload(env)
            other = await _upload(env)
            single = await service.run_turn(
                env.session_id, "青岚标尺", file_id=doc["file_id"], scope="file"
            )
            assert {r["file_id"] for r in single.assistant.refs} == {doc["file_id"]}
            assert any(r["block_id"] == doc["blocks"][7]["id"] for r in single.assistant.refs)
            project = await service.run_turn(env.session_id, "青岚标尺", scope="project")
            assert {r["file_id"] for r in project.assistant.refs} == {
                doc["file_id"],
                other["file_id"],
            }
            assert all(r["locatable"] and r["file_hash"] for r in project.assistant.refs)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


def test_invalid_reparse_never_exposes_previous_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """原文在磁盘上被改坏后，旧段落不能以新版本的身份继续展示或检索。"""
    env = _isolated(tmp_path, monkeypatch)

    async def scenario() -> None:
        try:
            doc = await _upload(env)
            fid = doc["file_id"]
            async with env.session_factory() as db:
                raw = await main.file_raw(fid, db)
                await asyncio.to_thread(Path(raw.path).write_bytes, b"binary\0")
                await main.reparse_file(fid, db)
            await _drain()
            async with env.session_factory() as db:
                file = await main.get_file(db, fid)
                assert file.status == file.index_status == "failed"
                with pytest.raises(ApiError) as err:
                    await main.file_blocks(fid, db)
                assert err.value.code == ErrorCode.PARSE_INCOMPLETE
            assert not await _visible(env, "青岚标尺")
            ctx = ToolContext(env.project_id, env.session_factory, env.derived_dir)
            reg = EvidenceRegistry()
            listed = await execute_tool("list_files", {}, ctx, reg)
            assert "南坡观测点" not in listed.content
            read = await execute_tool("read_file", {"file_id": fid}, ctx, reg)
            assert not read.ok and not reg.entries
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _assert_read_snapshot(
    ctx: ToolContext,
    file_id: str,
    tokens: tuple[str, str],
    revision: int,
    *,
    allow_stale: bool = False,
) -> None:
    present, absent = tokens
    reg = EvidenceRegistry()
    args = {"file_id": file_id, "contains": "青岚标尺"}
    out: ToolOutput = await execute_tool("read_file", args, ctx, reg)
    assert absent not in out.content
    if not out.ok:
        assert allow_stale and out.error == "stale_revision"
        assert not out.evidence_ids and not reg.entries
        return
    assert present in out.content
    refs, invalid = reg.resolve_citations(list(out.evidence_ids))
    assert not invalid and refs and all(r["parse_revision"] == revision for r in refs)


async def _run_markdown_snapshot_scenario(env: _TestEnv) -> None:
    try:
        fid = (await _upload(env))["file_id"]
        async with env.session_factory() as db:
            await main.move_or_rename_file(fid, schemas.PatchFile(name="新名.md"), db)
            path = Path((await main.file_raw(fid, db)).path)
        assert path.suffix == ".md"
        ctx = ToolContext(
            env.project_id,
            env.session_factory,
            env.derived_dir,
            retriever_factory=_offline_retriever,
            only_file_id=fid,
        )
        await _assert_read_snapshot(ctx, fid, ("240 米", "384 米"), 1)
        updated = "# 南坡观测点\n\n青岚标尺 384 米\nR17-4\n"
        await asyncio.to_thread(path.write_text, updated, encoding="utf-8")
        hits = await asyncio.to_thread(rg_search, path.parent, "青岚标尺 384 米", [path], 5)
        assert hits == [{"path": path.name, "line": 3, "text": "青岚标尺 384 米"}]
        assert await asyncio.to_thread(rg_search, path.parent, "384 米 R17-4", [path], 5) == []
        await _assert_read_snapshot(ctx, fid, ("240 米", "384 米"), 1, allow_stale=True)
        async with env.session_factory() as db:
            assert (await main.reparse_file(fid, db))["parse_revision"] == 2
        await _drain()
        await _assert_read_snapshot(ctx, fid, ("384 米", "240 米"), 2)
    finally:
        await _drain()
        await env.engine.dispose()


@pytest.mark.skipif(shutil.which("rg") is None, reason="未安装 ripgrep (rg)")
def test_markdown_literal_snapshot_and_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证外部覆写 Markdown 后 rg 即时可见新行，精读在重解析前不串值并在重解析后刷新版号。"""
    asyncio.run(_run_markdown_snapshot_scenario(_isolated(tmp_path, monkeypatch)))
