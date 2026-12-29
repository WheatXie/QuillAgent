"""只用合成事件验证跨会话观察和预算。"""

from dataclasses import replace

from quill_agent.agent.procedures import Event, Step, derive


def test_requires_two_independent_user_signals() -> None:
    """同一会话、未来、未成功、助手自评和异项目都不能凑够两票。"""
    first = Event("p", "s1", 1, "source_before_claim", "correction", "r1", "read_file", True)
    other = replace(first, session_id="s2", at=2, signal="confirmation", source_id="r2")
    for invalid in (
        replace(other, session_id="s1"),
        replace(other, source_id="r1"),
        replace(other, project_id="other"),
        replace(other, at=3),
        replace(other, signal="model"),
        replace(other, success=False),
        replace(other, tool="write_note"),
    ):
        assert not derive([invalid, first], project_id="p", cutoff=3, task="research_comparison")
    assert derive([other, first], project_id="p", cutoff=3, task="research_comparison") == [
        Step("source_before_claim", "check_source", ("r2", "r1"))
    ]


def test_conflict_and_budgets() -> None:
    """冲突冻结该键，按任务筛选；最多读取 24 条观察和 5 个来源。"""
    pair = [
        Event("p", f"s{i}", 1, "units_before_comparison", "correction", f"r{i}", "read_file", True)
        for i in range(2)
    ]
    task = "numeric_research_comparison"

    def steps(events: list[Event]) -> list[Step]:
        return derive(events, project_id="p", cutoff=3, task=task)

    assert steps(pair)[0].action == "check_units"
    assert not steps([replace(pair[0], signal="conflict"), *pair])
    assert not steps([pair[0]] * 24 + pair)
    assert not derive(pair, project_id="p", cutoff=3, task="paper_conflict_review")
    assert not derive(pair, project_id="p", cutoff=3, task="chat")
    combined = [
        replace(e, behavior=k, source_id=k + e.source_id)
        for k in ("source_before_claim", "units_before_comparison", "check_sample_scope")
        for e in pair
    ]
    assert len(steps(combined)) == 2
