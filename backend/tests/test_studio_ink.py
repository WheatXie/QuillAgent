"""手绘墨迹的笔压、配色和可编辑 PDF 注释。"""

from pathlib import Path

import pymupdf
import pytest
from pydantic import ValidationError

from quill_agent.studio import paper
from quill_agent.studio.types import Annotation, Notes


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
