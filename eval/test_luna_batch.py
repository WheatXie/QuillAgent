"""Lifecycle tests for the offline runner; no network adapter is constructed."""

from __future__ import annotations

import asyncio
import fcntl
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from eval import luna_batch, luna_papers
from eval.holdout_score import score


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
    assert summary["task_counts"] == {"H": 36, "JMLR": 36, "astro": 40}
    registration = json.loads(
        (luna_batch.ROOT / "eval/registrations/luna-batch.v1.json").read_text()
    )
    assert luna_batch.suites() == registration["registered_order"]
    assert "question" not in json.dumps(summary)
    assert luna_batch.main([]) == 0


def test_unregistered_id_is_rejected_before_runner(tmp_path: Path):
    """Require membership in the immutable registered sequence, not just a regex."""
    runner = FakeRunner(records=good_call())
    with pytest.raises(ValueError, match="unregistered_task_id"):
        luna_batch.run_one("astro-L01-6", tmp_path, runner)
    assert runner.calls == 0


def test_registered_id_cannot_skip_the_fixed_order(tmp_path: Path):
    """Reject a valid later task when the output series has not reached it."""
    runner = FakeRunner(records=good_call())
    with pytest.raises(RuntimeError, match="out_of_order_task"):
        luna_batch.run_one("H02-s1", tmp_path, runner)
    assert runner.calls == 0


def test_suite_transition_waits_for_the_registered_suite_to_finish(tmp_path: Path):
    """Permit the next suite only after the prior registered sequence closes."""
    runner = FakeRunner(records=good_call())
    luna_batch.run_one("H01-s1", tmp_path, runner, clock=lambda: 100.0)
    with pytest.raises(RuntimeError, match="suite_mismatch"):
        luna_batch.run_one("JQ01-s1", tmp_path, runner, clock=lambda: 161.0)


def test_complete_suite_can_resume_at_next_registered_suite(tmp_path: Path):
    """Allow one ledger to move from complete H order to the first JMLR task."""
    tasks = luna_batch.suites()["H"]
    for index, task_id in enumerate(tasks):
        luna_batch.run_one(
            task_id,
            tmp_path,
            FakeRunner(records=good_call()),
            clock=lambda index=index: 100.0 + index * luna_batch.COOLDOWN_SECONDS,
        )
    result = luna_batch.run_one(
        "JQ01-s1",
        tmp_path,
        FakeRunner(records=good_call()),
        clock=lambda: 100.0 + len(tasks) * luna_batch.COOLDOWN_SECONDS,
    )
    assert result["status"] == "complete"


def test_jmlr_pdf_manifest_comes_from_pinned_dataset(tmp_path: Path, monkeypatch):
    """Use dataset source filenames and hashes as the paper manifest authority."""
    specs = json.loads((luna_batch.ROOT / "eval/datasets/jmlr-cross.v1.json").read_text())[
        "sources"
    ]
    by_file = {item["file"]: item["sha256"] for item in specs}
    pages_by_file = {item["file"]: item["pages"] for item in specs}
    opened = []

    class Page:
        def get_text(self, *_args: object, **_kwargs: object) -> str:
            return "local fake page"

    class Pdf:
        def __init__(self, count):
            self.count = count

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def __iter__(self):
            return iter([Page() for _ in range(self.count)])

    def fake_open(path):
        opened.append(Path(path))
        return Pdf(pages_by_file[Path(path).name])

    monkeypatch.setitem(sys.modules, "pymupdf", SimpleNamespace(open=fake_open))
    monkeypatch.setattr(luna_papers, "_sha", lambda path: by_file[Path(path).name])
    docs = luna_papers._documents("jmlr", luna_batch.ROOT, tmp_path)
    assert [Path(path).name for path in opened] == [item["file"] for item in specs]
    assert [doc["id"] for doc in docs] == [item["key"] for item in specs]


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
    failed = FakeRunner(records=[{"status": "rate_limited", "retry_after": "90"}])
    assert luna_batch.run_one("H01-s1", halted, failed, clock=lambda: 100.0)["halt"] is True
    row = json.loads((halted / "state.jsonl").read_text().splitlines()[-1])
    assert row["next_allowed"] == 191
    with pytest.raises(RuntimeError, match="ledger_halted"):
        luna_batch.run_one("H02-s1", halted, runner)


def test_exception_is_redacted_and_preserves_known_usage(tmp_path: Path):
    """Keep a failure class, drop message text, and retain observed token values."""
    runner = FakeRunner(records=good_call(), error=RuntimeError)
    result = luna_batch.run_one("JQ01-s1", tmp_path, runner)
    assert result["halt"] is True
    data = (tmp_path / "JQ01-s1.json").read_text()
    assert "private error payload" not in data
    assert "RuntimeError" in data
    saved = json.loads(data)
    assert saved["fee_status"] == "unknown"
    assert saved["usage"]["total_tokens"] == 10


def test_partial_usage_keeps_per_call_values_and_unknown_aggregate():
    """Do not label a partial token sum as the batch total."""
    calls, totals = luna_batch._usage(
        [
            {
                "status": "completed",
                "usage": {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
            },
            {"status": "completed", "usage": {"input_tokens": 5}},
        ]
    )
    assert calls[0]["usage"]["total_tokens"] == 10
    assert calls[1]["usage"] == {"input_tokens": 5}
    assert totals == {"input_tokens": 12, "output_tokens": None, "total_tokens": None}


def test_saved_sanitized_refs_are_readable_by_holdout_scorer(tmp_path: Path):
    """Persist locator-only refs that the registered scorer accepts as input."""
    runner = FakeRunner(
        result={
            "status": "complete",
            "answer": "fixture",
            "insufficient": False,
            "refs": [
                {
                    "kind": "evidence",
                    "evidence_ids": ["E1"],
                    "file_id": "S1",
                    "page": 1,
                    "parse_revision": 1,
                    "block_id": "S1-p1",
                    "locatable": True,
                    "line_start": 1,
                    "line_end": 2,
                    "excerpt": "must not persist",
                    "file_name": "must-not-persist.pdf",
                }
            ],
        },
        records=good_call(),
    )
    luna_batch.run_one("H01-s1", tmp_path, runner)
    saved = json.loads((tmp_path / "H01-s1.json").read_text())["result"]
    assert saved["refs"] == [
        {
            "kind": "evidence",
            "evidence_ids": ["E1"],
            "file_id": "S1",
            "page": 1,
            "parse_revision": 1,
            "block_id": "S1-p1",
            "locatable": True,
            "line_start": 1,
            "line_end": 2,
        }
    ]
    assert "must not persist" not in json.dumps(saved)
    checked = score("H01", saved["answer"], saved["refs"], insufficient=saved["insufficient"])
    assert checked["passed"] is False


def test_halted_task_returns_nonzero_from_cli(monkeypatch, tmp_path: Path):
    """Expose the stop state through the CLI exit code without making a request."""
    monkeypatch.setenv("FOLIO_EVAL_MODEL_KEY", "fake-only")
    monkeypatch.setattr(
        luna_batch, "run_one", Mock(return_value={"halt": True, "status": "exception"})
    )
    assert luna_batch.main(["H01-s1", "--live", "--output", str(tmp_path)]) == 2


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

    class SlowRunner:
        adapter = type("FakeAdapter", (), {"records": []})()

        async def __call__(self, _task: str) -> None:
            await asyncio.sleep(0.02)

    slow = SlowRunner()
    result = luna_batch.run_one("astro-L01-30", tmp_path, slow)
    assert result["halt"] is True
    assert json.loads((tmp_path / "astro-L01-30.json").read_text())["status"] == "exception"
