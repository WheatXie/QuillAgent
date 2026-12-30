"""本地逐题台账。每份报告限一个来源和候选，分母固定为全部计划题次。"""

import argparse
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

type Record = dict[str, Any]

SUCCESS = ("passed", "abstained_correct")
FAILURE = ("failed", "abstained_wrong")
UNSCORED = ("missing_unknown", "skipped", "not_run")
DEFAULTS = {
    "ticket": None,
    "trace_id": None,
    "paper_group_id": None,
    "latency_ms": None,
    "tokens": None,
    "cost_usd": None,
    "negative_control": False,
}


SOURCES = ("synthetic", "frozen_replay", "local_execution", "live_model", "human_review")
RUN_FIELDS = {
    "dataset",
    "dataset_sha256",
    "scope",
    "comparability_key",
    "unit",
    "environment",
    "source",
    "version",
    "variant",
    "run_id",
}
REQUIRED = {"task_id", "attempt", "status"}
LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}")
DIGEST = re.compile(r"[0-9a-f]{64}")
SECRET = re.compile(
    r"(?:^|[_.-])sk[-_]|akia|asia[A-Z0-9]{16}|gh[pousr]_|github_pat_|AIza|xox[baprs]-|bearer|secret|password|api[_.-]?key|private[_.-]?key",
    re.I,
)


STAGES = (
    "parse",
    "chunk",
    "retrieval",
    "locator",
    "context",
    "crop",
    "compression",
    "answer",
    "citation",
    "numeric",
    "abstention",
    "memory",
    "tool",
    "approval",
    "write",
    "trace",
    "terminal",
    "grading",
    "tool_selection",
    "tool_arguments",
    "skill",
    "collaboration",
    "permission",
    "persistence",
    "layout",
    "ui",
    "parse_queue",
    "model_service",
    "budget",
    "other",
)


def _failure(data: Record) -> Record:
    required = {"earliest_stage", "evidence_sha256"}
    if not isinstance(data, dict) or not required <= data.keys() <= required | {
        "unknown_items",
        "category",
    }:
        raise ValueError("invalid failure fields")
    _digest(data["evidence_sha256"])
    stage = data["earliest_stage"]
    unknown = data.get("unknown_items", [])
    if stage not in STAGES or (stage == "other" and not unknown):
        raise ValueError("invalid earliest stage or missing pending items")
    if (
        not isinstance(unknown, list)
        or not all(item in STAGES for item in unknown)
        or len(unknown) != len(set(unknown))
    ):
        raise ValueError("invalid pending items")
    category = "UNKNOWN_PENDING" if unknown else stage.upper()
    if data.get("category", category) != category:
        raise ValueError("category contradicts evidence")
    return data | {"category": category, "unknown_items": unknown.copy()}


def _label(value: object) -> None:
    if (
        not isinstance(value, str)
        or not (LABEL.fullmatch(value) or DIGEST.fullmatch(value))
        or SECRET.search(value)
    ):
        raise ValueError("invalid public label")


def _digest(value: object) -> None:
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("expected sha256")


def _check_run(run: Record) -> None:
    if not isinstance(run, dict) or run.keys() != RUN_FIELDS or run["source"] not in SOURCES:
        raise ValueError("invalid run or source")
    _digest(run["dataset_sha256"])
    for value in run.values():
        _label(value)


def _check_row(row: Record) -> None:
    if not isinstance(row, dict) or not REQUIRED <= row.keys() <= REQUIRED | DEFAULTS.keys() | {
        "failure"
    }:
        raise ValueError("invalid trial fields")
    _label(row["task_id"])
    for key in ("trace_id", "ticket", "paper_group_id"):
        if row.get(key) is not None:
            _label(row[key])
    if type(row.get("negative_control", False)) is not bool:
        raise ValueError("invalid negative_control")
    for key in ("latency_ms", "tokens", "cost_usd"):
        value = row.get(key)
        if value is None:
            continue
        if row["status"] in UNSCORED or type(value) not in (int, float) or value < 0:
            raise ValueError("invalid measurement")
        if type(value) is float and (key == "tokens" or not math.isfinite(value)):
            raise ValueError("invalid measurement")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _trial(run: Record, row: Record) -> Record:
    _check_row(row)
    if row["status"] not in SUCCESS + FAILURE + UNSCORED or type(row["attempt"]) is not int:
        raise ValueError("invalid status or attempt")
    if row["status"] in FAILURE:
        row = row | {"failure": _failure(row.get("failure", {}))}
    elif "failure" in row:
        raise ValueError("failure requires a failed status")
    identity = _canonical([run, row["task_id"], row["attempt"]])
    return DEFAULTS | row | {"trial_id": hashlib.sha256(identity.encode()).hexdigest()}


