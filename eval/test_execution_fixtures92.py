"""Offline classification checks for the six fixed sandbox fixtures."""

from types import SimpleNamespace

import execution_fixtures92 as fixtures


def _result(**changes: object) -> SimpleNamespace:
    defaults = {
        "ok": True, "exit_code": 0, "stdout": "", "stderr": "", "timed_out": False,
        "truncated": False, "backend": "docker", "duration_ms": 7, "error": None,
    }
    return SimpleNamespace(**(defaults | changes))


def test_six_fixed_cases_have_independent_expected_outcomes() -> None:
    """Keep the six-case denominator and labels fixed."""
    assert [case.case_id for case in fixtures.FIXTURES] == [
        "calc_ok", "research_json", "invalid_json", "calc_error", "short_timeout", "output_cap"
    ]
    assert [case.expected for case in fixtures.FIXTURES] == [
        "success", "success", "invalid_input", "execution_error", "business_timeout", "output_truncated"
    ]
    assert all(case.output_limit_bytes > 0 for case in fixtures.FIXTURES)


def test_expected_results_and_negative_controls_are_distinct() -> None:
    """Normal error/timeout/truncation results stay distinct from infrastructure loss."""
    error = fixtures.FIXTURES[3]
    assert fixtures.classify(_result()) == "success"
    assert fixtures.classify(_result(stdout="7")) == "success"
    assert fixtures.classify(_result(ok=False, exit_code=-1, error="invalid_input")) == "invalid_input"
    assert fixtures.classify(_result(ok=False, exit_code=1, error="execution_failed")) == "execution_error"
    assert fixtures.classify(_result(ok=False, exit_code=-9, timed_out=True, error="timeout")) == "business_timeout"
    assert fixtures.classify(_result(truncated=True)) == "output_truncated"
    assert fixtures.classify(_result(ok=False, error="sandbox_unavailable")) == "environment_missing"
    assert fixtures.classify(_result(ok=False, error="sandbox_busy")) == "environment_missing"
    assert fixtures.classify(_result(ok=False, error="sandbox_unavailable", backend="subprocess")) == "environment_missing"
    assert fixtures.classify(_result(ok=False, exit_code=-1, timed_out=False, error="execution_failed")) == "execution_error"
    assert fixtures.classify(_result()) != error.expected


def test_records_exclude_output_and_free_form_error_text() -> None:
    """Persisted rows contain only short codes and bounded metadata."""
    case = fixtures.FIXTURES[0]
    row = fixtures._record(case, _result(stdout="private fixture output", stderr="/local/path", error="unrecognized detail"))
    assert row == {
        "case_id": "calc_ok", "expected": "success", "outcome": "execution_error",
        "matches_expected": False, "duration_ms": 7,
        "error_code": None, "output_limit_bytes": 256,
    }
    assert "stdout" not in row and "stderr" not in row
