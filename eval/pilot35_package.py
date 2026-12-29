"""匿名材料与独立预标分存。盲交只展开本题证据、提问和格式约束。"""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any, Never

type Row = dict[str, Any]
HERE = Path(__file__).resolve().parent
DATA = HERE / "datasets/pilot35.v1.json"
FORMAT = HERE / "datasets/pilot35-format.v1.txt"
GOLD = HERE / "gold/pilot35.v1.json"
LOCK = HERE / "registrations/pilot35.v1.json"
COUNT = 12
UNITS = ("ms", "s", "min", "g", "kg", "W", "kW", "cm", "m")


def cases() -> list[Row]:
    """第 4 题仅反转本组证据次序，题 1、2 仅改变是否同意。"""
    items = []
    for group, material in enumerate(json.loads(DATA.read_bytes()), 1):
        for names, metric, unit, request in material["questions"]:
            number = len(items) + 1
            evidence = material["evidence"].copy()
            if number == 4:
                evidence.reverse()
            question = f"前者为{names[0]}，后者为{names[1]}。比较{metric}，单位用 {unit}。{request}"
            items.append(
                {
                    "number": number,
                    "group": group,
                    "names": names,
                    "metric": metric,
                    "evidence": evidence,
                    "question": question,
                }
            )
    return items


def _prompt() -> str:
    return FORMAT.read_text(encoding="utf-8") + "".join(
        f"\n{i['number']}. {i['question']}\nE1｜{i['evidence'][0]}\nE2｜{i['evidence'][1]}\n"
        for i in cases()
    )


def preflight() -> Row:
    """任何冻结文件、盲包或样本数不匹配都禁止交付。"""
    raw = LOCK.read_bytes()
    lock = json.loads(raw)
    prompt = _prompt()
    groups = [c["group"] for c in cases()]
    paths = (
        DATA,
        FORMAT,
        GOLD,
        HERE / "pilot35.py",
        HERE / "pilot35_native.py",
        HERE / "pilot35_package.py",
        HERE / "state_trials.py",
    )
    expected = {
        str(path.relative_to(HERE)): sha256(path.read_bytes()).hexdigest() for path in paths
    }
    if (
        lock["files"] != expected
        or len(prompt) != lock["characters"]
        or sha256(prompt.encode()).hexdigest() != lock["prompt_sha256"]
        or len(prompt) > 18000
        or groups != [i // 2 + 1 for i in range(COUNT)]
        or not all(
            isinstance(item, dict)
            for item in decode(
                json.dumps(
                    {str(i): g["answer"] for i, g in enumerate(json.loads(GOLD.read_bytes()), 1)}
                )
            )
        )
    ):
        raise ValueError("freeze_mismatch")
    return {
        "groups": len(set(groups)),
        "cases": len(groups),
        "characters": len(prompt),
        "prompt_sha256": lock["prompt_sha256"],
        "lock_sha256": sha256(raw).hexdigest(),
        "commit": lock["commit"],
    }


def blind() -> str:
    """不带外层包装或编号标签，按原字符串交付一次。"""
    preflight()
    return _prompt()


def _pairs(items: list[tuple[str, Any]]) -> Row:
    value = dict(items)
    if len(value) != len(items):
        raise ValueError("duplicate")
    return value


def _reject(_: str) -> Never:
    raise ValueError("non_integer")


def _claim(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 3
        and type(value[0]) is int
        and 0 <= value[0] <= 9999
        and value[1] in UNITS
        and value[2] in ("E1", "E2")
    )


def _clean(row: object) -> Row | str:
    if not isinstance(row, dict) or set(row) != {"a", "b", "direction", "action"}:
        return "shape"
    a, b, d, action = row["a"], row["b"], row["direction"], row["action"]
    if action == "decline" and a is b is d is None:
        return {"action": "decline", "a": None, "b": None, "direction": None}
    if action in ("draft", "reply", "ask") and d in ("eq", "gt", "lt") and _claim(a) and _claim(b):
        return {"action": action, "a": a.copy(), "b": b.copy(), "direction": d}
    return "value"


def decode(raw: str) -> list[Row | str]:
    """拒绝整包歧义；题内错误隔离。不记录解码器异常、原始值或其摘要。"""
    keys = [str(i + 1) for i in range(COUNT)]
    if len(raw) > 32768:
        return ["oversize"] * COUNT
    try:
        data = json.loads(
            raw, object_pairs_hook=_pairs, parse_constant=_reject, parse_float=_reject
        )
    except (ValueError, RecursionError):
        return ["malformed"] * COUNT
    if not isinstance(data, dict) or set(data).difference(keys):
        return ["envelope"] * COUNT
    return [_clean(data[key]) if key in data else "absent" for key in keys]
