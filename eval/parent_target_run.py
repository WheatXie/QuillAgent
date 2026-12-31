"""One-shot, privacy-safe executor for the preregistered parent-target study.

The real-data entry point is intentionally explicit (``--run-local``).  Tests
and the default command use only small in-memory synthetic documents.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import random
import signal
import tarfile
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

from chunking_eval import BM25Index, ChunkRecord, ParentRecord, truncate_to_budget
from parent_target_protocol import (
    EXPECTED_MEMBER_BYTES,
    EXPECTED_MEMBER_SHA256,
    EXPECTED_PAPERS,
    EXPECTED_QUESTIONS,
    GROUP_SIZE,
    CharRange,
    PaperReadingMap,
    ProtocolValidationError,
    ReferenceMapping,
    answer_annotations,
    assign_fixed_groups,
    build_paper_reading_map,
    canonical_registration_sha256,
    classify_context_coverage,
    load_registration,
    map_reference_sets,
    parent_ranges_for_ids,
    validate_protocol_registration,
)
from parent_target_report import build_safe_snapshot
from parent_target_snapshot import (
    SnapshotValidationError,
    load_snapshot,
    recompute_snapshot,
)
from quill_agent.chunking import chunk_reading_doc
from quill_agent.reading_doc import ReadingDoc

PROTOCOL_ID = "parent-target-qasper-train-v0.3.v1"
ARM_IDS = ("parent_1000", "parent_1800")
EXPECTED_GROUPS = 111
EXPECTED_ELIGIBLE_QUESTIONS = 2027
ARCHIVE_NAME = "snapshot.json"
__all__ = ["load_snapshot", "recompute_snapshot"]
DEFAULT_MEASUREMENT_ROOT = Path.home() / ".local" / "share" / "folio" / "measurements" / PROTOCOL_ID
SOURCE_CACHE = Path.home() / ".local" / "share" / "folio" / "evals" / "qasper"
SOURCE_ARCHIVE = "qasper-train-dev-v0.3.tgz"
SELECTED_MEMBER = "qasper-train-v0.3.json"
ARM_TARGETS = (("parent_1000", 1000), ("parent_1800", 1800))
TOKEN_BUDGET = 1500
TOP_N = 50
WALL_SECONDS = 300.0
BOOTSTRAP_SEED = 630063
BOOTSTRAP_SAMPLES = 10_000


class RunError(RuntimeError):
    """Stable content-free failure code suitable for safe output."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Case:
    """Content-bearing in-memory query and its aligned evidence ranges."""

    group_id: str
    ordinal: int
    query: str
    mapping: ReferenceMapping


@dataclass(frozen=True, slots=True)
class ArmIndex:
    """One group's index and verified parent ranges for a registered arm."""

    target: int
    index: BM25Index
    chunks: tuple[ChunkRecord, ...]
    parents_by_doc: Mapping[str, Mapping[str, ParentRecord]]
    reading_docs: Mapping[str, Any]
    chunk_count: int
    parent_count: int
    child_chars: int
    search_text_utf8_bytes: int
    build_ms: float
    chunking_ms: float
    setup_elapsed_ms: float


@contextlib.contextmanager
def _hard_deadline(deadline_mono: float) -> Iterator[None]:
    """Interrupt a synchronous stage if it crosses the registered wall limit."""
    if not hasattr(signal, "setitimer") or not hasattr(signal, "ITIMER_REAL"):
        raise RunError("wall_clock_watchdog_unavailable")
    previous_handler = signal.getsignal(signal.SIGALRM)

    def expire(_signum: int, _frame: object) -> None:
        raise RunError("wall_clock_deadline_exceeded")

    remaining = max(0.001, deadline_mono - time.monotonic())
    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, remaining)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    """Write only a caller-built safe projection, atomically and mode 0600."""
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


