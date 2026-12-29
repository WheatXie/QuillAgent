"""活动文件的单次局部读图。合成原件，模型请求仅到内存 HTTP 传输层。"""

import asyncio
import base64
import json
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any

import httpx
import pymupdf
import pytest
from test_agent_approval_stream import SETTINGS, _parse_sse_text, _StreamEnv
from test_paper_studio import desk as desk  # noqa: PLC0414

from quill_agent import config
from quill_agent.agent import service
from quill_agent.main import app
from quill_agent.model_providers import client, settings


def _api() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/")


def test_capability_requires_declaration_for_this_endpoint_and_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """仅显式声明的模型和地址可发图。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)

    async def run() -> None:
        async with _api() as api:
            body = {"base_url": "https://example.test/a", "model": "vision", "api_key": "dummy"}
            for change in ({"base_url": "https://example.test/b"}, {"model": "other"}):
                await api.put("model-settings", json={**body, "supports_vision": True})
                assert (await api.get("model-settings")).json()["supports_vision"] is True
                assert settings.load_settings().supports_vision
                await api.put("model-settings", json={**body, **change})
                assert not settings.load_settings().supports_vision

    asyncio.run(run())


@pytest.fixture
def requests_seen(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """仅替换 SDK 下层传输，保留请求序列化。"""
    seen: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        message = {
            "role": "assistant",
            "content": '{"answer":"合成样例","citations":[],"evidence_insufficient":false}',
        }
        return httpx.Response(
            200,
            json={
                "id": "fake",
                "created": 1,
                "model": "mock-llm",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            },
        )

    def transport(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(client, "DefaultAsyncHttpxClient", transport)
    monkeypatch.setattr(service, "_load_settings", lambda: replace(SETTINGS, supports_vision=True))
    return seen


def _paper(desk: _StreamEnv) -> dict[str, Any]:
    path = desk.projects_dir / desk.project_id / "flash_attention.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=400, height=600)
        page.draw_rect(page.rect, color=None, fill=(0, 0, 1))
        page.insert_text((30, 500), "OUTSIDE_SECRET")
        page.draw_rect((40, 120, 160, 180), color=None, fill=(1, 0, 0))
        page.set_rotation(90)
        pdf.new_page()
        pdf.save(path)
    return {
        "content": "选区里的热图是什么颜色？",
        "scope": "project",
        "active_file_id": desk.file_a_id,
        "reading_context": {
            "source_hash": sha256(path.read_bytes()).hexdigest(),
            "page": 1,
            "selection": {"page": 1, "box": [0.1, 0.2, 0.4, 0.3], "quote": "DO_NOT_COPY"},
            "visual": {"allow_once": True, "rotation": 90, "scale": 2},
        },
    }


@pytest.mark.parametrize("activity", [False, True])
def test_visual_only_in_first_model_view(
    activity: bool,
    desk: _StreamEnv,
    requests_seen: list[dict[str, Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """检查实际 HTTP 请求、每个像素及用户可见持久记录。"""

    async def run() -> None:
        async with _api() as api:
            body = _paper(desk)
            base = f"sessions/{desk.session_id}"
            response = await api.post(
                base + "/turns/stream", params={"trace": True, "activity": activity}, json=body
            )
            events = _parse_sse_text(response.raise_for_status().text)
            visible = [e for e in events if e["type"] != "trace"]
            assert visible[:-2] == ([{"type": "crop_response"}] if activity else [])
            assert [e["type"] for e in visible[-2:]] == ["text", "done"]
            assert all(t in events[-1]["assistant"]["content"] for t in ("合成样例", "局部"))
            (request,) = requests_seen
            assert "OUTSIDE_SECRET" not in str(request) and "DO_NOT_COPY" not in str(request)
            assert "未提供图像" not in str(request)
            text, image = request["messages"][-1]["content"]
            assert text["type"] == "text" and image["type"] == "image_url"
            prefix, encoded = image["image_url"]["url"].split(",")
            assert prefix == "data:image/png;base64" and len(encoded) <= 512 * 1024
            pix = pymupdf.Pixmap(base64.b64decode(encoded))
            assert (pix.width, pix.height) == (120, 240)
            assert pix.samples == bytes([255, 0, 0]) * (120 * 240)
            runs = (await api.get(base + "/runs")).json()
            trace = await api.get(base + "/runs/" + runs[0]["run_id"] + "/export")
            history = await api.get(base + "/messages")
            assert history.json()[-1] == events[-1]["assistant"]
            assert events[-1]["assistant"]["model_id"] == SETTINGS.model
            assert "response_origin" not in events[-1]["assistant"]["research_context"]
            for secret in ("DO_NOT_COPY", "OUTSIDE_SECRET", "allow_once", encoded[:60]):
                assert secret not in response.text + trace.text + history.text + caplog.text
        await desk.engine.dispose()

    asyncio.run(run())


def test_no_remote_call_on_ambiguous_or_forbidden_area(
    desk: _StreamEnv, requests_seen: list[dict[str, Any]]
) -> None:
    """未知模型、缺少许可、多义目标均在本地回答，绝不推测图像。"""

    async def run() -> None:
        async with _api() as api:
            baseline = _paper(desk)
            no_auth = deepcopy(baseline)
            del no_auth["reading_context"]["visual"]
            no_box = deepcopy(no_auth)
            del no_box["reading_context"]["selection"]
            too_big = deepcopy(baseline)
            too_big["reading_context"]["selection"]["box"] = [0, 0, 1, 1]
            cases = [
                (no_auth, "允许本次读图"),
                (no_box, "框选"),
                (no_auth | {"content": "我框的这块是什么颜色？"}, "授权"),
                (baseline | {"content": "这个框里颜色如何？不要发图"}, "未发送"),
                (baseline | {"content": "这两块选区的颜色一样吗？"}, "哪一处"),
                (no_auth | {"content": "框线是虚线还是实线？"}, "授权"),
                (no_auth | {"content": "读一下热图里的值"}, "授权"),
                (baseline | {"model": "vision-pro"}, "视觉能力"),
                (too_big, "缩小"),
                (baseline | {"content": "热图中蓝色那个数值呢？"}, "哪一处"),
                (baseline | {"content": "这两处热图分别是什么颜色？"}, "哪一处"),
                (baseline | {"content": "蓝色那个"}, "哪一处"),
                (baseline | {"content": "热图中框线是虚线吗？不要发图"}, "未发送"),
            ]
            replies = []
            for body, expected in cases:
                path = f"sessions/{desk.session_id}/turns/stream"
                response = await api.post(path + "?activity=true", json=body)
                assert "crop_response" not in response.text
                done = _parse_sse_text(response.raise_for_status().text)[-1]
                assert expected in done["assistant"]["content"]
                if body is no_auth:
                    assert "框选" not in done["assistant"]["content"]
                assert "model_id" not in done["assistant"]
                assert done["assistant"]["research_context"]["response_origin"] == "local"
                replies.append(done["assistant"])
                assert not requests_seen
            history = await api.get(f"sessions/{desk.session_id}/messages")
            assert [m for m in history.json() if m["role"] == "assistant"] == replies
        await desk.engine.dispose()

    asyncio.run(run())


def test_structural_question_ignores_grant(
    desk: _StreamEnv, requests_seen: list[dict[str, Any]]
) -> None:
    """有授权也不为普通问题和批注本身的颜色发图。"""

    async def run() -> None:
        async with _api() as api:
            body = _paper(desk)
            for prompt in (
                "解释选区",
                "总结我框的这块文字",
                "我框选的区域里提到了哪些颜色？",
                "Which colors are mentioned in this selection?",
                "我圈出的这块颜色有什么含义？",
                "Change the color of the selected area.",
                "Read the values in this selection.",
                "热图上我的批注是什么颜色？",
                "热图颜色映射的原理是什么？",
                "怎么更改热图的颜色？",
                "总结热图颜色编码方法",
                "读取选区里的数值",
            ):
                response = await api.post(
                    f"sessions/{desk.session_id}/turns/stream?activity=true",
                    json=body | {"content": prompt},
                )
                assert _parse_sse_text(response.raise_for_status().text)[-1]["type"] == "done"
                assert "crop_response" not in response.text
                assert "image_url" not in str(requests_seen)
                assert "未提供图像" in str(requests_seen[-1])
        await desk.engine.dispose()

    asyncio.run(run())


def test_invalid_binding_never_reaches_provider(
    desk: _StreamEnv, requests_seen: list[dict[str, Any]]
) -> None:
    """拒绝跨页、错版、错角、超尺寸、类型混淆和重新提交授权。"""

    async def run() -> None:
        async with _api() as api:
            body = _paper(desk)
            view = body["reading_context"]
            path = f"sessions/{desk.session_id}/turns/stream"
            for change in (
                {"source_hash": "b" * 64},
                {"source_hash": None},
                {"page": 2},
                {"selection": {"page": 1, "box": [0, 0.8, 1.1, 1]}},
                *(
                    {"visual": view["visual"] | values}
                    for values in (
                        {"rotation": 91},
                        {"scale": True},
                        {"scale": 4},
                        {"allow_once": 1},
                    )
                ),
            ):
                response = await api.post(path, json=body | {"reading_context": view | change})
                assert response.is_client_error and "DO_NOT_COPY" not in response.text
            for override in ({"resume_id": "stale"}, {"mode": "rag"}):
                assert (await api.post(path, json=body | override)).is_client_error
            for change in (
                {"visual": view["visual"] | {"rotation": 0}},
                {"selection": {"page": 1, "box": [0, 0, 0.05, 1]}},
            ):
                response = await api.post(path, json=body | {"reading_context": view | change})
                assert _parse_sse_text(response.text)[-1]["type"] == "error"
            assert not requests_seen
        await desk.engine.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["tool", "redirect", "unavailable", "echo"])
def test_reject_tools_redirects_retries_and_image_echo(
    mode: str,
    desk: _StreamEnv,
    monkeypatch: pytest.MonkeyPatch,
    requests_seen: list[dict[str, Any]],
) -> None:
    """纯读图禁用工具，禁重定向、重试、图像回显和续跑复用。"""

    def respond(request: httpx.Request) -> httpx.Response:
        requests_seen.append(json.loads(request.content))
        if len(requests_seen) > 1 or mode == "unavailable":
            return httpx.Response(503, json={"error": {"message": str(requests_seen)}})
        if mode == "redirect":
            return httpx.Response(307, headers={"Location": "https://other.test/"})
        call = {
            "id": "list",
            "type": "function",
            "function": {"name": "list_files", "arguments": "{}"},
        }
        return httpx.Response(
            200,
            json={
                "id": "fake",
                "created": 1,
                "model": "mock-llm",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls" if mode == "tool" else "stop",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [call] if mode == "tool" else [],
                            "content": None
                            if mode == "tool"
                            else json.dumps(
                                {
                                    "answer": "iVBORw0KGgo" + "a" * 128,
                                    "citations": [],
                                }
                            ),
                        },
                    }
                ],
            },
        )

    def transport(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(client, "DefaultAsyncHttpxClient", transport)

    async def run() -> None:
        async with _api() as api:
            body = _paper(desk)
            base = f"sessions/{desk.session_id}"
            path = base + "/turns/stream"
            result = await api.post(path + "?activity=true", json=body)
            assert "crop_response" not in result.text
            assert _parse_sse_text(result.text)[-1]["type"] == "error"
            (first,) = requests_seen
            assert "tools" not in first
            assert "image_url" in str(first)
            paused = (await api.get(base + "/paused")).json()
            assert paused[0]["steps"] == 0
            body["resume_id"] = paused[0]["id"]
            assert (await api.post(path, json=body)).is_client_error
            del body["reading_context"]["visual"]
            response = await api.post(path, json=body)
            assert "授权" in response.text
            assert len(requests_seen) == 1
            for private in ("data:image/", "iVBOR", "allow_once", "DO_NOT_COPY"):
                assert private not in str(paused) + result.text + response.text
        await desk.engine.dispose()

    asyncio.run(run())


def test_general_figure_reading_is_isolated(
    desk: _StreamEnv, requests_seen: list[dict[str, Any]]
) -> None:
    """非热图问题也支持明确要求的看图，模型仅看本轮，不自动进入记忆。"""

    async def run() -> None:
        async with _api() as api:
            body = _paper(desk)
            base = f"sessions/{desk.session_id}"
            await api.put(base + "/memory", json={"enabled": True, "brief": "PRIVATE_BRIEF"})
            for prompt in (
                "这张图里蓝线是虚线吗",
                "看看选中的图里有什么",
                "请根据已框选的区域说明颜色分布。",
                "我框的这块是什么颜色？",
                "我圈出的这块图画了什么？",
                "这个框里哪边颜色更深？",
                "What colours do you see in the selected region?",
                "Is the line in this selection dashed?",
            ):
                result = await api.post(
                    base + "/turns/stream", json=body | {"content": prompt, "team": True}
                )
                done = _parse_sse_text(result.raise_for_status().text)[-1]
                assert "局部" in done["assistant"]["content"]
                assert done["assistant"]["research_context"]["enabled"] is False
                (request,) = requests_seen
                assert "tools" not in request and "image_url" in str(request)
                assert prompt in str(request)
                assert "PRIVATE_BRIEF" not in str(request) and "合成样例" not in str(request)
                requests_seen.clear()
        await desk.engine.dispose()

    asyncio.run(run())
