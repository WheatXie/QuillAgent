"""声明式注册脱敏 Luna 学习评测读数。"""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

Record = dict[str, Any]
_FIELD = re.compile(r"[a-z][a-z0-9_]*\Z")
_SOURCE = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_REGISTRY = Path(__file__).with_name("study_luna_registry.json")
_RAW = json.loads(_REGISTRY.read_text(encoding="utf-8"))
if _RAW.get("schema") != "study-luna-registration.v1":
    raise ValueError("registration_schema")
REGISTRATIONS = {item["key"]: item for item in _RAW["registrations"]}
if len(REGISTRATIONS) != len(_RAW["registrations"]):
    raise ValueError("duplicate_registration")


def project(spec: Record, raw: Record) -> Record:
    """验证 reader JSON，只留下静态字段白名单和来源哈希摘要。"""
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
    """用登记模板渲染读数，混合检索行可显示预算和有效分母。"""
    values = result["values"]
    readings = []
    for row in spec["readings"]:
        label, fields, note = (
            (row["label"], row["fields"], row["note"]) if isinstance(row, dict) else row
        )
        selected = (fields,) if isinstance(fields, str) else fields
        value = (
            "未测"
            if any(values[field] is None for field in selected)
            else " / ".join(str(values[f]) for f in selected)
        )
        if isinstance(row, dict) and "budget_tokens" in row:
            label = f"{label} · {row['budget_tokens']} token"
            note = f"分母 {values[row['denominator']]} 题；{note}"
        readings.append({"label": label, "value": value, "note": note})
    series = []
    for row in spec["series"]:
        label, field, unit = (
            (row["label"], row["field"], row["unit"]) if isinstance(row, dict) else row
        )
        if values[field] is not None:
            series.append({"label": label, "value": values[field], "unit": unit})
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
            tuple(spec["files"]),
            project_one,
            lambda data, _spec=spec: render(_spec, data),
            day=spec["day"],
            batch=spec["batch"],
        )
    return result
