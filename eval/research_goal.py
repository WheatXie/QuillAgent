"""脚本模型对真实研究流的离线验收。独立 CLI，导入服务之前隔离配置。"""

import argparse
import json
import os
import sys
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any
from uuid import uuid4

from case_ledger import build_ledger
from goal_links import VERSION, validate_links
from goal_links import fingerprint as link_fingerprint
from goal_observations import DIAGNOSIS_VERSION, diagnose, observe

HERE = Path(__file__).resolve().parent
DATA = HERE / "datasets" / "research-goal.v1.json"
type Row = dict[str, Any]
PLAN = {
    "approve": None,
    "reject": None,
    "conflict": None,
    "changed": "stale_source",
    "insufficient": "unsupported_claim",
    "forged": "forged_citation",
    "reconnect": None,
    "restart": None,
}


def _observe(run: Callable[[Path, str, Row], Row], root: Path, name: str, data: Row) -> Row:
    started = perf_counter()
    try:
        case = run(root / name, name, data)
    except Exception:  # noqa: BLE001 每题隔离，异常消息与调用参数不得进入报告
        return {
            "id": name,
            "defect_type": PLAN[name],
            "checks": {"execution": False},
            "facts": {},
            "trace_id": None,
            "native_runs": [],
            "terminal_confirmed": False,
            "trace": [],
            "note_sha256": None,
            "citations": {},
            "latency_ms": None,
        }
    case["latency_ms"] = round((perf_counter() - started) * 1000, 3)
    return case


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
        case["observation"] = observe(case)
        case["diagnosis"] = diagnose(case, fingerprint)
        status = case["diagnosis"]["task"]
        passed = status in ("passed", "abstained_correct")
        case.update(passed=passed, negative_control=bool(case["defect_type"]))
        row: Row = {
            "task_id": case["id"],
            "attempt": 1,
            "trace_id": case["trace_id"],
            "paper_group_id": "alpha-beta",
            "negative_control": case["negative_control"],
            "status": status,
            "latency_ms": case["latency_ms"],
        }
        if status == "missing_unknown":
            row["latency_ms"] = case["latency_ms"] = None
        elif not passed:
            row["failure"] = case["diagnosis"]["failure"]
        rows.append(row)
    ledger = build_ledger(run, rows, total)
    for case, trial in zip(cases, ledger["rows"], strict=True):
        case["trial_id"] = trial["trial_id"]
        case["native_status"] = "verified" if case["native_runs"] else "missing"
        case["native_sha256"] = link_fingerprint(case)
    validate_links(cases)
    trials = [c for c in cases if not c["negative_control"]]
    controls = [c for c in cases if c["negative_control"]]
    return {
        "schema_version": "research-goal.v1",
        "native_trace_version": VERSION,
        "diagnosis_version": DIAGNOSIS_VERSION,
        "ledger": ledger,
        "cases": cases,
        "grading_source": "local_execution",
        "execution_source": "synthetic",
        "model": "scripted.v1",
        "latency_scope": "case_wall_clock",
        "resume_scope": "research_checkpoint",
        "billing_equivalent": False,
        "limitations": ["synthetic_markdown", "no_semantic_judge", "no_sse_cursor"],
        "summary": {
            "unique_cases": total,
            "total_trials": total,
            "eligible": total - ledger["counts"]["missing_unknown"],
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
    if data.get("cases") != PLAN or set(data["sources"]) != {"alpha", "beta"}:
        parser.error("合成案例、负控标签或来源清单不符合预注册范围")
    parser.add_argument("--case", choices=PLAN)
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

        cases = [_observe(run_case, root, name, data) for name in plan]
    report = _report(cases, sha256(raw).hexdigest(), len(plan))
    print(json.dumps(report, ensure_ascii=False))
    if not report["summary"]["all_checks_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
