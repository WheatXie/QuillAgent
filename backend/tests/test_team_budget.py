"""动态协作走真实流式接口与临时 SQLite，模型只用离线脚本。"""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_agent_approval_stream import _patch_agent_model, _setup_env
from test_research_team import FORM, _ask, _client, _TeamModel


def _turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: Any
) -> tuple[dict[str, Any], _TeamModel]:
    env = _setup_env(tmp_path, monkeypatch)
    model = _TeamModel(env, overrides.pop("fault", ""))
    _patch_agent_model(monkeypatch, model)

    async def run() -> dict[str, Any]:
        try:
            async with _client() as client:
                events = await _ask(
                    client,
                    f"/api/sessions/{env.session_id}",
                    {**FORM, "team_policy": "dynamic", **overrides},
                )
                assert events[-1]["type"] == "done"
                return events[-1]["assistant"]["research_context"]
        finally:
            await env.engine.dispose()

    return asyncio.run(run()), model


def test_single_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """单助手可用同样配额，只有实际发出的请求计入。"""
    receipt, model = _turn(tmp_path, monkeypatch, team=False)
    assert "team" not in receipt and not model.child_calls
    meter = receipt["turn_budget"]
    assert (meter["calls"], meter["tools"], meter["tokens"]) == (1, 0, 30)
    assert meter["limits"]["calls"] == 4 and meter["limits"]["tools"] == 8
    assert meter["limits"]["output_tokens"] == 512
    assert 0 < meter["input_chars"] < 24000
