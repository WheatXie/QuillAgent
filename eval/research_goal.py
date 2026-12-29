"""脚本模型对真实研究流的离线验收。独立 CLI，导入服务之前隔离配置。"""

import argparse
import asyncio
import json
import os
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from case_ledger import build_ledger

HERE = Path(__file__).resolve().parent
DATA = HERE / "datasets" / "research-goal.v1.json"
type Row = dict[str, Any]


def _stage(checks: Row) -> str:
    for stage, names in (
        ("approval", ("preview", "approval", "duplicate_blocked", "version_blocked")),
        ("citation", ("invalid_citation",)),
        ("write", ("write", "files")),
        ("terminal", ("terminal",)),
        ("abstention", ("abstention",)),
        ("locator", ("locators",)),
    ):
        if any(checks.get(key) is False for key in names):
            return stage
    return "grading"


def _report(cases: list[Row], fingerprint: str, total: int) -> Row:
    run = {
        "dataset": "research-goal.v1",
        "dataset_sha256": fingerprint,
        "scope": "development",
        "comparability_key": "note.v1",
        "unit": "trial",
        "environment": "offline",
        "source": "synthetic",
        "version": "research.v1",
        "variant": "scripted.v1",
        "run_id": uuid4().hex,
    }
    rows: list[Row] = []
    for case in cases:
        passed = all(case["checks"].values())
        case.update(passed=passed, trace_id=uuid4().hex, negative_control=bool(case["defect_type"]))
        row: Row = {
            "task_id": case["id"],
            "attempt": 1,
            "trace_id": case["trace_id"],
            "paper_group_id": "alpha-beta",
            "negative_control": case["negative_control"],
            "status": "passed" if passed else "failed",
        }
        if passed and case["id"] == "insufficient":
            row["status"] = "abstained_correct"
        if not passed:
            row["failure"] = {
                "earliest_stage": _stage(case["checks"]),
                "unknown_items": ["tool", "grading"],
                "evidence_sha256": sha256(json.dumps(case, sort_keys=True).encode()).hexdigest(),
            }
        rows.append(row)
    ledger = build_ledger(run, rows, total)
    for case, trial in zip(cases, ledger["rows"], strict=True):
        case["trial_id"] = trial["trial_id"]
    trials = [c for c in cases if not c["negative_control"]]
    controls = [c for c in cases if c["negative_control"]]
    return {
        "schema_version": "research-goal.v1",
        "ledger": ledger,
        "cases": cases,
        "grading_source": "local_execution",
        "summary": {
            "trials_total": len(trials),
            "trials_passed": sum(c["passed"] for c in trials),
            "negative_controls_total": len(controls),
            "negative_controls_caught": sum(c["passed"] for c in controls),
            "all_checks_passed": all(c["passed"] for c in cases),
        },
    }


def main() -> None:
    """所有副作用限定在新建临时目录，不接受外部数据集和存储地址。"""
    raw = DATA.read_bytes()
    data = json.loads(raw)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=data["cases"])
    selected = parser.parse_args().case
    plan = [selected] if selected else list(data["cases"])
    with TemporaryDirectory(prefix="research-goal-") as directory:
        root = Path(directory)
        os.environ.update(
            PYTHON_DOTENV_DISABLED="1",
            QUILL_DATA_DIR=directory,
            QUILL_PROJECTS_DIR=str(root / "projects"),
            QUILL_DATABASE_URL="sqlite+aiosqlite:///:memory:",
        )
        sys.path.insert(0, str(HERE.parent / "backend" / "src"))
        from research_goal_flow import run_case  # noqa: PLC0415

        cases = [asyncio.run(run_case(root / name, name, data)) for name in plan]
    report = _report(cases, sha256(raw).hexdigest(), len(plan))
    print(json.dumps(report, ensure_ascii=False))
    if not report["summary"]["all_checks_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
