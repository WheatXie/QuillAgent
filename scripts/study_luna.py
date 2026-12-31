"""声明式注册脱敏 Luna 学习评测读数。"""

import re
from collections.abc import Callable
from typing import Any

Record = dict[str, Any]
REGISTRATIONS: dict[str, Record] = {}
_FIELD = re.compile(r"[a-z][a-z0-9_]*\Z")
_SOURCE = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")


def project(spec: Record, raw: Record) -> Record:
    """验证 reader JSON，只留下静态白名单数值和来源哈希摘要。"""
    if set(raw) != {"schema", "id", "sources", "values"}:
        raise ValueError("fields")
    if raw["schema"] != "luna-study.v1" or raw["id"] != spec["node"]:
        raise ValueError("binding")
    sources, values = raw["sources"], raw["values"]
    if (
        not isinstance(sources, dict)
        or not sources
        or any(
            not isinstance(k, str)
            or not _SOURCE.fullmatch(k)
            or not isinstance(v, str)
            or not _HASH.fullmatch(v)
            for k, v in sources.items()
        )
    ):
        raise ValueError("sources")
    fields = spec["fields"]
    if (
        not isinstance(values, dict)
        or set(values) != set(fields)
        or any(not _FIELD.fullmatch(k) for k in fields)
    ):
        raise ValueError("values")
    if any(v is not None and (type(v) is not int or v < 0) for v in values.values()):
        raise ValueError("number")
    for left, op, right in spec.get("relations", ()):
        a, b = values[left], values[right]
        if (
            a is not None
            and b is not None
            and not {"<=": a <= b, ">=": a >= b, "==": a == b}.get(op, False)
        ):
            raise ValueError("relation")
    return {"sources": dict(sources), "values": {key: values[key] for key in fields}}


def render(spec: Record, result: Record) -> Record:
    """Build fixed lesson display rows; no prose comes from the reader report."""
    values = result["values"]
    readings = []
    for label, fields, note in spec["readings"]:
        selected = (fields,) if isinstance(fields, str) else fields
        value = (
            "未测"
            if any(values[field] is None for field in selected)
            else " / ".join(str(values[f]) for f in selected)
        )
        readings.append({"label": label, "value": value, "note": note})
    series = [
        {"label": label, "value": values[field], "unit": unit}
        for label, field, unit in spec["series"]
        if values[field] is not None
    ]
    return {"label": spec["label"], "scope": spec["scope"], "readings": readings, "series": series}


def experiments(experiment_type: Callable[..., Any]) -> dict[str, Any]:
    """Convert static declarations to the existing history Experiment contract."""
    result = {}
    for key, spec in REGISTRATIONS.items():

        def project_one(report: Record, *, _spec: Record = spec, **_kwargs: Any) -> Record:
            return project(_spec, report)

        result[key] = experiment_type(
            spec["node"],
            spec["topic"],
            spec["ticket"],
            spec["kind"],
            spec["execution"],
            spec["grading"],
            (f"reader/{spec['node']}.json",),
            project_one,
            lambda r, _spec=spec: render(_spec, r),
            day=spec.get("day", "2026-12-31"),
            batch="folio-20261231",
        )
    return result
