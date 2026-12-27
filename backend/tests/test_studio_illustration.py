"""原页手绘：控制点校验、空白避让、笔序与真实 PDF Ink 往返。"""

import asyncio
import json
from typing import Any

import pymupdf
import pytest
from pydantic import ValidationError
from test_agent_approval_stream import _StreamEnv
from test_paper_studio import _client
from test_paper_studio import desk as paper_desk
from test_studio_assistant import _mock, _tool

from quill_agent.model_providers import client
from quill_agent.studio import operations as op
from quill_agent.studio import passages, planner
from quill_agent.studio.types import Annotation, Box, Notes
from quill_agent.studio.workspace import Workspace

studio = paper_desk
_CAT = {
    "op": "illustrate",
    "motif": "cat",
    "ink": "midnight",
    "accent": "coral",
    "center": [0.5, 0.5],
}
_LEAF = {
    "ink": "midnight",
    "op": "illustrate",
    "center": [0.5, 0.5],
    "strokes": [
        {"path": [10, 80, 12, 38, 42, 14, 85, 10, 80, 55, 42, 79, 10, 80], "ink": "jade"},
        {"path": [8, 85, 26, 59, 44, 47, 63, 33], "width": 0.7},
    ],
}


def _plan(*actions: dict[str, object]) -> op.Plan:
    return op.Plan.model_validate({"summary": "提议手绘", "actions": list(actions)})


def _bounds(marks: list[Annotation], page: passages.Page) -> Box:
    points = [(x * page.width, y * page.height) for m in marks for x, y in m.points]
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _check_group(preview: dict[str, Any]) -> int:
    (step,) = preview["steps"]
    pens = preview["content"]["items"]
    assert step["operation"] == "illustrate" and len(pens) >= 30
    assert step["ids"] == [m["id"] for m in pens]
    assert {m["group_id"] for m in pens} == {pens[0]["id"]}
    assert {m["ink"] for m in pens} == {"midnight", "coral"}
    assert all(m["kind"] == "pen" and m["page"] == 2 for m in pens)
    return len(pens)


