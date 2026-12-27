"""真实上传、解析、SQLite 检索及问答验证；模型、向量、重排与 MinerU 不访问外部服务。"""

import asyncio
import json
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from fastapi import UploadFile
from test_agent_hybrid_qa import CHUNK_ID_RE, USAGE, _TestEnv
from test_markdown_source import _drain, _isolated, _upload

from quill_agent import main
from quill_agent.agent import service
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import Completion
from quill_agent.model_providers.settings import ModelSettings


def _capture(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """只替代最终生成，记录检索后实际发送给模型的上下文。"""
    prompts: list[str] = []

    async def answer(
        _settings: ModelSettings, messages: list[dict[str, str]], **_kwargs: object
    ) -> Completion:
        prompt = messages[1]["content"]
        prompts.append(prompt)
        ids = CHUNK_ID_RE.findall(prompt)
        assert ids
        return Completion(
            text=json.dumps(
                {
                    "answer": "核对结果 [E1]。",
                    "citations": ids,
                    "evidence_insufficient": False,
                }
            ),
            usage=USAGE,
        )

    monkeypatch.setattr(service, "complete", answer)
    return prompts


async def _drop_index(env: _TestEnv, fid: str) -> None:
    async with env.session_factory() as db:
        assert await main.retriever.delete_document(db, file_id=fid) > 0
        row = await main.get_file(db, fid)
        row.index_status = "failed"
        await db.commit()


async def _reject_snapshot(env: _TestEnv, fid: str) -> None:
    with pytest.raises(ApiError) as preflight:
        await service.prepare_stream(env.session_id, fid, scope="file")
    assert preflight.value.code == ErrorCode.PARSE_INCOMPLETE
    with pytest.raises(ApiError) as turn:
        await service.run_turn(env.session_id, "青岚标尺", file_id=fid)
    assert turn.value.code == ErrorCode.PARSE_INCOMPLETE
    result = await service.run_turn(env.session_id, "青岚标尺", scope="project")
    assert result.assistant.content == service.NO_EVIDENCE_REPLY and not result.assistant.refs


def test_unindexed_markdown_rejects_mismatched_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本地关键词回退可引用明确原文；身份、块版本、文档版本及就绪状态逐一失效。"""
    env = _isolated(tmp_path, monkeypatch)
    prompts = _capture(monkeypatch)

    async def scenario() -> None:
        try:
            doc = await _upload(env)
            fid = doc["file_id"]
            await _drop_index(env, fid)
            await service.prepare_stream(env.session_id, fid, scope="file")
            answer = await service.run_turn(env.session_id, "青岚标尺", file_id=fid)
            ref = answer.assistant.refs[0]
            assert ref["file_id"] == fid and ref["parse_revision"] == 1
            assert ref["block_id"] == doc["blocks"][7]["id"] and ref["evidence_ids"] == ["E1"]
            assert "240 米" in ref["snippet"] and "第 8 段" in prompts[0] and "页" not in prompts[0]
            path = env.derived_dir / fid / "blocks.json"
            original = await asyncio.to_thread(path.read_bytes)
            for patch in (
                {"file_id": "other"},
                {"parse_revision": 2},
                {"blocks": [dict(doc["blocks"][7], parse_revision=2)]},
            ):
                await asyncio.to_thread(path.write_text, json.dumps(dict(doc) | patch))
                await _reject_snapshot(env, fid)
            await asyncio.to_thread(path.write_bytes, original)
            async with env.session_factory() as db:
                row = await main.get_file(db, fid)
                row.status = "failed"
                await db.commit()
            await _reject_snapshot(env, fid)
            assert len(prompts) == 1
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


async def _pdf(env: _TestEnv, monkeypatch: pytest.MonkeyPatch) -> str:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 60), "The visibility gain is 150 meters.")
        data = pdf.tobytes()
    monkeypatch.setattr(main, "is_scanned", lambda _path: False)

    async def offline(file_id: str) -> None:
        await main._finish_parse(file_id, 1, enrich=True, detail="离线保留快速解析正文")

    monkeypatch.setattr(main, "run_enrich", offline)
    async with env.session_factory() as db:
        row = await main.upload_file(
            env.project_id, db, UploadFile(BytesIO(data), filename="field.pdf")
        )
    await _drain()
    return row["id"]


def test_mixed_project_uses_real_pages_and_paragraphs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一项目实际生成两个格式，分别走全索引、部分索引、无索引的三条路径。"""
    env = _isolated(tmp_path, monkeypatch)
    prompts = _capture(monkeypatch)

    async def scenario() -> None:
        try:
            doc = await _upload(env)
            md = doc["file_id"]
            pdf = await _pdf(env, monkeypatch)
            for remove in (None, md, pdf):
                if remove:
                    await _drop_index(env, remove)
                answer = await service.run_turn(
                    env.session_id, "青岚标尺 visibility gain", scope="project"
                )
                assert {r["file_id"] for r in answer.assistant.refs} == {md, pdf}
                heads = [s for s in prompts[-1].splitlines() if s.startswith("[E")]
                md_heads = [s for s in heads if "观测.MD" in s]
                assert md_heads and all("段" in s and "页" not in s for s in md_heads)
                assert any("文献 field.pdf｜第 1 页" in s for s in heads)
                assert "240 米" in prompts[-1] and "150 meters" in prompts[-1]
            assert len(prompts) == 3
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())
