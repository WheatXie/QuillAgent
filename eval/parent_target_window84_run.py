"""Synthetic-first one-shot runner for the preregistered QASPER test window study.

The registered local entry point is disabled until the interpretation addendum
records explicit formal-run authorization. Every normal invocation is synthetic.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import signal
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from eval import parent_target_run as parent_run
from eval import parent_target_window83 as window83
from eval.parent_target_protocol import (
    CharRange,
    FixedPaperGroup,
    PaperReadingMap,
    ProtocolValidationError,
    ReferenceMapping,
    answer_annotations,
    assign_fixed_groups,
    build_paper_reading_map,
    canonical_registration_sha256,
    classify_context_coverage,
    map_reference_sets,
    parent_ranges_for_ids,
)
from eval.parent_target_window83 import (
    CONTEXT_TOKEN_BUDGET,
    GROUP_SIZE,
    TOP_N,
    Window83Error,
    audit_b_c_window_pair,
    overlap_projection_sha256,
    require_splits_disjoint,
    validate_registration,
)
from eval.parent_target_window83 import (
    load_registration as load_window83_registration,
)
from eval.parent_target_window84_snapshot import (
    BASE_REGISTRATION_SHA256,
    EXPECTED_ARCHIVE_BYTES,
    EXPECTED_ARCHIVE_SHA256,
    EXPECTED_ELIGIBLE,
    EXPECTED_EXCLUDED,
    EXPECTED_GROUPS,
    EXPECTED_MEMBER_BYTES,
    EXPECTED_MEMBER_SHA256,
    EXPECTED_PAPERS,
    EXPECTED_QUESTIONS,
    INTERPRETATION_SHA256,
    SCHEMA,
    STRUCTURE_RECEIPT_SHA256,
    Run84Error,
    build_summary,
    recompute_snapshot,
)

from chunking_eval import RetrievedHit

SUPPLEMENT_PATH = (
    Path(__file__).resolve().parent
    / "registrations"
    / "qasper-test-v0.3-window84-interpretation.v1.json"
)
STRUCTURE_RECEIPT_PATH = (
    Path(__file__).resolve().parent
    / "registrations"
    / "qasper-test-v0.3-window83-structure.v1.json"
)
MEASUREMENT_ROOT = (
    Path.home() / ".local" / "share" / "folio" / "measurements" / ("qasper-test-v0.3-window84.v1")
)
AUTHORIZATION_PATH = (
    Path.home()
    / ".local"
    / "share"
    / "folio"
    / "measurements"
    / ("qasper-test-v0.3-window84.authorization.json")
)
MEASUREMENT_ROOT_KEY = "~/.local/share/folio/measurements/qasper-test-v0.3-window84.v1"
ARCHIVE_NAME = "snapshot.json"
ARM_TARGETS = (("A", 1000), ("B", 1800))
MAX_WALL_SECONDS = 300.0


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise Run84Error("json_duplicate_key")
        result[key] = value
    return result


def validate_interpretation_registration() -> str:
    """Lock both frozen preregistration objects without changing their review history."""
    try:
        base = load_window83_registration()
        base_hash = validate_registration(base)
        supplement = json.loads(
            SUPPLEMENT_PATH.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Run84Error("interpretation_registration_unreadable") from exc
    if not isinstance(supplement, dict):
        raise Run84Error("interpretation_registration_shape_invalid")
    try:
        supplement_hash = canonical_registration_sha256(supplement)
    except ProtocolValidationError as exc:
        raise Run84Error(exc.code) from exc
    locked = supplement.get("locked_interpretation")
    history = supplement.get("execution_history_at_freeze")
    if (
        base_hash != BASE_REGISTRATION_SHA256
        or supplement_hash != INTERPRETATION_SHA256
        or supplement.get("supplement_id") != "qasper-test-v0.3-window84-interpretation.v1"
        or not isinstance(supplement.get("base_protocol"), Mapping)
        or supplement["base_protocol"].get("canonical_sha256") != base_hash
        or not isinstance(locked, Mapping)
        or locked.get("questions_qualified_before_retrieval") != EXPECTED_ELIGIBLE
        or locked.get("questions_excluded_before_retrieval") != EXPECTED_EXCLUDED
        or locked.get("physical_bm25_calls_total") != 2 * EXPECTED_ELIGIBLE
        or locked.get("B_candidate_sequences_shared_with_C") != EXPECTED_ELIGIBLE
        or locked.get("logical_arm_candidate_uses_total") != 3 * EXPECTED_ELIGIBLE
        or not isinstance(history, Mapping)
        or history.get("formal_run_started") is not False
        or history.get("physical_test_retrieval_calls") != 0
        or history.get("test_scores_computed") != 0
        or history.get("external_model_calls") != 0
    ):
        raise Run84Error("interpretation_registration_choice_mismatch")
    _load_structure_receipt()
    return supplement_hash


def _load_structure_receipt() -> dict[str, Any]:
    try:
        receipt = json.loads(
            STRUCTURE_RECEIPT_PATH.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Run84Error("structure_receipt_unreadable") from exc
    if not isinstance(receipt, dict):
        raise Run84Error("structure_receipt_shape_invalid")
    canonical = json.dumps(
        receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if (
        hashlib.sha256(canonical).hexdigest() != STRUCTURE_RECEIPT_SHA256
        or receipt.get("receipt_id") != "qasper-test-v0.3-window83-structure.v1"
        or receipt.get("status") != "shape_and_mapping_ok"
        or receipt.get("registration_canonical_sha256") != BASE_REGISTRATION_SHA256
        or receipt.get("split_disjointness")
        != {
            "test_train_dev_paper_id_intersections": 0,
            "test_train_dev_normalized_title_intersections": 0,
        }
        or receipt.get("fixed_groups")
        != {
            "papers": EXPECTED_PAPERS,
            "questions": EXPECTED_QUESTIONS,
            "group_count": EXPECTED_GROUPS,
            "papers_per_group_min": GROUP_SIZE,
            "papers_per_group_max": GROUP_SIZE,
        }
        or not isinstance(receipt.get("qualification_mapping"), Mapping)
        or receipt["qualification_mapping"].get("eligible_questions") != EXPECTED_ELIGIBLE
    ):
        raise Run84Error("structure_receipt_pin_mismatch")
    return receipt


@contextlib.contextmanager
def _hard_deadline(deadline_mono: float) -> Iterator[None]:
    if not hasattr(signal, "setitimer") or not hasattr(signal, "ITIMER_REAL"):
        raise Run84Error("wall_clock_watchdog_unavailable")
    prior_handler = signal.getsignal(signal.SIGALRM)

    def expire(_signum: int, _frame: object) -> NoReturn:
        raise Run84Error("wall_clock_deadline_exceeded")

    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline_mono - time.monotonic()))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, prior_handler)


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    """Atomically persist a caller-built, group-only projection with private mode."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + ".pending")
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise


