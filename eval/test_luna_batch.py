"""Lifecycle tests for the offline runner; no network adapter is constructed."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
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
    assert summary["registration"] == "luna-batch.v2"
    assert summary["task_counts"] == {"H": 36, "JMLR": 36, "astro": 40}
    registration = json.loads(
        (luna_batch.ROOT / "eval/registrations/luna-batch.v1.json").read_text()
    )
    assert luna_batch.suites() == registration["registered_order"]
    assert "question" not in json.dumps(summary)
    assert luna_batch.main([]) == 0


def test_guarded_adapter_hash_is_accepted(monkeypatch):
    """Accept only the registered guarded adapter revision alongside the original."""
    registration = json.loads(
        (luna_batch.ROOT / "eval/registrations/luna-batch.v1.json").read_text()
    )
    original = luna_batch._sha
    adapter_path = luna_batch.ROOT / "eval/luna_responses.py"

    def guarded_hash(path: Path) -> str:
        return registration["guarded_adapter_sha256"] if path == adapter_path else original(path)

    monkeypatch.setattr(luna_batch, "_sha", guarded_hash)
    assert len(luna_batch.suites()["H"]) == 36


def test_unknown_adapter_hash_is_rejected(monkeypatch):
    """Reject adapter revisions outside the original and guarded pair."""
    original = luna_batch._sha
    adapter_path = luna_batch.ROOT / "eval/luna_responses.py"
    monkeypatch.setattr(
        luna_batch,
        "_sha",
        lambda path: "0" * 64 if path == adapter_path else original(path),
    )
    with pytest.raises(ValueError, match="adapter_mismatch"):
        luna_batch.suites()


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


def test_suite_sequences_can_interleave_under_one_global_cooldown(tmp_path: Path):
    """Allow H01, JQ01, H02 while maintaining each suite's registered prefix."""
    runner = FakeRunner(records=good_call())
    for task_id, at in (("H01-s1", 100.0), ("JQ01-s1", 161.0), ("H02-s1", 222.0)):
        luna_batch.run_one(task_id, tmp_path, runner, clock=lambda at=at: at)
    completed = [
        row["task"]
        for row in map(json.loads, (tmp_path / "state.jsonl").read_text().splitlines())
        if row["state"] == "closed"
    ]
    assert completed == ["H01-s1", "JQ01-s1", "H02-s1"]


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
    assert [doc["name"] for doc in docs] == [
        item["title"].replace("/", "-") + ".pdf" for item in specs
    ]


def test_astro_arm_and_step_cap_survive_runner_contract(tmp_path: Path, monkeypatch):
    """Keep the string arm and numeric cap in the returned trial metadata."""

    class FakeEmbed:
        hit = miss = query = 0

        def __call__(self, _texts, _prefix):
            return []

    async def fake_trial(_docs, _question, _adapter, _model, **_kwargs: object):
        return {"status": "complete", "answer": "fixture answer", "refs": [], "trace": []}

    monkeypatch.setattr(
        luna_papers, "_documents", lambda *_args: [{"id": "P1", "pages": ["fixture"]}]
    )
    monkeypatch.setattr(luna_papers, "FrozenPassages", lambda *_args: FakeEmbed())
    monkeypatch.setitem(sys.modules, "eval.trial_graph", SimpleNamespace(run_trial=fake_trial))
    result = asyncio.run(
        luna_papers.run_paper_trial(
            "astro", "astro-D01-30", luna_batch.ROOT, tmp_path, tmp_path, None
        )
    )
    assert result["arm"] == "30"
    assert result["meta"]["step_cap"] == 30
    luna_batch.run_one("astro-L01-30", tmp_path / "persisted", FakeRunner(result, good_call()))
    saved = json.loads((tmp_path / "persisted/astro-L01-30.json").read_text())["result"]
    assert saved["arm"] == "30" and saved["meta"]["step_cap"] == 30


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


def test_empty_and_partial_answers_halt(tmp_path: Path):
    """Treat missing final text and partial trials as incomplete attempts."""
    for label, result in (
        ("empty", {"status": "complete", "answer": "  "}),
        ("partial", {"status": "partial", "answer": ""}),
    ):
        output = tmp_path / label
        assert (
            luna_batch.run_one("H01-s1", output, FakeRunner(result=result, records=good_call()))[
                "halt"
            ]
            is True
        )


