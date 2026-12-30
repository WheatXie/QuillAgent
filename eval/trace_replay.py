"""只重跑内置合成脚本。每题每轮新建数据库和目录，线上诊断快照不能作为输入。"""

import argparse
import asyncio
import json
import os
import re
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from case_ledger import build_ledger
from research_goal import HERE, Row
from trace_replay_checks import CONTROLS, inject, inspect_record

PLAN = ("approve", "reject")
FIXTURE = Path(__file__).resolve().parent / "datasets" / "research-goal.v1.json"
FIXTURE_SHA256 = "89916f4bf6b08b9d744ffdbaad7ddc63f3dfd8e54bcfd7ddf5076d5dcaf4bddd"


def digest(value: object) -> str:
    """只返回结构指纹，不输出业务负载。"""
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _source(row: Row | None) -> Row:
    row = row or {}
    key, count = row.get("run_id"), row.get("event_count")
    return {
        "run_id": key if isinstance(key, str) and re.fullmatch("[0-9a-f]{12}", key) else None,
        "event_count": count if type(count) is int and count > 0 else None,
    }


def _semantic(record: Row) -> str:
    spans = record["export"]["spans"]
    order = {s["span_id"]: i for i, s in enumerate(spans)}
    structure = [
        [
            order.get(s["parent_span_id"]),
            s["kind"],
            s["name"],
            s["attempt"],
            s["status"],
            s["reason"],
            s["citations"],
        ]
        for s in spans
    ]
    result = record["result"]
    return digest(
        [
            structure,
            result["trace"],
            result["citations"],
            result["note_sha256"],
            record["events"][-1]["assistant"]["content"],
        ]
    )


def _receipts(frames: list[Row], spans: list[Row]) -> list[Row]:
    """仅在整条记录已通过结构与脚本白名单校验后投影。"""
    changes: dict[str, list[int]] = {}
    for event in frames:
        changes.setdefault(event["node"]["node_id"], []).append(event["run"]["event_count"])
    keys = ("span_id", "parent_span_id", "kind", "name", "attempt", "status")
    return [{**{k: s[k] for k in keys}, "frames": changes[s["span_id"]]} for s in spans]


def _case(record: Row, name: str, attempt: int) -> Row:
    events = record["events"]
    frames = [e for e in events if e["type"] == "trace"]
    stream = _source(frames[-1]["run"] if frames else None)
    result = record["result"]
    last = events[-1]["type"] if events else None
    issue = inspect_record(record)
    passed = issue is None
    return {
        "id": name,
        "attempt": attempt,
        "trace_id": stream["run_id"],
        "stream": stream,
        "detail": _source(record["detail"]),
        "export": _source(record["export"]),
        "spans": _receipts(frames, record["export"]["spans"]) if passed else [],
        "span_count": len((record["export"] or {}).get("spans", [])),
        "last_event": last if last in ("done", "error", "trace") else None,
        "terminal_confirmed": passed,
        "passed": passed,
        "issue": issue,
        "semantic_sha256": _semantic(record) if passed else None,
        "note_sha256": result["note_sha256"],
    }


def _trial(case: Row) -> Row:
    row: Row = {
        "task_id": case["id"],
        "attempt": case["attempt"],
        "trace_id": case["trace_id"],
        "paper_group_id": "alpha-beta",
        "status": "passed" if case["passed"] else "failed",
    }
    if case["issue"] in ("fixture", "execution"):
        row["status"] = "missing_unknown"
    elif not case["passed"]:
        stage = {
            "write": "write",
            "terminal": "terminal",
            "business": "tool",
            "outcome": "grading",
        }.get(case["issue"], "trace")
        row["failure"] = {
            "earliest_stage": stage,
            "evidence_sha256": digest(case),
            "unknown_items": ["approval", "locator"] if case["issue"] == "outcome" else [],
        }
    return row


