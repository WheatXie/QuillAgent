"""真实合成 PDF 的原页占位、留白与无图像外传约束。"""

from hashlib import sha256
from pathlib import Path
from random import Random

import pymupdf
import pytest

from quill_agent.studio import layout, paper, passages, space
from quill_agent.studio import operations as op
from quill_agent.studio.types import Box

_FRAME = (126.0, 224.0, 501.0, 583.0)
_CAT = op.Illustration.model_validate(
    {"op": "illustrate", "ink": "midnight", "motif": "cat", "center": [0.55, 0.55]}
)
_CHART = op.Diagram(op="diagram", steps=["A", "B", "C"])


def _extract(pdf: pymupdf.Document, tmp_path: Path) -> passages.Page:
    path = tmp_path / "synthetic.pdf"
    pdf.save(path, deflate=True)
    digest = sha256(path.read_bytes()).hexdigest()
    page = passages.extract(paper.Original(path, digest), 1)
    assert page.image is None and (page.width, page.height) == (600, 800)
    assert sha256(path.read_bytes()).hexdigest() == digest
    return page


def _bars(p: pymupdf.Page, dx: int = 0, dy: int = 0) -> None:
    x, y, r, b = _FRAME
    p.draw_line((x + dx, y + dy), (x + dx, b + dy), width=0.5)
    p.draw_line((x + dx, b + dy), (r + dx, b + dy), width=0.5)
    for i, height in enumerate((70, 140, 260, 235, 205, 190, 231, 114)):
        left = x + dx + 15 + i * 44
        p.draw_rect((left, b + dy - height, left + 23, b + dy), color=None, fill=(0.1, 0.54, 0.91))


def _scan(kind: str) -> bytes:
    with pymupdf.open() as doc:
        p = doc.new_page(width=600, height=800)
        color = (0.45,) * 3 if kind == "dark" else (0.94, 0.96, 0.98)
        p.draw_rect(p.rect, color=None, fill=color)
        if kind == "bars":
            _bars(p)
        return p.get_pixmap().tobytes("png")


def _place(page: passages.Page, avoid: Box | None = None) -> None:
    """独立排版，保证插画和完整图解都能放下。按整组包围框检查，含中间留白。"""
    canvas = layout.Canvas(page, [])
    drawing, _ = canvas.illustrate(_CAT)
    diagram = layout.Canvas(page, []).diagram(_CHART)
    assert sum(mark.kind == "box" for mark in diagram) == len(_CHART.steps)
    for group in (drawing, diagram):
        bounds = canvas.abs_box(layout._bounds([point for mark in group for point in mark.points]))
        if avoid:
            assert not layout._overlap(bounds, avoid)
        else:
            assert bounds[0] < 330 < bounds[2] and bounds[1] < 440 < bounds[3]


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_cropped_vector_chart(tmp_path: Path, angle: int) -> None:
    """无字的轴线和柱形共同保护图内留白，忽略页外图元，旋转不改变原页坐标。"""
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=720, height=920)
        p.draw_rect((0, 0, 38, 60), fill=(0, 0, 0))
        _bars(p, 60, 70)
        p.set_cropbox((60, 70, 660, 870))
        p.set_rotation(angle)
        page = _extract(pdf, tmp_path)
    (box,) = layout.Canvas(page, []).blocked
    assert 100 < box[0] <= 126 and 200 < box[1] <= 224
    assert 501 <= box[2] < 520 and 583 <= box[3] < 605
    _place(page, _FRAME)


@pytest.mark.parametrize("kind", ["rim", "tiles", "paper", "bars", "picture", "inset", "noise"])
def test_local_background(tmp_path: Path, kind: str) -> None:
    """浅底、纸边线、分块填充均可落笔，扫描图表与独立图片仍受保护。"""
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=600, height=800)
        if kind == "rim":
            p.draw_rect(p.rect, fill=(1, 1, 1))
        elif kind == "tiles":
            for y in range(0, 800, 100):
                p.draw_rect((0, y, 600, y + 100), color=None, fill=(0.966 - y * 0.00003,) * 3)
        elif kind == "picture":
            p.insert_image(_FRAME, stream=_scan("dark"), keep_proportion=False)
        elif kind == "inset":
            p.draw_rect((26, 36, 574, 764), color=None, fill=(0.94, 0.96, 0.98))
            _bars(p)
        elif kind == "noise":
            data = (
                Random(14)
                .randbytes(600 * 800 * 3)
                .translate(bytes(242 + i % 6 for i in range(256)))
            )
            p.insert_image(p.rect, pixmap=pymupdf.Pixmap(pymupdf.csRGB, 600, 800, data, False))
        else:
            p.insert_image(p.rect, stream=_scan(kind))
        page = _extract(pdf, tmp_path)
    _place(page, _FRAME if kind in {"bars", "picture", "inset"} else None)


@pytest.mark.parametrize("kind", ["grid", "dark"])
def test_full_page(tmp_path: Path, kind: str) -> None:
    """满页细线数据和深色扫描件均不默许覆盖。"""
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=600, height=800)
        if kind == "grid":
            for x in range(12, 600, 18):
                p.draw_line((x, 7), (x, 795), width=0.22)
            for y in range(7, 800, 18):
                p.draw_line((12, y), (594, y), width=0.22)
        else:
            p.insert_image(p.rect, stream=_scan("dark"))
        page = _extract(pdf, tmp_path)
    with pytest.raises(op.RevisionError):
        layout.Canvas(page, []).illustrate(_CAT)
    with pytest.raises(op.RevisionError):
        layout.Canvas(page, []).diagram(_CHART)


def test_dense_labels(tmp_path: Path) -> None:
    """合并密集图注的排版障碍，不丢弃正文引文和字形。"""
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=600, height=800)
        p.insert_text((200, 100), "synthetic sample", fontsize=12)
        shape = p.new_shape()
        for i in range(1700):
            shape.insert_text((140 + 9 * (i % 40), 210 + 8 * (i // 40)), "X", fontsize=4)
        shape.commit()
        page = _extract(pdf, tmp_path)
    assert len(page.occupied) < 10 and len(page.lines) > 1600
    assert passages.locate(page, "synthetic sample").regions == [page.lines[0].box]
    _place(page, (140, 210, 491, 546))


def test_dense_points(tmp_path: Path) -> None:
    """超过逐图元预算的密集散点仍有明确位置，周围留白仍可用。"""
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=600, height=800)
        shape = p.new_shape()
        for i in range(12300):
            x, y = 125 + (i % 123) * 3, 225 + (i // 123) * 3
            shape.draw_rect((x, y, x + 1, y + 1))
            shape.finish(fill=(0.85,) * 3, color=None)
        shape.commit()
        page = _extract(pdf, tmp_path)
    assert len(page.occupied) == 1
    _place(page, (125, 225, 492, 523))


def test_hairline_and_local_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """普通矢量页免渲染。确需渲染且失败时，保留逐字定位并拒绝猜测空白。"""

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(pymupdf.Page, "get_pixmap", fail)
    with pymupdf.open() as pdf:
        p = pdf.new_page(width=600, height=800)
        p.insert_text((200, 100), "Result")
        p.draw_line((55, 295), (522, 295), width=0, color=(0.97,) * 3)
        ((x, y, r, b),) = space.occupied(p, [])
        assert 0 < x < 55 / 600 < 522 / 600 < r < 1 and 0 < y < 295 / 800 < b < 1
        monkeypatch.setattr(space, "_MAX_OBJECTS", 1)
        page = _extract(pdf, tmp_path)
    assert page.occupied == ((0, 0, 1, 1),)
    assert passages.locate(page, "Result").text == "Result"
