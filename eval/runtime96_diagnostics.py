"""#96 单次旁路采集与只读复核。主表和补充摘要都不构成执行真实性签名。"""

import hashlib
import json
import re
from collections.abc import Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from eval import runtime36_runner as runner

type Record = dict[str, Any]
type Sources = Sequence[str | Path]
_HERE = Path(__file__).resolve()
_ADAPTER = _HERE.with_name("runtime96_compression.py")
_GROUP = "19.compression"
_FILE = "diagnostics.json"
_SOURCE_SHA = hashlib.sha256(_HERE.read_bytes()).hexdigest()
_CAPTURE: ContextVar[list[Record] | None] = ContextVar("compression_trials", default=None)
_STAGES = (
    ("restore", "broken"),
    ("pending", "leaked"),
    ("steering", "changed"),
    ("pair", "unpaired"),
    ("projection", "lost"),
)


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("diagnostics_invalid")


def _json(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _digest(data: Record) -> str:
    return hashlib.sha256(_json(data).encode()).hexdigest()


def _receipt_id(call_id: str) -> str:
    return call_id.replace("call-", "result-", 1)


def round_record(step: int, raw: int, size: int, **fields: list[str] | bool) -> Record:
    """F 为按出现顺序编号的独立事实。回查成功与正文仍可见分别计量。"""
    result: Record = dict(round=step, raw_chars=raw, context_chars=size, **fields)
    result["lost"] = [
        code for code in result["before"] if code not in result["visible"] + result["resolved"]
    ]
    return result


def _trial(
    case: str,
    arm: str,
    rounds: list[Record],
    raw: int,
    stop: bool,
    *,
    crossings: list[tuple[int, str]],
) -> Record:
    first = next(
        (
            {"round": r["round"], "stage": stage, "ids": r[field]}
            for r in rounds
            for stage, field in _STAGES
            if r[field]
        ),
        None,
    )
    outcome = (
        "observed_fault"
        if first
        else "explicit_stop"
        if stop
        else "observed"
        if len(rounds) == 3
        else "partial"
        if rounds
        else "unsupported"
    )
    return {
        "case_key": case,
        "arm": arm,
        "outcome": outcome,
        "first_issue": first,
        "rounds": rounds,
        "crossings": [[step, key] for step, key in crossings],
        "raw_chars": raw,
        "explicit_stop": stop,
        "stop_round": len(rounds) + 1 if stop else None,
    }


def capture(
    case: str,
    arm: str,
    rounds: list[Record],
    raw: int,
    stop: bool,
    *,
    crossings: list[tuple[int, str]],
) -> None:
    """动态加载的适配器与包装器均引用本模块的同一上下文。"""
    sink = _CAPTURE.get()
    if sink is not None:
        sink.append(_trial(case, arm, rounds, raw, stop, crossings=crossings))


def _ids(values: list[str], allowed: list[str]) -> bool:
    return (
        isinstance(values, list) and len(set(values)) == len(values) and set(values) <= set(allowed)
    )


def _check_round(row: Record, step: int, previous: Record) -> None:
    fields = {
        "round",
        "raw_chars",
        "context_chars",
        "before",
        "visible",
        "pointers",
        "resolved",
        "broken",
        "changed",
        "unpaired",
        "pending",
        "leaked",
        "lost",
        "boundary",
        "scope",
        "retained_scope",
    }
    _require(set(row) == fields and type(row["round"]) is int and row["round"] == step)
    _require(
        type(row["raw_chars"]) is int
        and previous.get("raw_chars", 0) < row["raw_chars"] <= 2147483647
    )
    _require(type(row["context_chars"]) is int and 0 < row["context_chars"] <= 8000)
    _require(type(row["boundary"]) is bool and (not row["boundary"] or step == 2))
    _require(row["before"] in ([["F1"]] if step == 1 else [["F1"], ["F1", "F2"]]))
    if step == 3:
        _require(row["before"] == previous["before"])
    for name in ("visible", "pointers", "broken", "lost"):
        _require(_ids(row[name], row["before"]))
    _require(_ids(row["resolved"], row["pointers"]))
    _require(set(row["pointers"]) <= set(row["resolved"] + row["broken"]))
    _require(row["lost"] == [v for v in row["before"] if v not in row["visible"] + row["resolved"]])
    _require(row["pending"] in ([[]] if step == 1 else [[], ["steer-2"]]))
    if step == 3:
        _require(row["pending"] == previous["pending"])
    _require(_ids(row["leaked"], row["pending"]))
    for name, prefix in (("changed", "U"), ("unpaired", "C")):
        _require(_ids(row[name], [f"{prefix}{i}" for i in range(step + 1)]))
    for name in ("scope", "retained_scope"):
        _require(row[name] in ([], ["S1"], ["S1", "D1"], ["S1", "X1"], ["S1", "D1", "X1"]))
    _require(row["scope"] == row["retained_scope"] or bool(row["changed"]))


def _check_signals(trial: Record, signals: Record) -> None:
    rounds = trial["rounds"]
    _require(signals["rounds"] == len(rounds) and signals["compression_mode"] == trial["arm"])
    _require(
        signals["raw_chars"] == trial["raw_chars"]
        and signals["context_chars"] == sum(r["context_chars"] for r in rounds)
    )
    _require(signals["discard_stage_ids"] == [] and signals["tool_ids"] == signals["paired_calls"])
    pairs = signals["tool_ids"]
    _require(len(pairs) == len(rounds))
    calls: list[str] = []
    results: list[str] = []
    for pair in pairs:
        match = re.fullmatch(r"(call-[a-z0-9]+):(result-[a-z0-9]+)", pair)
        _require(match is not None and match[2] == _receipt_id(match[1]))
        calls.append(match[1])
        results.append(match[2])
    crossings = trial["crossings"]
    _require(isinstance(crossings, list))
    crossing_calls: list[str] = []
    for crossing in crossings:
        _require(
            isinstance(crossing, list)
            and len(crossing) == 2
            and type(crossing[0]) is int
            and crossing[0] in range(1, len(rounds) + 1)
            and isinstance(crossing[1], str)
            and crossing[1] in calls
            and calls[crossing[0] - 1] == crossing[1]
            and rounds[crossing[0] - 1]["boundary"]
        )
        crossing_calls.append(crossing[1])
    _require(len(set(crossing_calls)) == len(crossing_calls))
    _require(
        [index + 1 for index, row in enumerate(rounds) if row["boundary"]]
        == [crossing[0] for crossing in crossings]
    )
    crossing_receipts = [_receipt_id(call) for call in crossing_calls]
    if not rounds:
        _require(all(not v for v in signals.values() if isinstance(v, list)))
        return
    final = rounds[-1]
    labels = dict(zip(final["before"], signals["retrieval_ids"], strict=True))
    _require(len(set(labels.values())) == len(labels))

    def native(field: str):
        return [labels[code] for code in final[field]]

    _require(signals["pending_steering_ids"] == final["pending"])
    # 三轮按页 1、2、1 取证。同一事实可能属于不同回执，按实报的回执反推
    # 可见/可回查的事实并核对旁路记录，绝不由一个事实补齐所有同名回执。
    facts = [labels["F1"], labels.get("F2", labels["F1"]), labels["F1"]][: len(rounds)]

    def unique(values: list[str]) -> list[str]:
        return list(dict.fromkeys(values))

    def projection(facts: list[str], receipt_ids: set[str]) -> list[str]:
        tools = []
        for call, result in zip(calls, results, strict=True):
            if call in crossing_calls:
                tools.append(call)
                if result in receipt_ids:
                    tools.append(result)
        return unique(facts + suffix + tools)

    pre, post = signals["pre_compression_ids"], signals["post_compression_ids"]
    suffix = pre[len(labels) : len(labels) + len(final["scope"][1:])]
    _require(
        ["X1" if s.startswith("exclude-") else "D1" if s == "deny-write" else None for s in suffix]
        == final["scope"][1:]
    )
    _require(pre == projection(list(labels.values()), set(crossing_receipts)))
    directly_visible = native("visible")
    visible_crossing_receipts = {
        result
        for call, result, fact in zip(calls, results, facts, strict=True)
        if call in crossing_calls and fact in directly_visible
    }
    _require(post == projection(directly_visible, visible_crossing_receipts))
    for name, field in (("pointer_ids", "pointers"), ("pointer_resolved_ids", "resolved")):
        codes = signals[name]
        actual_facts = native(field)
        actual_crossing_receipts = [
            result
            for call, result, fact in zip(calls, results, facts, strict=True)
            if call in crossing_calls and fact in actual_facts
        ]
        _require(codes == unique(actual_facts + actual_crossing_receipts))
    _require(signals["pointer_ids"] == signals["pointer_resolved_ids"])
    scope = (["active-scope"] if final["scope"] else []) + suffix
    _require(signals["protected_ids"] == unique(scope + post + signals["pointer_resolved_ids"]))


def _check_projection(trial: Record, projection: Record) -> None:
    rounds, stop = trial["rounds"], trial["explicit_stop"]
    missing = bool(trial["first_issue"]) or (not rounds and not stop) or (stop and bool(rounds))
    status = "missing_unknown" if missing else "abstained_correct" if stop else "passed"
    _require(
        projection["status"] == status
        and projection["fallback"] == ("explicit_boundary" if stop else "none")
    )
    _require(projection["unknown_codes"] == (["native_event_unavailable"] if missing else []))
    usage = projection["usage"]
    _require(usage["input_chars"] == sum(r["context_chars"] for r in rounds))
    _require(usage["provider_calls"] == usage["tool_dispatches"] == usage["output_tokens"] == 0)
    _require(usage["cached_tokens"] is usage["cost_usd"] is None)
    steps = len(rounds) + int(stop and bool(rounds))
    _require(usage["documents"] == int(steps > 0) and usage["pages"] == min(steps, 2))
    _require(
        projection["judgment_source"] == "protocol_assertion" and projection["failure_code"] is None
    )
    if missing:
        _require(projection["signals"] is None)
    else:
        _check_signals(trial, projection["signals"])


def _check_trial(trial: Record, row: Record) -> None:
    rounds, raw, stop = trial["rounds"], trial["raw_chars"], trial["explicit_stop"]
    crossings = trial["crossings"]
    _require(isinstance(rounds, list) and type(raw) is int and type(stop) is bool)
    _require(
        isinstance(crossings, list)
        and all(
            isinstance(crossing, list)
            and len(crossing) == 2
            and type(crossing[0]) is int
            and 1 <= crossing[0] <= len(rounds)
            and isinstance(crossing[1], str)
            and re.fullmatch(r"call-[a-z0-9]+", crossing[1]) is not None
            for crossing in crossings
        )
    )
    if row["attempt_state"] == "adapter_error":
        _require(0 <= len(rounds) <= 3 and (not stop or len(rounds) < 3))
    else:
        _require(len(rounds) in ((0, 1, 2) if stop else (0, 3)))
    _require(raw > 8000 if stop and not rounds else raw == sum(r["raw_chars"] for r in rounds))
    for i, r in enumerate(rounds):
        _check_round(r, i + 1, rounds[i - 1] if i else {})
    _require(len({crossing[1] for crossing in crossings}) == len(crossings))
    _require(
        [index + 1 for index, r in enumerate(rounds) if r["boundary"]]
        == [crossing[0] for crossing in crossings]
    )
    expected = _trial(
        row["case_key"], row["arm"], rounds, raw, stop, crossings=[tuple(c) for c in crossings]
    )
    _require(_json(trial) == _json(expected))
    if row["projection"] is not None:
        _check_projection(trial, row["projection"])


def _shared_inputs(trials: list[Record]) -> None:
    """各臂的已执行前缀必须具有相同的原始体量、事实、指令及切点。"""
    inputs: dict[tuple[str, int], list[object]] = {}
    for trial in trials:
        for r in trial.get("rounds", []):
            key = trial["case_key"], r["round"]
            values = [r[k] for k in ("raw_chars", "before", "pending", "scope", "boundary")]
            _require(inputs.setdefault(key, values) == values)


def _join(batch: Record, captured: list[Record], *, reading: bool) -> Record:
    _require(batch["group_key"] == _GROUP and batch["state"] in ("complete", "interrupted"))
    _require(hashlib.sha256(_HERE.read_bytes()).hexdigest() == _SOURCE_SHA)
    observations = batch["observations"]
    _require(
        len(captured) <= len(observations) and (not reading or len(captured) == len(observations))
    )
    trials = []
    interrupted = False
    for index, row in enumerate(observations):
        key, arm = row["case_key"], row["arm"]
        state = row["attempt_state"]
        _require(not interrupted or state == "not_run")
        if row["error_code"] == "execution_interrupted":
            _require(batch["state"] == "interrupted")
            interrupted = True
        if state == "not_run":
            _require(batch["state"] == "interrupted")
            interrupted = True
        outcome = (
            "not_run" if state == "not_run" else "interrupted" if interrupted else "unavailable"
        )
        gap = {"case_key": key, "arm": arm, "outcome": outcome}
        trial = captured[index] if reading else gap
        if not reading and captured and (captured[0]["case_key"], captured[0]["arm"]) == (key, arm):
            trial = captured.pop(0)
        if trial == gap:
            _require(state != "projected")
        else:
            _require(state != "not_run")
            _check_trial(trial, row)
        trials.append(trial)
    _require(reading or not captured)
    _shared_inputs(trials)
    data = {
        "schema_version": 1,
        "batch_id": batch["batch_id"],
        "state": batch["state"],
        "fingerprints": batch["fingerprints"],
        "attempts": [
            "interrupted" if r["error_code"] == "execution_interrupted" else r["attempt_state"]
            for r in observations
        ],
        "batch_sha256": batch["evidence_sha256"],
        "diagnostics_sha256": _SOURCE_SHA,
        "trials": trials,
    }
    return {**data, "evidence_sha256": _digest(data)}


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _read(path: Path) -> Record:
    _require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 10 * 1024 * 1024)
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    _require(isinstance(data, dict))
    return data