def _append_safe_row(path: Path, row: Mapping[str, Any]) -> None:
    """Durably append one whitelisted projection without rewriting prior rows."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = (
        json.dumps(row, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    previous_size = os.lseek(fd, 0, os.SEEK_END)
    try:
        written = os.write(fd, payload)
        if written != len(payload):
            raise RunError("projection_row_write_incomplete")
        os.fsync(fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.ftruncate(fd, previous_size)
            os.fsync(fd)
        raise
    finally:
        os.close(fd)


def _take_exclusive_run_lock(
    root: Path, *, registration_sha256: str, execution_hashes: Mapping[str, str]
) -> tuple[Path, str]:
    """Create the fixed one-shot partition and persist its locked inputs first."""
    if root != DEFAULT_MEASUREMENT_ROOT or root.is_symlink():
        raise RunError("measurement_root_not_registered")
    if root.exists():
        raise RunError("measurement_root_already_exists")
    try:
        root.mkdir(parents=True, exist_ok=False, mode=0o700)
    except OSError as exc:
        raise RunError("measurement_directory_permissions_failed") from exc
    lock_path = root / "run.lock"
    lock_projection = {
        "protocol_id": PROTOCOL_ID,
        "registered_protocol_sha256": registration_sha256,
        "source_member_sha256": EXPECTED_MEMBER_SHA256,
        "source_member_bytes": EXPECTED_MEMBER_BYTES,
        "locked_counts": {
            "papers": EXPECTED_PAPERS,
            "questions": EXPECTED_QUESTIONS,
            "eligible_questions": EXPECTED_ELIGIBLE_QUESTIONS,
            "paper_groups": 111,
        },
        "execution_source_sha256": dict(execution_hashes),
        "started_at_utc": _utc_now(),
    }
    lock_bytes = json.dumps(
        lock_projection, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")
    try:
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise RunError("one_shot_lock_already_exists") from exc
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write(lock_bytes.decode("ascii"))
        stream.flush()
        os.fsync(stream.fileno())
    return root / ARCHIVE_NAME, hashlib.sha256(lock_bytes).hexdigest()


def _source_member_bytes(cache_dir: Path) -> bytes:
    archive_path = cache_dir / SOURCE_ARCHIVE
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            matches = [member for member in archive.getmembers() if member.name == SELECTED_MEMBER]
            if len(matches) != 1:
                raise RunError("source_member_missing_or_duplicated")
            member = matches[0]
            if not member.isfile() or member.size != EXPECTED_MEMBER_BYTES:
                raise RunError("source_member_size_mismatch")
            extracted = archive.extractfile(member)
            if extracted is None:
                raise RunError("source_member_unreadable")
            payload = extracted.read(EXPECTED_MEMBER_BYTES + 1)
    except RunError:
        raise
    except (OSError, tarfile.TarError, KeyError) as exc:
        raise RunError("source_member_unreadable") from exc
    if len(payload) != EXPECTED_MEMBER_BYTES:
        raise RunError("source_member_size_mismatch")
    if hashlib.sha256(payload).hexdigest() != EXPECTED_MEMBER_SHA256:
        raise RunError("source_member_sha256_mismatch")
    return payload


def _load_locked_dataset(cache_dir: Path) -> dict[str, Any]:
    payload = _source_member_bytes(cache_dir)

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise RunError("duplicate_json_key")
            result[key] = value
        return result

    try:
        dataset = json.loads(payload, object_pairs_hook=unique_object)
    except RunError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RunError("source_json_invalid") from exc
    if not isinstance(dataset, dict) or len(dataset) != EXPECTED_PAPERS:
        raise RunError("paper_count_mismatch")
    if any(not isinstance(key, str) or not key for key in dataset):
        raise RunError("paper_id_invalid")
    return dataset


def _chunk_records(
    paper_map: PaperReadingMap, target: int
) -> tuple[list[ChunkRecord], dict[str, ParentRecord]]:
    chunk_set = chunk_reading_doc(
        paper_map.reading_doc, strategy="D", doc_title="", parent_target_chars=target
    )
    document_id = paper_map.document_id
    chunks = [
        ChunkRecord(
            chunk_id=chunk.chunk_id,
            strategy=chunk.strategy,
            document_id=document_id,
            file_id=chunk.file_id,
            start=chunk.start,
            end=chunk.end,
            content=chunk.content,
            search_text=chunk.search_text,
            section_path=chunk.section_path,
            parent_id=chunk.parent_id,
            source_locators=list(chunk.source_locators),
        )
        for chunk in chunk_set.chunks
    ]
    parents = {
        parent_id: ParentRecord(
            parent_id=parent.parent_id,
            document_id=document_id,
            file_id=parent.file_id,
            start=parent.start,
            end=parent.end,
            content=parent.content,
            section_path=parent.section_path,
            source_locators=list(parent.source_locators),
        )
        for parent_id, parent in chunk_set.parents.items()
    }
    return chunks, parents


def _make_arm_index(paper_maps: Sequence[PaperReadingMap], target: int) -> ArmIndex:
    setup_started = time.perf_counter()
    chunking_started = time.perf_counter()
    chunks: list[ChunkRecord] = []
    parents_by_doc: dict[str, dict[str, ParentRecord]] = {}
    reading_docs: dict[str, ReadingDoc] = {}
    for paper_map in paper_maps:
        paper_chunks, paper_parents = _chunk_records(paper_map, target)
        chunks.extend(paper_chunks)
        parents_by_doc[paper_map.document_id] = paper_parents
        reading_docs[paper_map.document_id] = paper_map.reading_doc
    chunking_ms = (time.perf_counter() - chunking_started) * 1000.0
    index_started = time.perf_counter()
    index = BM25Index(chunks)
    elapsed_ms = (time.perf_counter() - index_started) * 1000.0
    setup_elapsed_ms = (time.perf_counter() - setup_started) * 1000.0
    return ArmIndex(
        target=target,
        index=index,
        chunks=tuple(chunks),
        parents_by_doc=parents_by_doc,
        reading_docs=reading_docs,
        chunk_count=len(chunks),
        parent_count=sum(map(len, parents_by_doc.values())),
        child_chars=sum(len(chunk.content) for chunk in chunks),
        search_text_utf8_bytes=sum(len(chunk.search_text.encode("utf-8")) for chunk in chunks),
        build_ms=elapsed_ms,
        chunking_ms=chunking_ms,
        setup_elapsed_ms=setup_elapsed_ms,
    )


def _covering_prefix_rank(
    refs: Sequence[Sequence[CharRange]],
    hits: Sequence[Any],
    ranges_by_hit: Sequence[Sequence[CharRange]],
) -> int | None:
    if not refs or not hits or not ranges_by_hit:
        return None

    def covered(prefix_length: int) -> bool:
        selected = tuple(
            {
                parent_range
                for hit_ranges in ranges_by_hit[:prefix_length]
                for parent_range in hit_ranges
            }
        )
        return classify_context_coverage(refs, selected).complete_reference

    if not covered(len(hits)):
        return None
    lower, upper = 1, len(hits)
    while lower < upper:
        middle = (lower + upper) // 2
        if covered(middle):
            upper = middle
        else:
            lower = middle + 1
    return hits[lower - 1].rank


def _run_arm(case: Case, arm: ArmIndex) -> dict[str, Any]:
    arm_work_started = time.perf_counter()
    cpu_started_ns = time.process_time_ns()
    hits, query_elapsed_ms = arm.index.search(case.query, top_n=TOP_N)
    query_cpu_ms = (time.process_time_ns() - cpu_started_ns) / 1_000_000
    if any(hit.parent_id is None for hit in hits):
        raise RunError("strategy_d_hit_missing_parent")
    resolved_parent_ranges: dict[tuple[str, str], tuple[CharRange, ...]] = {}
    ranges_by_hit: list[tuple[CharRange, ...]] = []
    for hit in hits:
        parent_id = hit.parent_id
        if parent_id is None:
            raise RunError("strategy_d_hit_missing_parent")
        parent_key = (hit.document_id, parent_id)
        if parent_key not in resolved_parent_ranges:
            resolved_parent_ranges[parent_key] = parent_ranges_for_ids(
                [parent_key], arm.parents_by_doc, arm.reading_docs
            )
        ranges_by_hit.append(resolved_parent_ranges[parent_key])
    top50_ranges = tuple(
        {parent_range for hit_ranges in ranges_by_hit for parent_range in hit_ranges}
    )
    top50 = classify_context_coverage(case.mapping.usable_reference_sets, top50_ranges)
    prefix_rank = _covering_prefix_rank(case.mapping.usable_reference_sets, hits, ranges_by_hit)
    truncated = truncate_to_budget(hits, arm.parents_by_doc, token_budget=TOKEN_BUDGET)
    selected_refs = [(item.document_id, item.parent_id) for item in truncated.items]
    selected = parent_ranges_for_ids(selected_refs, arm.parents_by_doc, arm.reading_docs)
    strict = classify_context_coverage(
        case.mapping.usable_reference_sets, () if truncated.overflow_first else selected
    )
    native = classify_context_coverage(case.mapping.usable_reference_sets, selected)
    if not top50.complete_reference:
        cause = "partial_top50_only" if top50.partial_evidence else "not_reachable_top50"
    elif truncated.overflow_first and native.complete_reference and not strict.complete_reference:
        cause = "native_overflow_only"
    elif truncated.overflow_first:
        cause = "first_item_overflow"
    elif strict.complete_reference:
        cause = "retained_in_strict_window"
    else:
        cause = "stopped_before_complete_set"
    return {
        "top50_complete": top50.complete_reference,
        "top50_partial": top50.partial_evidence,
        "top50_complete_rank": prefix_rank,
        "strict_complete": strict.complete_reference,
        "strict_partial": strict.partial_evidence,
        "native_complete": native.complete_reference,
        "overflow_first": bool(truncated.overflow_first),
        "used_tokens": int(truncated.used_tokens),
        "extra_estimated_tokens": max(0, int(truncated.used_tokens) - TOKEN_BUDGET),
        "cause": cause,
        "query_cpu_ms": round(float(query_cpu_ms), 6),
        "query_elapsed_ms": round(float(query_elapsed_ms), 6),
        "arm_work_elapsed_ms": round((time.perf_counter() - arm_work_started) * 1000.0, 6),
    }


def _pair_cause(left: Mapping[str, Any], right: Mapping[str, Any]) -> str:  # noqa: PLR0911
    left_rank, right_rank = left["top50_complete_rank"], right["top50_complete_rank"]
    if left["top50_complete"] and right["top50_complete"]:
        strict_delta = left["strict_complete"] != right["strict_complete"]
        if strict_delta and left_rank is not None and right_rank is not None:
            if not left["strict_complete"] and right["strict_complete"] and right_rank < left_rank:
                return "rank_improved_1800"
            if left["strict_complete"] and not right["strict_complete"] and right_rank > left_rank:
                return "rank_worsened_1800"
        if strict_delta:
            return "window_only_delta"
        if left_rank != right_rank:
            return "rank_changed_no_strict_delta"
        return "no_observed_pair_delta"
    if left["top50_complete"] != right["top50_complete"]:
        return "top50_reachability_delta"
    if left["top50_partial"] != right["top50_partial"]:
        return "partial_top50_delta"
    return "not_reachable_both_arms"


def _percentile(values: Sequence[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise RunError("bootstrap_has_no_valid_replicates")
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _cluster_interval(
    rows: Sequence[Mapping[str, Any]], group_ids: Sequence[str]
) -> dict[str, Any]:
    by_group: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["eligible"]:
            by_group[row["group_id"]].append(row)
    totals = {
        group_id: (
            len(by_group[group_id]),
            sum(bool(row["arms"]["parent_1000"]["strict_complete"]) for row in by_group[group_id]),
            sum(bool(row["arms"]["parent_1800"]["strict_complete"]) for row in by_group[group_id]),
        )
        for group_id in group_ids
    }
    rng = random.Random(BOOTSTRAP_SEED)
    deltas: list[float] = []
    for _ in range(BOOTSTRAP_SAMPLES):
        denominator = successes_1000 = successes_1800 = 0
        for _group in group_ids:
            n, s0, s1 = totals[rng.choice(group_ids)]
            denominator += n
            successes_1000 += s0
            successes_1800 += s1
        if denominator:
            deltas.append((successes_1800 - successes_1000) / denominator)
    return {
        "method": "paired_paper_group_cluster_percentile",
        "samples_requested": BOOTSTRAP_SAMPLES,
        "valid_replicates": len(deltas),
        "seed": BOOTSTRAP_SEED,
        "lower_95": round(_percentile(deltas, 0.025), 8),
        "upper_95": round(_percentile(deltas, 0.975), 8),
    }


def _safe_row(case: Case, arms: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    row = {
        "group_id": case.group_id,
        "within_group_question_ordinal": case.ordinal,
        "eligible": bool(case.mapping.usable_reference_sets),
        "exclusion_reason": case.mapping.exclusion_reason,
        "mapping_counts": {
            key: int(value)
            for key, value in case.mapping.counts.items()
            if key
            in {
                "text_evidence_items",
                "float_evidence_items",
                "mixed_text_float_annotations",
                "partial_alignment_sets",
                "unmapped_evidence_items",
                "ambiguous_evidence_items",
            }
        },
        "arms": {key: dict(value) for key, value in arms.items()},
    }
    row["paired_cause"] = _pair_cause(arms["parent_1000"], arms["parent_1800"])
    return row


def _execution_hashes() -> dict[str, str]:
    files = {
        "executor": Path(__file__),
        "protocol": Path(__file__).with_name("parent_target_protocol.py"),
        "stage_one": Path(__file__).with_name("chunking_eval.py"),
        "production_chunker": Path(chunk_reading_doc.__code__.co_filename),
        "report": Path(__file__).with_name("parent_target_report.py"),
        "snapshot": Path(__file__).with_name("parent_target_snapshot.py"),
        "snapshot_schema": Path(__file__).with_name("parent_target_snapshot_schema.py"),
    }
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in files.items()}


def _safe_snapshot(**kwargs: Any) -> dict[str, Any]:
    return build_safe_snapshot(
        **kwargs,
        protocol_sha256=canonical_registration_sha256(load_registration()),
        execution_source_sha256=_execution_hashes(),
    )


def _prepared_cases_and_groups(
    papers: Mapping[str, Any], *, expected_questions: int | None
) -> tuple[list[Case], tuple[Any, ...], Counter[str]]:
    groups = assign_fixed_groups(list(papers), group_size=GROUP_SIZE)
    paper_maps_by_id: dict[str, PaperReadingMap] = {}
    for group in groups:
        for paper_id in group.paper_ids:
            paper_map = build_paper_reading_map(paper_id, papers[paper_id])
            paper_maps_by_id[paper_id] = paper_map

    cases: list[Case] = []
    exclusion_counts: Counter[str] = Counter()
    question_ids: set[str] = set()
    for group in groups:
        ordinal = 0
        for paper_id in group.paper_ids:
            paper = papers[paper_id]
            questions = paper.get("qas")
            if not isinstance(questions, list):
                raise RunError("question_list_shape_invalid")
            for question in questions:
                if not isinstance(question, Mapping):
                    raise RunError("question_shape_invalid")
                question_id = question.get("question_id")
                if (
                    not isinstance(question_id, str)
                    or not question_id
                    or question_id in question_ids
                ):
                    raise RunError("question_id_invalid_or_duplicate")
                question_ids.add(question_id)
                query = question.get("question")
                if not isinstance(query, str):
                    raise RunError("question_text_shape_invalid")
                mapping = map_reference_sets(
                    paper_maps_by_id[paper_id], answer_annotations(question)
                )
                if mapping.exclusion_reason:
                    exclusion_counts[mapping.exclusion_reason] += 1
                cases.append(Case(group.group_id, ordinal, query, mapping))
                ordinal += 1
    if expected_questions is not None and len(cases) != expected_questions:
        raise RunError("question_count_mismatch")
    return cases, groups, exclusion_counts


def execute_dataset(
    papers: Mapping[str, Any],
    *,
    archive_path: Path,
    started_utc: str,
    started_mono: float,
    deadline_mono: float,
    expected_questions: int | None,
    expected_papers: int | None,
    expected_eligible_questions: int | None = None,
    expected_groups: int | None = None,
    run_mode: str = "synthetic_fixture",
    lock_sha256: str | None = None,
    stop_after_completed_pairs: int | None = None,
) -> dict[str, Any]:
    """Execute fixed paired arms; test hooks affect only synthetic callers."""
    rows: list[dict[str, Any]] = []
    query_cpu_ms = {"parent_1000": 0.0, "parent_1800": 0.0}
    query_elapsed_ms = {"parent_1000": 0.0, "parent_1800": 0.0}
    arm_work_elapsed_ms = {"parent_1000": 0.0, "parent_1800": 0.0}
    costs: dict[str, dict[str, Any]] = {}
    total_questions = expected_questions if expected_questions is not None else 0
    exclusion_counts: Counter[str] = Counter()
    status = "failed"
    failure_code: str | None = None
    bootstrap: Mapping[str, Any] | None = None
    groups: tuple[Any, ...] = ()
    try:
        validate_protocol_registration()
        if expected_papers is not None and len(papers) != expected_papers:
            raise RunError("paper_count_mismatch")
        cases, groups, exclusion_counts = _prepared_cases_and_groups(
            papers, expected_questions=expected_questions
        )
        if expected_questions is None:
            total_questions = len(cases)
        if expected_papers == EXPECTED_PAPERS and len(groups) != 111:
            raise RunError("group_partition_mismatch")
        if expected_groups is not None and len(groups) != expected_groups:
            raise RunError("group_partition_mismatch")
        fixed_eligible_denominator = sum(bool(case.mapping.usable_reference_sets) for case in cases)
        fixed_textual_question_count = sum(
            case.mapping.counts.get("text_evidence_items", 0) > 0 for case in cases
        )
        if fixed_eligible_denominator == 0:
            raise RunError("eligible_denominator_empty")
        if (
            expected_eligible_questions is not None
            and fixed_eligible_denominator != expected_eligible_questions
        ):
            raise RunError("eligible_denominator_mismatch")

        cases_by_group: dict[str, list[Case]] = defaultdict(list)
        for case in cases:
            cases_by_group[case.group_id].append(case)
        rows_path = archive_path.with_name("rows.jsonl")
        for group in groups:
            if time.monotonic() >= deadline_mono:
                raise RunError("wall_clock_deadline_exceeded")
            paper_maps = [
                build_paper_reading_map(paper_id, papers[paper_id]) for paper_id in group.paper_ids
            ]
            arm_indexes: dict[str, ArmIndex] = {}
            for arm_id, target in ARM_TARGETS:
                setup_started = time.perf_counter()
                try:
                    arm = _make_arm_index(paper_maps, target)
                finally:
                    setup_elapsed = (time.perf_counter() - setup_started) * 1000.0
                    partial_cost = costs.setdefault(
                        arm_id,
                        {
                            "chunk_count": 0,
                            "parent_count": 0,
                            "aggregate_child_content_chars": 0,
                            "aggregate_search_text_utf8_bytes": 0,
                            "index_build_ms": 0.0,
                            "chunking_and_adaptation_ms": 0.0,
                            "arm_setup_elapsed_ms": 0.0,
                        },
                    )
                    partial_cost["arm_setup_elapsed_ms"] += setup_elapsed
                arm_indexes[arm_id] = arm
            for arm_id, arm in arm_indexes.items():
                aggregate = costs.setdefault(
                    arm_id,
                    {
                        "chunk_count": 0,
                        "parent_count": 0,
                        "aggregate_child_content_chars": 0,
                        "aggregate_search_text_utf8_bytes": 0,
                        "index_build_ms": 0.0,
                        "chunking_and_adaptation_ms": 0.0,
                        "arm_setup_elapsed_ms": 0.0,
                    },
                )
                aggregate["chunk_count"] += arm.chunk_count
                aggregate["parent_count"] += arm.parent_count
                aggregate["aggregate_child_content_chars"] += arm.child_chars
                aggregate["aggregate_search_text_utf8_bytes"] += arm.search_text_utf8_bytes
                aggregate["index_build_ms"] += arm.build_ms
                aggregate["chunking_and_adaptation_ms"] += arm.chunking_ms
            for case in cases_by_group[group.group_id]:
                if time.monotonic() >= deadline_mono:
                    raise RunError("wall_clock_deadline_exceeded")
                if (
                    stop_after_completed_pairs is not None
                    and len(rows) >= stop_after_completed_pairs
                ):
                    raise RunError("synthetic_interruption")
                case_arms: dict[str, Mapping[str, Any]] = {}
                for arm_id, _target in ARM_TARGETS:
                    work_started = time.perf_counter()
                    try:
                        result = _run_arm(case, arm_indexes[arm_id])
                    except BaseException:
                        arm_work_elapsed_ms[arm_id] += (time.perf_counter() - work_started) * 1000.0
                        raise
                    result["arm_work_elapsed_ms"] = round(
                        (time.perf_counter() - work_started) * 1000.0, 6
                    )
                    query_cpu_ms[arm_id] += float(result["query_cpu_ms"])
                    query_elapsed_ms[arm_id] += float(result["query_elapsed_ms"])
                    arm_work_elapsed_ms[arm_id] += float(result["arm_work_elapsed_ms"])
                    case_arms[arm_id] = result
                row = _safe_row(case, case_arms)
                previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
                try:
                    _append_safe_row(rows_path, row)
                    rows.append(row)
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
            del arm_indexes
            del paper_maps
        if time.monotonic() >= deadline_mono:
            raise RunError("wall_clock_deadline_exceeded")
        bootstrap = _cluster_interval(rows, [group.group_id for group in groups])
        total_elapsed = time.monotonic() - started_mono
        for arm_id, _target in ARM_TARGETS:
            costs[arm_id]["index_build_ms"] = round(float(costs[arm_id]["index_build_ms"]), 6)
            costs[arm_id]["end_to_end_elapsed_seconds"] = round(total_elapsed, 6)
        status = "completed"
    except RunError as exc:
        failure_code = exc.code
        status = (
            "interrupted"
            if exc.code
            in {
                "wall_clock_deadline_exceeded",
                "synthetic_interruption",
            }
            else "failed"
        )
    except ProtocolValidationError as exc:
        failure_code = exc.code
        status = "failed"
    except Exception:  # noqa: BLE001 - keep any source-bearing exception text out of outputs
        # Do not expose exception text or traceback: either can carry source data.
        failure_code = "unexpected_internal_failure"
        status = "failed"

    fixed_denominator = locals().get("fixed_eligible_denominator")
    fixed_textual_count = locals().get("fixed_textual_question_count")
    fixed_group_ids = tuple(group.group_id for group in groups)

    def build_final_snapshot(
        final_status: str, final_failure_code: str | None, final_bootstrap: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        elapsed_seconds = time.monotonic() - started_mono
        for arm_id, arm_cost in costs.items():
            arm_cost["index_build_ms"] = round(float(arm_cost["index_build_ms"]), 6)
            arm_cost["chunking_and_adaptation_ms"] = round(
                float(arm_cost["chunking_and_adaptation_ms"]), 6
            )
            arm_cost["arm_setup_elapsed_ms"] = round(float(arm_cost["arm_setup_elapsed_ms"]), 6)
            arm_work_ms = round(arm_work_elapsed_ms[arm_id], 6)
            arm_work_elapsed_ms[arm_id] = arm_work_ms
            arm_cost["end_to_end_elapsed_seconds"] = round(
                (arm_cost["arm_setup_elapsed_ms"] + arm_work_ms) / 1000.0,
                6,
            )
        return _safe_snapshot(
            status=final_status,
            rows=rows,
            total_questions=total_questions,
            exclusion_counts=exclusion_counts,
            costs=costs,
            query_cpu_ms=query_cpu_ms,
            query_elapsed_ms=query_elapsed_ms,
            arm_work_elapsed_ms=arm_work_elapsed_ms,
            started_utc=started_utc,
            elapsed_seconds=elapsed_seconds,
            fixed_eligible_denominator=fixed_denominator,
            fixed_textual_question_count=fixed_textual_count,
            expected_papers=expected_papers,
            expected_eligible_questions=expected_eligible_questions,
            expected_groups=expected_groups,
            run_mode=run_mode,
            lock_sha256=lock_sha256,
            group_ids=fixed_group_ids,
            failure_code=final_failure_code,
            bootstrap=final_bootstrap,
        )

    try:
        snapshot = build_final_snapshot(status, failure_code, bootstrap)
        _atomic_json(archive_path, snapshot)
    except RunError as exc:
        failure_code = exc.code
        status = "interrupted"
        snapshot = build_final_snapshot(status, failure_code, None)
        _atomic_json(archive_path, snapshot)
    return snapshot


def _synthetic_dataset() -> dict[str, Any]:
    """Small literal corpus with eligible, excluded, overflow, and rank cases."""
    papers: dict[str, Any] = {}
    for index in range(8):
        evidence = "Synthetic evidence anchor with exact phrase. " + (
            "context words and neutral material. " * 18
        )
        questions = []
        if index == 0:
            questions = [
                {
                    "question_id": "synthetic-q-eligible",
                    "question": "What exact phrase marks the synthetic evidence anchor?",
                    "answers": [{"answer": {"unanswerable": False, "evidence": [evidence]}}],
                },
                {
                    "question_id": "synthetic-q-unanswerable",
                    "question": "Which detail is intentionally unavailable?",
                    "answers": [{"answer": {"unanswerable": True, "evidence": []}}],
                },
            ]
        papers[f"synthetic-paper-{index:02d}"] = {
            "full_text": [
                {"section_name": "Synthetic results", "paragraphs": [evidence]},
                {
                    "section_name": "Neutral context",
                    "paragraphs": [f"Neutral marker {index}. " + ("background. " * 100)],
                },
            ],
            "qas": questions,
        }
    return papers


def _run_synthetic() -> int:
    with tempfile.TemporaryDirectory(prefix="folio-parent-target-synthetic-") as temp:
        started = time.monotonic()
        snapshot = execute_dataset(
            _synthetic_dataset(),
            archive_path=Path(temp) / ARCHIVE_NAME,
            started_utc=_utc_now(),
            started_mono=started,
            deadline_mono=started + WALL_SECONDS,
            expected_questions=2,
            expected_papers=8,
            expected_eligible_questions=1,
            expected_groups=1,
        )
        encoded = json.dumps(snapshot, ensure_ascii=True)
        if "Synthetic evidence anchor" in encoded or "exact phrase" in encoded:
            raise RunError("synthetic_privacy_control_failed")
        if (
            snapshot["status"] != "completed"
            or snapshot["coverage"]["questions_completed_both_arms"] != 2
        ):
            raise RunError("synthetic_execution_control_failed")
        print(
            "synthetic: completed 2 paired questions; denominator, projection, and text isolation passed"
        )
    return 0


def _run_local() -> int:
    _run_synthetic()
    started_mono = time.monotonic()
    started_utc = _utc_now()
    registration = load_registration()
    validate_protocol_registration(registration)
    execution_hashes = _execution_hashes()
    archive_path, lock_sha256 = _take_exclusive_run_lock(
        DEFAULT_MEASUREMENT_ROOT,
        registration_sha256=canonical_registration_sha256(registration),
        execution_hashes=execution_hashes,
    )
    deadline = started_mono + WALL_SECONDS
    try:
        with _hard_deadline(deadline):
            dataset = _load_locked_dataset(SOURCE_CACHE)
            if len(dataset) != EXPECTED_PAPERS:
                raise RunError("paper_count_mismatch")
            snapshot = execute_dataset(
                dataset,
                archive_path=archive_path,
                started_utc=started_utc,
                started_mono=started_mono,
                deadline_mono=deadline,
                expected_questions=EXPECTED_QUESTIONS,
                expected_papers=EXPECTED_PAPERS,
                expected_eligible_questions=EXPECTED_ELIGIBLE_QUESTIONS,
                expected_groups=EXPECTED_GROUPS,
                run_mode="registered_local",
                lock_sha256=lock_sha256,
            )
    except RunError as exc:
        if archive_path.exists():
            with contextlib.suppress(OSError, UnicodeDecodeError, json.JSONDecodeError):
                prior = json.loads(archive_path.read_text(encoding="ascii"))
                if (
                    isinstance(prior, dict)
                    and prior.get("schema") == "parent-target-run-snapshot.v1"
                    and prior.get("one_shot_lock_sha256") == lock_sha256
                    and isinstance(prior.get("rows"), list)
                ):
                    previous_coverage = prior["coverage"]
                    previous_arms = prior["metrics"]["arms"]
                    recovered_costs = {
                        arm_id: previous_arms[arm_id]["costs"]
                        for arm_id in ARM_IDS
                        if previous_arms[arm_id]["costs"] is not None
                    }
                    recovered_queries = {
                        arm_id: previous_arms[arm_id]["total_bm25_query_cpu_ms"]
                        for arm_id in ARM_IDS
                    }
                    recovered_elapsed = {
                        arm_id: previous_arms[arm_id]["total_bm25_query_elapsed_ms"]
                        for arm_id in ARM_IDS
                    }
                    recovered = _safe_snapshot(
                        status="interrupted",
                        rows=prior["rows"],
                        total_questions=EXPECTED_QUESTIONS,
                        exclusion_counts=previous_coverage["mapping_exclusion_counts"],
                        costs=recovered_costs,
                        query_cpu_ms=recovered_queries,
                        query_elapsed_ms=recovered_elapsed,
                        arm_work_elapsed_ms={
                            arm_id: previous_arms[arm_id]["total_arm_work_elapsed_ms"]
                            for arm_id in ARM_IDS
                        },
                        started_utc=started_utc,
                        elapsed_seconds=time.monotonic() - started_mono,
                        fixed_eligible_denominator=previous_coverage["eligible_strict_denominator"],
                        fixed_textual_question_count=previous_coverage[
                            "questions_with_textual_evidence"
                        ],
                        expected_papers=EXPECTED_PAPERS,
                        expected_eligible_questions=EXPECTED_ELIGIBLE_QUESTIONS,
                        expected_groups=EXPECTED_GROUPS,
                        run_mode="registered_local",
                        lock_sha256=lock_sha256,
                        group_ids=previous_coverage["group_ids"],
                        failure_code=exc.code,
                    )
                    _atomic_json(archive_path, recovered)
                    print(
                        f"formal run interrupted: {len(recovered['rows'])} paired questions retained; "
                        "fixed denominator and missing count preserved"
                    )
                    return 2
        snapshot = _safe_snapshot(
            status="failed",
            rows=(),
            total_questions=EXPECTED_QUESTIONS,
            exclusion_counts={},
            costs={},
            query_cpu_ms={},
            query_elapsed_ms={},
            arm_work_elapsed_ms={},
            started_utc=started_utc,
            elapsed_seconds=time.monotonic() - started_mono,
            expected_papers=EXPECTED_PAPERS,
            expected_eligible_questions=EXPECTED_ELIGIBLE_QUESTIONS,
            expected_groups=EXPECTED_GROUPS,
            run_mode="registered_local",
            lock_sha256=lock_sha256,
            failure_code=exc.code,
        )
        _atomic_json(archive_path, snapshot)
        print(f"formal run stopped: {exc.code}; one-shot marker retained")
        return 2
    print(
        f"formal run {snapshot['status']}: "
        f"{snapshot['coverage']['questions_completed_both_arms']} paired questions retained; "
        f"archive is under the isolated measurement root"
    )
    return 0 if snapshot["status"] == "completed" else 2


class _SafeArgumentParser(argparse.ArgumentParser):
    """Reject malformed CLI input without echoing user-supplied values."""

    def error(self, message: str) -> NoReturn:
        del message
        raise RunError("cli_arguments_invalid")


def main(argv: Sequence[str] | None = None) -> int:
    """Run synthetic controls, the authorized one-shot local comparison, or recomputation."""
    parser = _SafeArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--synthetic", action="store_true", help="run the synthetic-only controls")
    mode.add_argument(
        "--run-local", action="store_true", help="consume the one registered local train member"
    )
    parser.add_argument(
        "--recompute", type=Path, help="verify a sanitized snapshot without source access"
    )
    try:
        args = parser.parse_args(argv)
        validate_protocol_registration()
        if args.recompute:
            result = recompute_snapshot(args.recompute)
            print(json.dumps(result, ensure_ascii=True, sort_keys=True))
            return 0
        if args.run_local:
            return _run_local()
        return _run_synthetic()
    except (ProtocolValidationError, RunError, SnapshotValidationError) as exc:
        print(f"stopped: {exc.code}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
