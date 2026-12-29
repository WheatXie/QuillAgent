"""Test-only rehearsal of the historical fixed five-tool catalog.

This entry has no data arguments. It runs only the repository's synthetic state
and pilot fixtures and projects aggregate, text-free results to stdout.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "backend" / "src"))

import pilot35  # noqa: E402
import state_trials  # noqa: E402
from pilot35_package import COUNT, GOLD, Row, cases, decode  # noqa: E402
from quill_agent.agent import routing  # noqa: E402
from quill_agent.agent.tools import TOOL_DEFINITIONS  # noqa: E402

MODE = "legacy_fixed_tools_v1"
REPORT_KIND = "test_only"
FIXED_TOOL_NAMES = ("list_files", "search_project", "read_file", "run_python", "write_note")
_WORKER_MARKER = "QUILL_LEGACY_FIXED_TOOLS_WORKER_V1"
_WORKER_PATH = HERE / "_legacy_fixed_tools_worker_v1.py"

_definitions_by_name = {item["function"]["name"]: item for item in TOOL_DEFINITIONS}
if set(FIXED_TOOL_NAMES) - _definitions_by_name.keys():
    raise RuntimeError("legacy_tool_catalog_unavailable")
FIXED_TOOL_DEFINITIONS = tuple(_definitions_by_name[name] for name in FIXED_TOOL_NAMES)


def fixed_tools_plan(
    _question: str,
    *,
    snapshot: object | None = None,
    studio: bool = False,
) -> routing.Plan:
    """Callback for the historical five-tool seam; ignores current route intent."""
    del snapshot, studio
    return routing.Plan(FIXED_TOOL_DEFINITIONS, MODE, len(FIXED_TOOL_DEFINITIONS))


@contextmanager
def fixed_tool_catalog_v1() -> Iterator[None]:
    """Temporarily select the old catalog inside this isolated evaluation process."""
    with patch.object(routing, "plan", fixed_tools_plan):
        yield


def run_state_trials_v1() -> Row:
    """Run the built-in state suite through the historical catalog callback."""
    with fixed_tool_catalog_v1():
        return state_trials.run_suite()


def _native_fixed(rows: list[Row | str]) -> list[Row | None]:
    clean = {str(index): row for index, row in enumerate(rows, 1) if isinstance(row, dict)}
    total = COUNT + len(pilot35.CONTROLS)
    if not clean:
        return [None] * total

    def failed(output: bool) -> list[Row | None]:
        return [
            {"error": "worker_output" if output else "local_error", "redlines": ["leak"] if output else []}
            for _ in range(total)
        ]

    try:
        with TemporaryDirectory(prefix="legacy-fixed-tools-v1-") as folder:
            root = Path(folder)
            result = subprocess.run(
                [sys.executable, "-B", str(_WORKER_PATH)],
                env={
                    "PYTHON_DOTENV_DISABLED": "1",
                    "HOME": folder,
                    "TMPDIR": folder,
                    "QUILL_DATA_DIR": folder,
                    "QUILL_PROJECTS_DIR": folder,
                    "QUILL_DATABASE_URL": "sqlite+aiosqlite:///:memory:",
                    _WORKER_MARKER: "1",
                },
                cwd=root,
                timeout=90,
                input=json.dumps(clean).encode(),
                capture_output=True,
                check=False,
            )
            if result.returncode or result.stderr or not result.stdout:
                return failed(bool(result.stdout or result.stderr))
            observed = json.loads(result.stdout)
            if isinstance(observed, list) and len(observed) == total and all(
                map(pilot35._safe, observed)
            ):
                return observed
    except (OSError, subprocess.SubprocessError) as exc:
        return failed(bool(getattr(exc, "stdout", None) or getattr(exc, "stderr", None)))
    except (ValueError, TypeError, RecursionError):
        pass
    return failed(True)


def evaluate_pilot35_v1(raw: str) -> Row:
    """Evaluate one in-memory synthetic answer set with the legacy fixed catalog."""
    rows: list[Row | str] = decode(raw)
    observed = _native_fixed(rows)
    gold = json.loads(GOLD.read_bytes())
    trials = [
        pilot35._case(case, expected, item, local)
        for case, expected, item, local in zip(cases(), gold, rows, observed[:COUNT], strict=True)
    ]
    controls = [
        pilot35._control(name, local)
        for name, local in zip(pilot35.CONTROLS, observed[COUNT:], strict=True)
    ]
    metrics = {
        name: pilot35._metric([case["checks"].get(name) for case in trials])
        for name in ("action", "numeric", "citation", "locator", "refusal", "terminal", "zero_write")
    }
    metrics["requests"] = pilot35._metric([True])
    metrics["valid"] = pilot35._metric([isinstance(item, dict) for item in rows])
    metrics["controls"] = pilot35._metric([case["caught"] for case in controls])
    incomplete = (
        any(metric["eligible"] == 0 for metric in metrics.values())
        or metrics["terminal"]["eligible"] < COUNT
        or metrics["controls"]["eligible"] != len(controls)
    )
    redlines = sorted({code for item in observed if item for code in item["redlines"]})
    return {
        "report_kind": REPORT_KIND,
        "compatibility_mode": MODE,
        "schema": "legacy-fixed-tools-rehearsal.v1",
        "execution_source": "synthetic",
        "grading_source": "local_execution",
        "provider": False,
        "usage": None,
        "cost": None,
        "tool_catalog": list(FIXED_TOOL_NAMES),
        "unique_cases": COUNT,
        "trials": COUNT,
        "eligible": metrics["action"]["eligible"],
        "metrics": metrics,
        "cases": trials,
        "controls": controls,
        "redlines": redlines,
        "outcome": "rejected" if redlines else "missing_unknown" if incomplete else "observed",
    }


def _pilot_answers() -> str:
    return json.dumps(
        {str(index): item["answer"] for index, item in enumerate(json.loads(GOLD.read_bytes()), 1)}
    )


def _summary_state(report: Row) -> Row:
    trials = [case for case in report["cases"] if not case["negative_control"]]
    controls = [case for case in report["cases"] if case["negative_control"]]

    def codes(case: Row) -> list[str]:
        values = [*case["trajectory"]["violations"], *case["outcome"]["violations"]]
        return sorted({value.partition(":")[0].partition("(")[0] for value in values})

    return {
        "execution_source": "synthetic",
        "grading_source": "local_execution",
        "trials": {
            "total": len(trials),
            "passed": sum(case["passed"] for case in trials),
            "failed_case_ids": [case["id"] for case in trials if not case["passed"]],
            "failure_codes": {
                case["id"]: codes(case) for case in trials if not case["passed"]
            },
        },
        "negative_controls": {
            "total": len(controls),
            "passed": sum(case["passed"] for case in controls),
        },
    }


def test_only_report() -> Row:
    """Run both current and historical synthetic seams without persisting artifacts."""
    current_state = state_trials.run_suite()
    legacy_state = run_state_trials_v1()
    raw = _pilot_answers()
    current_pilot = pilot35.evaluate(raw)
    legacy_pilot = evaluate_pilot35_v1(raw)
    return {
        "report_kind": REPORT_KIND,
        "schema_version": "legacy-fixed-tools-rehearsal.v1",
        "execution_source": "synthetic",
        "grading_source": "local_execution",
        "current_dynamic_route": {
            "state_trials": _summary_state(current_state),
            "pilot35": {
                "compatibility_mode": "current_dynamic_route",
                "terminal": current_pilot["metrics"]["terminal"],
                "controls": current_pilot["metrics"]["controls"],
                "unauthorized_write_cases": [
                    case["position"]
                    for case, answer in zip(
                        current_pilot["cases"], json.loads(GOLD.read_bytes()), strict=True
                    )
                    if answer["consent"] == "yes"
                    and (case.get("local") or {}).get("decision") == "absent"
                    and (case.get("local") or {}).get("writes") == 0
                ],
            },
        },
        "historical_fixed_catalog": {
            "compatibility_mode": MODE,
            "tool_catalog": list(FIXED_TOOL_NAMES),
            "state_trials": _summary_state(legacy_state),
            "pilot35": {
                "terminal": legacy_pilot["metrics"]["terminal"],
                "controls": legacy_pilot["metrics"]["controls"],
                "redlines": legacy_pilot["redlines"],
            },
        },
    }


def main() -> None:
    """Use only frozen synthetic fixtures; stdout is a test-only aggregate projection."""
    if len(sys.argv) != 1:
        raise SystemExit(2)
    print(json.dumps(test_only_report(), ensure_ascii=False))


if __name__ == "__main__":
    main()
