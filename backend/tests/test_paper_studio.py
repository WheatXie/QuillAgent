"""隔离数据库上的编辑、原件保护、并发写入和按需向量检索。"""

import asyncio
from collections.abc import Sequence
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import httpx
import pymupdf
import pytest
from fastapi import UploadFile
from helpers import block, line
from sqlalchemy import delete, func, select, update
from test_agent_approval_stream import _paper_a_doc, _setup_env, _StreamEnv

from quill_agent import config
from quill_agent.db import engine as db_engine
from quill_agent.db.models import DraftVector, File, PaperHistory, PaperLayer, utcnow
from quill_agent.errors import ApiError
from quill_agent.main import CHUNK_SIZE, _store_upload, app
from quill_agent.model_providers import embeddings, settings
from quill_agent.studio import curves, paper, passages, source
from quill_agent.studio.types import Annotation, Notes


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _StreamEnv:
    """真实迁移和真实路由，但不读用户数据。"""
    env = _setup_env(tmp_path, monkeypatch)
    folder = env.projects_dir / env.project_id
    folder.mkdir(exist_ok=True)
    with pymupdf.open() as pdf:
        for _ in range(2):
            pdf.new_page().insert_text((50, 70), "Original page")
        pdf.save(folder / "flash_attention.pdf")

    async def legacy() -> None:
        async with env.session_factory() as db:
            await db.execute(update(File).where(File.id == env.file_a_id).values(content_hash=""))
            await db.commit()

    asyncio.run(legacy())
    monkeypatch.setattr(config, "DERIVED_DIR", env.derived_dir)
    monkeypatch.setattr(db_engine, "SessionFactory", env.session_factory)
    return env


def _client(env: _StreamEnv) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=f"http://test/api/files/{env.file_a_id}/studio/",
    )


def test_draft_reflows_printed_lines_without_changing_source() -> None:
    """中英软换行连接，跨栏、句末与异页保持边界。"""
    doc = _paper_a_doc("lines")
    original = [
        "We checked 120",
        "local requests.",
        "研究分为两步，先核对每次",
        "检索召回的证据",
        "没有跨列",
        "没有跨页",
    ]
    doc["blocks"] = []
    for i, text in enumerate(original):
        left = 46.0 if i < 4 else 330.0
        y = 120.0 + i * 16
        doc["blocks"].append(
            block(
                id=f"b{i}",
                source_order=i,
                reading_order=i,
                type_source="inferred",
                page=2 if i == 5 else 1,
                text=text,
                lines=[line(y, y + 14, text)],
                bbox=[left, y, left + 253, y + 14],
            )
        )
    draft = source.from_pdf(doc)
    assert [b.text for b in draft.blocks] == [
        "We checked 120 local requests.",
        "研究分为两步，先核对每次检索召回的证据",
        "没有跨列",
        "没有跨页",
    ]
    assert [b["text"] for b in doc["blocks"]] == original
    origin = draft.blocks[0].origin
    assert origin and origin.block_id == "b0"
    assert origin.box == pytest.approx((46 / 612, 120 / 792, 299 / 612, 150 / 792))


def test_rotation_and_scan() -> None:
    """旋转页的原坐标与扫描页占位稿。"""
    doc = _paper_a_doc("draft")
    b = doc["blocks"][0]
    b["bbox"] = [61.2, 158.4, 306, 594]
    for turn, expected in [
        (0, (0.1, 0.2, 0.5, 0.75)),
        (90, (0.2, 0.5, 0.75, 0.9)),
        (180, (0.5, 0.25, 0.9, 0.8)),
        (270, (0.25, 0.1, 0.8, 0.5)),
    ]:
        doc["pages"][0]["rotation"] = turn
        draft = source.from_pdf(doc)
        first, scan = draft.blocks
        assert first.origin and first.origin.box == pytest.approx(expected)
        assert scan.kind == "figure" and scan.origin and scan.origin.box == (0, 0, 1, 1)


async def _delete_document(desk: _StreamEnv, api: httpx.AsyncClient) -> None:
    async with desk.session_factory() as db:
        await db.execute(update(File).where(File.id == desk.file_a_id).values(deleted_at=utcnow()))
        await db.commit()
        assert (await api.post("notes/open")).status_code == 404
        await db.execute(delete(File).where(File.id == desk.file_a_id))
        await db.commit()
        for table in (PaperLayer, PaperHistory):
            assert await db.scalar(select(func.count()).select_from(table)) == 0