def _execution_source_hashes() -> dict[str, str]:
    files = {
        "window84_run.py": Path(__file__),
        "window84_snapshot.py": Path(__file__).with_name("parent_target_window84_snapshot.py"),
        "window83.py": Path(window83.__file__),
        "protocol.py": Path(__file__).with_name("parent_target_protocol.py"),
        "parent_target_run.py": Path(parent_run.__file__),
        "chunking_eval.py": Path(__file__).with_name("chunking_eval.py"),
        "production_chunker.py": Path(parent_run.chunk_reading_doc.__code__.co_filename),
        "window84_synthetic_test.py": (
            Path(__file__).resolve().parents[1]
            / "backend"
            / "tests"
            / "test_parent_target_window84.py"
        ),
    }
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in files.items()}


def _runner_snapshot_sha256(execution_hashes: Mapping[str, str]) -> str:
    canonical = json.dumps(
        execution_hashes, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")
    return hashlib.sha256(canonical).hexdigest()


def validate_single_use_authorization(
    *, supplement_sha256: str, runner_snapshot_sha256: str
) -> None:
    """Require an external one-run marker before creating the fixed measurement root."""
    try:
        marker = json.loads(
            AUTHORIZATION_PATH.read_text(encoding="ascii"), object_pairs_hook=_unique_object
        )
    except Run84Error:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Run84Error("single_use_authorization_unreadable") from exc
    expected_keys = {
        "authorization_id",
        "status",
        "base_protocol_sha256",
        "interpretation_sha256",
        "runner_snapshot_sha256",
        "measurement_root_key",
        "synthetic_tests_passed_at_utc",
        "formal_run_authorized",
    }
    if not isinstance(marker, dict) or set(marker) != expected_keys:
        raise Run84Error("single_use_authorization_shape_invalid")
    passed_at = marker.get("synthetic_tests_passed_at_utc")
    if not isinstance(passed_at, str) or not passed_at.endswith("Z"):
        raise Run84Error("synthetic_pass_time_invalid")
    try:
        passed_at_utc = datetime.fromisoformat(passed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise Run84Error("synthetic_pass_time_invalid") from exc
    if passed_at_utc.tzinfo is None or passed_at_utc > datetime.now(UTC):
        raise Run84Error("synthetic_pass_time_invalid")
    if (
        marker.get("authorization_id") != "qasper-test-v0.3-window84-single-use.v1"
        or marker.get("status") != "approved_for_one_run"
        or marker.get("base_protocol_sha256") != BASE_REGISTRATION_SHA256
        or marker.get("interpretation_sha256") != supplement_sha256
        or marker.get("runner_snapshot_sha256") != runner_snapshot_sha256
        or marker.get("measurement_root_key") != MEASUREMENT_ROOT_KEY
        or marker.get("formal_run_authorized") is not True
    ):
        raise Run84Error("single_use_authorization_mismatch")


def _new_group_row(group_id: str, eligible: int) -> dict[str, Any]:
    return {
        "group_id": group_id,
        "eligible": eligible,
        "processed_eligible": 0,
        "arms": {
            arm_id: {
                "strict_complete": 0,
                "strict_partial": 0,
                "strict_outside": 0,
                "native_complete": 0,
                "overflow_first": 0,
                "extra_estimated_tokens": 0,
                "overflow_native_tokens_total": 0,
                "used_tokens_total": 0,
            }
            for arm_id in ("A", "B", "C")
        },
        "transitions": {
            pair_id: {
                f"{left}_to_{right}": 0
                for left in ("strict", "partial", "outside")
                for right in ("strict", "partial", "outside")
            }
            for pair_id in ("A_to_B", "B_to_C")
        },
        "regression_patterns": {
            "A_to_B": dict.fromkeys(
                (
                    "rank_improved_1800",
                    "rank_worsened_1800",
                    "window_only_delta",
                    "rank_changed_no_strict_delta",
                    "top50_reachability_delta",
                    "partial_top50_delta",
                    "not_reachable_both_arms",
                    "no_observed_pair_delta",
                ),
                0,
            ),
            "B_to_C": dict.fromkeys(
                ("strict_gain", "strict_regression", "both_strict", "both_non_strict"), 0
            ),
        },
        "failure_modes": {
            arm_id: dict.fromkeys(
                (
                    "strict_complete",
                    "first_parent_overflow",
                    "top50_reachable_not_fully_windowed",
                    "top50_partial_only",
                    "outside_top50",
                ),
                0,
            )
            for arm_id in ("A", "B", "C")
        },
        "a_to_b_regressions": {
            "b_top50_not_complete": 0,
            "b_first_parent_overflow": 0,
            "b_top50_reachable_not_fully_windowed": 0,
        },
        "audit": {
            "shared_order_pairs": 0,
            "retention_proof_pairs": 0,
            "relative_order_proof_pairs": 0,
            "scanned_hits_total": 0,
            "max_scanned_hits_per_question": 0,
            "b_parent_items_total": 0,
            "c_parent_items_total": 0,
        },
        "costs": {
            "a_chunk_count": 0,
            "b_chunk_count": 0,
            "a_search_text_utf8_bytes": 0,
            "b_search_text_utf8_bytes": 0,
            "a_query_cpu_ns": 0,
            "b_query_cpu_ns": 0,
            "a_query_elapsed_ms": 0,
            "b_query_elapsed_ms": 0,
            "a_setup_elapsed_ms": 0,
            "b_setup_elapsed_ms": 0,
            "b_window_cpu_ns": 0,
            "c_window_cpu_ns": 0,
        },
    }


def _prepare_cases(
    papers: Mapping[str, Any],
    *,
    expected_questions: int | None,
    expected_papers: int | None,
    expected_eligible_questions: int | None,
    expected_groups: int | None,
    expected_exclusions: Mapping[str, int] | None,
    deadline_mono: float,
) -> tuple[
    tuple[Any, ...],
    dict[str, list[tuple[str, ReferenceMapping]]],
    list[dict[str, Any]],
    dict[str, Any],
]:
    if expected_papers is not None and len(papers) != expected_papers:
        raise Run84Error("paper_count_mismatch")
    groups = assign_fixed_groups(
        tuple(papers), prefix=window83.GROUPING_PREFIX, group_size=GROUP_SIZE
    )
    if (expected_groups is not None and len(groups) != expected_groups) or any(
        len(group.paper_ids) != GROUP_SIZE for group in groups
    ):
        raise Run84Error("group_partition_mismatch")

    paper_maps: dict[str, PaperReadingMap] = {}
    for group in groups:
        for paper_id in group.paper_ids:
            if time.monotonic() >= deadline_mono:
                raise Run84Error("wall_clock_deadline_exceeded")
            paper_maps[paper_id] = build_paper_reading_map(paper_id, papers[paper_id])
    group_by_paper = {paper_id: group for group in groups for paper_id in group.paper_ids}
    cases_by_group: dict[str, list[tuple[str, ReferenceMapping]]] = defaultdict(list)
    group_eligible: Counter[str] = Counter()
    exclusions: Counter[str] = Counter()
    question_count = 0
    for paper_id, raw_paper in papers.items():
        if not isinstance(raw_paper, Mapping):
            raise Run84Error("paper_shape_invalid")
        questions = raw_paper.get("qas", [])
        if not isinstance(questions, list):
            raise Run84Error("question_list_shape_invalid")
        group_id = group_by_paper[paper_id].group_id
        for question in questions:
            if time.monotonic() >= deadline_mono:
                raise Run84Error("wall_clock_deadline_exceeded")
            if not isinstance(question, Mapping):
                raise Run84Error("question_shape_invalid")
            try:
                mapping = map_reference_sets(paper_maps[paper_id], answer_annotations(question))
            except ProtocolValidationError as exc:
                raise Run84Error(exc.code) from exc
            question_count += 1
            if not mapping.usable_reference_sets:
                if mapping.exclusion_reason is None:
                    raise Run84Error("mapping_exclusion_reason_missing")
                exclusions[mapping.exclusion_reason] += 1
                continue
            query = question.get("question")
            if not isinstance(query, str):
                raise Run84Error("question_text_shape_invalid")
            cases_by_group[group_id].append((query, mapping))
            group_eligible[group_id] += 1

    eligible = sum(group_eligible.values())
    if expected_questions is not None and question_count != expected_questions:
        raise Run84Error("question_count_mismatch")
    if eligible <= 0:
        raise Run84Error("eligible_denominator_empty")
    if expected_eligible_questions is not None and eligible != expected_eligible_questions:
        raise Run84Error("eligible_denominator_mismatch")
    if expected_exclusions is not None and dict(sorted(exclusions.items())) != dict(
        sorted(expected_exclusions.items())
    ):
        raise Run84Error("exclusion_projection_mismatch")
    rows = [_new_group_row(group.group_id, group_eligible[group.group_id]) for group in groups]
    rows_by_id = {row["group_id"]: row for row in rows}
    counts = {
        "papers": len(papers),
        "total_questions": question_count,
        "eligible_questions": eligible,
        "observed_papers": len(papers),
        "observed_questions": question_count,
        "qualification_state": "observed",
        "exclusions": dict(sorted(exclusions.items())),
        "physical_bm25_calls": {"A": 0, "B": 0, "C_additional": 0, "total": 0},
        "shared_candidate_sequences": 0,
        "logical_arm_candidate_uses": 0,
    }
    return groups, cases_by_group, rows, {"counts": counts, "rows_by_id": rows_by_id}


def _ranges_for_items(items: Sequence[Any], arm: parent_run.ArmIndex) -> tuple[CharRange, ...]:
    parents: list[tuple[str, str]] = []
    for item in items:
        if item.parent_id is None:
            raise Run84Error("d_parent_missing")
        parents.append((item.document_id, item.parent_id))
    return parent_ranges_for_ids(parents, arm.parents_by_doc, arm.reading_docs)


def aggregate_window_cpu_gate(
    b_observations_ns: Sequence[int], c_observations_ns: Sequence[int]
) -> tuple[float | None, bool]:
    """Gate aggregate B/C window CPU totals; retain zero-cost question observations."""
    if len(b_observations_ns) != len(c_observations_ns) or any(
        value < 0 for value in (*b_observations_ns, *c_observations_ns)
    ):
        raise Run84Error("window_cpu_aggregate_invalid")
    b_total = sum(b_observations_ns)
    c_total = sum(c_observations_ns)
    if b_total == 0 or c_total == 0:
        return None, False
    ratio = window83.aggregate_c_over_b_window_cpu_ratio(b_total, c_total)
    return ratio, ratio <= 3.0


def _state(complete: bool, partial: bool) -> str:
    if complete:
        return "strict"
    return "partial" if partial else "outside"


def _score_window(
    mapping: ReferenceMapping,
    items: Sequence[Any],
    arm: parent_run.ArmIndex,
    *,
    overflow_first: bool,
) -> tuple[str, bool]:
    ranges = _ranges_for_items(items, arm)
    strict = classify_context_coverage(
        mapping.usable_reference_sets, () if overflow_first else ranges
    )
    native = classify_context_coverage(mapping.usable_reference_sets, ranges)
    return _state(strict.complete_reference, strict.partial_evidence), native.complete_reference


def _top50_status(
    mapping: ReferenceMapping, hits: Sequence[RetrievedHit], arm: parent_run.ArmIndex
) -> tuple[bool, bool, int | None]:
    ranges_by_hit = [
        parent_ranges_for_ids(
            [(hit.document_id, hit.parent_id)],
            arm.parents_by_doc,
            arm.reading_docs,
        )
        for hit in hits
        if hit.parent_id is not None
    ]
    ranges = tuple({parent_range for hit_ranges in ranges_by_hit for parent_range in hit_ranges})
    coverage = classify_context_coverage(mapping.usable_reference_sets, ranges)
    complete_rank = parent_run._covering_prefix_rank(
        mapping.usable_reference_sets, hits, ranges_by_hit
    )
    return coverage.complete_reference, coverage.partial_evidence, complete_rank


def _record_arm(
    row: dict[str, Any],
    arm_id: str,
    state: str,
    *,
    native_complete: bool,
    overflow_first: bool,
    used_tokens: int,
) -> None:
    result = row["arms"][arm_id]
    state_field = "strict_complete" if state == "strict" else f"strict_{state}"
    result[state_field] += 1
    result["native_complete"] += int(native_complete)
    result["overflow_first"] += int(overflow_first)
    result["extra_estimated_tokens"] += max(0, used_tokens - CONTEXT_TOKEN_BUDGET)
    if overflow_first:
        result["overflow_native_tokens_total"] += used_tokens
    result["used_tokens_total"] += used_tokens


def _failure_mode(
    state: str, overflow_first: bool, top50_complete: bool, top50_partial: bool
) -> str:
    if state == "strict":
        return "strict_complete"
    if overflow_first:
        return "first_parent_overflow"
    if top50_complete:
        return "top50_reachable_not_fully_windowed"
    if top50_partial:
        return "top50_partial_only"
    return "outside_top50"


def _run_group(
    group: FixedPaperGroup,
    cases: Sequence[tuple[str, ReferenceMapping]],
    row: dict[str, Any],
    papers: Mapping[str, Any],
    counts: dict[str, Any],
    *,
    deadline_mono: float,
) -> None:
    paper_maps = [
        build_paper_reading_map(paper_id, papers[paper_id]) for paper_id in group.paper_ids
    ]
    arms: dict[str, parent_run.ArmIndex] = {}
    for arm_id, target in ARM_TARGETS:
        setup_started = time.perf_counter()
        arm = parent_run._make_arm_index(paper_maps, target)
        row["costs"][f"{arm_id.lower()}_chunk_count"] = arm.chunk_count
        row["costs"][f"{arm_id.lower()}_search_text_utf8_bytes"] = arm.search_text_utf8_bytes
        row["costs"][f"{arm_id.lower()}_setup_elapsed_ms"] = round(
            (time.perf_counter() - setup_started) * 1000
        )
        arms[arm_id] = arm
    a_arm = arms["A"]
    b_arm = arms["B"]
    for query, mapping in cases:
        if time.monotonic() >= deadline_mono:
            raise Run84Error("wall_clock_deadline_exceeded")
        a_case = parent_run.Case(group.group_id, 0, query, mapping)
        counts["physical_bm25_calls"]["A"] += 1
        a_result = parent_run._run_arm(a_case, a_arm)
        row["costs"]["a_query_cpu_ns"] += max(0, round(float(a_result["query_cpu_ms"]) * 1_000_000))
        row["costs"]["a_query_elapsed_ms"] += max(0, round(float(a_result["query_elapsed_ms"])))
        b_cpu_start = time.process_time_ns()
        counts["physical_bm25_calls"]["B"] += 1
        b_hits, b_query_elapsed_ms = b_arm.index.search(query, top_n=TOP_N)
        b_query_cpu_ns = max(0, time.process_time_ns() - b_cpu_start)
        audit = audit_b_c_window_pair(
            b_hits, b_arm.parents_by_doc, token_budget=CONTEXT_TOKEN_BUDGET
        )
        counts["shared_candidate_sequences"] += 1
        counts["logical_arm_candidate_uses"] += 3
        row["costs"]["b_query_cpu_ns"] += b_query_cpu_ns
        row["costs"]["b_query_elapsed_ms"] += max(0, round(float(b_query_elapsed_ms)))
        row["costs"]["b_window_cpu_ns"] += audit.b_window_cpu_ns
        row["costs"]["c_window_cpu_ns"] += audit.c_window_cpu_ns

        a_state = (
            "strict"
            if a_result["strict_complete"]
            else ("partial" if a_result["strict_partial"] else "outside")
        )
        b_state, b_native = _score_window(
            mapping, audit.b_items, b_arm, overflow_first=audit.b_overflow_first
        )
        c_state, c_native = _score_window(
            mapping, audit.c_items, b_arm, overflow_first=audit.c_overflow_first
        )
        b_top50_complete, b_top50_partial, b_top50_rank = _top50_status(mapping, b_hits, b_arm)
        a_top50_complete = bool(a_result["top50_complete"])
        a_top50_partial = bool(a_result["top50_partial"])
        _record_arm(
            row,
            "A",
            a_state,
            native_complete=bool(a_result["native_complete"]),
            overflow_first=bool(a_result["overflow_first"]),
            used_tokens=int(a_result["used_tokens"]),
        )
        _record_arm(
            row,
            "B",
            b_state,
            native_complete=b_native,
            overflow_first=audit.b_overflow_first,
            used_tokens=audit.b_used_tokens,
        )
        _record_arm(
            row,
            "C",
            c_state,
            native_complete=c_native,
            overflow_first=audit.c_overflow_first,
            used_tokens=audit.c_used_tokens,
        )
        row["transitions"]["A_to_B"][f"{a_state}_to_{b_state}"] += 1
        row["transitions"]["B_to_C"][f"{b_state}_to_{c_state}"] += 1
        for arm_id, state, overflow, top50_complete, top50_partial in (
            (
                "A",
                a_state,
                bool(a_result["overflow_first"]),
                a_top50_complete,
                a_top50_partial,
            ),
            ("B", b_state, audit.b_overflow_first, b_top50_complete, b_top50_partial),
            ("C", c_state, audit.c_overflow_first, b_top50_complete, b_top50_partial),
        ):
            failure_mode = _failure_mode(state, overflow, top50_complete, top50_partial)
            row["failure_modes"][arm_id][failure_mode] += 1
        ab_pattern = parent_run._pair_cause(
            a_result,
            {
                "top50_complete": b_top50_complete,
                "top50_partial": b_top50_partial,
                "top50_complete_rank": b_top50_rank,
                "strict_complete": b_state == "strict",
            },
        )
        row["regression_patterns"]["A_to_B"][ab_pattern] += 1
        if a_state == "strict" and b_state != "strict":
            if not b_top50_complete:
                loss_mode = "b_top50_not_complete"
            elif audit.b_overflow_first:
                loss_mode = "b_first_parent_overflow"
            else:
                loss_mode = "b_top50_reachable_not_fully_windowed"
            row["a_to_b_regressions"][loss_mode] += 1
        if b_state == "strict" and c_state != "strict":
            bc_pattern = "strict_regression"
        elif b_state != "strict" and c_state == "strict":
            bc_pattern = "strict_gain"
        elif b_state == "strict":
            bc_pattern = "both_strict"
        else:
            bc_pattern = "both_non_strict"
        row["regression_patterns"]["B_to_C"][bc_pattern] += 1
        row["processed_eligible"] += 1
        row["audit"]["shared_order_pairs"] += int(audit.same_candidate_order)
        row["audit"]["retention_proof_pairs"] += 1
        row["audit"]["relative_order_proof_pairs"] += 1
        row["audit"]["scanned_hits_total"] += audit.c_scanned_hits
        row["audit"]["max_scanned_hits_per_question"] = max(
            row["audit"]["max_scanned_hits_per_question"], audit.c_scanned_hits
        )
        row["audit"]["b_parent_items_total"] += len(audit.b_items)
        row["audit"]["c_parent_items_total"] += len(audit.c_items)
    del paper_maps, arms


def _source_projection(verified: bool) -> dict[str, Any]:
    return {
        "archive_bytes": EXPECTED_ARCHIVE_BYTES,
        "archive_sha256": EXPECTED_ARCHIVE_SHA256,
        "selected_member": "qasper-test-v0.3.json",
        "selected_member_bytes": EXPECTED_MEMBER_BYTES,
        "selected_member_sha256": EXPECTED_MEMBER_SHA256,
        "verified_from_local_source": verified,
    }


def _build_snapshot(
    *,
    status: str,
    failure_code: str | None,
    groups: list[dict[str, Any]],
    counts: dict[str, Any],
    run_mode: str,
    started_at_utc: str,
    elapsed_seconds: float,
    source_verified: bool,
    lock_sha256: str | None,
) -> dict[str, Any]:
    calls = counts["physical_bm25_calls"]
    calls["total"] = calls["A"] + calls["B"]
    counts["run_mode"] = run_mode
    counts["physical_bm25_calls"] = dict(calls)
    execution_hashes = _execution_source_hashes()
    return {
        "schema": SCHEMA,
        "status": status,
        "failure_code": failure_code,
        "protocol_sha256": BASE_REGISTRATION_SHA256,
        "interpretation_sha256": INTERPRETATION_SHA256,
        "structure_receipt_sha256": STRUCTURE_RECEIPT_SHA256,
        "execution_source_sha256": execution_hashes,
        "runner_snapshot_sha256": _runner_snapshot_sha256(execution_hashes),
        "source": _source_projection(source_verified),
        "run_mode": run_mode,
        "started_at_utc": started_at_utc,
        "elapsed_seconds": round(elapsed_seconds, 6),
        "one_shot_lock_sha256": lock_sha256,
        "counts": counts,
        "groups": groups,
        "summary": build_summary(
            groups, counts=counts, elapsed_seconds=elapsed_seconds, status=status
        ),
    }


def execute_dataset(
    papers: Mapping[str, Any],
    *,
    archive_path: Path,
    run_mode: str = "synthetic_fixture",
    started_mono: float | None = None,
    deadline_mono: float | None = None,
    expected_questions: int | None = None,
    expected_papers: int | None = None,
    expected_eligible_questions: int | None = None,
    expected_groups: int | None = None,
    expected_exclusions: Mapping[str, int] | None = None,
    source_verified: bool = False,
    lock_sha256: str | None = None,
    started_at_utc: str | None = None,
) -> dict[str, Any]:
    """Map qualification first, then run A and one shared B/C retrieval per eligible case."""
    start = time.monotonic() if started_mono is None else started_mono
    deadline = start + MAX_WALL_SECONDS if deadline_mono is None else deadline_mono
    started_at_utc = _utc_now() if started_at_utc is None else started_at_utc
    groups: list[dict[str, Any]] = []
    registered_locked = run_mode == "registered_local"
    counts: dict[str, Any] = {
        "papers": EXPECTED_PAPERS if registered_locked else len(papers),
        "total_questions": EXPECTED_QUESTIONS if registered_locked else 0,
        "eligible_questions": EXPECTED_ELIGIBLE if registered_locked else 0,
        "observed_papers": 0,
        "observed_questions": 0,
        "qualification_state": (
            "locked_expected_not_observed" if registered_locked else "observed"
        ),
        "exclusions": (
            {
                "ambiguous_only": 3,
                "float_only": 30,
                "no_answer_or_empty_evidence": 13,
                "unanswerable_only": 98,
                "unmapped_only": 18,
            }
            if registered_locked
            else {}
        ),
        "physical_bm25_calls": {"A": 0, "B": 0, "C_additional": 0, "total": 0},
        "shared_candidate_sequences": 0,
        "logical_arm_candidate_uses": 0,
        "run_mode": run_mode,
    }
    status = "failed"
    failure_code: str | None = None
    try:
        validate_interpretation_registration()
        fixed_groups, cases_by_group, groups, prepared = _prepare_cases(
            papers,
            expected_questions=expected_questions,
            expected_papers=expected_papers,
            expected_eligible_questions=expected_eligible_questions,
            expected_groups=expected_groups,
            expected_exclusions=expected_exclusions,
            deadline_mono=deadline,
        )
        counts = prepared["counts"]
        rows_by_id = prepared["rows_by_id"]
        for group in fixed_groups:
            if time.monotonic() >= deadline:
                raise Run84Error("wall_clock_deadline_exceeded")
            _run_group(
                group,
                cases_by_group.get(group.group_id, ()),
                rows_by_id[group.group_id],
                papers,
                counts,
                deadline_mono=deadline,
            )
        if time.monotonic() >= deadline:
            raise Run84Error("wall_clock_deadline_exceeded")
        calls = counts["physical_bm25_calls"]
        if calls["A"] != counts["eligible_questions"] or calls["B"] != counts["eligible_questions"]:
            raise Run84Error("physical_retrieval_count_mismatch")
        status = "completed"
    except Run84Error as exc:
        failure_code = exc.code
        status = "interrupted" if exc.code == "wall_clock_deadline_exceeded" else "failed"
    except Window83Error as exc:
        failure_code = exc.code
        status = "failed"
    except ProtocolValidationError as exc:
        failure_code = exc.code
        status = "failed"
    except parent_run.RunError as exc:
        failure_code = exc.code
        status = "failed"
    except Exception:  # noqa: BLE001 - exception text can contain source material
        failure_code = "unexpected_internal_failure"
        status = "failed"

    elapsed = max(0.0, time.monotonic() - start)
    try:
        snapshot = _build_snapshot(
            status=status,
            failure_code=failure_code,
            groups=groups,
            counts=counts,
            run_mode=run_mode,
            started_at_utc=started_at_utc,
            elapsed_seconds=elapsed,
            source_verified=source_verified,
            lock_sha256=lock_sha256,
        )
        _atomic_json(archive_path, snapshot)
        elapsed_after_archive = max(0.0, time.monotonic() - start)
        if elapsed_after_archive >= MAX_WALL_SECONDS or time.monotonic() >= deadline:
            status = "interrupted"
            failure_code = "wall_clock_deadline_exceeded"
        snapshot = _build_snapshot(
            status=status,
            failure_code=failure_code,
            groups=groups,
            counts=counts,
            run_mode=run_mode,
            started_at_utc=started_at_utc,
            elapsed_seconds=elapsed_after_archive,
            source_verified=source_verified,
            lock_sha256=lock_sha256,
        )
        _atomic_json(archive_path, snapshot)
    except Run84Error as exc:
        status = "interrupted" if exc.code == "wall_clock_deadline_exceeded" else "failed"
        failure_code = exc.code
        snapshot = _build_snapshot(
            status=status,
            failure_code=failure_code,
            groups=groups,
            counts=counts,
            run_mode=run_mode,
            started_at_utc=started_at_utc,
            elapsed_seconds=max(0.0, time.monotonic() - start),
            source_verified=source_verified,
            lock_sha256=lock_sha256,
        )
        _atomic_json(archive_path, snapshot)
    return snapshot


def _take_exclusive_run_lock(
    *, registration_sha256: str, interpretation_sha256: str, execution_hashes: Mapping[str, str]
) -> str:
    if MEASUREMENT_ROOT.is_symlink() or MEASUREMENT_ROOT.exists():
        raise Run84Error("measurement_root_already_exists")
    try:
        MEASUREMENT_ROOT.mkdir(parents=True, exist_ok=False, mode=0o700)
        projection = {
            "protocol_id": "qasper-test-v0.3-window83.v1",
            "registered_protocol_sha256": registration_sha256,
            "interpretation_sha256": interpretation_sha256,
            "source_member_sha256": EXPECTED_MEMBER_SHA256,
            "source_member_bytes": EXPECTED_MEMBER_BYTES,
            "locked_counts": {
                "papers": EXPECTED_PAPERS,
                "questions": EXPECTED_QUESTIONS,
                "eligible_questions": EXPECTED_ELIGIBLE,
                "excluded_questions": EXPECTED_EXCLUDED,
                "paper_groups": EXPECTED_GROUPS,
            },
            "execution_source_sha256": dict(execution_hashes),
            "started_at_utc": _utc_now(),
        }
        payload = json.dumps(
            projection, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        ).encode("ascii")
        fd = os.open(MEASUREMENT_ROOT / "run.lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise Run84Error("measurement_lock_creation_failed") from exc
    return hashlib.sha256(payload).hexdigest()


def _check_structure_receipt(
    summary: window83.StructuralPrecheckSummary, receipt: Mapping[str, Any]
) -> None:
    expected_exclusions = {
        "ambiguous_only": 3,
        "float_only": 30,
        "no_answer_or_empty_evidence": 13,
        "unanswerable_only": 98,
        "unmapped_only": 18,
    }
    if (
        summary.status != "shape_and_mapping_ok"
        or summary.papers != EXPECTED_PAPERS
        or summary.questions != EXPECTED_QUESTIONS
        or summary.groups != EXPECTED_GROUPS
        or summary.eligible_questions != EXPECTED_ELIGIBLE
        or dict(summary.exclusion_counts) != expected_exclusions
        or summary.questions != receipt["fixed_groups"]["questions"]
        or summary.eligible_questions != receipt["qualification_mapping"]["eligible_questions"]
        or dict(summary.exclusion_counts)
        != {
            reason: count
            for reason, count in receipt["qualification_mapping"][
                "mutually_exclusive_exclusions"
            ].items()
            if count
        }
    ):
        raise Run84Error("structure_receipt_mismatch")


def write_preflight_gap_snapshot(
    archive_path: Path,
    *,
    started_at_utc: str,
    started_mono: float,
    failure_code: str,
    lock_sha256: str,
) -> dict[str, Any]:
    """Persist the registered expected denominator when source qualification never ran."""
    counts = {
        "papers": EXPECTED_PAPERS,
        "total_questions": EXPECTED_QUESTIONS,
        "eligible_questions": EXPECTED_ELIGIBLE,
        "observed_papers": 0,
        "observed_questions": 0,
        "qualification_state": "locked_expected_not_observed",
        "exclusions": {
            "ambiguous_only": 3,
            "float_only": 30,
            "no_answer_or_empty_evidence": 13,
            "unanswerable_only": 98,
            "unmapped_only": 18,
        },
        "physical_bm25_calls": {"A": 0, "B": 0, "C_additional": 0, "total": 0},
        "shared_candidate_sequences": 0,
        "logical_arm_candidate_uses": 0,
        "run_mode": "registered_local",
    }
    snapshot = _build_snapshot(
        status="interrupted" if failure_code == "wall_clock_deadline_exceeded" else "failed",
        failure_code=failure_code,
        groups=[],
        counts=counts,
        run_mode="registered_local",
        started_at_utc=started_at_utc,
        elapsed_seconds=max(0.0, time.monotonic() - started_mono),
        source_verified=False,
        lock_sha256=lock_sha256,
    )
    _atomic_json(archive_path, snapshot)
    return snapshot


def _run_local() -> int:
    """Run once only after a later registration explicitly enables formal execution."""
    started = time.monotonic()
    started_at_utc = _utc_now()
    supplement_sha = validate_interpretation_registration()
    hashes = _execution_source_hashes()
    runner_snapshot_sha = _runner_snapshot_sha256(hashes)
    validate_single_use_authorization(
        supplement_sha256=supplement_sha, runner_snapshot_sha256=runner_snapshot_sha
    )
    registration = load_window83_registration()
    registration_sha = canonical_registration_sha256(registration)
    lock_sha = _take_exclusive_run_lock(
        registration_sha256=registration_sha,
        interpretation_sha256=supplement_sha,
        execution_hashes=hashes,
    )
    archive_path = MEASUREMENT_ROOT / ARCHIVE_NAME
    deadline = started + MAX_WALL_SECONDS
    try:
        with _hard_deadline(deadline):
            papers, archive_bytes, archive_digest, member_bytes, member_digest = (
                window83._read_test_papers()
            )
            if (
                archive_bytes != EXPECTED_ARCHIVE_BYTES
                or archive_digest != EXPECTED_ARCHIVE_SHA256
                or member_bytes != EXPECTED_MEMBER_BYTES
                or member_digest != EXPECTED_MEMBER_SHA256
                or len(papers) != EXPECTED_PAPERS
            ):
                raise Run84Error("source_member_pin_mismatch")
            train_papers, dev_papers = window83._read_train_dev_identity()
            projection_digest = overlap_projection_sha256(train_papers, dev_papers)
            if projection_digest != window83.EXPECTED_OVERLAP_PROJECTION_SHA256:
                raise Run84Error("overlap_reference_hash_mismatch")
            require_splits_disjoint(papers, train_papers, dev_papers)
            shape_summary = window83._qualify_test_papers(papers)
            receipt = _load_structure_receipt()
            _check_structure_receipt(shape_summary, receipt)
            snapshot = execute_dataset(
                papers,
                archive_path=archive_path,
                run_mode="registered_local",
                started_mono=started,
                deadline_mono=deadline,
                expected_questions=EXPECTED_QUESTIONS,
                expected_papers=EXPECTED_PAPERS,
                expected_eligible_questions=EXPECTED_ELIGIBLE,
                expected_groups=EXPECTED_GROUPS,
                expected_exclusions=shape_summary.exclusion_counts,
                source_verified=True,
                lock_sha256=lock_sha,
                started_at_utc=started_at_utc,
            )
        if snapshot["status"] != "completed":
            return 2
        print("window84: completed; anonymous group archive is ready for read-only review")
        return 0
    except (Run84Error, Window83Error) as exc:
        write_preflight_gap_snapshot(
            archive_path,
            started_at_utc=started_at_utc,
            started_mono=started,
            failure_code=exc.code,
            lock_sha256=lock_sha,
        )
        print(f"stopped: {exc.code}")
        return 2


def _synthetic_papers() -> dict[str, Any]:
    evidence = "Synthetic window84 evidence anchor. " + ("neutral detail. " * 14)
    papers: dict[str, Any] = {}
    for index in range(EXPECTED_PAPERS):
        questions = []
        if index == 0:
            questions = [
                {
                    "question_id": "synthetic-id-eligible",
                    "question": "What exact phrase identifies the synthetic anchor?",
                    "answers": [{"answer": {"unanswerable": False, "evidence": [evidence]}}],
                },
                {
                    "question_id": "synthetic-id-unanswerable",
                    "question": "Which synthetic detail is missing?",
                    "answers": [{"answer": {"unanswerable": True, "evidence": []}}],
                },
            ]
        papers[f"synthetic-paper-{index:03d}"] = {
            "title": f"Synthetic title {index}",
            "full_text": [
                {
                    "section_name": "Synthetic section",
                    "paragraphs": [evidence if index == 0 else f"Synthetic neutral paper {index}."],
                }
            ],
            "qas": questions,
        }
    return papers


def _run_synthetic() -> int:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="folio-window84-synthetic-") as temp:
        archive_path = Path(temp) / ARCHIVE_NAME
        snapshot = execute_dataset(
            _synthetic_papers(),
            archive_path=archive_path,
            run_mode="synthetic_fixture",
            started_mono=started,
            deadline_mono=started + MAX_WALL_SECONDS,
            expected_papers=EXPECTED_PAPERS,
            expected_questions=2,
            expected_eligible_questions=1,
            expected_groups=EXPECTED_GROUPS,
            expected_exclusions={"unanswerable_only": 1},
        )
        if snapshot["status"] != "completed":
            raise Run84Error("synthetic_execution_control_failed")
        encoded = archive_path.read_text(encoding="ascii")
        if any(
            secret in encoded
            for secret in (
                "synthetic-id-eligible",
                "synthetic-id-unanswerable",
                "What exact phrase identifies",
                "Synthetic window84 evidence anchor",
            )
        ):
            raise Run84Error("synthetic_privacy_control_failed")
        summary = recompute_snapshot(archive_path)
        if summary["eligible_denominator"] != 1 or summary["group_count"] != EXPECTED_GROUPS:
            raise Run84Error("synthetic_recompute_control_failed")
        passed_at = _utc_now()
        print(
            "synthetic: passed"
            f" at={passed_at}"
            f" runner_snapshot_sha256={snapshot['runner_snapshot_sha256']}"
            f" schema={SCHEMA}"
        )
    return 0


class _SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        _ = message
        raise Run84Error("cli_arguments_invalid")


def main(argv: Sequence[str] | None = None) -> int:
    """Run literal controls, explicitly authorized local execution, or read-only recomputation."""
    parser = _SafeArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--synthetic", action="store_true", help="run literal synthetic controls only"
    )
    mode.add_argument(
        "--run-local", action="store_true", help="run the once-only registered test partition"
    )
    parser.add_argument(
        "--recompute", type=Path, help="verify an anonymous archive without source access"
    )
    try:
        args = parser.parse_args(argv)
        validate_interpretation_registration()
        if args.recompute:
            summary = recompute_snapshot(args.recompute)
            print(json.dumps(summary, ensure_ascii=True, sort_keys=True))
            return 0
        if args.run_local:
            return _run_local()
        return _run_synthetic()
    except (Run84Error, Window83Error) as exc:
        print(f"stopped: {exc.code}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
