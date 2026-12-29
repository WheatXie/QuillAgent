"""动态协作走真实流式接口与临时 SQLite，模型只用离线脚本。"""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_agent_approval_stream import _patch_agent_model, _setup_env
from test_research_team import FORM, _ask, _client, _TeamModel

from quill_agent.agent import team, team_budget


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


def test_parallel_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """两个助手各自选取文献，各用一次模型，主助手另行核验。"""
    receipt, model = _turn(tmp_path, monkeypatch)
    report, meter = receipt["team"], receipt["turn_budget"]
    assert report["strategy"] == "parallel" and "fallback" not in report
    assert model.child_calls == report["calls"] == 2
    assert (meter["calls"], meter["tools"], meter["tokens"]) == (3, 2, 90)
    assert [b["evidence_ids"] for b in report["branches"]] == [[1], [2]]
    for branch in report["branches"]:
        assert branch["status"] == "completed"
        assert branch["meter"]["tokens"] == 30
        assert branch["meter"]["tools"] == branch["meter"]["calls"] == 1
    assert "[E1]" in model.main_view and "[E2]" in model.main_view


@pytest.mark.parametrize("fault", ["write_note", "run_python", "delegate", "timeout"])
def test_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    """越权或超时整组退回，丢弃所有候选但保留已派发成本。"""
    monkeypatch.setattr(team, "BRANCH_SECONDS", 0.2)
    receipt, model = _turn(tmp_path, monkeypatch, fault=fault)
    report = receipt["team"]
    assert report["strategy"] == "single" and report["registered"] == 0
    assert "主助手独立" in model.main_view and "[E1]" not in model.main_view
    assert receipt["turn_budget"]["tools"] == 1
    assert report["calls"] == 2 and receipt["turn_budget"]["calls"] == 3
    assert all(not b["evidence_ids"] for b in report["branches"])
    if fault == "timeout":
        assert model.closed == 1 and report["fallback"] == "timeout"
        assert report["tokens"] is receipt["total_tokens"] is None
    else:
        assert report["fallback"] == "unavailable"


def test_keep_parent_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """剩三次请求时不拆分，给主助手留出取证和终答。"""
    monkeypatch.setitem(team_budget.LIMITS, "calls", 3)
    receipt, model = _turn(tmp_path, monkeypatch)
    assert model.child_calls == 0 and receipt["team"]["fallback"] == "budget"
    assert receipt["turn_budget"]["calls"] == 1
