"""真实迁移、合成论文和离线 Agent 的步骤建议审阅闭环。"""

from pathlib import Path
from typing import Any

import httpx
import pytest
from test_agent_approval_stream import _multitool_model, _patch_agent_model
from test_agent_memory import _run, _setup, _turn
from test_project_memory import _client


def test_project_opt_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """默认关闭，首次启用后旧视图无权重复更改。"""
    env, _ = _setup(tmp_path, monkeypatch, [])
    path = f"/api/sessions/{env.session_id}/procedures"

    async def run() -> None:
        async with _client() as api:
            view = (await api.get(path)).raise_for_status().json()
            assert not view["enabled"] and not view["items"]
            change = {"version": view["version"], "enabled": True}
            assert (await api.put(path, json=change)).raise_for_status().json()["enabled"]
            assert (await api.put(path, json=change)).status_code == 409

    _run(env, run)


def _path(sid: str) -> str:
    return f"/api/sessions/{sid}/procedures"


async def _submit(
    api: httpx.AsyncClient, sid: str, operation: str, **fields: Any
) -> dict[str, Any]:
    path = _path(sid)
    view = (await api.get(path)).raise_for_status().json()
    send = api.post if operation else api.put
    return (
        (await send(path + operation, json={"version": view["version"], **fields}))
        .raise_for_status()
        .json()
    )


KEY = "source_before_claim"


async def _feedback(
    api: httpx.AsyncClient, sid: str, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    _patch_agent_model(monkeypatch, _multitool_model())
    turn = await _turn(api, sid, "FlashAttention 加速比是多少？")
    return await _submit(
        api, sid, "/feedback", message_id=turn["assistant"]["id"], behavior=KEY, signal="correction"
    )


def test_real_read_receipts_require_separate_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两轮独立的受控检索成功后仅提议，不能从客户端伪造回执。"""
    env, _ = _setup(tmp_path, monkeypatch, [])

    async def run() -> None:
        async with _client() as api:
            sid = env.session_id
            await _submit(api, sid, "", enabled=True)
            first = await _feedback(api, sid, monkeypatch)
            assert first["items"][0]["status"] == "observing"
            other = (await api.post(f"/api/projects/{env.project_id}/sessions")).json()["id"]
            pending = await _feedback(api, other, monkeypatch)
            [item] = pending["items"]
            assert item["status"] == "pending"
            assert {s["session_id"] for s in item["sources"]} == {sid, other}
            assert all(
                s["file_revision"] == 2 and s["tool"] == "search_project" for s in item["sources"]
            )
            assert "3.2x" not in str(item)
            fake = {
                "version": pending["version"],
                "message_id": "missing",
                "behavior": KEY,
                "signal": "confirmation",
            }
            path = _path(other) + "/feedback"
            assert (await api.post(path, json={**fake, "success": True})).status_code == 422
            assert (await api.post(path, json=fake)).status_code == 409
            approved = await _submit(api, other, "/review", behavior=KEY, action="approve")
            assert approved["items"][0]["status"] == "approved"

    _run(env, run)