def test_hand_drawn_group_roundtrip(studio: _StreamEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟一次模型工具调用，经工作台预览、接受、重开、导出和撤回；原 PDF 不改动。"""
    path = studio.projects_dir / studio.project_id / "flash_attention.pdf"
    original = path.read_bytes()
    sent = _mock(monkeypatch, _tool(_CAT))
    route = "notes/assistant/"

    async def scenario() -> None:
        try:
            async with _client(studio) as api:
                await api.post("notes/open")
                job = (await api.post(route + "start", json={"version": 1})).json()
                body = {**job, "page": 2, "instruction": "在空白处画只猫", "illustration": True}
                preview = (await api.post(route + "plan", json=body)).raise_for_status().json()
                count = _check_group(preview)
                confirm = {**job, "proposal_id": preview["proposal_id"]}
                accepted = (
                    (await api.post(route + "accept", json=confirm)).raise_for_status().json()
                )
                assert accepted["version"] == 2
                assert (await api.post("notes/open")).json()["content"] == preview["content"]
                output = (await api.post("notes/pdf", json={"version": 2})).raise_for_status()
                _check_ink(output.content, count)
                restored = (await api.post("notes/restore/1", json={"version": 2})).json()
                assert restored["content"]["items"] == []
        finally:
            await studio.engine.dispose()

    asyncio.run(scenario())
    assert path.read_bytes() == original
    guide = sent[0][0].get("content") or ""
    assert "illustrate" in guide and "<svg" not in guide.lower()
    assert "#RRGGBB" in guide and "midnight" not in guide and "coral" not in guide


def _check_ink(blob: bytes, count: int) -> None:
    with pymupdf.open(stream=blob, filetype="pdf") as pdf:
        assert not list(pdf[0].annots())
        page = pdf[1]
        marks = list(page.annots())
        assert len(marks) == count and all(m.type[1] == "Ink" for m in marks)
        assert len({round(m.border["width"], 2) for m in marks}) >= 5
        assert "Original page" in page.get_text()


def test_same_physical_aspect_and_obstacles() -> None:
    """宽页和竖页保持同一物理纵横比，避开正文、图像、原有标记和页边缘。"""
    ratios = []
    for width, height in [(400, 650), (650, 400)]:
        page = passages.Page(1, width, height, (), ((0.0, 0.0, 1.0, 0.79),))
        note = Annotation(id="note", page=1, kind="note", points=[(0.5, 0.9)], text="已有批注")
        space = Workspace(Notes(items=[note]), 1, None, page)
        doc, steps = space.propose(_plan({**_CAT, "size": 0.52}))
        assert isinstance(doc, Notes) and "缩小" in steps[0].after and "移至" in steps[0].after
        x, y, r, b = _bounds(doc.items[1:], page)
        assert 9 <= x < r <= width - 9 and height * 0.79 + 4 <= y < b <= height - 9
        assert r <= width / 2 - 14 or x >= width / 2 + 14
        ratios.append((r - x) / (b - y))
    assert ratios[0] == pytest.approx(ratios[1])


def test_custom_curves_and_alternate_motifs() -> None:
    """自绘曲线与画稿均使用普通画笔，笔序、朝向与表情可控。"""
    page = passages.Page(1, 600, 800, (), ())
    space = Workspace(Notes(), 1, None, page)
    doc, steps = space.propose(
        _plan(_LEAF, {"op": "illustrate", "motif": "bird", "ink": "#1B5F40"})
    )
    assert isinstance(doc, Notes) and len(steps) == 2
    assert [m.ink for m in doc.items[:2]] == ["jade", "midnight"]
    assert steps[0].ids == [m.id for m in doc.items[:2]]
    assert all(2 <= len(item.points) <= 2048 for item in doc.items)
    assert len(steps[1].ids) >= 20 and len({m.group_id for m in doc.items}) == 2
    cat, _ = space.propose(_plan(_CAT))
    other, _ = space.propose(_plan({**_CAT, "facing": "right", "expression": "wink"}))
    assert isinstance(cat, Notes) and isinstance(other, Notes)
    assert len(cat.items) != len(other.items)
    for a, b in zip(cat.items[0].points, other.items[0].points, strict=True):
        assert a[0] + b[0] == pytest.approx(1)
        assert a[1] == pytest.approx(b[1])


def test_no_space_is_explained_without_drawing() -> None:
    """整页占用时明确说明留白不足，原有内容保持不变。"""
    space = Workspace(Notes(), 1, None, passages.Page(1, 600, 800, (), ((0.0, 0.0, 1.0, 1.0),)))
    result = planner._try_plan(space, _plan(_CAT).model_dump_json())
    assert "留白" in result.summary and result.content is None and result.steps == []
    assert space.base == Notes()


def test_curves_reject_unbounded_or_executable_inputs() -> None:
    """拒绝标记语言、任意外链、越界控制点、无效曲线、超预算和混合画稿。"""
    invalid: list[object] = [
        "<svg/>",
        "https://example.test/stroke",
        [0] * 8,
        [0, 0, 1, 1, 1, 1, 2, 101],
        [0, 0, 1, 2, 3, 4, 5, 6, 7],
        [0, 0, 0, 0, 0, 0, True, 1],
        [0, 0] + [1, 2, 3, 4, 5, 6] * 17,
    ]
    for path in invalid:
        with pytest.raises(ValidationError):
            _plan({"op": "illustrate", "ink": "jade", "strokes": [{"path": path}]})
    for action in [
        {**_CAT, "strokes": _LEAF["strokes"]},
        {**_CAT, "url": "file:///tmp/x"},
        {**_CAT, "motif": "<img>"},
        {**_CAT, "center": [-0.1, 0.5]},
        {**_LEAF, "strokes": [{"path": [0, 0] + [1, 2, 3, 4, 5, 6] * 16}] * 7},
    ]:
        with pytest.raises(ValidationError):
            op.Plan.model_validate_json(json.dumps({"summary": "检查", "actions": [action]}))


def test_short_paths_preserve_lifts_colour_and_geometry() -> None:
    """直线和二次曲线精确升阶，闭合后下笔独立，单色不凭空添加第二色。"""
    raw = {
        "op": "illustrate",
        "ink": "#35815D",
        "strokes": [
            {"d": "M0 0 L75 0 90 3 Z M0 0 Q30 90 90 0", "width": 0.9},
            {"d": "M0 0 C5 20 90 12 92 20", "ink": "#D8C066"},
        ],
    }
    a = op.Illustration.model_validate(raw)
    assert len(a.strokes) == 3
    first, second, third = a.strokes
    assert first.path[:8] == [0, 0, 25, 0, 50, 0, 75, 0]
    assert first.path[-2:] == [0, 0]
    assert first.width == second.width == 0.9
    assert second.path == [0, 0, 20, 60, 50, 60, 90, 0]
    assert third.ink == "#D8C066" and third.path == [0, 0, 5, 20, 90, 12, 92, 20]
    assert a.accent == a.ink == "#35815D"
    assert op.Illustration.model_validate(a.model_dump()) == a
    assert "d" in str(raw["strokes"])


def test_gesture_controls_are_local_and_rescale_together() -> None:
    """实测波浪控制点 101，原曲线在边界内。更大的出界控制点也不能改变两笔的比例。"""
    wave = "M14 98 Q25 94 36 98 Q47 101 58 97 Q71 94 84 98"
    raw = {"op": "illustrate", "strokes": [{"d": wave, "ink": "#347BA0"}, {"d": "M0 0 L100 0"}]}
    action = op.Illustration.model_validate(raw)
    assert action.ink == "#347BA0" and action.strokes[0].path[:2] == [14, 98]
    scaled = op.Illustration.model_validate(
        {**raw, "ink": "jade", "strokes": [{"d": "M-10 0 L20 0 M20 0 C20 5 80 26 110 0"}]}
    )
    assert len(scaled.strokes) == 2
    assert scaled.strokes[0].path[-2:] == scaled.strokes[1].path[:2]
    assert scaled.strokes[0].path[-2] == 25
    assert scaled.strokes[1].path[-2] == 100


def test_bad_lines_report_the_actual_action() -> None:
    """禁止把短记法当任意绘图脚本。校验反馈只报告真正命中的动作类型。"""
    for drawing in [
        "",
        "M1 2",
        "L12 12",
        "M1 1 Q15 4 5",
        "M0 0 A11 2 0 0 1 8 9",
        "M1 2 L12 45 Z 3 4",
        "M0 0 L9 9</path>",
        "M0 0L1025 30",
        "M0 0L4 4" * 41,
        "M0 0" + "L1 1" * 17,
        "M0 0 C1 2 3 4 5 6" * 39 + " " * 4096,
    ]:
        with pytest.raises(ValidationError) as raised:
            _plan({"op": "illustrate", "ink": "azure", "strokes": [{"d": drawing}]})
        error = raised.value.errors()[0]
        assert "illustrate" in error["loc"] and "strokes" in error["loc"]
        assert "MarkText" not in str(raised.value)
    for stroke in [
        {"d": "M1 2 L5 3", "path": [0] * 8},
        {"d": False},
        {"d": "M0 0L1 2", "ink": "blue"},
    ]:
        with pytest.raises(ValidationError):
            _plan({"op": "illustrate", "ink": "jade", "strokes": [stroke]})
    with pytest.raises(ValidationError, match="主色"):
        _plan({"op": "illustrate", "motif": "bird"})


def test_two_tool_calls_in_one_turn_are_one_review() -> None:
    """同一响应中的两个手绘提议共用一次确认，不允许夹带批注之外的操作。"""
    space = Workspace(Notes(), 1, None, passages.Page(1, 600, 400, (), ()), illustration=True)

    def action(x: float) -> dict[str, object]:
        return {
            "op": "illustrate",
            "ink": "#385A68",
            "center": [x, 0.5],
            "strokes": [{"d": "M0 0 Q35 23 88 9"}],
        }

    calls = tuple(
        client.ToolCallRequest(str(x), "propose_changes", _plan(action(x)).model_dump_json())
        for x in (0.22, 0.78)
    )
    review = planner._result(space, client.ToolCompletion("", "", calls, None), [])
    assert review and isinstance(review.content, Notes)
    assert len(review.steps) == len(review.content.items) == 2
    assert review.content.items[0].points[0][0] < 0.5 < review.content.items[1].points[0][0]
    with pytest.raises(op.RevisionError, match="仅接收"):
        planner._try_plan(
            space, _plan(action(0.3), {"op": "diagram", "steps": ["A", "B"]}).model_dump_json()
        )
    assert space.base == Notes()