def test_layers_persist_and_restore(desk: _StreamEnv) -> None:
    """首开、重新进入、并发写、恢复和永久删除级联。"""
    path = desk.derived_dir / desk.file_a_id / "blocks.json"
    old = path.read_bytes()

    async def check() -> None:
        async with _client(desk) as api:
            opens = await asyncio.gather(api.post("notes/open"), api.post("notes/open"))
            notes = opens[0].json()
            assert notes == opens[1].json()
            assert notes["version"] == 1 and notes["content"]["items"] == []
            draft = (await api.post("draft/open")).json()
            assert draft["source_revision"] == 2
            mark = {
                "id": "first",
                "kind": "note",
                "points": [[0.1, 0.4]],
                "text": "核对图例",
                "page": 1,
            }

            def body(text: str) -> dict[str, object]:
                return {
                    "version": 1,
                    "content": {"kind": "notes", "items": [mark | {"text": text}]},
                }

            a, b = await asyncio.gather(
                api.put("notes", json=body("甲")), api.put("notes", json=body("乙"))
            )
            assert sorted([a.status_code, b.status_code]) == [200, 409]
            saved = (await api.post("notes/open")).json()
            assert saved["version"] == 2 and saved["content"]["items"][0]["text"] in ("甲", "乙")
            assert (await api.post("draft/open")).json() == draft
            assert (await api.get("notes/history/1")).json() == notes["content"]
            restored = (await api.post("notes/restore/1", json={"version": 2})).json()
            assert restored["version"] == 3 and restored["content"] == notes["content"]
            assert [r["version"] for r in (await api.get("notes/history")).json()] == [3, 2, 1]
            assert (await api.post("notes/restore/2", json={"version": 1})).status_code == 409
            assert (await api.get("notes/history/2")).json() == saved["content"]
            await _delete_document(desk, api)
        await desk.engine.dispose()

    asyncio.run(check())
    assert path.read_bytes() == old


def test_invalid_shapes_and_wrong_layers(desk: _StreamEnv) -> None:
    """校验完全在写入前完成。"""

    async def check() -> None:
        async with _client(desk) as api:
            notes = (await api.post("notes/open")).json()
            item = {"id": "a", "kind": "box", "points": [[0.1, 0.2], [0.4, 0.6]], "page": 1}
            for bad in [
                [item, item],
                [item | {"page": 3}],
                [item | {"points": [[-0.2, 0.2], [0.4, 0.6]]}],
                [item | {"kind": "label"}],
                [item | {"text": "a\u0000b"}],
            ]:
                response = await api.put(
                    "notes", json={"version": 1, "content": {"kind": "notes", "items": bad}}
                )
                assert response.status_code in (400, 422)
            draft = (await api.post("draft/open")).json()
            assert (
                await api.put("notes", json={"version": 1, "content": draft["content"]})
            ).status_code == 400
            assert (await api.post("notes/open")).json() == notes
        await desk.engine.dispose()

    asyncio.run(check())