def build_ledger(run: Record, rows: list[Record], total_trials: int) -> Record:
    """用预先声明的总题次生成可序列化台账。"""
    _check_run(run)
    if (
        type(total_trials) is not int
        or total_trials <= 0
        or not isinstance(rows, list)
        or len(rows) != total_trials
    ):
        raise ValueError("invalid total_trials")
    trials = [_trial(run, row) for row in rows]
    metadata = {}
    attempts: Counter[str] = Counter()
    for trial in sorted(trials, key=lambda row: row["attempt"]):
        task = trial["task_id"]
        identity = trial["paper_group_id"], trial["negative_control"]
        if metadata.setdefault(task, identity) != identity:
            raise ValueError("inconsistent task metadata")
        attempts[task] += 1
        if attempts[trial["task_id"]] != trial["attempt"]:
            raise ValueError("duplicate or missing attempt")
    observed = Counter(row["status"] for row in trials)
    counts = {s: observed[s] for s in SUCCESS + FAILURE + UNSCORED}
    return {
        "run": run.copy(),
        "rows": trials,
        "total_trials": total_trials,
        "counts": counts,
        "shares": {s: n / total_trials for s, n in counts.items()},
        "offline_recomputable": run["source"] == "frozen_replay",
    }


def validate_ledger(report: Record) -> None:
    """由原始字段复算并逐项核对，禁止未声明字段。"""
    if not isinstance(report, dict) or report.keys() != {
        "run",
        "rows",
        "total_trials",
        "counts",
        "shares",
        "offline_recomputable",
    }:
        raise ValueError("invalid ledger fields")
    if not isinstance(report["rows"], list) or not all(isinstance(r, dict) for r in report["rows"]):
        raise ValueError("invalid ledger rows")
    rows = [{k: v for k, v in row.items() if k != "trial_id"} for row in report["rows"]]
    expected = build_ledger(report["run"], rows, report["total_trials"])
    if _canonical(expected) != _canonical(report):
        raise ValueError("ledger mismatch")


def _transition(before: str, after: str) -> str:
    if before in UNSCORED or after in UNSCORED:
        return "unscored"
    if before in SUCCESS:
        return "stable_success" if after in SUCCESS else "regressed"
    return "improved" if after in SUCCESS else "persistent_failure"


def pair_ledgers(before: Record, after: Record) -> Record:
    """逐题次核对复测，失败转好与新增回退分别列出。"""
    validate_ledger(before)
    validate_ledger(after)
    baseline, candidate = before["run"], after["run"]
    locked = RUN_FIELDS - {"version", "variant", "run_id"}
    if baseline["run_id"] == candidate["run_id"] or any(
        baseline[k] != candidate[k] for k in locked
    ):
        raise ValueError("incomparable runs")
    left = {(r["task_id"], r["attempt"]): r for r in before["rows"]}
    right = {(r["task_id"], r["attempt"]): r for r in after["rows"]}
    if left.keys() != right.keys():
        raise ValueError("different trial sets")
    groups: Record = {
        key: []
        for key in ("improved", "regressed", "persistent_failure", "stable_success", "unscored")
    }
    for key in sorted(left):
        old, new = left[key], right[key]
        if any(old[k] != new[k] for k in ("paper_group_id", "negative_control")):
            raise ValueError("different task metadata")
        groups[_transition(old["status"], new["status"])].append(
            {
                "task_id": old["task_id"],
                "attempt": old["attempt"],
                "before_trial_id": old["trial_id"],
                "after_trial_id": new["trial_id"],
                "before_ticket": old["ticket"],
                "after_ticket": new["ticket"],
                "before_status": old["status"],
                "after_status": new["status"],
            }
        )
    return {"before_run": before["run"].copy(), "after_run": after["run"].copy(), **groups}


def _unique_fields(pairs: list[tuple[str, object]]) -> Record:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _read(path: Path) -> Record:
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("cannot read unique JSON object") from exc
    if not isinstance(data, dict):
        raise ValueError("expected JSON object")
    return data


def main() -> None:
    """离线读取 JSON，验证后才向标准输出写入结果。"""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="输入包含 run、rows、total_trials 的 JSON").add_argument(
        "path", type=Path
    )
    commands.add_parser("validate", help="复算并校验台账").add_argument("path", type=Path)
    pair = commands.add_parser("pair", help="配对基线与同口径复测台账")
    pair.add_argument("path", type=Path)
    pair.add_argument("candidate", type=Path)
    args = parser.parse_args()
    raw = _read(args.path)
    if args.command == "build":
        if raw.keys() != {"run", "rows", "total_trials"}:
            raise ValueError("expected run, rows, total_trials")
        result = build_ledger(**raw)
    elif args.command == "pair":
        result = pair_ledgers(raw, _read(args.candidate))
    else:
        validate_ledger(raw)
        result = {"valid": True}
    print(_canonical(result))


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error)) from None
