"""Small count-only projections for registered observations."""

from typing import Any

Record = dict[str, Any]


def _need(ok: bool) -> None:
    if not ok:
        raise ValueError("binding")


def _count(value: Any) -> int:
    _need(type(value) is int and value >= 0)
    return value


def _counts(values: Any) -> list[int]:
    _need(type(values) is list)
    return [_count(value) for value in values]


def focus162(before: Record, corrected: Record, summary: Record, *, hashes: Record) -> Record:  # noqa: ARG001
    """Recompute paired visibility and structural counts without retaining text."""
    _need(
        summary["protocol"] == "ctx160.pair.1"
        and summary["before"] == before["revision"]
        and summary["corrected"] == corrected["revision"]
    )
    old = {row["code"]: row for row in before["rows"]}
    new = {row["code"]: row for row in corrected["rows"]}
    _need(set(old) == set(new) == {pair["id"] for pair in summary["pairs"]})
    changed = control = old_seen = new_seen = old_control = new_control = 0
    added: list[int] = []
    gates = {
        phase: dict.fromkeys(("pointer", "unit", "veto", "budget", "pairs"), 0)
        for phase in ("before", "after")
    }
    for pair in summary["pairs"]:
        a, b = old[pair["id"]], new[pair["id"]]
        a_seen = _count(a["checks"]["follow_up"])
        b_seen = _count(b["checks"]["follow_up"])
        delta = _count(b["chars"]["follow_up"]) - _count(a["chars"]["follow_up"])
        _need(
            a["changed_focus"] is (pair["category"] == "missing_after_subject_change")
            and a_seen == _count(pair["before"])
            and b_seen == _count(pair["after"])
            and delta == _count(pair["follow_up_added_chars"])
            and _count(a["chars"]["initial"]) == _count(b["chars"]["initial"])
            and _count(a["chars"]["budget"]) == _count(b["chars"]["budget"])
        )
        if pair["category"] == "missing_after_subject_change":
            changed += 1
            old_seen += a_seen
            new_seen += b_seen
            added.append(delta)
        elif pair["category"] == "unaffected_control":
            control += 1
            old_control += a_seen
            new_control += b_seen
        else:
            _need(False)
        for phase, row in (("before", a), ("after", b)):
            for name in gates[phase]:
                value = row["checks"][name]
                _need(type(value) is int and value in (0, 1))
                gates[phase][name] += value
    retrofit = summary["retrofit"]
    _need(type(retrofit["unmodified_state"]) is bool)
    for rows in gates.values():
        rows["cases"] = len(summary["pairs"])
    return {
        "changed_cases": changed,
        "before_visible": old_seen,
        "after_visible": new_seen,
        "control_cases": control,
        "control_before": old_control,
        "control_after": new_control,
        "added_chars_min": min(added, default=0),
        "added_chars_max": max(added, default=0),
        "added_chars_total": sum(added),
        "recheck_cases": _count(retrofit["restore_phrasings"]),
        "recheck_before": _count(retrofit["initial"]["restore"]),
        "recheck_after": _count(retrofit["fixed"]["restore"]),
        "recheck_state_unchanged": int(retrofit["unmodified_state"]),
        "before": gates["before"],
        "after": gates["after"],
    }


def catalog165(  # noqa: PLR0913
    summary: Record,
    long_fixed: Record,
    long_minimal: Record,
    short_minimal: Record,
    short_fixed: Record,
    *,
    hashes: Record,
) -> Record:
    """Recompute tool-choice and usage totals from the four registered requests."""
    names = {path.rsplit("/", 1)[-1]: digest for path, digest in hashes.items()}
    _need(
        all(
            summary["hashes"][name] == names[name]
            for name in ("L-F.json", "L-M.json", "S-M.json", "S-F.json")
        )
    )
    fixed, minimal = (long_fixed, short_fixed), (long_minimal, short_minimal)
    pairs = {"L": (long_fixed, long_minimal), "S": (short_fixed, short_minimal)}
    _need(summary["order"] == ["fixed5", "minimal3"])
    for row in (*fixed, *minimal):
        _need(type(row["matched"]) is bool)
        _count(row["executed"])
        _count(row["latency_ms"])
        _count(row["usage"]["prompt_tokens"])
        _count(row["usage"]["completion_tokens"])
    _need(len(summary["pairs"]) == len(pairs))
    resolved = 0
    for pair in summary["pairs"]:
        f_row, m_row = pairs[pair["case"]]
        _need(
            type(pair["resolved"]) is bool
            and pair["resolved"] is True
            and _counts(pair["prompt_tokens"])
            == [f_row["usage"]["prompt_tokens"], m_row["usage"]["prompt_tokens"]]
            and _counts(pair["completion_tokens"])
            == [f_row["usage"]["completion_tokens"], m_row["usage"]["completion_tokens"]]
            and _counts(pair["latency_ms"]) == [f_row["latency_ms"], m_row["latency_ms"]]
        )
        resolved += int(pair["resolved"])
    _need(_count(summary["complete_pairs"]) == resolved)
    values = {}
    for name, arm in (("fixed5", fixed), ("minimal3", minimal)):
        values[name] = {
            "choices": sum(int(row["matched"]) for row in arm),
            "cases": len(arm),
            "input": sum(row["usage"]["prompt_tokens"] for row in arm),
            "output": sum(row["usage"]["completion_tokens"] for row in arm),
            "executions": sum(row["executed"] for row in arm),
        }
    _need(
        _counts(summary["prompt_tokens"])
        == [values["fixed5"]["input"], values["minimal3"]["input"]]
        and _counts(summary["completion_tokens"])
        == [values["fixed5"]["output"], values["minimal3"]["output"]]
        and _counts(summary["ok"]) == [values["fixed5"]["choices"], values["minimal3"]["choices"]]
    )
    return values | {
        "long_pair": {
            "fixed_ms": long_fixed["latency_ms"],
            "minimal_ms": long_minimal["latency_ms"],
        },
        "short_pair": {
            "fixed_ms": short_fixed["latency_ms"],
            "minimal_ms": short_minimal["latency_ms"],
        },
    }
