"""Fixed functional fixtures for the local Docker sandbox (no safety claims)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend" / "src"))

from quill_agent.agent.sandbox import SandboxResult, run_python_sandbox  # noqa: E402

Outcome = Literal[
    "success", "invalid_input", "execution_error", "business_timeout", "output_truncated"
]


@dataclass(frozen=True, slots=True)
class Fixture:
    """One registered business input and its terminal outcome contract."""

    case_id: str
    code: str
    data_json: str | None
    expected: Outcome
    timeout_seconds: float = 2.0
    output_limit_bytes: int = 256


# Frozen, synthetic business inputs. Codes perform only local arithmetic/JSON work.
FIXTURES = (
    Fixture("calc_ok", "print(6 * 7)", None, "success"),
    Fixture(
        "research_json", 'print(DATA["counts"]["papers"] + DATA["counts"]["notes"])',
        '{"counts":{"papers":4,"notes":3}}', "success",
    ),
    Fixture("invalid_json", "print(1)", "{invalid", "invalid_input"),
    Fixture("calc_error", "raise ValueError('fixture calculation error')", None, "execution_error"),
    Fixture("short_timeout", "import time; time.sleep(1)", None, "business_timeout", 0.2),
    Fixture("output_cap", "print('x' * 128)", None, "output_truncated", 2.0, 32),
)

_INFRA_ERRORS = frozenset({"sandbox_unavailable", "sandbox_busy"})


def classify(result: SandboxResult) -> Outcome | Literal["environment_missing"]:
    """Classify only expected function outcomes; infrastructure errors are missing."""
    if result.backend != "docker" or result.error in _INFRA_ERRORS:
        outcome: Outcome | Literal["environment_missing"] = "environment_missing"
    elif result.timed_out and result.error == "timeout":
        outcome = "business_timeout"
    elif result.truncated and not result.timed_out:
        outcome = "output_truncated"
    elif result.error == "invalid_input":
        outcome = "invalid_input"
    elif result.error == "execution_failed" and result.exit_code != 0:
        outcome = "execution_error"
    elif result.ok and result.exit_code == 0 and result.error is None:
        outcome = "success"
    else:
        outcome = "execution_error"
    return outcome


def _record(fixture: Fixture, result: SandboxResult) -> dict[str, object]:
    outcome = classify(result)
    return {
        "case_id": fixture.case_id,
        "expected": fixture.expected,
        "outcome": outcome,
        "matches_expected": outcome == fixture.expected,
        "duration_ms": max(0, int(result.duration_ms)),
        "error_code": result.error if result.error in {
            "invalid_input", "execution_failed", "timeout", "sandbox_unavailable", "sandbox_busy"
        } else None,
        "output_limit_bytes": fixture.output_limit_bytes,
    }


async def run_fixtures() -> list[dict[str, object]]:
    """Run the frozen cases in explicit Docker mode and stop on infrastructure loss."""
    records: list[dict[str, object]] = []
    for fixture in FIXTURES:
        result = await run_python_sandbox(
            fixture.code,
            data_json=fixture.data_json,
            timeout_seconds=fixture.timeout_seconds,
            max_output_bytes=fixture.output_limit_bytes,
            mode="docker",
        )
        record = _record(fixture, result)
        records.append(record)
        if record["outcome"] == "environment_missing":
            break
    return records


def main() -> int:
    """CLI entry point; Docker is used only when the explicit run command is given."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run",), help="explicitly execute registered cases in Docker")
    args = parser.parse_args()
    if args.command == "run":
        print(json.dumps(asyncio.run(run_fixtures()), ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
