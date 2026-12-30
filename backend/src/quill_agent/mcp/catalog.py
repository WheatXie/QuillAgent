"""工具描述一律不进入预览或模型，只把受限 schema 投影成参数表。"""

import json
import math
import re
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, Field

from .protocol import Connection, Object

NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}")
_MAX_PARAMS = 16
_MAX_TOOLS = 32
type Scalar = Literal["string", "integer", "number", "boolean"]


class Parameter(BaseModel):
    """可展示的单个标量参数。"""

    name: str
    type: Scalar
    required: bool


class Tool(BaseModel):
    """本机白名单工具，不带外部说明。"""

    name: str
    parameters: list[Parameter]


@dataclass(frozen=True)
class Definition:
    """完整工具定义只保留指纹以防批准前被替换。"""

    tool: Tool
    fingerprint: bytes


class _Field(BaseModel, strict=True, extra="forbid"):
    type: Scalar
    title: str | None = None
    description: str | None = None
    default: str | int | float | bool | None = None


class _Schema(BaseModel, strict=True, extra="forbid"):
    type: Literal["object"]
    properties: dict[str, _Field]
    required: list[str] = []
    title: str | None = None
    description: str | None = None
    additional_properties: bool = Field(False, alias="additionalProperties")


def _definition(name: str, item: Object) -> Definition | None:
    hints = item.get("annotations")
    if (
        not isinstance(hints, dict)
        or hints.get("readOnlyHint") is not True
        or hints.get("destructiveHint", False) is not False
    ):
        return None
    try:
        schema = _Schema.model_validate(item.get("inputSchema"))
    except ValueError:
        return None
    if (
        schema.additional_properties
        or len(schema.properties) > _MAX_PARAMS
        or not set(schema.required) <= schema.properties.keys()
        or any(
            "default" in field.model_fields_set and not _valid(field.type, field.default)
            for field in schema.properties.values()
        )
        or not all(NAME.fullmatch(key) for key in schema.properties)
    ):
        return None
    parameters = [
        Parameter(name=k, type=v.type, required=k in schema.required)
        for k, v in schema.properties.items()
    ]
    digest = sha256(json.dumps(item, sort_keys=True, allow_nan=False).encode()).digest()
    return Definition(Tool(name=name, parameters=parameters), digest)


async def catalog(connection: Connection, names: frozenset[str]) -> dict[str, Definition]:
    """名称重复使目录失去唯一性，整批拒绝。"""
    seen: set[str] = set()
    allowed = {}
    async for item in connection.listing():
        name = item.get("name")
        if not isinstance(name, str) or name not in names:
            continue
        if name in seen or len(seen) >= _MAX_TOOLS:
            raise ValueError
        seen.add(name)
        if definition := _definition(name, item):
            allowed[name] = definition
    return allowed


_MAX_STRING = 1024
_SAFE_NUMBER = (1 << 53) - 1


def _valid(kind: Scalar, value: object) -> bool:
    if kind == "string":
        return isinstance(value, str) and len(value) <= _MAX_STRING and value.isprintable()
    if kind == "boolean":
        return type(value) is bool
    if type(value) is int:
        return abs(value) <= _SAFE_NUMBER
    return (
        kind == "number"
        and type(value) is float
        and math.isfinite(value)
        and abs(value) <= _SAFE_NUMBER
    )


def valid_arguments(tool: Tool, arguments: dict[str, object]) -> bool:
    """拒绝未声明字段和隐式转换，预览与线上请求使用相同标量。"""
    if arguments.keys() - {p.name for p in tool.parameters}:
        return False
    return all(
        _valid(p.type, arguments[p.name]) if p.name in arguments else not p.required
        for p in tool.parameters
    )