def test_nonempty_partial_with_completed_provider_is_scorable(tmp_path: Path):
    """Allow a recoverable partial graph result with usable final answer text."""
    runner = FakeRunner(
        result={"status": "partial", "answer": "usable final answer", "insufficient": False},
        records=good_call(),
    )
    result = luna_batch.run_one("H01-s1", tmp_path, runner)
    saved = json.loads((tmp_path / "H01-s1.json").read_text())["result"]
    assert result["halt"] is False
    assert saved["status"] == "partial"
    assert saved["answer"] == "usable final answer"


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
            "trace": [
                {
                    "kind": "action",
                    "tool": "search_project",
                    "route": "混合检索",
                    "query_hash": "a" * 64,
                    "parameter_summary": {"keys": ["/home/private passage"], "top_k": 1},
                    "raw_tool_text": "must not persist",
                }
            ],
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
    assert "/home/private passage" not in json.dumps(saved)
    assert saved["trace"] == [
        {
            "kind": "action",
            "tool": "search_project",
            "route": "混合检索",
            "query_hash": "a" * 64,
            "parameter_summary": {"top_k": 1},
        }
    ]
    checked = score("H01", saved["answer"], saved["refs"], insufficient=saved["insufficient"])
    assert checked["passed"] is False


def test_halted_task_returns_nonzero_from_cli(monkeypatch, tmp_path: Path):
    """Isolate live CLI state and expose a stop without making a request."""
    monkeypatch.setenv("FOLIO_EVAL_MODEL_KEY", "fake-only")
    original_home = os.environ.get("HOME")
    observed: dict[str, str | None] = {}

    def fake_run(*_args: object, **_kwargs: object) -> dict[str, Any]:
        observed.update(
            {
                key: os.environ.get(key)
                for key in ("HOME", "QUILL_DATA_DIR", "QUILL_PROJECTS_DIR", "QUILL_DATABASE_URL")
            }
        )
        return {"halt": True, "status": "exception"}

    monkeypatch.setattr(luna_batch, "run_one", Mock(side_effect=fake_run))
    assert luna_batch.main(["H01-s1", "--live", "--output", str(tmp_path)]) == 2
    home = observed["HOME"]
    assert home is not None and home != original_home
    assert observed["QUILL_DATA_DIR"] == str(Path(home) / "data")
    assert observed["QUILL_PROJECTS_DIR"] == str(Path(home) / "projects")
    assert observed["QUILL_DATABASE_URL"] == "sqlite+aiosqlite:///:memory:"
    assert os.environ.get("HOME") == original_home
    assert "FOLIO_EVAL_MODEL_KEY" not in os.environ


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


def test_precheck_projection_is_strict_and_counts_explicit_empty_citations():
    """Keep strict JSON parsing and explicit zero distinct from missing fields."""
    assert luna_batch._precheck_signal(
        '{"answer":"fixture","evidence_insufficient":false,"citations":[]}'
    ) == {"evidence_insufficient": False, "citation_count": 0, "parseable": True}
    assert luna_batch._precheck_signal('{"answer":"fixture"}') == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": True,
    }
    assert luna_batch._precheck_signal('{"answer":"x","answer":"y"}') == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": False,
    }
    assert luna_batch._precheck_signal(None) == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": None,
    }
    assert luna_batch._precheck_signal('{"citations":["E1",7]}') == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": True,
    }
    assert luna_batch._clean_precheck(
        {
            "evidence_insufficient": "true",
            "citation_count": -1,
            "parseable": "/private/path",
            "raw": "secret",
        }
    ) == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": None,
    }


def test_deep_json_signal_failure_does_not_change_completion():
    """A deeply nested public payload remains transparent to graph consumption."""
    completion = SimpleNamespace(text="[" * 2000 + "0" + "]" * 2000, tool_calls=())

    class Adapter:
        async def __call__(self, *_args: object, **_kwargs: object) -> object:
            return completion

    observer = luna_batch._SignalAdapter(Adapter())
    returned = asyncio.run(observer(None, [], tools=None))
    assert returned is completion
    assert observer.signal == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": False,
    }


