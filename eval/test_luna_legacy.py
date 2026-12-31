"""Offline contract checks for the legacy one-question adapter."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import eval.luna_legacy as legacy
import pytest


class Caller:
    """Fail loudly if the contract test accidentally invokes a model."""

    async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
        """Reject accidental calls in this offline unit test."""
        raise AssertionError("the test stub must not be called")


def test_run_ids_are_fixed_and_invalid_ids_fail_before_io(tmp_path: Path) -> None:
    """Reject unknown cells without touching the supplied paths."""
    with pytest.raises(ValueError, match="unknown run_id"):
        asyncio.run(legacy.run_cell("legacy-held-q99", Caller(), tmp_path, tmp_path, tmp_path))


def test_adapter_injects_offline_e5_no_rerank_and_six_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pin model, step, approval, dataset, snapshot, and reranker settings."""
    captured: dict[str, Any] = {}

    async def fake_run_agent_eval(**kwargs: Any) -> Any:  # noqa: ANN401
        captured.update(kwargs)
        return SimpleNamespace(
            questions=(
                SimpleNamespace(
                    question_id="q01-cross-paper-ae-pretraining-vs-vae",
                    final_answer="stub answer",
                    outcome="answer",
                    abstain_correct=None,
                    strict_abstain_passed=None,
                    semantic_abstain_passed=None,
                    steps=2,
                    approval_approved=0,
                    approval_rejected=0,
                    approval_triggered=1,
                    tool_calls_total=1,
                    valid_ref_count=0,
                    forged_citation_count=0,
                    numeric_passed=None,
                    numeric_matched_values=(),
                    retrieved_set_satisfied=True,
                    cited_set_satisfied=False,
                    tool_trace=[{"name": "search_project"}],
                    final_refs=[],
                ),
            ),
        )

    monkeypatch.setattr(legacy, "run_agent_eval", fake_run_agent_eval)
    monkeypatch.setattr(legacy, "_local_embedder", lambda _path: object())
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-dev-q01", Caller(), tmp_path / "e5", tmp_path, tmp_path)
    )

    assert result["status"] == "complete", result
    assert result["summary"]["answer_state"] == "answer"
    assert captured["model_caller"] is not None
    assert captured["rerank_fn"] is None
    assert captured["config"].max_steps == 6
    assert captured["config"].auto_approve is False
    assert captured["config"].questions == ("q01",)
    assert captured["config"].runs_dir == tmp_path
    assert captured["embed_fn"] is not None


def test_model_failure_is_reported_as_model_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not turn an injected model exception into a completed refusal."""

    async def fail_in_model(**kwargs: Any) -> Any:  # noqa: ANN401
        await kwargs["model_caller"](None, [], tools=None)

    class BrokenCaller:
        """Raise a synthetic transport failure without a network request."""

        async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            """Simulate one failed model invocation."""
            raise ConnectionError("synthetic")

    monkeypatch.setattr(legacy, "run_agent_eval", fail_in_model)
    monkeypatch.setattr(legacy, "_local_embedder", lambda _path: object())
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-dev-q01", BrokenCaller(), tmp_path / "e5", tmp_path, tmp_path)
    )

    assert result == {
        "status": "missing",
        "reason": "model_call_failed",
        "stage": "model",
        "halt_batch": True,
        "model_errors": 1,
    }


def test_caught_model_failure_latches_caller_and_is_still_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner that catches errors cannot retry the injected caller."""
    calls = 0

    class BrokenCaller:
        async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401
            nonlocal calls
            calls += 1
            raise ConnectionError("private upstream detail")

    async def fake_run_agent_eval(**kwargs: Any) -> Any:  # noqa: ANN401
        for _ in range(2):
            with suppress(Exception):
                await kwargs["model_caller"](None, [], tools=None)
        return SimpleNamespace(
            questions=(
                SimpleNamespace(
                    question_id="q01-cross-paper-ae-pretraining-vs-vae",
                    final_answer=legacy.NO_EVIDENCE_REPLY,
                    outcome="abstain",
                    abstain_correct=True,
                    strict_abstain_passed=True,
                    semantic_abstain_passed=True,
                    steps=1,
                    approval_approved=0,
                    approval_rejected=0,
                    tool_calls_total=0,
                    valid_ref_count=0,
                    forged_citation_count=0,
                    numeric_passed=None,
                    numeric_matched_values=(),
                    retrieved_set_satisfied=False,
                    cited_set_satisfied=False,
                    tool_trace=[],
                    final_refs=[],
                ),
            ),
        )

    monkeypatch.setattr(legacy, "run_agent_eval", fake_run_agent_eval)
    monkeypatch.setattr(legacy, "_local_embedder", lambda _path: object())
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-dev-q01", BrokenCaller(), tmp_path / "e5", tmp_path, tmp_path)
    )

    assert calls == 1
    assert result["status"] == "missing" and result["halt_batch"] is True
    assert "private upstream detail" not in str(result)


