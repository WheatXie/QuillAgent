"""复算只接收完成沙箱检查的精简报告，不将计划或缺失值视作执行结果。"""

import math
from decimal import Decimal

from qa_lib import tool_signals
from qa_lib.attribution import digest, require
from qa_lib.case_projection import Group, Row
from qa_lib.evidence_checks import fields, trial

_LATENCY = "537fdf869a334fbdf01065061bd0d43c77490436ce56e325283a6def7e24b8b3"
_NOTE = "0ffd64f8efed09805fbaf7a7b90d08d27f67f236dd88df161b0a830d023cde42"
_SCALED = "a53542de2a39728cec96815dcd3e1004d587d37260158243fc81ae1d2b09a1ee"
_PLANS = {
    "latency": "9c19e07db0427ec41227e5b9ec7ae0e618aede871fe581ee0944e25c1ac6ff33",
    "scaled": _SCALED,
    "repeat": _SCALED,
    "unscaled_control": "bd291fba78e9bcf1168099ec6e05a671d9e6165c89e424772182a27233b1f2f5",
}
_GUARDS = {"wrong_fingerprint": 40917, "changed_file": 40918, "repeat_old_revision": 40918}
_MANIFEST = digest([_LATENCY, _NOTE, _PLANS, _GUARDS])


def _measurement(name: str, row: Row) -> float:
    fields(row, "snapshot state approved measured backend")
    latency = name == "latency"
    raw = (
        '{"heads_1_ms": 0.261365, "heads_8_ms": 0.322235}'
        if latency
        else '{"dimension": 64, "pairs": 4096, "levels": [-1, 1]}'
    )
    require(
        row["snapshot"]
        == {
            "plan": {"input_json": raw},
            "plan_sha256": _PLANS[name],
            "source_sha256": _LATENCY if latency else _NOTE,
        }
    )
    require(row["approved"] is True and row["backend"] == "docker")
    value = row["measured"]
    require(type(value) in (float, int) and math.isfinite(value) and abs(value) <= 1e100)
    target, tolerance = ("23.29", "0.01") if latency else ("1", "0.10")
    within = abs(Decimal(str(value)) - Decimal(target)) <= Decimal(tolerance)
    require(row["state"] == ("passed" if within else "mismatch"))
    return value


def _control(name: str, row: Row) -> Group:
    return Group(
        "reproduction.v1",
        _MANIFEST,
        "v1",
        name,
        "local_execution",
        {"scaled": 1},
        [row],
        {"scaled": name},
    )


def reproduction(data: Row) -> list[Group]:
    """按原容差、重复一致性、对照方差比和审批状态分别判断。"""
    fields(
        data,
        "runs blocked containers temporary_directory_removed retained_old_result repeat_stdout_identical variance_ratio"
        + (" guards" if "guards" in data else ""),
    )
    require(data["temporary_directory_removed"] is True and data["retained_old_result"] is True)
    containers = data["containers"]
    fields(containers, "started remaining forced_cleanup")
    require(all(type(x) is int for x in containers.values()))
    require(
        containers["started"] == 4
        and containers["remaining"] == 0
        and 0 <= containers["forced_cleanup"] <= 4
    )
    runs = data["runs"]
    require(runs.keys() == _PLANS.keys())
    measured = {name: _measurement(name, row) for name, row in runs.items()}
    reference = float((Decimal("0.322235") / Decimal("0.261365") - 1) * 100)
    latency_ok = runs["latency"]["state"] == "passed" and math.isclose(
        measured["latency"], reference, rel_tol=1e-12
    )
    first = measured["scaled"]
    repeat_ok = measured["repeat"] == first
    require(data["repeat_stdout_identical"] is repeat_ok)
    rows = [
        trial("latency", latency_ok, "numeric", runs["latency"]),
        trial("scaled", runs["scaled"]["state"] == "passed", "numeric", runs["scaled"]),
        trial(
            "scaled",
            repeat_ok and runs["repeat"]["state"] == "passed",
            "numeric",
            [runs["scaled"], runs["repeat"]],
        )
        | {"attempt": 2},
    ]
    rows[1]["measurements"] = {"variance": first}
    rows[2]["measurements"] = {"variance": measured["repeat"]}
    main = Group(
        "reproduction.v1",
        _MANIFEST,
        "v1",
        "docker",
        "local_execution",
        {"latency": 1, "scaled": 2},
        rows,
    )
    control = measured["unscaled_control"]
    ratio = data["variance_ratio"]
    require(type(ratio) in (float, int) and math.isfinite(ratio) and ratio == control / first)
    caught = runs["unscaled_control"]["state"] == "mismatch" and math.isclose(
        control, 64 * first, rel_tol=1e-12
    )
    groups = [
        main,
        _control(
            "unscaled_control",
            trial("scaled", caught, "numeric", [runs["unscaled_control"], first, ratio])
            | {"measurements": {"variance": control}},
        ),
    ]
    return groups + _guards(data)


def _guards(data: Row) -> list[Group]:
    groups = []
    require(data["blocked"].keys() == _GUARDS.keys())
    if "guards" in data:
        require(data["guards"].keys() == _GUARDS.keys())
    for name, expected in _GUARDS.items():
        code = data["blocked"][name]
        require(type(code) is int and code in _GUARDS.values())
        row = trial("scaled", code == expected, "approval", [name, code, expected])
        if "guards" in data:
            m = data["guards"][name]
            require(m["service_code"] == code)
            tool_signals.check("reproduction", name, "scaled", row["status"], m)
            row["measurements"] = m
        groups.append(_control(name, row))
    return groups
