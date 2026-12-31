"""Offline contracts for the one-question legacy adapter."""

from __future__ import annotations

# ruff: noqa: ANN401, D101, D102, D103
import asyncio
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import eval.luna_legacy as legacy
import pytest


class Caller:
    async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("unexpected model call")


def row(**changes: Any) -> SimpleNamespace:
    defaults = {
        "question_id": "q01-cross-paper-ae-pretraining-vs-vae",
        "final_answer": "grounded answer",
        "outcome": "answer",
        "abstain_correct": None,
        "strict_abstain_passed": None,
        "semantic_abstain_passed": None,
        "steps": 2,
        "approval_approved": 0,
        "approval_rejected": 0,
        "tool_calls_total": 1,
        "valid_ref_count": 1,
        "forged_citation_count": 0,
        "numeric_passed": None,
        "numeric_matched_values": (),
        "retrieved_set_satisfied": True,
        "cited_set_satisfied": True,
        "tool_trace": [],
        "final_refs": [],
    }
    return SimpleNamespace(**(defaults | changes))


def install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: Any) -> Path:
    monkeypatch.setattr(legacy, "run_agent_eval", runner)
    monkeypatch.setattr(legacy, "_local_embedder", lambda _path: object())
    model_dir = tmp_path / "e5"
    model_dir.mkdir(exist_ok=True)
    return model_dir


def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runner: Any, caller: Any = None) -> dict:
    model_dir = install(monkeypatch, tmp_path, runner)
    return asyncio.run(
        legacy.run_cell("legacy-dev-q01", caller or Caller(), model_dir, tmp_path, tmp_path)
    )


def test_run_ids_are_fixed_and_invalid_ids_fail_before_io(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown run_id"):
        asyncio.run(legacy.run_cell("legacy-held-q99", Caller(), tmp_path, tmp_path, tmp_path))


def test_adapter_injects_offline_e5_no_rerank_and_six_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    async def runner(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return SimpleNamespace(questions=(row(),))

    result = run(monkeypatch, tmp_path, runner)
    assert result["status"] == "complete" and result["summary"]["answer_state"] == "answer"
    assert captured["model_caller"] and captured["embed_fn"] and captured["rerank_fn"] is None
    assert captured["config"].max_steps == 6 and not captured["config"].auto_approve
    assert captured["config"].questions == ("q01",) and captured["config"].runs_dir == tmp_path


def test_model_failure_is_missing_and_halts_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def runner(**kwargs: Any) -> Any:
        await kwargs["model_caller"](None, [], tools=None)

    class Broken:
        async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionError("synthetic secret detail")

    result = run(monkeypatch, tmp_path, runner, Broken())
    assert result["status"] == "missing" and result["halt_batch"]
    assert result["stage"] == "model" and "synthetic secret" not in str(result)


def test_caught_model_failure_latches_caller_and_stays_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    class Broken:
        async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise ConnectionError("private upstream detail")

    async def runner(**kwargs: Any) -> Any:
        for _ in range(2):
            with suppress(Exception):
                await kwargs["model_caller"](None, [], tools=None)
        return SimpleNamespace(questions=(row(final_answer=legacy.NO_EVIDENCE_REPLY),))

    result = run(monkeypatch, tmp_path, runner, Broken())
    assert calls == 1 and result["status"] == "missing" and result["halt_batch"]
    assert "private upstream detail" not in str(result)


@pytest.mark.parametrize(
    ("answer", "tool_trace", "expected_status"),
    [
        ("grounded answer", [{"name": "read_file", "error": "temporary failure"}], "complete"),
        (legacy.NO_EVIDENCE_REPLY, [], "complete"),
        (legacy.NO_EVIDENCE_REPLY, [{"name": "write_note", "error": "user_rejected"}], "partial"),
    ],
)
def test_terminal_answer_tool_recovery_and_approval_remain_distinct(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    tool_trace: list[dict[str, str]],
    expected_status: str,
) -> None:
    refusal = answer == legacy.NO_EVIDENCE_REPLY
    result = run(
        monkeypatch,
        tmp_path,
        lambda **_: asyncio.sleep(
            0,
            result=SimpleNamespace(
                questions=(
                    row(
                        final_answer=answer,
                        outcome="abstain" if refusal else "answer",
                        abstain_correct=True if refusal else None,
                        strict_abstain_passed=True if refusal else None,
                        semantic_abstain_passed=True if refusal else None,
                        approval_rejected=int(tool_trace[-1].get("error") == "user_rejected")
                        if tool_trace
                        else 0,
                        tool_trace=tool_trace,
                    ),
                )
            ),
        ),
    )
    assert result["status"] == expected_status
    if refusal:
        assert result["summary"]["strict_abstain_passed"] is True
    if expected_status == "complete" and tool_trace:
        assert result["summary"]["failed_tools"] == 1


def test_pipeline_exception_is_failed_and_halts_without_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_path: Path) -> Any:
        raise RuntimeError("private local path detail")

    monkeypatch.setattr(legacy, "_local_embedder", broken)
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-dev-q01", Caller(), tmp_path / "e5", tmp_path, tmp_path)
    )
    assert result["status"] == "failed" and result["halt_batch"]
    assert "private local path detail" not in str(result)
