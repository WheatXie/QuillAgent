"""Offline classification checks for the six fixed sandbox fixtures."""

import asyncio
import json
from types import SimpleNamespace

import pytest

import execution_fixtures92 as fixtures
from quill_agent.agent import sandbox
from quill_agent.agent.sandbox import _decode


def _result(**changes: object) -> SimpleNamespace:
    defaults = {
        "ok": True,
        "exit_code": 0,
        "stdout": "",
        "stderr": "",
        "timed_out": False,
        "truncated": False,
        "backend": "docker",
        "duration_ms": 7,
        "error": None,
    }
    return SimpleNamespace(**(defaults | changes))


def test_six_fixed_cases_have_independent_expected_outcomes() -> None:
    """Keep the six-case denominator and labels fixed."""
    assert [case.case_id for case in fixtures.FIXTURES] == [
        "calc_ok",
        "research_json",
        "invalid_json",
        "calc_error",
        "short_timeout",
        "output_cap",
    ]
    assert [case.expected for case in fixtures.FIXTURES] == [
        "success",
        "success",
        "invalid_input",
        "execution_error",
        "business_timeout",
        "output_truncated",
    ]
    assert all(case.output_limit_bytes > 0 for case in fixtures.FIXTURES)


def test_expected_results_and_negative_controls_are_distinct() -> None:
    """Normal error/timeout/truncation results stay distinct from infrastructure loss."""
    _, _, invalid, error, timeout, truncation = fixtures.FIXTURES
    assert fixtures.classify(fixtures.FIXTURES[0], _result(stdout="42\n")) == "success"
    assert fixtures.classify(fixtures.FIXTURES[1], _result(stdout="7\n")) == "success"
    assert (
        fixtures.classify(
            invalid,
            _result(
                ok=False,
                exit_code=-1,
                stderr="data_json 解析失败，请使用有效 JSON 与有限数值",
                error="invalid_input",
            ),
        )
        == "invalid_input"
    )
    assert (
        fixtures.classify(
            error,
            _result(
                ok=False,
                exit_code=1,
                stdout="",
                stderr="ValueError: fixture calculation error",
                error="execution_failed",
            ),
        )
        == "execution_error"
    )
    assert (
        fixtures.classify(
            timeout,
            _result(
                ok=False, exit_code=-9, stdout="fixture-started\n", timed_out=True, error="timeout"
            ),
        )
        == "business_timeout"
    )
    assert (
        fixtures.classify(truncation, _result(stdout="x" * 32, truncated=True))
        == "output_truncated"
    )


def test_three_negative_controls_and_timeout_start_marker() -> None:
    """Infra loss, Docker CLI exits, and contradictory flags cannot pass as fixtures."""
    error, timeout = fixtures.FIXTURES[3], fixtures.FIXTURES[4]
    assert (
        fixtures.classify(timeout, _result(ok=False, error="sandbox_unavailable"))
        == "environment_missing"
    )
    for docker_exit in (125, 126, 127):
        assert (
            fixtures.classify(
                error,
                _result(
                    ok=False,
                    exit_code=docker_exit,
                    stderr="docker failed",
                    error="execution_failed",
                ),
            )
            == "unclassified"
        )
    assert (
        fixtures.classify(
            timeout,
            _result(
                ok=False,
                exit_code=-9,
                stdout="fixture-started\n",
                timed_out=True,
                truncated=True,
                error="timeout",
            ),
        )
        == "unclassified"
    )
    assert (
        fixtures.classify(timeout, _result(ok=False, exit_code=-9, timed_out=True, error="timeout"))
        == "environment_missing"
    )
    assert fixtures.classify(timeout, _result(timed_out=True, error="timeout")) == "unclassified"
    assert fixtures.classify(timeout, _result()) == "unclassified"
    assert (
        fixtures.classify(
            timeout,
            _result(ok=False, exit_code=1, stderr="fixed runtime error", error="execution_failed"),
        )
        == "execution_error"
    )


def test_calc_error_keeps_room_for_registered_traceback() -> None:
    """The exact 286-byte synthetic traceback remains under this case's 1024-byte cap."""
    case = fixtures.FIXTURES[3]
    ending = "ValueError: fixture calculation error"
    stderr = "T" * (286 - len(ending.encode())) + ending
    result = _result(
        ok=False,
        exit_code=1,
        stdout="",
        stderr=stderr,
        error="execution_failed",
        truncated=False,
    )
    assert len(stderr.encode()) == 286 < case.output_limit_bytes
    assert fixtures.classify(case, result) == "execution_error"
    assert fixtures._record(case, result)["output_limit_bytes"] == 1024


def test_invalid_json_uses_real_preflight_result_without_recording_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real Docker-mode preflight rejects bad JSON before touching Docker."""
    case = fixtures.FIXTURES[2]

    async def fail_if_docker_is_touched() -> str | None:
        raise AssertionError("invalid input reached Docker")

    monkeypatch.setattr(sandbox, "_image_id", fail_if_docker_is_touched)
    result = asyncio.run(
        fixtures.run_python_sandbox(case.code, data_json=case.data_json, mode="docker")
    )
    assert result.backend == "docker" and result.error == "invalid_input"
    assert not result.ok and result.exit_code == -1 and result.stderr
    assert not result.timed_out and not result.truncated and result.stdout == ""
    row = fixtures._record(case, result)
    assert row["outcome"] == "invalid_input" and row["matches_expected"] is True
    assert result.stderr not in json.dumps(row, ensure_ascii=False)


def test_decode_obeys_registered_byte_cap() -> None:
    """ASCII truncation in the product decoder retains exactly the 32-byte cap."""
    assert _decode(b"x" * 128, 32) == "x" * 32


def test_records_exclude_output_and_free_form_error_text() -> None:
    """Persisted rows contain only short codes and bounded metadata."""
    case = fixtures.FIXTURES[0]
    row = fixtures._record(
        case,
        _result(stdout="private fixture output", stderr="/local/path", error="unrecognized detail"),
    )
    assert row == {
        "case_id": "calc_ok",
        "expected": "success",
        "outcome": "unclassified",
        "matches_expected": False,
        "duration_ms": 7,
        "error_code": None,
        "output_limit_bytes": 256,
    }
    assert "stdout" not in row and "stderr" not in row
