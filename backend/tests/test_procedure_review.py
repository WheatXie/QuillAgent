"""真实迁移、合成论文和离线 Agent 的步骤建议审阅闭环。"""

from pathlib import Path

import pytest
from test_agent_memory import _run, _setup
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
