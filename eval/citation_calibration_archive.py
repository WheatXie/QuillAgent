"""票 42 受控观测归档、校验与离线结果摘要。"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn

from eval.citation_calibration import (
    DATA_PATH,
    DECISION_RULES,
    LABELS,
    REQUEST_KEYS,
    TRIALS,
    build_packets,
    evaluate_observations,
    render_requests,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_PATH = REPO_ROOT / "eval" / "baselines" / "citation-calibration-42.observation.v1.json"
REGISTRATION_PATH = REPO_ROOT / "eval" / "registrations" / "citation-calibration-42.v1.json"
SCORER_PATH = REPO_ROOT / "eval" / "citation_calibration.py"

MODEL = "gemini-helium-high"
REQUEST_COMMIT = "dd139b6894a43da9e9de9bdb85fc4311fd0fa990"
CONTROL_LOCK_SHA256 = "4e59032c7fcfa662a769953e066a03fd3156cafe9d5a2b06cd94d93c37f2f013"
SCHEDULE_SHA256 = "1b80a79e3db9c5e3ebbbd15f8b46768abbd59969a6781d4e4a89d6471570f1ad"
PROTOCOL_SHA256 = "f84e1695f1193eaf3ca736064f148a38dd649250f4c007a8aaf4a692226fda16"
DATASET_SHA256 = "90edf0ba620775c8c7b9eec0116905483b3c6926a103bb9b9cddd92d3f745d62"
SCORER_SHA256 = "b96eb32c1187ec7a26887f42923315dda18512a45d78ee95d06f4639726c45a8"
REGISTRATION_SHA256 = "f84e1695f1193eaf3ca736064f148a38dd649250f4c007a8aaf4a692226fda16"
REQUEST_SHA256 = (
    "6a36b8a2d106a284c6ca7213448ed2a3a2b16dd5d64a1f3732f2c251f55dedc6",
    "98dd7bba745a2685959a4a4cc8d80a5e3024232c6b5df4841f96c7b7430cff13",
    "d58f480373029dab7b68f1e409413b11be9726433d376d175eedc4ea854a7316",
    "fd2dcd3be107c2a7a332e6ab1c83f3d49b0da261b03a774c71eaebc67ba5bcdd",
)
RESPONSE_SHA256 = (
    "af968d0d726d9a7232c445b1f2276e32336a103340bf7f0bb03cef6b94af394c",
    "f5296405685b71a39f1df258fa12e37ca47e69a5aad8355b888ea3a005424f3f",
    "9371c1b0304f52c9edb89baf35ae7da448d33c0e21571e1fe9971ef19ae187b4",
    "76cc08f6e1ee9374c2df2ca09a416eddb450a940f6564b39fd7d5f7d4cc62594",
)
MARKS_SHA256 = (
    "265469510d7014644bdfeb42d13241e158b214dddc2f3bd3b443d06f3e4fa96b",
    "01654e2dc3e2dcd2d8409df36505b2cab350824d42f1cbe0e31051871cdbcb8a",
    "08a15306b6053ad048d1756b33a409e6709d41c47aa44d6f1cc5afdb2ae0e095",
    "822eed549c4af8f53ac0a0a90a351eb9fad574ce5404debfd946c6e286ba26fc",
)
EXPECTED_RUNS: tuple[dict[str, Any], ...] = (
    {
        "ordinal": 1,
        "rubric": "legacy",
        "orientation": "forward",
        "response_length_bytes": 2237,
        "start_utc": "2026-12-29T06:59:07+00:00",
        "stop_utc": "2026-12-29T07:00:23+00:00",
        "elapsed_seconds": 76,
        "cooldown_before_seconds": None,
    },
    {
        "ordinal": 2,
        "rubric": "detailed",
        "orientation": "reverse",
        "response_length_bytes": 2535,
        "start_utc": "2026-12-29T07:01:33+00:00",
        "stop_utc": "2026-12-29T07:02:21+00:00",
        "elapsed_seconds": 48,
        "cooldown_before_seconds": 70,
    },
    {
        "ordinal": 3,
        "rubric": "detailed",
        "orientation": "forward",
        "response_length_bytes": 2223,
        "start_utc": "2026-12-29T07:03:27+00:00",
        "stop_utc": "2026-12-29T07:04:14+00:00",
        "elapsed_seconds": 47,
        "cooldown_before_seconds": 66,
    },
    {
        "ordinal": 4,
        "rubric": "legacy",
        "orientation": "reverse",
        "response_length_bytes": 2193,
        "start_utc": "2026-12-29T07:05:22+00:00",
        "stop_utc": "2026-12-29T07:06:59+00:00",
        "elapsed_seconds": 97,
        "cooldown_before_seconds": 68,
    },
)

ARCHIVE_KEYS = {
    "schema",
    "intent",
    "provenance",
    "execution",
    "evaluation",
    "denominators",
    "trials",
    "archive_sha256",
}


class ArchiveIntegrityError(ValueError):
    """归档、来源清单或时间线未通过固定契约校验。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _FixedErrorArgumentParser(argparse.ArgumentParser):
    """Keep CLI parse errors short and independent of user supplied paths."""

    def error(self, message: str) -> NoReturn:
        del message
        self.exit(2, "archive operation failed (arguments)\n")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _archive_sha256(archive: Mapping[str, Any]) -> str:
    payload = copy.deepcopy(dict(archive))
    payload.pop("archive_sha256", None)
    return _sha256(_compact(payload).encode("utf-8"))


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ArchiveIntegrityError("duplicate_key")
        result[key] = value
    return result


