"""合成项目的真实迁移、HTTP 审阅和研究流。模型与文件都在临时目录内。"""

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_agent_memory import _run, _setup

from quill_agent.main import app


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _create(
    api: httpx.AsyncClient, path: str, key: str, value: str, **source: Any
) -> dict[str, Any]:
    current = (await api.get(path)).raise_for_status().json()
    form = {"version": current["version"], "key": key, "value": value, **source}
    return (await api.post(path + "/items", json=form)).raise_for_status().json()


async def _confirm(
    api: httpx.AsyncClient, path: str, view: dict[str, Any], item: dict[str, Any]
) -> httpx.Response:
    return await api.post(
        path + "/items/" + item["id"] + "/confirm", json={"version": view["version"]}
    )


async def _forget(
    api: httpx.AsyncClient, path: str, view: dict[str, Any], item: dict[str, Any]
) -> dict[str, Any]:
    return (
        (await api.delete(path + "/items/" + item["id"], params={"version": view["version"]}))
        .raise_for_status()
        .json()
    )


def test_project_review_replaces_a_key_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同键改口降级，旧卡失效，替换后遗忘不恢复旧值。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    path = f"/api/projects/{env.project_id}/memory"

    async def run() -> None:
        async with _client() as api:
            candidate = await _create(api, path, "pressure_unit", "kPa")
            [old] = candidate["items"]
            assert old["status"] == "pending" and old["origin"] == "manual"
            confirmed = (await _confirm(api, path, candidate, old)).raise_for_status().json()
            assert confirmed["items"][0]["status"] == "confirmed"
            conflict = await _create(api, path, "pressure_unit", "MPa")
            assert [row["status"] for row in conflict["items"]] == ["conflict", "conflict"]
            assert (await _confirm(api, path, confirmed, old)).status_code == 409
            new = next(row for row in conflict["items"] if not row["confirmed"])
            updated = (await _confirm(api, path, conflict, new)).raise_for_status().json()
            assert [row["value"] for row in updated["items"]] == ["MPa"]
            assert (await _forget(api, path, updated, new))["items"] == []
            assert (
                await api.post(
                    path + "/items",
                    json={
                        "version": updated["version"],
                        "key": "pressure_unit",
                        "value": "论文明示压力为3.1",
                    },
                )
            ).status_code == 422

    _run(env, run)


def test_concurrent_review_keeps_one_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两窗口基于同一个冲突列表同时选择，只有一个版本可获准。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    path = f"/api/projects/{env.project_id}/memory"

    async def run() -> None:
        async with _client() as api:
            await _create(api, path, "language", "英文")
            view = await _create(api, path, "language", "中文")
            results = await asyncio.gather(
                *(_confirm(api, path, view, row) for row in view["items"])
            )
            assert sorted(r.status_code for r in results) == [200, 409]
            assert (await api.get(path)).json() == next(r.json() for r in results if r.is_success)

    _run(env, run)