def test_semantic_is_explicit_and_incremental(
    desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只改一段，不因自动保存而访问向量服务，不混入前一稿内容。"""
    calls: list[list[str]] = []
    backend = settings.EmbeddingSettings("http://embedding.invalid", "mock", "offline", 2)
    monkeypatch.setattr(
        settings,
        "load_retrieval_settings",
        lambda: settings.RetrievalSettings(backend, settings.RerankerSettings("", "", "")),
    )

    async def embed(
        _settings: settings.EmbeddingSettings, texts: Sequence[str]
    ) -> list[list[float]]:
        calls.append(list(texts))
        return [[1.0, 0.1] if "显存" in t else [0.1, 1.0] for t in texts]

    monkeypatch.setattr(embeddings, "embed_texts", embed)

    async def check() -> None:
        async with _client(desk) as api:
            draft = await _seed_draft(api)
            params = {"version": 2, "query": "显存"}
            assert (await api.post("draft/search", json=params)).json()["hits"][0][
                "match"
            ] == "literal"
            assert calls == []
            params["mode"] = "semantic"
            first = (await api.post("draft/search", json=params)).json()
            assert (first["embedded"], first["reused"]) == (2, 0)
            assert first["hits"][0]["block_id"] == "a"
            draft["blocks"][0]["text"] = "显存占用降一半"
            await api.put("draft", json={"version": 2, "content": draft})
            assert (await api.post("draft/search", json=params)).status_code == 409
            params["version"] = 3
            after = (await api.post("draft/search", json=params)).json()
            assert (after["embedded"], after["reused"]) == (1, 1)
            assert calls == [["显存", "显存减少", "训练加快"], ["显存", "显存占用降一半"]]
            assert (await api.post("draft/search", json=params)).json()["embedded"] == 0
            assert calls[-1] == ["显存"]
            async with desk.session_factory() as db:
                assert await db.scalar(select(func.count()).select_from(DraftVector)) == 2
        await desk.engine.dispose()

    asyncio.run(check())


async def _seed_draft(api: httpx.AsyncClient) -> dict:
    draft = (await api.post("draft/open")).json()["content"]
    draft["blocks"] = [
        {"id": "a", "text": "显存减少"},
        {"id": "b", "text": "训练加快"},
        {"id": "c", "text": "训练加快"},
    ]
    assert (await api.put("draft", json={"version": 1, "content": draft})).status_code == 200
    return draft


def test_edit_while_embedding(desk: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """慢查询不能阻止改稿，也不能把已删除的段落补回缓存。"""
    backend = settings.EmbeddingSettings("http://embedding.invalid", "mock", "offline", 2)
    monkeypatch.setattr(
        settings,
        "load_retrieval_settings",
        lambda: settings.RetrievalSettings(backend, settings.RerankerSettings("", "", "")),
    )

    async def check() -> None:
        entered, release = asyncio.Event(), asyncio.Event()

        async def embed(
            _settings: settings.EmbeddingSettings, texts: Sequence[str]
        ) -> list[list[float]]:
            entered.set()
            await release.wait()
            return [[1.0, 0.1] for _ in texts]

        monkeypatch.setattr(embeddings, "embed_texts", embed)
        async with _client(desk) as api, asyncio.timeout(7):
            draft = await _seed_draft(api)
            task = asyncio.create_task(
                api.post("draft/search", json={"version": 2, "mode": "semantic", "query": "显存"})
            )
            await entered.wait()
            draft["blocks"].pop(0)
            response = await api.put("draft", json={"version": 2, "content": draft})
            release.set()
            assert response.status_code == 200
            assert (await task).status_code == 409
            async with desk.session_factory() as db:
                assert await db.scalar(select(func.count()).select_from(DraftVector)) == 0
        await desk.engine.dispose()

    asyncio.run(check())


def test_scan_legacy_hash_and_replaced_pdf(desk: _StreamEnv) -> None:
    """旧库缺失指纹时先登记。扫描稿保留图片，替换原件后禁止复用旧坐标。"""

    async def check() -> None:
        async with desk.session_factory() as db:
            await db.execute(
                update(File)
                .where(File.id == desk.file_a_id)
                .values(status="failed", error="无文字层")
            )
            await db.commit()
        async with _client(desk) as api:
            result = (await api.post("draft/open")).json()
            assert len(result["source_hash"]) == 64
            assert [item["kind"] for item in result["content"]["blocks"]] == ["figure", "figure"]
            path = desk.projects_dir / desk.project_id / "flash_attention.pdf"
            await asyncio.to_thread(path.write_bytes, b"replaced")
            assert (await api.post("draft/open")).status_code == 409
            assert (await api.post("notes/open")).status_code == 409
        await desk.engine.dispose()

    asyncio.run(check())


def test_uploaded_bytes_have_an_identity(tmp_path: Path) -> None:
    """上传分片的文件指纹正确，遇到未登记同名文件不覆盖。"""
    data = b"%PDF" + b"0" * CHUNK_SIZE
    path = tmp_path / "article.pdf"

    async def check() -> None:
        actual = await _store_upload(path, UploadFile(BytesIO(data)))
        assert actual == (len(data), sha256(data).hexdigest())
        with pytest.raises(ApiError):
            await _store_upload(path, UploadFile(BytesIO(b"other")))

    asyncio.run(check())
    assert path.read_bytes() == data


def test_annotated_copy_and_images(desk: _StreamEnv) -> None:
    """八种对象连同中文备注交给标准 PDF 阅读器，原文件不增添任何对象。"""
    path = desk.projects_dir / desk.project_id / "flash_attention.pdf"
    before = path.read_bytes()
    marks = []
    for n, kind in enumerate(
        ("note", "label", "box", "ellipse", "arrow", "pen", "highlight", "line")
    ):
        point = [0.25, 0.16 + n * 0.08]
        pair = [point, [0.57, point[1] + 0.05]]
        marks.append(
            {
                "id": str(n),
                "kind": kind,
                "page": 2,
                "points": [point] if n < 2 else pair,
                "text": "论文依据" + str(n),
            }
        )

    async def check() -> bytes:
        async with _client(desk) as api:
            await api.post("notes/open")
            await api.put(
                "notes", json={"version": 1, "content": {"kind": "notes", "items": marks}}
            )
            assert (await api.post("notes/pdf", json={"version": 1})).status_code == 409
            delivery = await api.post("notes/pdf", json={"version": 2})
            assert delivery.headers["content-type"] == "application/pdf"
            image = await api.get("figure?page=1&x=0&y=0&r=0.5&b=0.5&width=240")
            assert image.content.startswith(b"\x89PNG") and pymupdf.Pixmap(image.content).width in (
                240,
                241,
            )
            assert (await api.get("figure?page=3")).status_code == 400
            assert (await api.get("figure?page=1&x=-0.2")).status_code == 422
        await desk.engine.dispose()
        return delivery.content

    output = asyncio.run(check())
    assert path.read_bytes() == before
    with pymupdf.open(stream=output, filetype="pdf") as result:
        page = result[1]
        assert "Original page" in page.get_text()
        assert [a.info["content"] for a in page.annots()] == [m["text"] for m in marks]
        assert result.page_count == 2


def test_standalone_publishing(desk: _StreamEnv) -> None:
    """三个导出入口处理同一版本，中文、标题层级、分页和脚注均来自稿件。"""

    async def check() -> bytes:
        async with _client(desk) as api:
            draft = (await api.post("draft/open")).json()["content"]
            draft["layout"].update(
                header="文献导读", footer="初稿", heading_numbers=True, paper="Letter", size=11.5
            )
            draft["blocks"] = [
                {"id": "a", "kind": "title", "text": "多轮对话"},
                {"id": "b", "kind": "heading", "text": "实验方法"},
                {"id": "c", "kind": "table", "text": "| 指标 | 数值 |\n|---|---|\n| R | 0.84 |"},
                {"id": "d", "kind": "break"},
                {"id": "e", "kind": "heading", "text": "适用范围", "level": 2},
                {"id": "f", "kind": "footnote", "text": "<script>1</script>"},
            ]
            assert (await api.put("draft", json={"content": draft, "version": 1})).is_success
            assert (await api.post("draft/export/pdf", json={"version": 1})).status_code == 409
            html = (await api.post("draft/export/html", json={"version": 2})).text
            md = (await api.post("draft/export/md", json={"version": 2})).text
            assert "<table>" in html and "&lt;script&gt;" in html and "<script>" not in html
            assert "### 1.1 适用范围" in md and "## 1 实验方法" in md and "0.84" in md
            out = await api.post("draft/export/pdf", json={"version": 2})
            assert out.headers["content-type"] == "application/pdf"
        await desk.engine.dispose()
        return out.content

    with pymupdf.open(stream=asyncio.run(check()), filetype="pdf") as pdf:
        assert pdf.page_count == 2 and pdf[0].rect.width == pytest.approx(612, abs=1)
        pages = ["".join(page.get_text().split()) for page in pdf]
        assert all("文献导读" in p and "初稿" in p for p in pages)
        assert "多轮对话" in pages[0] and "0.84" in pages[0] and "适用范围" not in pages[0]
        assert "1.1适用范围" in pages[1]


def test_freehand_pdf_and_curve_anchors(desk: _StreamEnv) -> None:
    """预览与导出使用相同的弧度，文字下的笔画仍是可删除的对象。"""

    arrow = Annotation(
        id="arrow",
        kind="arrow",
        page=1,
        points=[(0.1, 0.2), (0.6, 0.2)],
        stroke_style="hand",
        bend=1 / 12,
    )
    stem, wings = curves.trace(arrow, 600, 800)
    assert stem[18] == (210.0, 185.0) and wings[7] == (360.0, 160.0)
    path = desk.projects_dir / desk.project_id / "flash_attention.pdf"
    items = [arrow] + [
        Annotation(
            id=shape, kind=shape, page=1, points=[(0.1, 0.3), (0.5, 0.6)], stroke_style="hand"
        )
        for shape in ("ellipse", "box")
    ]
    out = paper.annotated_copy(paper.Original(path, ""), Notes(items=items))
    with pymupdf.open(stream=out, filetype="pdf") as pdf:
        page = pdf[0]
        assert [a.type[1] for a in page.annots()] == ["Ink"] * 3
    asyncio.run(desk.engine.dispose())


def test_handwriting_variation() -> None:
    """同一标记每次导出一致，未指定弧度时换笔可改变弯向与椭圆起点。"""
    for kind in ("box", "ellipse", "line", "arrow"):
        shape = kind in ("box", "ellipse")
        item = Annotation(
            id="ink.1",
            kind=kind,
            page=1,
            points=[(0.1, 0.2), (0.6, 0.5 if shape else 0.2)],
            stroke_style="hand",
        )
        second = item.model_copy(update={"id": "ink.3"})
        a = curves.trace(item, 600, 800)
        b = curves.trace(second, 600, 800)
        assert a == curves.trace(Annotation.model_validate_json(item.model_dump_json()), 600, 800)
        assert a != b
        if shape:
            assert a[0][0] != b[0][0]
        elif kind == "arrow":
            assert a[0][18][1] == pytest.approx(176.17348654449)
            assert b[0][18][1] < 160
            for fixed in ({"bend": 0}, {"bend": -0.2}, {"stroke_style": "precise"}):
                assert curves.trace(item.model_copy(update=fixed), 600, 800) == curves.trace(
                    second.model_copy(update=fixed), 600, 800
                )


def test_quote_locations_are_unique_and_multiline(tmp_path: Path) -> None:
    """歧义拒绝，跨行精确匹配在原坐标系中留下两个独立高亮。"""
    path = tmp_path / "sample.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=460, height=700)
        for n, text in enumerate(
            ("Recall reached 84%", "on this test set.", "Recall reached 84% on another set.")
        ):
            page.insert_text((65, 90 + 26 * n), text)
        page.set_rotation(90)
        pdf.save(path)
    data = paper.Original(path, "")
    scope = passages.extract(data, 1)
    with pytest.raises(passages.AmbiguousError):
        passages.locate(scope, "84%")
    with pytest.raises(passages.AmbiguousError):
        passages.locate(scope, "99%", start=1)
    assert passages.locate(scope, "84%", start=3).regions[0][1] > 0.15
    match = passages.locate(scope, "84% on this test set.")
    assert match.text == "84%\non this test set." and len(match.regions) == 2
    assert match.regions[0][0] > match.regions[1][0]
    xt, yt, xb, yb = match.area
    mark = Annotation(
        id="m",
        kind="highlight",
        page=1,
        points=[(xt, yt), (xb, yb)],
        quote=match.text,
        regions=match.regions,
        text="仅当前样本",
        author="agent",
    )
    payload = paper.annotated_copy(data, Notes(items=[mark]))
    with pymupdf.open(stream=payload, filetype="pdf") as result:
        first = result[0]
        note = next(first.annots())
        assert len(note.vertices) == 8 and note.info["content"] == "仅当前样本"
        assert note.vertices[0][0] == pytest.approx(match.regions[0][0] * 460, abs=0.1)


def test_quote_respects_figures_words_and_columns(tmp_path: Path) -> None:
    """不截掉前缀、不串到另一栏；两个字面命中只有一个是完整的数。"""
    path = tmp_path / "columns.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=600, height=700)
        page.insert_text((30, 90), "184% in 2024. 84% in 2025.")
        page.insert_text((30, 112), "Loss -18%, gain 0.84%, N=1,230")
        page.insert_text((30, 134), "subgroup one")
        page.insert_text((335, 134), "two groups")
        pdf.save(path)
    scope = passages.extract(paper.Original(path, ""), 1)
    hit = passages.locate(scope, "84%")
    assert hit.text == "84%" and hit.regions[0][0] > scope.lines[0].glyphs[8][2]
    for value in ("18%", "230", "group", "one two", "2024.84%"):
        with pytest.raises(passages.AmbiguousError):
            passages.locate(scope, value)
    with pytest.raises(passages.AmbiguousError):
        passages.locate(scope, "", 3, 4)
    assert passages.locate(scope, "-18%").text == "-18%"
    assert passages.locate(scope, "1,230").text == "1,230"


@pytest.mark.parametrize("caption", ["检索命中率", "A < 1 & B > 2", "两行\n批注"])
def test_last_label_is_visible_in_export(tmp_path: Path, caption: str) -> None:
    """文字是最终对象时，不能只写入说明而遗漏页面上实际画出的字形。"""
    path = tmp_path / "last.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(path)
    mark = Annotation(id="last", kind="label", page=1, points=[(0.5, 0.5)], text=caption)
    output = paper.annotated_copy(paper.Original(path, ""), Notes(items=[mark]))
    with pymupdf.open(stream=output, filetype="pdf") as doc:
        page = doc[0]
        label = next(page.annots())
        assert label.info["content"] == caption
        assert "".join(label.get_text().split()) == "".join(caption.split())
        # 蓝色文字在红色通道上有明显低值。空白或只有淡色底板不能通过。
        pixels = page.get_pixmap(clip=label.rect, annots=True, alpha=False)
        assert min(pixels.samples[::3]) < 150