def _report(cases: list[Row], controls: list[Row]) -> Row:
    run = {
        "dataset": "trace-replay.v1",
        "dataset_sha256": FIXTURE_SHA256,
        "scope": "development",
        "comparability_key": "trace.v2",
        "unit": "trial",
        "environment": "offline",
        "source": "synthetic",
        "version": "research.v1",
        "variant": "scripted.v1",
        "run_id": uuid4().hex,
    }
    ledger = build_ledger(run, [_trial(c) for c in cases], len(PLAN) * 2)
    originals = {}
    for case, row in zip(cases, ledger["rows"], strict=True):
        case["trial_id"] = row["trial_id"]
        case["replay_of"] = originals.get(case["id"])
        originals[case["id"]] = row["trial_id"]
    for control in controls:
        control.update(trial_id=cases[0]["trial_id"], trace_id=cases[0]["trace_id"])
    caught = sum(c["caught"] for c in controls)
    return {
        "negative_controls": controls,
        "schema_version": "trace-replay.v1",
        "execution_source": "synthetic",
        "grading_source": "local_execution",
        "replay_scope": "synthetic_only",
        "limitations": ["no_sse_cursor", "no_live_replay", "semantic_equivalence_only"],
        "ledger": ledger,
        "cases": cases,
        "summary": {
            "unique_cases": len(PLAN),
            "total_trials": ledger["total_trials"],
            "eligible": ledger["total_trials"] - ledger["counts"]["missing_unknown"],
            "negative_controls_total": len(CONTROLS),
            "negative_controls_caught": caught,
            "all_checks_passed": all(c["passed"] for c in cases) and caught == len(CONTROLS),
        },
    }


def _controls(record: Row | None) -> list[Row]:
    rows = []
    for defect, expected in CONTROLS.items():
        observed = None
        if record:
            corrupted = inject(record, defect)
            observed = inspect_record(corrupted)
            if inspect_record(corrupted) != observed:
                observed = "inconsistent"
        rows.append(
            {
                "defect_type": defect,
                "expected": expected,
                "observed": observed,
                "caught": observed == expected,
            }
        )
    return rows


def _missing(name: str, attempt: int, issue: str) -> Row:
    return {
        "id": name,
        "attempt": attempt,
        "trace_id": None,
        "stream": None,
        "detail": None,
        "export": None,
        "last_event": None,
        "terminal_confirmed": False,
        "passed": False,
        "issue": issue,
        "spans": [],
        "span_count": None,
        "semantic_sha256": None,
        "note_sha256": None,
    }


def _execute(root: Path, data: Row, fault: str | None) -> Row:
    from trace_replay_flow import capture  # noqa: PLC0415

    cases: list[Row] = []
    controls = _controls(None)
    seen = set()
    for name in PLAN:
        for attempt in (1, 2):
            injected = fault if name == "approve" and attempt == 2 else None
            try:
                sandbox = root / f"{name}-{attempt}"
                sandbox.mkdir()
                record = asyncio.run(capture(sandbox, name, data))
                if injected:
                    record = inject(record, injected)
                case = _case(record, name, attempt)
                if case["passed"] and case["trace_id"] in seen:
                    case.update(passed=False, issue="identity")
                if (
                    case["passed"]
                    and attempt == 2
                    and cases[-1]["passed"]
                    and case["semantic_sha256"] != cases[-1]["semantic_sha256"]
                ):
                    case.update(passed=False, issue="replay_mismatch")
                if not cases and case["passed"]:
                    controls = _controls(record)
            except Exception:  # noqa: BLE001 保留缺测，禁止将运行参数或异常原文打印到报告
                case = _missing(name, attempt, "execution")
            seen.add(case["trace_id"])
            cases.append(case | {"injected": injected})
    return _report(cases, controls)


def _run(fault: str | None) -> Row:
    try:
        raw = FIXTURE.read_bytes() if not FIXTURE.is_symlink() else b""
    except OSError:
        raw = b""
    if sha256(raw).hexdigest() != FIXTURE_SHA256:
        return _report(
            [_missing(name, i, "fixture") for name in PLAN for i in (1, 2)], _controls(None)
        )
    with TemporaryDirectory(prefix="trace-replay-") as directory:
        root = Path(directory)
        os.environ.update(
            PYTHON_DOTENV_DISABLED="1",
            QUILL_DATA_DIR=directory,
            QUILL_PROJECTS_DIR=str(root / "projects"),
            QUILL_DATABASE_URL="sqlite+aiosqlite:///:memory:",
        )
        sys.path.insert(0, str(HERE.parent / "backend" / "src"))
        return _execute(root, json.loads(raw), fault)


def main() -> None:
    """独立进程运行，不允许传入快照、任务、数据库或项目目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inject", choices=CONTROLS, help="额外污染批准重演的输入，验证命令拒绝")
    fault = parser.parse_args().inject
    report = _run(fault)
    print(json.dumps(report))
    if not report["summary"]["all_checks_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
