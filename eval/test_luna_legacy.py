"""Offline contract checks for the legacy one-question adapter."""

from __future__ import annotations

import asyncio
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
                    steps=2,
                    approval_approved=0,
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
    assert captured["model_caller"] is not None
    assert captured["rerank_fn"] is None
    assert captured["config"].max_steps == 6
    assert captured["config"].auto_approve is False
    assert captured["config"].questions == ("q01",)
    assert captured["config"].runs_dir == tmp_path
    assert captured["embed_fn"] is not None