def test_precheck_is_separate_from_terminal(tmp_path: Path, monkeypatch):
    """Capture the model projection before the graph replaces its visible answer."""

    class Adapter:
        def __init__(self, replies):
            self.replies = list(replies)
            self.records = good_call()

        async def __call__(self, *_args: object, **_kwargs: object) -> object:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    async def fake_paper(_suite, _task, _root, _assets, _work, adapter):
        await adapter(None, [], tools=None)
        return {
            "status": "complete",
            "answer": "文献证据不足，无法回答。",
            "refs": [{"evidence_ids": ["E-final"]}],
            "trace": [],
        }

    monkeypatch.setattr(luna_batch, "suites", lambda _root: {"JMLR": ["JQ01-s1"]})
    monkeypatch.setitem(
        sys.modules,
        "eval.luna_papers",
        SimpleNamespace(run_paper_trial=fake_paper),
    )
    adapter = Adapter(
        [SimpleNamespace(text='{"evidence_insufficient":false,"citations":[]}', tool_calls=())]
    )
    runner = luna_batch._default_runner(tmp_path, tmp_path, tmp_path, adapter)
    assert runner.adapter is adapter
    result = luna_batch.run_one("JQ01-s1", tmp_path / "saved", runner, root=tmp_path)
    saved = json.loads((tmp_path / "saved/JQ01-s1.json").read_text())["result"]
    assert result["halt"] is False
    assert saved["precheck"] == {
        "evidence_insufficient": False,
        "citation_count": 0,
        "parseable": True,
    }
    assert saved["terminal_state"] == "no_evidence"
    assert saved["refs"][0]["evidence_ids"] == ["E-final"]


def test_tool_final_call_clears_precheck_across_tasks(tmp_path: Path, monkeypatch):
    """A tool-ending task cannot reuse either an earlier call or prior task signal."""

    class Adapter:
        def __init__(self):
            self.replies = [
                SimpleNamespace(
                    text='{"evidence_insufficient":true,"citations":["E1"]}',
                    tool_calls=(),
                ),
                SimpleNamespace(
                    text='{"evidence_insufficient":false,"citations":[]}',
                    tool_calls=(),
                ),
                SimpleNamespace(text='{"evidence_insufficient":true}', tool_calls=(object(),)),
            ]
            self.records = good_call()

        async def __call__(self, *_args: object, **_kwargs: object) -> object:
            return self.replies.pop(0)

    async def fake_paper(_suite, task, _root, _assets, _work, adapter):
        await adapter(None, [], tools=None)
        if task == "JQ02-s1":
            await adapter(None, [], tools=None)
        return {
            "status": "complete",
            "answer": "fixture final" if task == "JQ01-s1" else "",
            "refs": [],
            "trace": [],
        }

    monkeypatch.setattr(
        luna_batch,
        "suites",
        lambda _root: {"JMLR": ["JQ01-s1", "JQ02-s1"]},
    )
    monkeypatch.setitem(
        sys.modules,
        "eval.luna_papers",
        SimpleNamespace(run_paper_trial=fake_paper),
    )
    adapter = Adapter()
    runner = luna_batch._default_runner(tmp_path, tmp_path, tmp_path, adapter)
    out = tmp_path / "saved"
    first = luna_batch.run_one("JQ01-s1", out, runner, root=tmp_path, clock=lambda: 100)
    second = luna_batch.run_one("JQ02-s1", out, runner, root=tmp_path, clock=lambda: 161)
    one = json.loads((out / "JQ01-s1.json").read_text())["result"]
    two = json.loads((out / "JQ02-s1.json").read_text())["result"]
    assert first["halt"] is False and one["precheck"]["evidence_insufficient"] is True
    assert second["halt"] is True
    assert two["precheck"] == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": None,
    }
    assert two["terminal_state"] == "missing"


