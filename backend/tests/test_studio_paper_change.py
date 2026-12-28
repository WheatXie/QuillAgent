"""临时 SQLite 和真实 PDF 上核对旧窗口、来源归属与副本恢复。"""

import asyncio
import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import httpx
import pymupdf
import pytest
from fastapi import UploadFile
from test_agent_hybrid_qa import _offline_retriever, _setup_env, _TestEnv
from test_markdown_source import _drain

from quill_agent import config, main
from quill_agent.db import engine as db_engine
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.studio import store
from quill_agent.studio.types import Snapshot


def _pdf(name: str, width: int) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page(width=width, height=800)
        page.insert_textbox(
            (36, 36, width - 12, 600),
            name + " A measured result from repeated local observations. The sample size was 128.",
        )
        return doc.tobytes()


async def _reparse(env: _TestEnv, file_id: str, data: bytes) -> None:
    async with env.session_factory() as db:
        path = Path((await main.file_raw(file_id, db)).path)
        await asyncio.to_thread(path.write_bytes, data)
        # 仅清测试缓存，走真实全量重解析，产生新的块 ID 与解析版本。
        await asyncio.to_thread((env.derived_dir / file_id / "blocks.json").unlink)
        await main.reparse_file(file_id, db)
    await _drain()


async def _edit(api: httpx.AsyncClient, kind: str) -> Snapshot:
    content = (await api.post(kind + "/open")).json()["content"]
    if kind == "draft":
        content["blocks"][0]["text"] = "Editor retained this sentence."
    else:
        content["items"] = [
            {"id": "a", "kind": "box", "page": 1, "points": [[0.1, 0.2], [0.3, 0.4]]}
        ]
    result = await api.put(kind, json={"version": 1, "content": content})
    return Snapshot.model_validate_json(result.content)


async def _same_source(api: httpx.AsyncClient, saved: Snapshot) -> Snapshot:
    kind = saved.content.kind
    opened = await api.post(kind + "/open")
    assert Snapshot.model_validate_json(opened.content) == saved
    initial = await api.post(kind + "/restore/1", json={"version": 2})
    assert initial.json()["version"] == 3
    edited = await api.put(kind, json={"version": 3, "content": saved.content.model_dump()})
    current = Snapshot.model_validate_json(edited.content)
    assert current.version == 4 and current.content == saved.content
    assert current.source_revision == 1 and current.source_hash == saved.source_hash
    if kind == "draft":
        text = await api.post("draft/export/md", json={"version": 4})
        assert "Editor retained" in text.text
    else:
        output = await api.post("notes/pdf", json={"version": 4})
        with pymupdf.open(stream=output.content, filetype="pdf") as pdf:
            page = pdf[0]
            (box,) = page.annots()
            # 600×800 原页上，批注框的中心仍在 (0.2, 0.3)。
            x, y, r, b = box.rect
            assert ((x + r) / 2, (y + b) / 2) == pytest.approx((120, 240))
    return current


async def _changed_source(api: httpx.AsyncClient, saved: Snapshot) -> None:
    kind = saved.content.kind
    previous = saved.content.model_dump(mode="json")
    old = {"version": saved.version}
    export = "notes/pdf" if kind == "notes" else "draft/export/md"
    for response in (
        await api.post(kind + "/open"),
        await api.get(kind + "/history"),
        await api.get(kind + "/history/1"),
        await api.post(export, json=old),
        await api.put(kind, json=old | {"content": previous}),
        await api.post(kind + "/restore/1", json=old),
    ):
        assert response.status_code == 409 and response.json()["code"] == ErrorCode.LAYER_CHANGED
    copy = await api.get(kind + "/archive")
    assert copy.headers["cache-control"] == "no-store"
    assert Snapshot.model_validate_json(copy.content) == saved
    if kind == "draft":
        text = await api.get("draft/archive.md")
        assert text.status_code == 200 and text.headers["cache-control"] == "no-store"
        assert "Editor retained" in text.text and saved.source_hash in text.text
        assert "Replacement" not in text.text


async def _scenario(env: _TestEnv) -> None:
    original = _pdf("Original", 600)
    async with env.session_factory() as db:
        file = await main.upload_file(
            env.project_id, db, UploadFile(BytesIO(original), filename="article.pdf")
        )
    await _drain()
    file_id = file["id"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url=f"http://test/api/files/{file_id}/studio/",
    ) as api:
        drafts = [await _edit(api, kind) for kind in ("draft", "notes")]
        await _reparse(env, file_id, original)
        saved = [await _same_source(api, layer) for layer in drafts]
        await _reparse(env, file_id, _pdf("Replacement", 350))
        async with env.session_factory() as db:
            doc = await main.file_blocks(file_id, db)
            assert doc["parse_revision"] == 3 and doc["pages"][0]["width"] == 350
        for layer in saved:
            await _changed_source(api, layer)
        await _reparse(env, file_id, original)
        for layer in saved:
            response = await api.post(layer.content.kind + "/open")
            assert Snapshot.model_validate_json(response.content) == layer
            versions = await api.get(layer.content.kind + "/history")
            assert [entry["version"] for entry in versions.json()] == [4, 3, 2, 1]


def test_reparse_keeps_layers_bound_to_pdf_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """换版不换原件时可写，换原件后旧窗口不能改写历史，放回原件可恢复。"""
    env = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(main, "SessionFactory", env.session_factory)
    monkeypatch.setattr(db_engine, "SessionFactory", env.session_factory)
    monkeypatch.setattr(main, "DERIVED_DIR", env.derived_dir)
    monkeypatch.setattr(config, "DERIVED_DIR", env.derived_dir)
    monkeypatch.setattr(main, "retriever", _offline_retriever())
    monkeypatch.setattr(main, "_BACKGROUND", set())
    monkeypatch.setattr(main.mineru, "health", Mock(side_effect=OSError()))
    try:
        asyncio.run(_scenario(env))
    finally:
        asyncio.run(env.engine.dispose())


def test_write_check_reuses_only_unchanged_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同样大小和修改时间的不同原件也不能借用前一次校验。"""
    path = tmp_path / "large.pdf"
    data = b"0" * (8 * 1024 * 1024)
    path.write_bytes(data)
    original = path.stat()
    digest = sha256(data).hexdigest()
    read = Mock(wraps=store.verified_hash)
    monkeypatch.setattr(store, "verified_hash", read)
    for _ in range(20):
        store._check_original(path, digest)
    read.assert_called_once()
    other = tmp_path / "other.pdf"
    other.write_bytes(b"1" + data[1:])
    os.utime(other, ns=(original.st_atime_ns, original.st_mtime_ns))
    other.replace(path)
    with pytest.raises(ApiError) as exc:
        store._check_original(path, digest)
    assert exc.value.code is ErrorCode.LAYER_CHANGED and read.call_count == 2
