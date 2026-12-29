"""活动文件的单次局部读图。合成原件，模型请求仅到内存 HTTP 传输层。"""

import asyncio
from pathlib import Path

import httpx
import pytest

from quill_agent import config
from quill_agent.main import app
from quill_agent.model_providers import settings


def _api() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/")


def test_capability_requires_declaration_for_this_endpoint_and_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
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