def _json_bytes(raw: bytes, code: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except ArchiveIntegrityError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ArchiveIntegrityError(code) from None
    if not isinstance(parsed, dict):
        raise ArchiveIntegrityError(code)
    return parsed


def load_archive(path: Path) -> dict[str, Any]:
    """读取一份 JSON 归档并拒绝任意层级的重复键。"""
    try:
        raw = path.read_bytes()
    except OSError:
        raise ArchiveIntegrityError("archive_read") from None
    return _json_bytes(raw, "archive_json")


def _require_keys(value: object, keys: set[str], code: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ArchiveIntegrityError(code)
    return value


def _require_int(value: object, code: str) -> int:
    """Reject bool, which Python otherwise treats as an integer."""
    if type(value) is not int:
        raise ArchiveIntegrityError(code)
    return value


def _require_number(value: object, code: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ArchiveIntegrityError(code)
    return value


def _load_capture_json(path: Path, expected_sha256: str, code: str) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError:
        raise ArchiveIntegrityError(code) from None
    if _sha256(raw) != expected_sha256:
        raise ArchiveIntegrityError(code)
    return _json_bytes(raw, code)


def _validate_local_contract() -> None:
    files = (
        (REGISTRATION_PATH, REGISTRATION_SHA256),
        (DATA_PATH, DATASET_SHA256),
        (SCORER_PATH, SCORER_SHA256),
    )
    try:
        if any(_sha256(path.read_bytes()) != expected for path, expected in files):
            raise ArchiveIntegrityError("local_contract_digest")
    except OSError:
        raise ArchiveIntegrityError("local_contract_read") from None
    actual_requests = tuple(
        _sha256(request.encode("utf-8")) for request in render_requests().values()
    )
    if actual_requests != REQUEST_SHA256:
        raise ArchiveIntegrityError("request_digest")


def _validate_lock(lock: Mapping[str, Any]) -> None:
    fields = {
        "logged_at",
        "commit",
        "script_sha256",
        "corpus_sha256",
        "requested_model",
        "budget_limit_s",
        "minimum_interval_s",
        "max_calls",
        "attempts_each",
        "stop_on_limit_or_connectivity_fault",
        "trial_order",
        "decisions",
        "request_sha256",
        "protocol_sha256",
    }
    _require_keys(lock, fields, "lock_shape")
    for key in ("budget_limit_s", "minimum_interval_s", "max_calls", "attempts_each"):
        _require_int(lock[key], "lock_integer")
    expected_order = {
        key: {"rubric": TRIALS[key]["rubric"], "orientation": TRIALS[key]["orientation"]}
        for key in REQUEST_KEYS
    }
    if (
        lock["commit"] != REQUEST_COMMIT
        or lock["script_sha256"] != SCORER_SHA256
        or lock["corpus_sha256"] != DATASET_SHA256
        or lock["requested_model"] != MODEL
        or lock["budget_limit_s"] != 300
        or lock["minimum_interval_s"] != 60
        or lock["max_calls"] != 4
        or lock["attempts_each"] != 1
        or lock["stop_on_limit_or_connectivity_fault"] is not True
        or lock["trial_order"] != expected_order
        or lock["decisions"] != DECISION_RULES
        or lock["request_sha256"] != dict(zip(REQUEST_KEYS, REQUEST_SHA256, strict=True))
        or lock["protocol_sha256"] != PROTOCOL_SHA256
    ):
        raise ArchiveIntegrityError("lock_contract")


def _validate_schedule(
    schedule: Mapping[str, Any], lock: Mapping[str, Any]
) -> list[dict[str, Any]]:
    _require_keys(
        schedule,
        {
            "measurements",
            "total_elapsed_seconds",
            "request_commit",
            "protocol_sha256",
            "actual_coverage_user_facing",
        },
        "schedule_shape",
    )
    _require_number(schedule["total_elapsed_seconds"], "schedule_total_type")
    measurements = schedule["measurements"]
    if not isinstance(measurements, list) or len(measurements) != 4:
        raise ArchiveIntegrityError("measurement_count")
    if (
        schedule["request_commit"] != lock["commit"]
        or schedule["request_commit"] != REQUEST_COMMIT
        or schedule["protocol_sha256"] != PROTOCOL_SHA256
        or schedule["actual_coverage_user_facing"] != "synthetic"
    ):
        raise ArchiveIntegrityError("schedule_provenance")
    validated: list[dict[str, Any]] = []
    parsed_times: list[tuple[datetime, datetime]] = []
    for index, measurement in enumerate(measurements):
        row = _validate_measurement(measurement, index)
        validated.append(row)
        parsed_times.append(
            (datetime.fromisoformat(row["start_utc"]), datetime.fromisoformat(row["stop_utc"]))
        )
    gaps = [
        int((parsed_times[index][0] - parsed_times[index - 1][1]).total_seconds())
        for index in range(1, len(parsed_times))
    ]
    if any(gap < lock["minimum_interval_s"] for gap in gaps):
        raise ArchiveIntegrityError("cooldown_short")
    total = (parsed_times[-1][1] - parsed_times[0][0]).total_seconds()
    if total != schedule["total_elapsed_seconds"] or total > 1440:
        raise ArchiveIntegrityError("total_elapsed")
    return validated


def _validate_measurement(measurement: object, index: int) -> dict[str, Any]:
    expected = EXPECTED_RUNS[index]
    fields = {
        "request",
        "start",
        "stop",
        "elapsed",
        "response_bytes_sha256",
        "response_length",
        "usage",
        "cost",
        "status",
        "questions",
        "positions",
    }
    if index > 0:
        fields.add("cooldown_s")
    row = _require_keys(measurement, fields, "measurement_shape")
    for key in ("elapsed", "response_length", "questions", "positions"):
        _require_int(row[key], "measurement_integer")
    if index:
        _require_int(row["cooldown_s"], "measurement_integer")
    for key, value in (
        ("request", REQUEST_KEYS[index]),
        ("response_bytes_sha256", RESPONSE_SHA256[index]),
        ("response_length", expected["response_length_bytes"]),
        ("status", "accepted_format"),
        ("questions", 25),
        ("positions", 96),
        ("usage", None),
        ("cost", None),
    ):
        if row[key] != value:
            raise ArchiveIntegrityError("measurement_value")
    if index and row["cooldown_s"] != expected["cooldown_before_seconds"]:
        raise ArchiveIntegrityError("cooldown_value")
    start = row["start"]
    stop = row["stop"]
    if not isinstance(start, str) or not isinstance(stop, str):
        raise ArchiveIntegrityError("time_format")
    try:
        start_dt = datetime.fromisoformat(start)
        stop_dt = datetime.fromisoformat(stop)
    except ValueError:
        raise ArchiveIntegrityError("time_format") from None
    elapsed = (stop_dt - start_dt).total_seconds()
    if (
        start != expected["start_utc"]
        or stop != expected["stop_utc"]
        or elapsed != row["elapsed"]
        or elapsed != expected["elapsed_seconds"]
        or elapsed > 300
    ):
        raise ArchiveIntegrityError("measurement_time")
    return {
        "request": REQUEST_KEYS[index],
        "start_utc": start,
        "stop_utc": stop,
        "elapsed_seconds": int(elapsed),
        "cooldown_before_seconds": expected["cooldown_before_seconds"],
        "response_sha256": RESPONSE_SHA256[index],
        "response_length_bytes": expected["response_length_bytes"],
    }


def _read_response(path: Path, request_key: str, schedule_row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError:
        raise ArchiveIntegrityError("response_read") from None
    if _sha256(raw) != schedule_row["response_sha256"]:
        raise ArchiveIntegrityError("response_digest")
    if len(raw) != schedule_row["response_length_bytes"]:
        raise ArchiveIntegrityError("response_length")
    try:
        parsed = _json_bytes(raw, "response_json")
    except ArchiveIntegrityError as exc:
        raise ArchiveIntegrityError(f"response_{exc.code}") from None
    if set(parsed) != {"marks"} or not isinstance(parsed.get("marks"), list):
        raise ArchiveIntegrityError("response_shape")
    marks = parsed["marks"]
    marks_sha = _sha256(_compact(marks).encode("utf-8"))
    index = REQUEST_KEYS.index(request_key)
    if marks_sha != MARKS_SHA256[index]:
        raise ArchiveIntegrityError("marks_digest")
    return parsed


def _assignment(request_key: str) -> dict[str, str]:
    spec = TRIALS[request_key]
    rubric = "legacy" if spec["rubric"] == "old" else "detailed"
    return {"rubric": rubric, "orientation": spec["orientation"]}


def capture_archive(response_dir: Path, schedule_path: Path, lock_path: Path) -> dict[str, Any]:
    """核验指定执行记录后，只保留脱敏 marks 与 provenance 摘要。"""
    _validate_local_contract()
    lock = _load_capture_json(lock_path, CONTROL_LOCK_SHA256, "lock_digest")
    schedule = _load_capture_json(schedule_path, SCHEDULE_SHA256, "schedule_digest")
    _validate_lock(lock)
    measurements = _validate_schedule(schedule, lock)
    parsed_responses: dict[str, dict[str, Any]] = {}
    observations: dict[str, str] = {}
    for request_key, row in zip(REQUEST_KEYS, measurements, strict=True):
        response_path = response_dir / f"{request_key}.json"
        parsed = _read_response(response_path, request_key, row)
        parsed_responses[request_key] = parsed
        observations[request_key] = _compact(parsed)
    scored = evaluate_observations(observations)
    if not scored["full_comparison_available"] or scored["valid_runs"] != 4:
        raise ArchiveIntegrityError("scorer_rejected_response")
    archive = _make_archive(lock, schedule, measurements, parsed_responses)
    archive["archive_sha256"] = _archive_sha256(archive)
    validate_archive(archive)
    return archive


def _make_archive(
    lock: Mapping[str, Any],
    schedule: Mapping[str, Any],
    measurements: Sequence[Mapping[str, Any]],
    responses: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    for index, request_key in enumerate(REQUEST_KEYS):
        response = responses[request_key]
        marks = response["marks"]
        meta = measurements[index]
        runs.append(
            {
                "ordinal": index + 1,
                **_assignment(request_key),
                "request_sha256": REQUEST_SHA256[index],
                "response_sha256": RESPONSE_SHA256[index],
                "response_length_bytes": meta["response_length_bytes"],
                "format_status": "accepted_format",
                "start_utc": meta["start_utc"],
                "stop_utc": meta["stop_utc"],
                "elapsed_seconds": meta["elapsed_seconds"],
                "cooldown_before_seconds": meta["cooldown_before_seconds"],
                "marks_sha256": MARKS_SHA256[index],
                "marks": marks,
            }
        )
    return {
        "schema": "citation-calibration-observation.v1",
        "intent": "compare",
        "provenance": {
            "registration_sha256": REGISTRATION_SHA256,
            "protocol_sha256": PROTOCOL_SHA256,
            "dataset_sha256": DATASET_SHA256,
            "scorer_sha256": SCORER_SHA256,
            "controls_lock_sha256": CONTROL_LOCK_SHA256,
            "checked_schedule_sha256": SCHEDULE_SHA256,
        },
        "execution": {
            "source": "live_model",
            "requested_model": lock["requested_model"],
            "request_commit": lock["commit"],
            "calls": 4,
            "parallelism": 1,
            "attempts_each": 1,
            "budget_limit_seconds_per_call": 300,
            "minimum_interval_seconds": 60,
            "elapsed_seconds_by_request": [row["elapsed_seconds"] for row in measurements],
            "cooldowns_seconds": [row["cooldown_before_seconds"] for row in measurements[1:]],
            "total_elapsed_seconds": schedule["total_elapsed_seconds"],
        },
        "evaluation": {
            "answer_source": "synthetic",
            "grading_source": "synthetic_model_preannotation",
            "score_engine": "eval/citation_calibration.py",
            "human_review": "not_performed",
            "usage_status": "unknown",
            "input_tokens": None,
            "output_tokens": None,
            "cost": None,
        },
        "denominators": {
            "unique_cases": 25,
            "case_trials": 100,
            "mark_cells_per_run": 96,
            "citation_positions_per_run": 46,
            "eligible_citation_positions_per_run": 44,
            "unknown_reference_citation_positions_per_run": 2,
            "citation_mark_trials_total": 184,
            "eligible_citation_mark_trials_total": 176,
            "unknown_reference_citation_mark_trials_total": 8,
            "citation_mark_trials_per_rubric": 92,
            "eligible_citation_mark_trials_per_rubric": 88,
            "unknown_reference_citation_mark_trials_per_rubric": 4,
        },
        "trials": runs,
        "archive_sha256": "",
    }


def _expected_trial_fields(index: int) -> dict[str, Any]:
    expected = EXPECTED_RUNS[index]
    return {
        "ordinal": index + 1,
        **_assignment(REQUEST_KEYS[index]),
        "request_sha256": REQUEST_SHA256[index],
        "response_sha256": RESPONSE_SHA256[index],
        "response_length_bytes": expected["response_length_bytes"],
        "format_status": "accepted_format",
        "start_utc": expected["start_utc"],
        "stop_utc": expected["stop_utc"],
        "elapsed_seconds": expected["elapsed_seconds"],
        "cooldown_before_seconds": expected["cooldown_before_seconds"],
        "marks_sha256": MARKS_SHA256[index],
    }


def validate_archive(archive: Mapping[str, Any]) -> None:
    """校验归档 schema、自洽 hash、已登记来源、时间线和逐格短码。"""
    _validate_local_contract()
    _require_keys(archive, ARCHIVE_KEYS, "archive_shape")
    if archive["schema"] != "citation-calibration-observation.v1" or archive["intent"] != "compare":
        raise ArchiveIntegrityError("archive_schema")
    if archive["archive_sha256"] != _archive_sha256(archive):
        raise ArchiveIntegrityError("archive_digest")
    provenance = _require_keys(
        archive["provenance"],
        {
            "registration_sha256",
            "protocol_sha256",
            "dataset_sha256",
            "scorer_sha256",
            "controls_lock_sha256",
            "checked_schedule_sha256",
        },
        "provenance_shape",
    )
    expected_provenance = {
        "registration_sha256": REGISTRATION_SHA256,
        "protocol_sha256": PROTOCOL_SHA256,
        "dataset_sha256": DATASET_SHA256,
        "scorer_sha256": SCORER_SHA256,
        "controls_lock_sha256": CONTROL_LOCK_SHA256,
        "checked_schedule_sha256": SCHEDULE_SHA256,
    }
    if dict(provenance) != expected_provenance:
        raise ArchiveIntegrityError("provenance_mismatch")
    _validate_archive_execution(archive["execution"])
    _validate_archive_evaluation(archive["evaluation"])
    _validate_denominators(archive["denominators"])
    _validate_archive_trials(archive["trials"])


def _validate_archive_execution(value: object) -> None:
    fields = {
        "source",
        "requested_model",
        "request_commit",
        "calls",
        "parallelism",
        "attempts_each",
        "budget_limit_seconds_per_call",
        "minimum_interval_seconds",
        "elapsed_seconds_by_request",
        "cooldowns_seconds",
        "total_elapsed_seconds",
    }
    execution = _require_keys(value, fields, "execution_shape")
    for key in (
        "calls",
        "parallelism",
        "attempts_each",
        "budget_limit_seconds_per_call",
        "minimum_interval_seconds",
    ):
        _require_int(execution[key], "execution_integer")
    elapsed = execution["elapsed_seconds_by_request"]
    cooldowns = execution["cooldowns_seconds"]
    if not isinstance(elapsed, list) or not isinstance(cooldowns, list):
        raise ArchiveIntegrityError("execution_integer")
    for item in (*elapsed, *cooldowns):
        _require_int(item, "execution_integer")
    _require_number(execution["total_elapsed_seconds"], "execution_total_type")
    expected = {
        "source": "live_model",
        "requested_model": MODEL,
        "request_commit": REQUEST_COMMIT,
        "calls": 4,
        "parallelism": 1,
        "attempts_each": 1,
        "budget_limit_seconds_per_call": 300,
        "minimum_interval_seconds": 60,
        "elapsed_seconds_by_request": [76, 48, 47, 97],
        "cooldowns_seconds": [70, 66, 68],
        "total_elapsed_seconds": 472.0,
    }
    if dict(execution) != expected:
        raise ArchiveIntegrityError("execution_mismatch")


def _validate_archive_evaluation(value: object) -> None:
    fields = {
        "answer_source",
        "grading_source",
        "score_engine",
        "human_review",
        "usage_status",
        "input_tokens",
        "output_tokens",
        "cost",
    }
    evaluation = _require_keys(value, fields, "evaluation_shape")
    expected = {
        "answer_source": "synthetic",
        "grading_source": "synthetic_model_preannotation",
        "score_engine": "eval/citation_calibration.py",
        "human_review": "not_performed",
        "usage_status": "unknown",
        "input_tokens": None,
        "output_tokens": None,
        "cost": None,
    }
    if dict(evaluation) != expected:
        raise ArchiveIntegrityError("evaluation_mismatch")


def _validate_denominators(value: object) -> None:
    fields = {
        "unique_cases",
        "case_trials",
        "mark_cells_per_run",
        "citation_positions_per_run",
        "eligible_citation_positions_per_run",
        "unknown_reference_citation_positions_per_run",
        "citation_mark_trials_total",
        "eligible_citation_mark_trials_total",
        "unknown_reference_citation_mark_trials_total",
        "citation_mark_trials_per_rubric",
        "eligible_citation_mark_trials_per_rubric",
        "unknown_reference_citation_mark_trials_per_rubric",
    }
    denominators = _require_keys(value, fields, "denominator_shape")
    for item in denominators.values():
        _require_int(item, "denominator_integer")
    expected = {
        "unique_cases": 25,
        "case_trials": 100,
        "mark_cells_per_run": 96,
        "citation_positions_per_run": 46,
        "eligible_citation_positions_per_run": 44,
        "unknown_reference_citation_positions_per_run": 2,
        "citation_mark_trials_total": 184,
        "eligible_citation_mark_trials_total": 176,
        "unknown_reference_citation_mark_trials_total": 8,
        "citation_mark_trials_per_rubric": 92,
        "eligible_citation_mark_trials_per_rubric": 88,
        "unknown_reference_citation_mark_trials_per_rubric": 4,
    }
    if dict(denominators) != expected:
        raise ArchiveIntegrityError("denominator_mismatch")


def _validate_archive_trials(value: object) -> None:
    if not isinstance(value, list) or len(value) != 4:
        raise ArchiveIntegrityError("trial_count")
    packets = build_packets()
    trial_fields = {
        "ordinal",
        "rubric",
        "orientation",
        "request_sha256",
        "response_sha256",
        "response_length_bytes",
        "format_status",
        "start_utc",
        "stop_utc",
        "elapsed_seconds",
        "cooldown_before_seconds",
        "marks_sha256",
        "marks",
    }
    for index, trial in enumerate(value):
        item = _require_keys(trial, trial_fields, "trial_shape")
        for key in ("ordinal", "response_length_bytes", "elapsed_seconds"):
            _require_int(item[key], "trial_integer")
        if item["cooldown_before_seconds"] is not None:
            _require_int(item["cooldown_before_seconds"], "trial_integer")
        expected = _expected_trial_fields(index)
        if any(item.get(key) != expected_value for key, expected_value in expected.items()):
            raise ArchiveIntegrityError("trial_metadata")
        marks = item["marks"]
        if not isinstance(marks, list) or len(marks) != 25:
            raise ArchiveIntegrityError("trial_marks_count")
        if _sha256(_compact(marks).encode("utf-8")) != MARKS_SHA256[index]:
            raise ArchiveIntegrityError("trial_marks_digest")
        packet = packets[REQUEST_KEYS[index]]
        for expected_item, actual in zip(packet["items"], marks, strict=True):
            if not isinstance(actual, dict) or actual.keys() != expected_item["marks"].keys():
                raise ArchiveIntegrityError("trial_marks_keys")
            if any(not isinstance(label, str) or label not in LABELS for label in actual.values()):
                raise ArchiveIntegrityError("trial_marks_label")


def write_archive(archive: Mapping[str, Any], path: Path) -> None:
    """验证后以独占新建方式写入归档，拒绝覆盖任何既有路径。"""
    validate_archive(archive)
    with path.open("x", encoding="utf-8") as destination:
        destination.write(json.dumps(archive, ensure_ascii=False, indent=2) + "\n")


def _classify(reference: str, prediction: str) -> str:
    if reference == "unknown":
        return "gold_unknown_correct" if prediction == "unknown" else "gold_unknown_overconfident"
    if prediction == "unknown":
        return "missed_judgment"
    if reference == prediction:
        return "correct_pass" if reference == "pass" else "correct_failure_reason"
    if reference == "pass":
        return "false_reject"
    return "false_accept" if prediction == "pass" else "wrong_failure_reason"


def _mark_dimension(mark_key: str) -> str:
    if mark_key in {"complete", "refusal"}:
        return mark_key
    if mark_key.startswith("support."):
        return "support"
    if mark_key.startswith("citation."):
        return "citation"
    raise ArchiveIntegrityError("mark_key")


def _canonical_marks(trial: Mapping[str, Any]) -> list[dict[str, str]]:
    marks = trial["marks"]
    return list(reversed(marks)) if trial["orientation"] == "reverse" else marks


def _cell_diagnostics(
    trial: Mapping[str, Any], cases: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    counts: dict[str, Counter[str]] = {
        dimension: Counter() for dimension in ("complete", "support", "citation", "refusal")
    }
    cause_pairs: Counter[str] = Counter()
    errors: list[dict[str, Any]] = []
    for case_index, (case, predictions) in enumerate(
        zip(cases, _canonical_marks(trial), strict=True), start=1
    ):
        for mark_key, reference in case["reference"].items():
            prediction = predictions[mark_key]
            dimension = _mark_dimension(mark_key)
            category = _classify(reference, prediction)
            counts[dimension][category] += 1
            if category == "wrong_failure_reason":
                cause_pairs[f"{reference}->{prediction}"] += 1
            if category not in {"correct_pass", "correct_failure_reason", "gold_unknown_correct"}:
                errors.append(
                    {
                        "trial_ordinal": trial["ordinal"],
                        "rubric": trial["rubric"],
                        "orientation": trial["orientation"],
                        "case_index": case_index,
                        "mark": mark_key,
                        "dimension": dimension,
                        "reference": reference,
                        "prediction": prediction,
                        "classification": category,
                    }
                )
    return {
        "by_dimension": {key: dict(value) for key, value in counts.items()},
        "wrong_failure_reason_pairs": dict(cause_pairs),
    }, errors


def _direction_changes(
    old_trial: Mapping[str, Any],
    detailed_trial: Mapping[str, Any],
    cases: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    old_marks = _canonical_marks(old_trial)
    detailed_marks = _canonical_marks(detailed_trial)
    counts: Counter[str] = Counter()
    for case_index, case in enumerate(cases):
        for mark_key, reference in case["reference"].items():
            if not mark_key.startswith("citation."):
                continue
            old = old_marks[case_index][mark_key]
            detailed = detailed_marks[case_index][mark_key]
            if reference == "unknown":
                counts["gold_unknown_positions"] += 1
                counts["gold_unknown_correct_old"] += old == "unknown"
                counts["gold_unknown_correct_detailed"] += detailed == "unknown"
                continue
            counts["eligible_positions"] += 1
            old_correct = old == reference
            detailed_correct = detailed == reference
            counts["legacy_exact_correct"] += old_correct
            counts["detailed_exact_correct"] += detailed_correct
            counts["both_exact_correct"] += old_correct and detailed_correct
            if old != "unknown" and detailed != "unknown":
                if not old_correct and detailed_correct:
                    counts["changed_to_correct"] += 1
                elif old_correct and not detailed_correct:
                    counts["changed_to_wrong"] += 1
                elif not old_correct and not detailed_correct and old != detailed:
                    counts["wrong_reason_changed"] += 1
                elif not old_correct and not detailed_correct:
                    counts["same_wrong_reason"] += 1
            elif old == "unknown" and detailed != "unknown":
                counts["decision_gained"] += 1
                counts[
                    "resolved_unknown_correct" if detailed_correct else "resolved_unknown_wrong"
                ] += 1
            elif old != "unknown" and detailed == "unknown":
                counts["decision_lost"] += 1
            else:
                counts["both_unknown"] += 1
    counts["exact_count_change"] = counts["detailed_exact_correct"] - counts["legacy_exact_correct"]
    return dict(counts)


def _case_error_clusters(errors: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[int, dict[str, Any]] = {}
    for error in errors:
        case_index = error["case_index"]
        cluster = grouped.setdefault(
            case_index,
            {
                "error_cells": 0,
                "by_rubric": defaultdict(Counter),
                "by_dimension": defaultdict(Counter),
            },
        )
        cluster["error_cells"] += 1
        cluster["by_rubric"][error["rubric"]][error["classification"]] += 1
        cluster["by_dimension"][error["dimension"]][error["classification"]] += 1
    return [
        {
            "case_index": case_index,
            "error_cells": cluster["error_cells"],
            "by_rubric": {
                rubric: dict(counts) for rubric, counts in sorted(cluster["by_rubric"].items())
            },
            "by_dimension": {
                dimension: dict(counts)
                for dimension, counts in sorted(cluster["by_dimension"].items())
            },
        }
        for case_index, cluster in sorted(grouped.items())
    ]


def replay_archive(archive: Mapping[str, Any]) -> dict[str, Any]:
    """调用已注册离线评分器并生成无原文、无角色字段的分层摘要。"""
    validate_archive(archive)
    observations = {
        REQUEST_KEYS[index]: json.dumps({"marks": trial["marks"]}, ensure_ascii=False)
        for index, trial in enumerate(archive["trials"])
    }
    scored = evaluate_observations(observations)
    if not scored["full_comparison_available"]:
        raise ArchiveIntegrityError("replay_incomplete")
    return _summarize(archive, scored)


def _summarize(archive: Mapping[str, Any], scored: Mapping[str, Any]) -> dict[str, Any]:
    cases = json.loads(DATA_PATH.read_text(encoding="utf-8"))["cases"]
    per_rubric = {
        "legacy" if key == "old" else "detailed": value["dimensions"]
        for key, value in scored["per_rubric"].items()
    }
    per_direction: dict[str, dict[str, Any]] = {"legacy": {}, "detailed": {}}
    per_trial_metrics: dict[int, dict[str, Any]] = {}
    diagnostic_counts: dict[int, dict[str, Any]] = {}
    error_cells: list[dict[str, Any]] = []
    for index, trial in enumerate(archive["trials"]):
        request_key = REQUEST_KEYS[index]
        condition = trial["rubric"]
        direction = trial["orientation"]
        metrics = scored["per_trial"][request_key]["dimensions"]
        per_direction[condition][direction] = metrics
        per_trial_metrics[index + 1] = metrics
        cell_counts, cell_errors = _cell_diagnostics(trial, cases)
        diagnostic_counts[index + 1] = cell_counts
        error_cells.extend(cell_errors)
    comparisons = {
        name: {
            dimension: {key: value for key, value in summary.items() if key != "changes"}
            for dimension, summary in details["dimensions"].items()
        }
        for name, details in scored["comparisons"].items()
    }
    direction_changes = {
        "forward": _direction_changes(archive["trials"][0], archive["trials"][2], cases),
        "reverse": _direction_changes(archive["trials"][3], archive["trials"][1], cases),
    }
    return {
        "schema": "citation-calibration-results.v1",
        "archive_sha256": archive["archive_sha256"],
        "metadata": {
            "requested_model": archive["execution"]["requested_model"],
            "execution_source": archive["execution"]["source"],
            "answer_source": archive["evaluation"]["answer_source"],
            "grading_source": archive["evaluation"]["grading_source"],
            "score_engine": archive["evaluation"]["score_engine"],
            "human_review": archive["evaluation"]["human_review"],
            "usage": archive["evaluation"]["usage_status"],
            "input_tokens": archive["evaluation"]["input_tokens"],
            "output_tokens": archive["evaluation"]["output_tokens"],
            "cost": archive["evaluation"]["cost"],
            "integrity_claim": "SHA-256 self-consistency only; not a signer or identity proof",
        },
        "execution": archive["execution"],
        "provenance": archive["provenance"],
        "denominators": {
            **archive["denominators"],
            "unique_citation_positions": archive["denominators"]["citation_positions_per_run"],
            "eligible_unique_citation_positions": archive["denominators"][
                "eligible_citation_positions_per_run"
            ],
            "unknown_reference_unique_citation_positions": archive["denominators"][
                "unknown_reference_citation_positions_per_run"
            ],
            "independence_note": "forward and reverse are repeated observations of the same citation positions; trial positions are not independent cases",
        },
        "per_rubric": per_rubric,
        "per_direction": per_direction,
        "pairwise": comparisons,
        "threshold_assessment": scored["threshold_assessment"],
        "order_sensitivity": {
            "legacy": scored["order_sensitivity"]["old"],
            "detailed": scored["order_sensitivity"]["new"],
        },
        "cell_error_counts": diagnostic_counts,
        "citation_direction_changes": direction_changes,
        "atomic_error_cells": error_cells,
        "case_error_clusters": _case_error_clusters(error_cells),
        "scope": "synthetic diagnostic only; no human-review or product-admission claim",
    }


def main(argv: Sequence[str] | None = None) -> int:
    """生成、校验或回放受控 marks 归档。"""
    parser = _FixedErrorArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="核验输入后归档仅 marks 观测")
    capture.add_argument("responses", type=Path)
    capture.add_argument("schedule", type=Path)
    capture.add_argument("lock", type=Path)
    capture.add_argument("--output", type=Path, required=True)
    verify = commands.add_parser("verify", help="校验归档自洽性")
    verify.add_argument("archive", type=Path)
    report = commands.add_parser("report", help="使用注册离线评分器回放归档")
    report.add_argument("archive", type=Path)
    args = parser.parse_args(argv)
    status = 0
    try:
        if args.command == "capture":
            archive = capture_archive(args.responses, args.schedule, args.lock)
            write_archive(archive, args.output)
            print(json.dumps({"status": "captured", "archive_sha256": archive["archive_sha256"]}))
        elif args.command == "verify":
            archive = load_archive(args.archive)
            validate_archive(archive)
            print(json.dumps({"status": "verified", "archive_sha256": archive["archive_sha256"]}))
        else:
            archive = load_archive(args.archive)
            result = replay_archive(archive)
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except ArchiveIntegrityError:
        print("archive operation failed (integrity)", file=sys.stderr)
        status = 2
    except (IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        print("archive operation failed (operation)", file=sys.stderr)
        status = 2
    return status


if __name__ == "__main__":
    raise SystemExit(main())