def test_recovered_terminal_answer_after_tool_failure_remains_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real terminal answer remains scoreable after a recovered tool error."""

    async def fake_run_agent_eval(**_kwargs: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(
            questions=(
                SimpleNamespace(
                    question_id="q01-cross-paper-ae-pretraining-vs-vae",
                    final_answer="grounded answer",
                    outcome="answer",
                    abstain_correct=None,
                    strict_abstain_passed=None,
                    semantic_abstain_passed=None,
                    steps=2,
                    approval_approved=0,
                    approval_rejected=0,
                    tool_calls_total=2,
                    valid_ref_count=1,
                    forged_citation_count=0,
                    numeric_passed=None,
                    numeric_matched_values=(),
                    retrieved_set_satisfied=True,
                    cited_set_satisfied=True,
                    tool_trace=[{"name": "read_file", "error": "temporary failure"}],
                    final_refs=[],
                ),
            ),
        )

    monkeypatch.setattr(legacy, "run_agent_eval", fake_run_agent_eval)
    monkeypatch.setattr(legacy, "_local_embedder", lambda _path: object())
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-dev-q01", Caller(), tmp_path / "e5", tmp_path, tmp_path)
    )

    assert result["status"] == "complete"
    assert result["summary"]["failed_tools"] == 1


def test_pipeline_failure_is_failed_and_halts_without_echoing_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local pipeline faults halt the batch without exposing exception details."""

    def fail_embedder(_path: Path) -> Any:  # noqa: ANN401
        raise RuntimeError("private local path detail")

    monkeypatch.setattr(legacy, "_local_embedder", fail_embedder)
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-dev-q01", Caller(), tmp_path / "e5", tmp_path, tmp_path)
    )

    assert result["status"] == "failed" and result["halt_batch"] is True
    assert "private local path detail" not in str(result)


def test_intentional_terminal_refusal_keeps_legacy_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A completed abstention keeps its existing score path."""

    async def fake_run_agent_eval(**_kwargs: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(
            questions=(
                SimpleNamespace(
                    question_id="q22-abstain-transformer-training-kwh-carbon",
                    final_answer=legacy.NO_EVIDENCE_REPLY,
                    outcome="abstain",
                    abstain_correct=True,
                    strict_abstain_passed=True,
                    semantic_abstain_passed=True,
                    steps=1,
                    approval_approved=0,
                    approval_rejected=0,
                    tool_calls_total=1,
                    valid_ref_count=0,
                    forged_citation_count=0,
                    numeric_passed=None,
                    numeric_matched_values=(),
                    retrieved_set_satisfied=False,
                    cited_set_satisfied=False,
                    tool_trace=[],
                    final_refs=[],
                ),
            ),
        )

    monkeypatch.setattr(legacy, "run_agent_eval", fake_run_agent_eval)
    monkeypatch.setattr(legacy, "_local_embedder", lambda _path: object())
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-held-q22", Caller(), tmp_path / "e5", tmp_path, tmp_path)
    )

    assert result["status"] == "complete" and result["halt_batch"] is False
    assert result["summary"]["strict_abstain_passed"] is True


def test_refusal_and_rejected_approval_are_not_counted_as_tool_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep graph refusal, approval rejection, and failed tools distinct."""

    async def fake_run_agent_eval(**_kwargs: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(
            questions=(
                SimpleNamespace(
                    question_id="q22-abstain-transformer-training-kwh-carbon",
                    final_answer=legacy.NO_EVIDENCE_REPLY,
                    outcome="abstain",
                    abstain_correct=True,
                    strict_abstain_passed=True,
                    semantic_abstain_passed=True,
                    steps=1,
                    approval_approved=0,
                    approval_rejected=1,
                    tool_calls_total=1,
                    valid_ref_count=0,
                    forged_citation_count=0,
                    numeric_passed=None,
                    numeric_matched_values=(),
                    retrieved_set_satisfied=False,
                    cited_set_satisfied=False,
                    tool_trace=[{"name": "write_note", "error": "user_rejected"}],
                    final_refs=[],
                ),
            ),
        )

    monkeypatch.setattr(legacy, "run_agent_eval", fake_run_agent_eval)
    monkeypatch.setattr(legacy, "_local_embedder", lambda _path: object())
    (tmp_path / "e5").mkdir()
    result = asyncio.run(
        legacy.run_cell("legacy-held-q22", Caller(), tmp_path / "e5", tmp_path, tmp_path)
    )

    assert result["status"] == "partial"
    assert result["reason"] == "approval_rejected"
    assert result["summary"]["answer_state"] == "no_evidence_reply"
    assert result["summary"]["strict_abstain_passed"] is True
    assert result["summary"]["failed_tools"] == 0
