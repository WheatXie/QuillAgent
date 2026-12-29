"""Synthetic coverage for runtime batch counter extraction."""

from copy import deepcopy
from typing import Any

import pytest
from scripts.study_runtime import project


def _batch(
    group: str,
    arms: tuple[str, ...] = ("left", "right"),
    *,
    review_statuses: dict[tuple[str, str], str] | None = None,
    missing: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    review_statuses = review_statuses or {}
    missing = missing or set()
    observations = []
    reviewed = []
    for arm in arms:
        for number in range(4):
            case_key = f"case-{number}"
            pair = case_key, arm
            projected = pair not in missing
            signals: dict[str, Any] = {"raw_chars": 100 + number, "context_chars": 50 + number}
            usage = {"input_chars": 700 + number}
            observation = {
                "case_key": case_key,
                "arm": arm,
                "attempt_state": "projected" if projected else "adapter_error",
                "projection": (
                    {
                        "case_key": case_key,
                        "arm": arm,
                        "group_key": group,
                        "status": "failed" if number == 0 else "passed",
                        "signals": signals,
                        "usage": usage,
                    }
                    if projected
                    else None
                ),
            }
            observations.append(observation)
            if not projected:
                continue
            status = review_statuses.get(pair, "passed")
            reviewed.append(
                {
                    "case_key": case_key,
                    "arm": arm,
                    "review": {
                        "case_key": case_key,
                        "arm": arm,
                        "group_key": group,
                        "status": status,
                        "mechanism_conformant": number != 1,
                        "negative_control": number in {2, 3},
                    },
                }
            )
    return {
        "group_key": group,
        "observations": observations,
        "reviewed_observations": reviewed,
    }


def _int_leaves(value: object) -> list[int]:
    if isinstance(value, dict):
        return [number for item in value.values() for number in _int_leaves(item)]
    assert type(value) is int and value >= 0
    return [value]


def test_reviews_drive_arm_totals_and_missing_observations() -> None:
    """Only reviewed status contributes scored results; unavailable rows stay missing."""
    statuses = {
        ("case-0", "left"): "failed",
        ("case-1", "left"): "missing_unknown",
        ("case-2", "left"): "failed",
    }
    batch = _batch(
        "20.memory",
        review_statuses=statuses,
        missing={("case-3", "left")},
    )
    result = project(batch, hashes={"registered": "a" * 64})
    left = result["batch_0"]["arm_0"]
    assert left == {
        "passed": 0,
        "failed": 2,
        "missing": 2,
        "total": 4,
        "mechanism_mismatches": 1,
        "negative_control_errors": 1,
    }
    assert _int_leaves(result)


@pytest.mark.parametrize("group", ["22.cursor", "22.heartbeat", "22.terminal", "28.collaboration"])
def test_other_runtime_groups_share_counts_without_character_inference(group: str) -> None:
    """Unrelated runtime projections expose counters without guessed character totals."""
    result = project(_batch(group), hashes={"registered": "b" * 64})
    arm = result["batch_0"]["arm_0"]
    assert arm["total"] == arm["passed"] == 4
    assert "input_chars" not in arm and "context_chars" not in arm


def test_tools_use_usage_input_only_and_keep_batch_versions_separate() -> None:
    """#18.tools uses usage input and preserves each input batch as a separate round."""
    first = _batch("18.tools")
    second = deepcopy(first)
    second["observations"][0]["projection"]["usage"]["input_chars"] = 900
    second["observations"][0]["projection"]["signals"]["raw_chars"] = 999999
    result = project(first, second, hashes={"first": "a" * 64, "second": "b" * 64})
    assert result["batch_0"]["arm_0"]["input_chars"] == sum(700 + i for i in range(4))
    assert result["batch_1"]["arm_0"]["input_chars"] == sum(700 + i for i in range(4)) + 200
    assert _int_leaves(result)


def test_compression_uses_original_and_context_counts_only() -> None:
    """#19 raw_chars is original input; context_chars is reported separately."""
    batch = _batch("19.compression")
    batch["observations"][0]["projection"]["usage"]["input_chars"] = 999999
    result = project(batch, hashes={"registered": "c" * 64})["batch_0"]["arm_0"]
    assert result["input_chars"] == sum(100 + i for i in range(4))
    assert result["context_chars"] == sum(50 + i for i in range(4))


def test_missing_compression_rows_do_not_receive_filled_character_totals() -> None:
    """Missing inputs do not turn absent character evidence into zero counts."""
    batch = _batch(
        "19.compression",
        missing={(f"case-{number}", arm) for number in range(4) for arm in ("left", "right")},
    )
    counters = project(batch, hashes={"registered": "f" * 64})["batch_0"]["arm_0"]
    assert counters["missing"] == counters["total"] == 4
    assert "input_chars" not in counters and "context_chars" not in counters


def test_partial_character_coverage_omits_each_incomplete_total() -> None:
    """A counter appears only when all four rows supply that exact signal."""
    batch = _batch("19.compression")
    del batch["observations"][0]["projection"]["signals"]["raw_chars"]
    result = project(batch, hashes={"registered": "7" * 64})["batch_0"]["arm_0"]
    assert "input_chars" not in result
    assert result["context_chars"] == sum(50 + i for i in range(4))


def test_reviewed_negative_controls_only_count_failed_reviews() -> None:
    """An unreviewed negative control is missing, not a failed negative control."""
    batch = _batch("21.steering")
    batch["reviewed_observations"] = [
        row for row in batch["reviewed_observations"] if row["case_key"] != "case-3"
    ]
    counters = project(batch, hashes={"registered": "d" * 64})["batch_0"]["arm_0"]
    assert counters["negative_control_errors"] == 0
    assert counters["missing"] == 1


@pytest.mark.parametrize("mutation", ["duplicate_case", "wrong_group", "bad_review", "bad_hash_count"])
def test_invalid_batch_bindings_are_rejected(mutation: str) -> None:
    """Batch, arm, case and supplied hash bindings fail closed."""
    batch = _batch("19.compression")
    hashes = {"registered": "e" * 64}
    if mutation == "duplicate_case":
        batch["observations"][1]["case_key"] = batch["observations"][0]["case_key"]
    elif mutation == "wrong_group":
        batch["observations"][0]["projection"]["group_key"] = "other"
    elif mutation == "bad_review":
        batch["reviewed_observations"][0]["review"]["group_key"] = "other"
    else:
        hashes = {"one": "e" * 64, "two": "f" * 64}
    with pytest.raises(ValueError, match="binding"):
        project(batch, hashes=hashes)


def test_registered_expectations_bind_group_arm_order_and_batch_order() -> None:
    """Registered labels cannot drift when source or observation order changes."""
    first = _batch("18.tools", arms=("fixed5", "minimal"))
    second = deepcopy(first)
    expectation = (("18.tools", ("fixed5", "minimal")),) * 2
    result = project(
        first,
        second,
        hashes={"first": "1" * 64, "second": "2" * 64},
        expected=expectation,
    )
    assert list(result) == ["batch_0", "batch_1"]
    with pytest.raises(ValueError, match="binding"):
        project(
            first,
            second,
            hashes={"first": "1" * 64, "second": "2" * 64},
            expected=(expectation[1], ("18.tools", ("minimal", "fixed5"))),
        )