def test_failed_final_adapter_call_clears_earlier_signal(tmp_path: Path, monkeypatch):
    """A failed final callback leaves only unknown signals in the persisted row."""

    class Adapter:
        records = good_call()

        async def __call__(self, *_args: object, **_kwargs: object) -> object:
            if not hasattr(self, "called"):
                self.called = True
                return SimpleNamespace(
                    text='{"evidence_insufficient":true,"citations":[]}', tool_calls=()
                )
            raise RuntimeError("private payload")

    async def fake_paper(_suite, _task, _root, _assets, _work, adapter):
        await adapter(None, [], tools=None)
        await adapter(None, [], tools=None)
        return {"status": "complete", "answer": "unreachable"}

    monkeypatch.setattr(luna_batch, "suites", lambda _root: {"JMLR": ["JQ01-s1"]})
    monkeypatch.setitem(
        sys.modules,
        "eval.luna_papers",
        SimpleNamespace(run_paper_trial=fake_paper),
    )
    adapter = Adapter()
    runner = luna_batch._default_runner(tmp_path, tmp_path, tmp_path, adapter)
    result = luna_batch.run_one("JQ01-s1", tmp_path / "saved", runner, root=tmp_path)
    saved = json.loads((tmp_path / "saved/JQ01-s1.json").read_text())
    assert result["halt"] is True
    assert saved["result"]["precheck"] == {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": None,
    }
    assert saved["result"]["terminal_state"] == "missing"
    assert "private payload" not in json.dumps(saved)


@pytest.mark.parametrize(
    ("rel_path", "error"),
    [
        ("eval/registrations/luna-batch.v1.json", "base_registration_mismatch"),
        ("eval/trial_graph.py", "pinned_input_mismatch"),
        (luna_batch.GRAPH_PATH, "pinned_input_mismatch"),
    ],
)
def test_v2_hash_mismatch_blocks_runner(tmp_path, monkeypatch, rel_path, error):
    """Block runner when base registration or pinned graph hash is tampered."""
    real_sha = luna_batch._sha
    target = (luna_batch.ROOT / rel_path).resolve()
    monkeypatch.setattr(
        luna_batch, "_sha", lambda p: "0" * 64 if Path(p).resolve() == target else real_sha(p)
    )
    runner = FakeRunner(records=good_call())
    with pytest.raises(ValueError, match=error):
        luna_batch.run_one("H01-s1", tmp_path, runner, clock=lambda: 100.0)
    assert runner.calls == 0


def test_v2_invalid_registration_rejected(tmp_path):
    """Reject v2 registration with extra pinned key or invalid schema/locations."""
    rel = Path("eval/registrations/luna-batch.v2.json")
    dst = tmp_path / rel
    dst.parent.mkdir(parents=True)
    base = json.loads((luna_batch.ROOT / rel).read_text())
    for patch in ({"pinned": "extra"}, {"schema": "luna-batch.v1"}, {"locations": "subset"}):
        dst.write_text(json.dumps(base | patch))
        with pytest.raises(ValueError, match="invalid_registration"):
            luna_batch.suites(root=tmp_path)


def test_v2_ledger_registration_enforcement(tmp_path):
    """Record v2 registration on H01-s1 and block H02-s1 on old, missing, or mixed ledgers."""
    runner = FakeRunner(records=good_call())
    luna_batch.run_one("H01-s1", tmp_path, runner, clock=lambda: 100.0)
    rows = [json.loads(line) for line in (tmp_path / "state.jsonl").read_text().splitlines()]
    saved = json.loads((tmp_path / "H01-s1.json").read_text())
    assert [item["registration"] for item in (*rows, saved)] == [luna_batch.REGISTRATION] * 3
    bad_dir = tmp_path / "mismatch"
    bad_dir.mkdir()
    stripped = [{k: v for k, v in row.items() if k != "registration"} for row in rows]
    v1, v2 = "luna-batch.v1", luna_batch.REGISTRATION
    for regs in ((v1, v1), (None, None), (v1, v2), (None, v2), (v2, v1), (v2, None)):
        mutated = [
            row if reg is None else row | {"registration": reg}
            for row, reg in zip(stripped, regs, strict=True)
        ]
        (bad_dir / "state.jsonl").write_text("\n".join(map(json.dumps, mutated)) + "\n")
        with pytest.raises(RuntimeError, match="registration_mismatch"):
            luna_batch.run_one("H02-s1", bad_dir, runner, clock=lambda: 161.0)
    assert runner.calls == 1
