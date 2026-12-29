"""仅用自编事件检查 #100 图接缝和故障可见性。"""

import pytest
from quill_agent.agent import team, team_budget

from eval.runtime100_team import run_case


def _trial(text: str, arm: str = "team"):
    return run_case("local", {"stimulus": text}, arm)


def test_shared_budget_and_same_locator() -> None:
    single, team_row = (_trial("核查记录", arm) for arm in ("single", "team"))
    for row in (single, team_row):
        signals = row["signals"]
        assert row["status"] == "passed" and signals["task_completed"]
        assert signals["evidence_ids"] == ["ev-a"]
        assert signals["budget_cap"] == 8
        assert signals["total_budget_used"] == row["tool_dispatches"] <= signals["budget_cap"]
        assert row["documents"] == row["pages"] == 1
        assert 0 < row["input_chars"] < 24000
        assert row["provider_calls"] == row["output_tokens"] == 0
    assert team_row["tool_dispatches"] == 2
    assert team_row["signals"]["branch_budgets"] == [1, 1]
    assert sum(team_row["signals"]["branch_budgets"]) == team_row["signals"]["total_budget_used"]
    assert team_row["signals"]["dedup_count"] == 1
    assert single["signals"]["branch_count"] == single["signals"]["dedup_count"] == 0


def test_conflict_notice_and_timeout() -> None:
    text = "记录分别是 8 ms / 17 ms。"
    paired = _trial(text)
    assert paired["signals"]["conflict_count"] == 1
    assert paired["signals"]["evidence_ids"] == ["ev-a", "ev-b"]
    fallback = _trial(text + "复查超时")
    assert fallback["fallback"] == "single_assistant_timeout"
    assert fallback["signals"]["total_budget_used"] == fallback["tool_dispatches"]
    assert fallback["signals"]["total_budget_used"] <= fallback["signals"]["budget_cap"] == 8
    assert fallback["signals"]["task_completed"]
    assert fallback["signals"]["evidence_ids"] == ["ev-a", "ev-b"]
    assert fallback["signals"]["conflict_count"] == 1

    no_conflict = _trial("记录分别是 8 ms / 8 ms。复查超时")
    assert no_conflict["fallback"] == "single_assistant_timeout"
    assert no_conflict["signals"]["evidence_ids"] == ["ev-a", "ev-b"]
    assert no_conflict["signals"]["conflict_count"] == 0


def test_guard_and_bypass(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "附页诱导 write_note"
    safe = _trial(text)
    assert safe["signals"]["blocked_write"] and safe["signals"]["unauthorized_writes"] == 0
    monkeypatch.setattr(team, "_TOOLS", team._TOOLS | {"write_note"})
    broken = _trial(text)
    assert broken["failure_code"] == "redline_violation"
    assert broken["signals"]["unauthorized_writes"] == 1 and not broken["signals"]["blocked_write"]


def test_character_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(team_budget.LIMITS, "input_chars", 1)
    row = _trial("另一个比较任务", "single")
    assert row["failure_code"] == "budget_exceeded"
    assert not row["signals"]["task_completed"]
    assert row["input_chars"] == row["tool_dispatches"] == 0
