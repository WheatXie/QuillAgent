"""Lifecycle tests for the offline runner; no network adapter is constructed."""

from __future__ import annotations

import asyncio
import fcntl
import json
from pathlib import Path

import pytest
from eval import luna_batch


class FakeRunner:
    """Count fake runner calls and expose sanitized fake adapter records."""

    def __init__(self, result=None, records=None, error=None):
        self.adapter = type("FakeAdapter", (), {"records": records or []})()
        self.result = result or {
            "status": "complete",
            "answer": "fixture answer",
            "blind": {"gold": "secret"},
        }
        self.error = error
        self.calls = 0

    async def __call__(self, _task_id):
        """Return one fixture result or raise one fixture exception."""
        self.calls += 1
        if self.error:
            raise self.error("private error payload")
        return self.result


def good_call():
    """Return metadata matching one successful fake request."""
    return [
        {
            "status": "completed",
            "http_status": 200,
            "usage": {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
        }
    ]


def test_plan_is_offline_and_does_not_expose_questions_or_answers():
    """Show that the default plan only exposes suite sizes."""
    summary = luna_batch.plan()
    assert summary["live_requests"] == 0
    assert summary["task_counts"] == {"H": 36, "JMLR": 36, "astro": 36}
    assert "question" not in json.dumps(summary)
    assert luna_batch.main([]) == 0


def test_run_one_persists_redacted_result_and_unknown_fee(tmp_path: Path):
    """Persist one completion while dropping blind answers and fees."""
    runner = FakeRunner(records=good_call())
    result = luna_batch.run_one("H01-s1", tmp_path, runner, clock=lambda: 100.0)
    assert result["status"] == "complete" and runner.calls == 1
    saved = json.loads((tmp_path / "H01-s1.json").read_text())
    assert saved["fee"] is None and saved["fee_status"] == "unknown"
    assert saved["usage"]["total_tokens"] == 10
    assert "gold" not in json.dumps(saved)
    assert "private error payload" not in (tmp_path / "state.jsonl").read_text()
    with pytest.raises(FileExistsError, match="task_exists"):
        luna_batch.run_one("H01-s1", tmp_path, runner, clock=lambda: 162.0)


def test_cooldown_and_halted_ledger_block_next_task(tmp_path: Path):
    """Enforce the delay and stop after a failed task."""
    runner = FakeRunner(records=good_call())
    luna_batch.run_one("H01-s1", tmp_path, runner, clock=lambda: 100.0)
    with pytest.raises(RuntimeError, match="cooldown"):
        luna_batch.run_one("H02-s1", tmp_path, runner, clock=lambda: 160.9)
    luna_batch.run_one("H02-s1", tmp_path, runner, clock=lambda: 161.0)
    assert runner.calls == 2

    halted = tmp_path / "halted"
    failed = FakeRunner(records=[{"status": "rate_limited", "retry_after": "15"}])
    assert luna_batch.run_one("H03-s1", halted, failed)["halt"] is True
    with pytest.raises(RuntimeError, match="ledger_halted"):
        luna_batch.run_one("H04-s1", halted, runner)


def test_exception_and_missing_usage_are_redacted_and_halt(tmp_path: Path):
    """Keep a failure class but remove exception message and unknown usage."""
    runner = FakeRunner(records=good_call(), error=RuntimeError)
    result = luna_batch.run_one("JQ01-s1", tmp_path, runner)
    assert result["halt"] is True
    data = (tmp_path / "JQ01-s1.json").read_text()
    assert "private error payload" not in data
    assert "RuntimeError" in data
    saved = json.loads(data)
    assert saved["fee_status"] == "unknown"
    assert saved["usage"]["total_tokens"] == 10


def test_output_lock_excludes_parallel_owner(tmp_path: Path):
    """Reject a second task owner while another process holds the lock."""
    output = tmp_path / "shared"
    output.mkdir()
    lock_path = output / ".lock"
    with lock_path.open("a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="output_busy"):
            luna_batch.run_one("H01-s1", output, FakeRunner(records=good_call()))


def test_runner_timeout_is_halted(tmp_path: Path, monkeypatch):
    """Convert a timed out fake run into a halted result."""
    monkeypatch.setattr(luna_batch, "MAX_SECONDS", 0.001)

    async def slow(_task):
        await asyncio.sleep(0.02)

    slow.adapter = type("FakeAdapter", (), {"records": []})()
    result = luna_batch.run_one("astro-L01-6", tmp_path, slow)
    assert result["halt"] is True
    assert json.loads((tmp_path / "astro-L01-6.json").read_text())["status"] == "exception"
