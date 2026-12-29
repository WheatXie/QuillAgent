"""Extract bounded runtime counters from batches already bound to verified SHA refs."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

Record = dict[str, Any]
ObservationMap = dict[tuple[str, str], Record]
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ARM = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
_REVIEW_STATUSES = {"passed", "failed", "missing_unknown"}


def _require(valid: object) -> None:
    if not valid:
        raise ValueError("binding")


def _integer(value: object) -> int | None:
    if value is None:
        return None
    _require(type(value) is int and value >= 0)
    return value


def _index_observations(
    group: str, rows: list[Record]
) -> tuple[ObservationMap, list[str], dict[str, set[str]]]:
    by_key: ObservationMap = {}
    arms: list[str] = []
    cases_by_arm: dict[str, set[str]] = {}
    for row in rows:
        _require(isinstance(row, dict))
        case_key, arm = row.get("case_key"), row.get("arm")
        _require(
            isinstance(case_key, str)
            and case_key
            and isinstance(arm, str)
            and _ARM.fullmatch(arm) is not None
        )
        key = case_key, arm
        _require(key not in by_key)
        by_key[key] = row
        if arm not in cases_by_arm:
            arms.append(arm)
            cases_by_arm[arm] = set()
        cases_by_arm[arm].add(case_key)
        projection = row.get("projection")
        if row.get("attempt_state") == "projected":
            _require(isinstance(projection, dict))
        else:
            _require(projection is None)
        if isinstance(projection, dict):
            _require(
                projection.get("group_key") == group
                and projection.get("arm") == arm
                and projection.get("case_key") == case_key
            )
    _require(arms and all(len(cases) == 4 for cases in cases_by_arm.values()))
    registered_cases = next(iter(cases_by_arm.values()))
    _require(all(cases == registered_cases for cases in cases_by_arm.values()))
    return by_key, arms, cases_by_arm


def _index_reviews(group: str, rows: list[Record], observations: ObservationMap) -> ObservationMap:
    reviews: ObservationMap = {}
    for row in rows:
        _require(isinstance(row, dict))
        case_key, arm, review = row.get("case_key"), row.get("arm"), row.get("review")
        _require(isinstance(case_key, str) and isinstance(arm, str) and isinstance(review, dict))
        key = case_key, arm
        observation = observations.get(key)
        _require(key not in reviews and observation is not None)
        _require(observation.get("attempt_state") == "projected")
        _require(review.get("group_key") == group and review.get("case_key") == case_key)
        _require(review.get("arm") == arm and review.get("status") in _REVIEW_STATUSES)
        _require(type(review.get("mechanism_conformant")) is bool)
        _require(type(review.get("negative_control")) is bool)
        reviews[key] = review
    return reviews


def _count_review(counters: Record, review: Record | None) -> None:
    if review is None:
        counters["missing"] += 1
        return
    counters["mechanism_mismatches"] += int(not review["mechanism_conformant"])
    if review["status"] == "missing_unknown":
        counters["missing"] += 1
        return
    counters[review["status"]] += 1
    counters["negative_control_errors"] += int(
        review["negative_control"] and review["status"] == "failed"
    )


def _character_values(group: str, projection: Record) -> Record:
    if group == "18.tools":
        usage = projection.get("usage")
        value = _integer(usage.get("input_chars")) if isinstance(usage, dict) else None
        return {"input_chars": value} if value is not None else {}
    if group == "19.compression":
        signals = projection.get("signals")
        if isinstance(signals, dict):
            raw_chars = _integer(signals.get("raw_chars"))
            context_chars = _integer(signals.get("context_chars"))
            return {
                **({"input_chars": raw_chars} if raw_chars is not None else {}),
                **({"context_chars": context_chars} if context_chars is not None else {}),
            }
    return {}


def _arm_counts(
    group: str,
    arm: str,
    cases: set[str],
    observations: ObservationMap,
    reviews: ObservationMap,
) -> Record:
    counters = {
        "passed": 0,
        "failed": 0,
        "missing": 0,
        "total": 4,
        "mechanism_mismatches": 0,
        "negative_control_errors": 0,
    }
    char_totals: dict[str, int] = {}
    char_counts: dict[str, int] = {}
    for case_key in sorted(cases):
        observation = observations[(case_key, arm)]
        review = reviews.get((case_key, arm))
        _count_review(
            counters,
            review if observation.get("attempt_state") == "projected" else None,
        )
        projection = observation.get("projection")
        if isinstance(projection, dict):
            for name, value in _character_values(group, projection).items():
                char_totals[name] = char_totals.get(name, 0) + value
                char_counts[name] = char_counts.get(name, 0) + 1
    for name, count in char_counts.items():
        if count == counters["total"]:
            counters[name] = char_totals[name]
    _require(sum(counters[key] for key in ("passed", "failed", "missing")) == counters["total"])
    return counters


def _batch(batch: Record) -> Record:
    _require(isinstance(batch, dict))
    group, observations, reviewed = (
        batch.get("group_key"),
        batch.get("observations"),
        batch.get("reviewed_observations"),
    )
    _require(isinstance(group, str) and group and isinstance(observations, list))
    _require(isinstance(reviewed, list))
    by_key, arms, cases_by_arm = _index_observations(group, observations)
    reviews = _index_reviews(group, reviewed, by_key)
    # Arm labels are replaced with input-order slots; each batch stays separate.
    return {
        f"arm_{index}": _arm_counts(group, arm, cases_by_arm[arm], by_key, reviews)
        for index, arm in enumerate(arms)
    }


def project(
    *sources: Record,
    hashes: Mapping[str, str],
    expected: Sequence[tuple[str, tuple[str, ...]]] | None = None,
) -> Record:
    """Return per-batch, per-arm nonnegative counters without merging revisions.

    Callers pass parsed batch.json records only after validating each source against
    its registered SHA-256 ref. Hash names are intentionally not returned.
    """
    _require(sources and isinstance(hashes, Mapping) and len(sources) == len(hashes))
    if expected is not None:
        _require(len(expected) == len(sources))
    _require(
        all(
            isinstance(name, str)
            and isinstance(value, str)
            and _SHA256.fullmatch(value) is not None
            for name, value in hashes.items()
        )
    )
    result = {}
    for index, source in enumerate(sources):
        _require(isinstance(source, dict))
        if expected is not None:
            group, arms = expected[index]
            observations = source.get("observations")
            _require(isinstance(observations, list) and all(isinstance(row, dict) for row in observations))
            _require(
                source.get("group_key") == group
                and tuple(dict.fromkeys(row.get("arm") for row in observations)) == arms
            )
        result[f"batch_{index}"] = _batch(source)
    return result
