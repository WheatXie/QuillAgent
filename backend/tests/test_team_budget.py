"""动态协作走真实流式接口与临时 SQLite，模型只用离线脚本。"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from test_agent_approval_stream import USAGE, _patch_agent_model, _ScriptedModel, _setup_env, line
from test_research_team import FORM, _ask, _client, _TeamModel

from quill_agent.agent import team, team_budget
from quill_agent.model_providers.client import ToolCallRequest, ToolCompletion


def _turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: Any
) -> tuple[dict[str, Any], _TeamModel]:
    env = _setup_env(tmp_path, monkeypatch)
    if overrides.pop("conflict", False):
        for file_id, score in ((env.file_a_id, 82), (env.file_b_id, 89)):
            doc = env.derived_dir / file_id / "blocks.json"
            data = json.loads(doc.read_text())
            quote = f"准确率为 {score}%。"
            data["blocks"][0].update(text=quote, lines=[line(70.0, 84.0, quote)])
            doc.write_text(json.dumps(data))
    if overrides.pop("duplicate", False):
        overrides.update(scope="file", file_id=env.file_a_id)
    model = _TeamModel(env, overrides.pop("fault", ""))
    if overrides.pop("sequential", False):
        model.planned.set()
    _patch_agent_model(monkeypatch, overrides.pop("script", model))

    async def run() -> dict[str, Any]:
        try:
            async with _client() as client:
                events = await _ask(
                    client,
                    f"/api/sessions/{env.session_id}",
                    {**FORM, "team_policy": "dynamic", **overrides},
                )
                assert events[-1]["type"] == "done"
                answer = events[-1]["assistant"]
                return {**answer["research_context"], "answer": answer["content"]}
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


def test_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """同指标不同值只标为待核，不直接断言结论矛盾。"""
    receipt, model = _turn(tmp_path, monkeypatch, conflict=True)
    assert receipt["team"]["conflicts"] == [[1, 2]]
    assert "潜在冲突" in model.main_view
    assert "潜在冲突" in receipt["answer"]
    assert "准确率" not in json.dumps(receipt["team"], ensure_ascii=False)


def test_dependent_duplicate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """单篇依赖复核不把同一处材料包装为两份。"""
    receipt, model = _turn(
        tmp_path, monkeypatch, duplicate=True, sequential=True, content="核验 GPU SRAM 的说法"
    )
    report = receipt["team"]
    assert report["strategy"] == "dependent" and model.child_calls == 2
    assert report["branches"][1]["depends_on"] == ["evidence_scout"]
    assert report["duplicates"] == report["registered"] == 1
    assert report["conflicts"] == [] and "[E2]" not in model.main_view


def test_provider_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """主模型未返回用量时不能把分支总和当作全轮已知花费。"""
    receipt, _ = _turn(tmp_path, monkeypatch, fault="pause")
    assert receipt["turn_budget"]["stop"] == "timeout"
    assert receipt["turn_budget"]["outputs"] == [10, 10, None]
    assert receipt["team"]["tokens"] == 60 and receipt["total_tokens"] is None


def test_single_tool_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """允许的首次批次计量，下一批超过剩余额度就整体阻止。"""
    monkeypatch.setitem(team_budget.LIMITS, "tools", 2)
    call = ToolCallRequest("read", "list_files", "{}")
    script = _ScriptedModel(
        [ToolCompletion("", "", (call,), USAGE), ToolCompletion("", "", (call, call), USAGE)]
    )
    receipt, _ = _turn(tmp_path, monkeypatch, team=False, script=script)
    assert receipt["turn_budget"]["stop"] == "budget"
    assert script.call_count == 2 and receipt["turn_budget"]["tools"] == 1
    assert "缩小问题范围" in receipt["answer"]


def test_output_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """上游无视单次输出上限时，不派发其中的工具动作。"""
    call = ToolCallRequest("read", "list_files", "{}")
    script = _ScriptedModel(
        [ToolCompletion("", "", (call,), {**USAGE, "completion_tokens": 513, "total_tokens": 533})]
    )
    receipt, _ = _turn(tmp_path, monkeypatch, team=False, script=script)
    meter = receipt["turn_budget"]
    assert meter["stop"] == "budget" and meter["outputs"] == [513] and meter["tools"] == 0


def test_parent_conflict_after_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """超时后仅以主助手重新读取的原文提示差异，分支不领回证据。"""
    respond = _TeamModel.__call__

    async def read_both(model: _TeamModel, *args: Any, **kwargs: Any) -> ToolCompletion:
        reply = await respond(model, *args, **kwargs)
        if model.closed and "主助手独立" in model.main_view:
            calls = tuple(
                ToolCallRequest(key, "read_file", json.dumps({"file_id": key}))
                for key in (model.env.file_a_id, model.env.file_b_id)
            )
            return ToolCompletion("", "", calls, USAGE)
        return reply

    monkeypatch.setattr(team, "BRANCH_SECONDS", 0.2)
    monkeypatch.setattr(_TeamModel, "__call__", read_both)
    receipt, _ = _turn(tmp_path, monkeypatch, fault="timeout", conflict=True)
    report = receipt["team"]
    assert receipt["registered"] == 2 and report["registered"] == 0
    assert all(not branch["evidence_ids"] for branch in report["branches"])
    assert report["conflicts"] == [[1, 2]]
    assert "协作核对超时" in receipt["answer"] and "潜在冲突" in receipt["answer"]