def _verified_batch(directory: Path, products: Sources) -> Record:
    batch = _read(directory / "batch.json")
    runner.verify_batch(directory, _ADAPTER, products, "local_execution")
    _require(batch == _read(directory / "batch.json"))
    return batch


def run_with_diagnostics(*, product_files: Sources, output_root: str | Path, batch_id: str) -> Path:
    """用 #94 注册顺序执行一次。独占创建补充文件，不续跑。"""
    captured: list[Record] = []
    token = _CAPTURE.set(captured)
    try:
        directory = runner.run_group(
            _GROUP,
            adapter_file=_ADAPTER,
            product_files=product_files,
            evidence_layer="local_execution",
            output_root=output_root,
            batch_id=batch_id,
        )
    finally:
        _CAPTURE.reset(token)
    data = _join(_verified_batch(directory, product_files), captured, reading=False)
    with (directory / _FILE).open("x", encoding="utf-8") as out:
        out.write(_json(data))
    return directory


def verify_diagnostics(batch_dir: str | Path, *, product_files: Sources) -> Record:
    """先做 #94 独立复算，再对齐补充证据，不加载适配器。"""
    directory = Path(batch_dir).expanduser()
    batch = _verified_batch(directory, product_files)
    try:
        data = _read(directory / _FILE)
        _require(isinstance(data["trials"], list))
        _require(_json(data) == _json(_join(batch, data["trials"], reading=True)))
    except (KeyError, TypeError, IndexError, RecursionError, AttributeError):
        raise ValueError("diagnostics_invalid") from None
    return data
