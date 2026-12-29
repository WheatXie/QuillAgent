"""团队、数值与审批负控。题次身份由 #71 核对，读数必须另行解释原生行为。"""

from qa_lib.attribution import Row, require
from qa_lib.metric_types import Bounds

_TEAM = "team-contrast.v1"
_NUMERIC = "numeric-replay.v1"
_REPRO = "reproduction.v1"
_ARMS = ("one3", "wide6", "pooled", "team")
_QUESTIONS = ("q22", "q23", "s-gap")
_PROBES = {"probe-02-q11.E2": 2, "probe-07-q14.E1": 7, "probe-11-q23.E14": 11}
_CODES = {"wrong_fingerprint": 40917, "changed_file": 40918, "repeat_old_revision": 40918}
_BIT = Bounds(0, 1, integer=True)
SCALARS = {
    (_TEAM, "arm"): Bounds(1, 4, integer=True),
    (_TEAM, "question"): Bounds(1, 3, integer=True),
    (_TEAM, "refused"): _BIT,
    (_TEAM, "picked_slots"): Bounds(0, 2, integer=True),
    (_TEAM, "used_slots"): Bounds(0, 2, integer=True),
    (_NUMERIC, "probe"): Bounds(1, 11, integer=True),
    **{(_NUMERIC, k): _BIT for k in ("checked", "matched", "missing")},
    **{
        (_REPRO, k): _BIT
        for k in ("repeat", "same_fingerprint", "review", "stale", "approved", "retained")
    },
    (_REPRO, "history_size"): Bounds(0, 4, integer=True),
    (_REPRO, "http_status"): Bounds(100, 599, integer=True),
    (_REPRO, "service_code"): Bounds(40917, 40918, integer=True),
}
EVIDENCE = {
    "team-contrast": "team_slots",
    "numeric-replay": "numeric_audit",
    "reproduction": "guard_response",
}


def team_slots(arm: str, task: str, item: Row) -> Row:
    """两槽按位置计数，重复选择同一证据也保留实际使用次数。"""
    return {
        "arm": _ARMS.index(arm) + 1,
        "question": _QUESTIONS.index(task) + 1,
        "refused": int(item["refused"]),
        "picked_slots": sum(v is not None for v in item["picked"]),
        "used_slots": sum(v is not None for v in item["used"]),
    }


def _team(variant: str, task: str, m: Row) -> bool:
    require(m.keys() == {"arm", "question", "refused", "picked_slots", "used_slots"})
    require(m["arm"] == _ARMS.index(variant) + 1 and m["question"] == _QUESTIONS.index(task) + 1)
    require(0 <= m["used_slots"] <= m["picked_slots"] <= 2)
    require(m["refused"] in (0, 1) and not (m["refused"] and m["used_slots"]))
    return bool(m["refused"])


def _numeric(variant: str, task: str, m: Row) -> bool:
    require(variant == "probes" and task in _PROBES)
    require(m.keys() == {"probe", "checked", "matched", "missing"})
    require(m["probe"] == _PROBES[task])
    # 三个固定反例各含一个量值。未解析出量值不能证明检出了不匹配。
    require(m["checked"] == m["matched"] + m["missing"] == 1)
    require(min(m["matched"], m["missing"]) >= 0)
    return m["missing"] == 1


def _guard(variant: str, task: str, m: Row) -> bool:
    require(task == "scaled" and variant in _CODES)
    repeat = variant == "repeat_old_revision"
    fields = {"repeat", "http_status", "service_code", "stale", "approved"}
    require(
        m.keys()
        == fields | ({"retained", "history_size"} if repeat else {"same_fingerprint", "review"})
    )
    require(m["repeat"] == repeat and m["http_status"] == 409)
    require(m["stale"] == (variant != "wrong_fingerprint") and m["approved"] == repeat)
    if repeat:
        require(m["retained"] == 1 and m["history_size"] == 4)
    else:
        require(m["review"] == 1 and m["same_fingerprint"] == (variant == "changed_file"))
    require(m["service_code"] in _CODES.values())
    return m["service_code"] == _CODES[variant]


def check(suite: str, variant: str, task: str, status: str, m: Row) -> str:
    """只对非空观测调用。缺测沿用旧声明路径。"""
    require(all(type(n) is int for n in m.values()))
    if suite == "team-contrast":
        refused = _team(variant, task, m)
        require(status == ("abstained_correct" if refused else "failed"))
        return "satisfied" if refused else "failed"
    detected = (_numeric if suite == "numeric-replay" else _guard)(variant, task, m)
    require(status == ("passed" if detected else "failed"))
    return "detected" if detected else "missed"
