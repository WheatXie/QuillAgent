"""Offline tests for redacted Luna H/J trial aggregation."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))

from luna_metrics import summarize_trials  # noqa: E402


def _row(group: str, task: int, trial: int, *, passed: bool = True) -> dict:
    name = f"H{task:02d}" if group == "H" else f"JQ{task:02d}"
    return {
        "task": f"{name}-s{trial}",
        "status": "complete",
        "halt": False,
        "calls": [{"status": "completed"}],
        "usage": {"total_tokens": 5},
        "result": {
            "task": name,
            "status": "complete",
            "answer": "yes" if passed else "no",
            "insufficient": False,
            "refs": [],
        },
        "_pass": passed,
    }


def test_h_groups_preserve_first_and_leave_incomplete_cells_missing() -> None:
    """First-round totals include tasks whose later trials are missing."""
    rows = [_row("H", task, 1, passed=task % 2 == 0) for task in range(1, 13)]
    rows += [_row("H", task, trial) for task in range(1, 5) for trial in (2, 3)]
    rows[0]["usage"]["total_tokens"] = None

    def fake_score(*args: Any, **kwargs: Any) -> dict:
        answer = args[1]
        _insufficient = kwargs["insufficient"]
        return {"passed": answer == "yes", "reason": "passed" if answer == "yes" else "miss"}

    with patch("luna_metrics.score_holdout", side_effect=fake_score):
        result = summarize_trials("H", rows)
    assert result["first"] == {"passed": 6, "total": 12, "planned": 12, "rate": 0.5}
    assert result["any3"]["total"] == result["all3"]["total"] == 4
    assert result["missing_trials"] == 16
    assert result["tokens"] is None
    assert result["clusters"][next(iter(result["clusters"]))]["first_scored"] == 3
    assert len(result["cells"]) == 36


def test_h_missing_and_halted_rows_do_not_score_and_tokens_stay_unknown(monkeypatch) -> None:
    """A halt or absent answer is missing, not a failed score."""
    monkeypatch.setattr(
        "luna_metrics.score_holdout", Mock(return_value={"passed": True, "reason": "passed"})
    )
    rows = [_row("H", 1, 1), _row("H", 1, 2), _row("H", 1, 3)]
    rows[0]["result"]["answer"] = "ok"
    rows[1]["halt"] = True
    rows[2]["result"].pop("answer")
    result = summarize_trials("H", rows)
    assert result["cells"][1]["reason"] == "halted"
    assert result["cells"][2]["reason"] == "no_answer"
    assert result["tokens"] is None
    assert result["first"]["passed"] == 1


def test_recovered_tool_failure_keeps_score_and_count(monkeypatch) -> None:
    """A recovered tool error remains scoreable and counted in its trace."""
    monkeypatch.setattr(
        "luna_metrics.score_holdout", Mock(return_value={"passed": True, "reason": "passed"})
    )
    row = _row("H", 1, 1)
    row["result"]["trace"] = [{"kind": "action", "ok": False}]
    result = summarize_trials("H", [row])
    assert result["cells"][0]["passed"] is True
    assert result["cells"][0]["tool_failures"] == 1


def test_rejects_duplicates_unknown_groups_and_bad_trial_suffix() -> None:
    """Duplicate, wrong-group, and conflicting identifiers are rejected."""
    row = _row("H", 1, 1)
    with pytest.raises(ValueError):
        summarize_trials("H", [row, row])
    with pytest.raises(ValueError):
        summarize_trials("J", [row])
    row["task"] = "H01-s4"
    with pytest.raises(ValueError):
        summarize_trials("H", [row])
    row["task"] = "H01-s1"
    row["result"]["task"] = "H02"
    with pytest.raises(ValueError):
        summarize_trials("H", [row])


def test_empty_rows_return_fixed_grid() -> None:
    """An empty batch still returns the registered 12 by 3 grid."""
    result = summarize_trials("J", [])
    assert result["first"] == {"passed": 0, "total": 0, "planned": 12, "rate": None}
    assert result["any3"]["total"] == result["all3"]["total"] == 0
    assert result["any3"]["rate"] is result["all3"]["rate"] is None
    assert result["missing_trials"] == 36
    assert all(cell["reason"] == "missing" for cell in result["cells"])


def test_j_uses_only_locator_pair_and_registered_pages() -> None:
    """J success uses pair coverage and all registered anchor pages only."""
    registration = json.loads((ROOT / "eval/registrations/jmlr-cross.v1.json").read_text())
    anchors = {item["id"]: item for item in registration["anchors"]}
    question = registration["questions"][0]
    refs = [
        {
            "kind": "evidence",
            "file_id": anchors[anchor]["source"],
            "page": anchors[anchor]["page"],
            "locatable": True,
        }
        for claim in question["claims"]
        for anchor in claim["anchor_ids"]
    ]
    rows = [_row("J", 1, trial) for trial in (1, 2, 3)]
    for row in rows:
        row["result"]["refs"] = refs
    result = summarize_trials("J", rows)
    assert all(cell["passed"] is True for cell in result["cells"][:3])
    assert result["extra_pages"] == 0
    assert result["clusters"]["J01/J02"]["tasks"] == 3
    assert result["cells"][0]["both_papers"] and result["cells"][0]["all_anchors"]


def test_j_distinguishes_no_refs_from_missing_refs_and_counts_unique_extra_pages() -> None:
    """Missing references are unknown; explicit empty and extra pages are measured."""
    rows = [_row("J", 1, trial) for trial in (1, 2, 3)]
    for row in rows:
        row["result"].pop("refs")
    result = summarize_trials("J", rows)
    assert result["cells"][0]["passed"] is None
    assert result["cells"][0]["reason"] == "refs_missing"
    assert result["first"]["total"] == 0 and result["first"]["rate"] is None

    row = _row("J", 1, 1)
    row["result"]["refs"] = []
    empty_refs = summarize_trials("J", [row])
    assert empty_refs["cells"][0]["passed"] is False
    assert empty_refs["cells"][0]["both_papers"] is False

    registration = json.loads((ROOT / "eval/registrations/jmlr-cross.v1.json").read_text())
    anchors = {item["id"]: item for item in registration["anchors"]}
    question = registration["questions"][0]
    refs = [
        {
            "kind": "evidence",
            "file_id": anchors[a]["source"],
            "page": anchors[a]["page"],
            "locatable": True,
        }
        for claim in question["claims"]
        for a in claim["anchor_ids"]
    ]
    refs += [{"kind": "evidence", "file_id": "J01", "page": 999, "locatable": True}] * 2
    row["result"]["refs"] = refs
    extra = summarize_trials("J", [row])
    assert extra["cells"][0]["passed"] is True
    assert extra["cells"][0]["extra_pages"] == 1


def test_legacy_id_and_per_call_usage_are_supported() -> None:
    """Legacy row ids can use the complete provider-call usage sum."""
    row = _row("H", 1, 1)
    row["id"] = row.pop("task")
    row.pop("usage")
    row["calls"] = [
        {"status": "completed", "usage": {"total_tokens": 4}},
        {"status": "completed", "usage": {"total_tokens": 7}},
    ]
    result = summarize_trials("H", [row])
    assert result["cells"][0]["provider_calls"] == 2
    assert result["cells"][0]["tokens"] == 11
    row["usage"] = {"total_tokens": 12}
    assert summarize_trials("H", [row])["cells"][0]["tokens"] is None
