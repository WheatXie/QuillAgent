"""从宿主核验过的事件提议固定的只读步骤。提议没有执行和审批能力。"""

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice

MAX_EVENTS = 24
MAX_SOURCES = 5
READ_TOOLS = {"read_file", "search_project"}
ACTIONS = {
    "source_before_claim": "check_source",
    "units_before_comparison": "check_units",
    "surface_conflict": "compare_conflicts",
    "check_sample_scope": "check_sample",
    "mark_evidence_limitations": "mark_limitations",
}


TASKS = {
    "research_comparison": {"check_source", "check_sample", "mark_limitations"},
    "numeric_research_comparison": {
        "check_source",
        "check_units",
        "check_sample",
        "mark_limitations",
    },
    "paper_conflict_review": {
        "check_source",
        "compare_conflicts",
        "check_sample",
        "mark_limitations",
    },
    "evidence_limit_review": {"check_source", "check_sample", "mark_limitations"},
}
MIN_SESSIONS = 2


@dataclass(frozen=True, slots=True)
class Event:
    """一条用户反馈和它指向的已核版工具回执。"""

    project_id: str
    session_id: str
    at: int
    behavior: str
    signal: str
    source_id: str
    tool: str
    success: bool


@dataclass(frozen=True, slots=True)
class Step:
    """需要另行审阅的动作及其独立来源。"""

    behavior: str
    action: str
    sources: tuple[str, ...]


def derive(events: Iterable[Event], *, project_id: str, cutoff: int, task: str) -> list[Step]:
    """按新到旧读取有限窗口。截止点本身不可见。"""
    votes: dict[str, dict[str, str]] = {}
    blocked: set[str] = set()
    for event in islice(events, MAX_EVENTS):
        if event.project_id != project_id or event.at >= cutoff:
            continue
        key = event.behavior
        if event.signal == "conflict":
            blocked.add(key)
        elif (
            ACTIONS.get(key) in TASKS.get(task, set())
            and event.signal in ("correction", "confirmation")
            and event.session_id
            and event.source_id
            and event.success is True
            and event.tool in READ_TOOLS
        ):
            votes.setdefault(key, {}).setdefault(event.session_id, event.source_id)
    steps: list[Step] = []
    used: set[str] = set()
    for key, group in votes.items():
        sources = tuple(dict.fromkeys(group.values()))[:MIN_SESSIONS]
        if key in blocked or len(sources) < MIN_SESSIONS or len(used.union(sources)) > MAX_SOURCES:
            continue
        steps.append(Step(key, ACTIONS[key], sources))
        used.update(sources)
    return steps
