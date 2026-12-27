"""手绘墨迹的笔压、配色和可编辑 PDF 注释。"""

import asyncio
from pathlib import Path

import pymupdf
import pytest
from pydantic import TypeAdapter, ValidationError
from test_agent_approval_stream import _StreamEnv
from test_paper_studio import _client
from test_paper_studio import desk as paper_desk
from test_studio_assistant import _mock, _tool

from quill_agent.studio import operations as op
from quill_agent.studio import paper
from quill_agent.studio.types import Annotation, Ink, Notes

studio = paper_desk


def test_pressure_samples() -> None:
    """压感与轨迹等长，省略压力的旧笔迹可继续打开。"""
    pen = Annotation(id="p", kind="pen", page=1, points=[(0.1, 0.3), (0.3, 0.4)])
    assert pen.pressures is None
    raw = pen.model_dump()
    for values in ([0.1], [0.3, 2], [-0.1, 0.3], [0.2, float("nan")]):
        with pytest.raises(ValidationError):
            Annotation.model_validate({**raw, "pressures": values})
    with pytest.raises(ValidationError):
        Annotation.model_validate({**raw, "kind": "line", "pressures": [0, 1]})


def test_illustration_ink(tmp_path: Path) -> None:
    """两种插画色写入可编辑、逐笔独立的 Ink，中心线仍经过同一组采样点。"""
    path = tmp_path / "sample.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=600, height=800)
        pdf.save(path)
    notes = Notes(
        items=[
            Annotation(
                id=tone,
                kind="pen",
                page=1,
                points=[(0.1, 0.3), (0.2, 0.6), (0.3, 0.4)],
                pressures=[0.2, 0.8, 0.3],
                stroke_style="hand",
                ink=tone,
            )
            for tone in ("midnight", "coral")
        ]
    )
    assert Notes.model_validate_json(notes.model_dump_json()) == notes
    payload = paper.annotated_copy(paper.Original(path, ""), notes)
    with pymupdf.open(stream=payload, filetype="pdf") as result:
        page = result[0]
        for annot, hex_color in zip(page.annots(), ("152747", "ff91a5"), strict=True):
            assert annot.type[1] == "Ink"
            assert annot.vertices == [[(60, 240), (120, 480), (180, 320)]]
            assert annot.colors["stroke"] == pytest.approx(
                [n / 255 for n in bytes.fromhex(hex_color)]
            )


def test_rgb_protocol() -> None:
    """只接受原八色或六位 RGB，对批注、画稿和模型单笔使用同一限制。"""
    adapter = TypeAdapter(Ink)
    presets = ("azure", "jade", "iris", "ochre", "rose", "sea", "midnight", "coral")
    for tone in (*presets, "#00FfaA", "#ffffff", "#000000"):
        assert adapter.validate_python(tone) == tone
    curve = {"path": [0, 0, 5, 6, 7, 9, 40, 90]}
    for invalid in (
        "red",
        "Azure",
        "fff",
        "#fff",
        "#12345678",
        "#12345g",
        " #abcdef",
        "#abcdef\n",
        "rgb(0,0,0)",
        "var(--ink)",
        "url(#123456)",
        "<svg/>",
        "#abcdef;opacity:0",
        "#１２３４５６",
        b"#abcdef",
        123456,
    ):
        with pytest.raises(ValidationError):
            adapter.validate_python(invalid)
        with pytest.raises(ValidationError):
            op.PenCurve.model_validate({**curve, "ink": invalid})


def test_mixed_rgb_preview_storage_and_pdf(
    studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实预览、采纳、临时库重开和导出保持每笔的大小写与 RGB 通道。"""
    tones = ["#aA0F73", "#01f8Be", "#F4cd00"]
    _mock(
        monkeypatch,
        _tool(
            {
                "op": "illustrate",
                "ink": tones[1],
                "strokes": [
                    {"path": [5, 50, 10, 0, 47, 8, 50, 25], "ink": tones[0]},
                    {"path": [50, 25, 80, 0, 95, 21, 84, 51]},
                    {"path": [84, 51, 75, 69, 59, 96, 50, 98], "ink": tones[2]},
                ],
            }
        ),
    )

    async def save() -> bytes:
        try:
            async with _client(studio) as api:
                await api.post("notes/open")
                job = (
                    (await api.post("notes/assistant/start", json={"version": 1}))
                    .raise_for_status()
                    .json()
                )
                body = {**job, "page": 1, "instruction": "画三笔配色不同的弧线"}
                preview = (
                    (await api.post("notes/assistant/plan", json=body)).raise_for_status().json()
                )
                assert [m["ink"] for m in preview["content"]["items"]] == tones
                confirm = {**job, "proposal_id": preview["proposal_id"]}
                (await api.post("notes/assistant/accept", json=confirm)).raise_for_status()
                saved = (await api.post("notes/open")).raise_for_status().json()
                assert saved["content"] == preview["content"]
                return (
                    (await api.post("notes/pdf", json={"version": saved["version"]}))
                    .raise_for_status()
                    .content
                )
        finally:
            await studio.engine.dispose()

    with pymupdf.open(stream=asyncio.run(save()), filetype="pdf") as pdf:
        page = pdf[0]
        for annot, ink in zip(page.annots(), tones, strict=True):
            assert annot.type[1] == "Ink"
            assert annot.colors["stroke"] == pytest.approx(
                [n / 255 for n in bytes.fromhex(ink[1:])]
            )


def test_rgb_label_export(tmp_path: Path) -> None:
    """富文本标签与标准 PDF 标记均保留自定颜色。"""
    path = tmp_path / "color.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=600, height=800)
        pdf.save(path)
    notes = Notes(
        items=[
            Annotation(
                id=kind,
                kind=kind,
                page=1,
                text="RGB",
                ink="#0DbAF9",
                points=[(0.1, 0.3)] if kind in ("label", "note") else [(0.1, 0.2), (0.3, 0.4)],
            )
            for kind in ("label", "note", "highlight", "line", "box", "ellipse", "arrow")
        ]
    )
    payload = paper.annotated_copy(paper.Original(path, ""), notes)
    with pymupdf.open(stream=payload, filetype="pdf") as pdf:
        page = pdf[0]
        for annot, mark in zip(page.annots(), notes.items, strict=True):
            if mark.kind == "label":
                assert "color:#0DbAF9;" in pdf.xref_get_key(annot.xref, "DS")[1]
            else:
                assert annot.colors["stroke"] == pytest.approx(
                    [n / 255 for n in bytes.fromhex("0DbAF9")]
                )
