"""Deterministic public-interface checks for the trial graph runner."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from eval.trial_graph import run_trial

from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings


class ScriptedModel:
    """Return prearranged completions without external calls."""

    def __init__(self, steps: Sequence[ToolCompletion]) -> None:
        self.steps = list(steps)
        self.messages: list[list[ToolChatMessage]] = []

    async def __call__(
        self,
        _settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """Capture the public graph request and return its next scripted response."""
        _ = tools
        self.messages.append(list(messages))
        return self.steps[min(len(self.messages) - 1, len(self.steps) - 1)]


class FailingModel:
    """Return one search action, then simulate a single transport failure."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(
        self,
        _settings: ModelSettings,
        _messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """Fail on the second graph turn so the first tool trace remains observable."""
        _ = tools
        self.calls += 1
        if self.calls == 1:
            return completion(call=("search_project", {"query": "synthetic fixture", "top_k": 1}))
        raise ConnectionError("synthetic offline failure")


def completion(*, text: str = "", call: tuple[str, dict[str, Any]] | None = None) -> ToolCompletion:
    """Build one scripted model completion."""
    calls = (
        ()
        if call is None
        else (ToolCallRequest(id=f"call-{len(text)}", name=call[0], arguments=json.dumps(call[1])),)
    )
    return ToolCompletion(
        text=text, reasoning="private reasoning omitted", tool_calls=calls, usage=None
    )


@pytest.mark.parametrize(
    ("pages", "expected_pages"),
    [
        (
            [
                "For a batch of eight, the Cobalt relay median latency was 41 ms in the local experiment."
            ],
            [1],
        ),
        (
            [
                "Cobalt relay cross-page section: the first page records the baseline. Median latency was 41 ms.",
                "Cobalt relay cross-page section: the second page records the follow-up. Median latency remained 41 ms.",
            ],
            [1, 2],
        ),
    ],
    ids=["single-page", "one-evidence-two-pages"],
)
def test_run_trial_uses_real_project_search_and_preserves_locatable_refs(
    tmp_path: Path, pages: list[str], expected_pages: list[int]
) -> None:
    """Search one synthetic page or one cross-page section and preserve its locators."""
    model = ScriptedModel(
        [
            completion(
                call=("search_project", {"query": "cobalt relay median latency", "top_k": 2})
            ),
            completion(
                text=json.dumps(
                    {
                        "answer": "The median was 41 ms [E1].",
                        "citations": ["E1"],
                        "evidence_insufficient": False,
                    }
                )
            ),
        ]
    )
    result = asyncio.run(
        run_trial(
            documents=[
                {
                    "id": "a11",
                    "name": "Synthetic-Relay.pdf",
                    "pages": pages,
                }
            ],
            question="What was the Cobalt relay median latency? Cite the source.",
            model=model,
            model_dir=tmp_path / "unused-model",
            work_dir=tmp_path,
            max_steps=1,
            embed_fn=fixed_embedding,
        )
    )

    assert result["status"] == "complete", result.get("reason")
    assert result["answer"] == "The median was 41 ms [E1].", result
    assert result["insufficient"] is False
    assert result["steps"] == 1
    assert (
        next(item for item in result["trace"] if item["kind"] == "terminal")["budget_triggered"]
        is True
    )
    assert result["refs"][0]["kind"] == "evidence"
    assert result["refs"][0]["file_id"] == "a11"
    assert [ref["page"] for ref in result["refs"]] == expected_pages, result["refs"]
    assert all(ref["locatable"] and ref["evidence_ids"] == ["E1"] for ref in result["refs"])
    assert result["refs"][0]["page"] == 1
    assert [item["tool"] for item in result["trace"] if item["kind"] == "action"] == [
        "search_project"
    ]
    action = next(item for item in result["trace"] if item["kind"] == "action")
    assert action["route"] == "混合检索"
    assert action["evidence_count"] == 1
    assert [location["evidence_id"] for location in action["locations"]] == [
        "E1" for _ in expected_pages
    ], action
    assert [location["page"] for location in action["locations"]] == expected_pages, action
    assert all(
        set(location)
        == {"evidence_id", "file_id", "parse_revision", "page", "line_start", "line_end"}
        for location in action["locations"]
    )
    assert "Cobalt relay" not in json.dumps(action["locations"])
    assert action["query_hash"]
    assert "Cobalt relay median latency was 41" not in json.dumps(result["trace"])
    assert result["blind"]["evidence_map"]["E1"]["file_id"] == "a11"
    blind_page = result["blind"]["evidence_map"]["E1"]["page"]
    if len(expected_pages) == 1:
        assert blind_page == 1
    else:
        assert blind_page in expected_pages


def test_run_trial_stops_at_approval_without_resuming_side_effect(tmp_path: Path) -> None:
    """Stop before the graph resumes an approval-gated write action."""
    model = ScriptedModel(
        [
            completion(call=("write_note", {"name": "summary.md", "content": "do not write"})),
        ]
    )
    result = asyncio.run(
        run_trial(
            documents=[
                {
                    "id": "a11",
                    "name": "Synthetic-Relay.pdf",
                    "pages": ["Unrelated synthetic paragraph."],
                }
            ],
            question="Write a note with the result.",
            model=model,
            model_dir=tmp_path / "unused-model",
            work_dir=tmp_path,
            embed_fn=fixed_embedding,
        )
    )

    assert result["status"] == "stopped"
    assert result["insufficient"] is None
    assert result["reason"] == "approval_required"
    assert len(model.messages) == 1
    assert not list(tmp_path.rglob("summary.md"))


def test_run_trial_records_model_failure_without_retry(tmp_path: Path) -> None:
    """Report interruption while retaining the successful tool action that preceded it."""
    model = FailingModel()
    result = asyncio.run(
        run_trial(
            documents=[
                {"id": "a11", "name": "Synthetic-Relay.pdf", "pages": ["Synthetic fixture only."]}
            ],
            question="What does the synthetic fixture contain?",
            model=model,
            model_dir=tmp_path / "unused-model",
            work_dir=tmp_path,
            embed_fn=fixed_embedding,
        )
    )

    assert result["status"] == "failed"
    assert result["insufficient"] is None
    assert result["reason"] == "ConnectionError"
    assert model.calls == 2
    assert result["steps"] == 1
    action = next(item for item in result["trace"] if item["kind"] == "action")
    assert action["route"] == "混合检索"
    assert action["locations"][0]["page"] == 1


def fixed_embedding(texts: list[str], _prefix: str) -> list[list[float]]:
    """Return fixed dimensional vectors so tests require no model assets."""
    assert texts
    return [[1.0] + [0.0] * 383 for _ in texts]
