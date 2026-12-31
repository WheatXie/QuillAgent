"""Offline contracts for the injected final-read experiment."""

from __future__ import annotations

# ruff: noqa: ANN401, ARG005, D103
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import luna_read


def test_plan_keeps_original_case_pairs_and_marks_shared_samples(tmp_path: Path) -> None:
    snapshot_path = tmp_path / "eval/report/context/tools.json"
    snapshot_path.parent.mkdir(parents=True)
    snapshot_path.write_text(
        json.dumps(
            {
                "questions": {
                    f"{qid}-synthetic": {
                        "calls": [{"name": "read_file", "output": "synthetic"}],
                        "registry": {"entries": []},
                    }
                    for qid in ("q11", "q12", "q13", "q14", "q20", "q23", "q24")
                }
            }
        ),
        encoding="utf-8",
    )
    plan = luna_read.prepare(tmp_path)
    by_group: dict[str, set[str]] = {}
    for row in plan:
        for group in row["groups"]:
            by_group.setdefault(group, set()).add(row["run_id"])

    assert {name: len(rows) for name, rows in by_group.items()} == {
        "prefix_current": 10,
        "previous_current": 6,
        "anchors": 10,
    }
    assert all(row["question_trace_group"] for row in plan)
    assert sum(row["reused_across_groups"] for row in plan) == 6
    assert len({row["run_id"] for row in plan}) == len(plan)


def test_run_cell_calls_external_reader_once_and_returns_redacted_scores(
    tmp_path: Path, monkeypatch: Any
) -> None:
    calls: list[tuple[Any, ...]] = []
    seen_policies: list[str] = []

    async def caller(settings: Any, messages: Any, *, tools: Any = None) -> Any:
        calls.append((settings, list(messages), tools))
        return SimpleNamespace(text="answer [E1]", reasoning="", tool_calls=(), usage=None)

    synthetic_case = {
        "calls": [{"name": "read_file", "args": {}, "output": "synthetic quote"}],
        "registry": {"entries": []},
    }
    question = SimpleNamespace(
        id="q11-synthetic", question="Where is the synthetic result?", expected=None
    )
    dataset = SimpleNamespace(questions=[question])
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": question.question},
        {
            "role": "tool",
            "name": "read_file",
            "content": "synthetic quote /Users/example/private.pdf",
        },
    ]
    monkeypatch.setattr(
        luna_read,
        "_load_inputs",
        lambda _: (
            dataset,
            {"questions": {"q11-synthetic": synthetic_case}, "files": {}},
            {"audit": {"safe": True, "local_path_messages": 1}, "lookup": {}},
        ),
    )

    def simulate(policy: str, *_args: Any, **_kwargs: Any) -> tuple[Any, dict[str, int]]:
        seen_policies.append(policy)
        return messages, {"final_chars": 15, "peak_tool_chars": 15}

    monkeypatch.setattr(luna_read, "simulate", simulate)
    monkeypatch.setattr(
        luna_read,
        "mark_anchors",
        lambda history, _registry: [
            {**message, "content": (message.get("content") or "") + " ⟦source⟧"}
            if message["role"] == "tool"
            else message
            for message in history
        ],
    )
    monkeypatch.setattr(luna_read, "_verify_final_answer", lambda *args, **kwargs: ("safe", [], []))
    monkeypatch.setattr(
        luna_read, "_match_gold_evidences", lambda *args, **kwargs: (("e1",), True, 1.0)
    )
    monkeypatch.setattr(luna_read, "_resolve_cited_locators", lambda *args, **kwargs: [])

    result = asyncio.run(luna_read.run_cell("q11|current", caller, tmp_path))

    assert result["status"] == "complete", result
    assert result["measurements"]["complete_evidence"] is True
    assert result["measurements"]["trajectory_frozen"] is True
    assert result["measurements"]["new_answer"] is True
    assert len(calls) == 1 and calls[0][2] is None
    assert calls[0][0].model == "injected"
    assert any(message.get("content") == question.question for message in calls[0][1])
    assert "answer" not in result
    assert result["measurements"]["redacted_path_messages"] == 1
    assert "/Users/" not in str(calls[0][1])

    marked = asyncio.run(luna_read.run_cell("q11|current_marked", caller, tmp_path))

    assert marked["status"] == "complete"
    assert marked["measurements"]["anchor_changed"] is True
    assert marked["measurements"]["anchor_marks"] == 1
    assert seen_policies == ["current", "current"]
    assert any("⟦source⟧" in (message.get("content") or "") for message in calls[1][1])


def test_model_error_is_missing_and_stops_batch_without_exposing_exception(
    tmp_path: Path, monkeypatch: Any
) -> None:
    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise ConnectionError("do not echo private exception")

    question = SimpleNamespace(id="q11-synthetic", question="Question", expected=None)
    monkeypatch.setattr(
        luna_read,
        "_load_inputs",
        lambda _: (
            SimpleNamespace(questions=[question]),
            {
                "questions": {"q11-synthetic": {"calls": [], "registry": {"entries": []}}},
                "files": {},
            },
            {"audit": {}, "lookup": {}},
        ),
    )

    result = asyncio.run(luna_read.run_cell("q11|current", broken, tmp_path))

    assert result["status"] == "missing"
    assert result["halt_batch"] is True
    assert "do not echo" not in str(result)


def test_model_tool_continuation_is_partial_and_stops_batch(
    tmp_path: Path, monkeypatch: Any
) -> None:
    async def continuing(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(text="", tool_calls=(object(),), reasoning="", usage=None)

    question = SimpleNamespace(id="q11-synthetic", question="Question", expected=None)
    monkeypatch.setattr(
        luna_read,
        "_load_inputs",
        lambda _: (
            SimpleNamespace(questions=[question]),
            {
                "questions": {"q11-synthetic": {"calls": [], "registry": {"entries": []}}},
                "files": {},
            },
            {"audit": {}, "lookup": {}},
        ),
    )

    result = asyncio.run(luna_read.run_cell("q11|current", continuing, tmp_path))

    assert result["status"] == "partial"
    assert result["halt_batch"] is True


def test_empty_model_reply_is_missing_and_stops_batch(tmp_path: Path, monkeypatch: Any) -> None:
    async def empty(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(text="", tool_calls=(), reasoning="", usage=None)

    question = SimpleNamespace(id="q11-synthetic", question="Question", expected=None)
    monkeypatch.setattr(
        luna_read,
        "_load_inputs",
        lambda _: (
            SimpleNamespace(questions=[question]),
            {
                "questions": {"q11-synthetic": {"calls": [], "registry": {"entries": []}}},
                "files": {},
            },
            {"audit": {}, "lookup": {}},
        ),
    )

    result = asyncio.run(luna_read.run_cell("q11|current", empty, tmp_path))

    assert result["status"] == "missing" and result["halt_batch"] is True
