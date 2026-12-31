"""Synthetic-only tests for the one-shot parent-target runner and projection."""

from __future__ import annotations

import json
from pathlib import Path

import eval.parent_target_run as parent_run
import eval.parent_target_snapshot_schema as snapshot_schema
import pytest
from eval.parent_target_run import (
    _run_synthetic,
    _take_exclusive_run_lock,
    _utc_now,
    execute_dataset,
    load_snapshot,
    recompute_snapshot,
)


def _execute(tmp_path: Path, *, stop_after: int | None = None) -> dict[str, object]:
    started = parent_run.time.monotonic()
    return execute_dataset(
        parent_run._synthetic_dataset(),
        archive_path=tmp_path / "snapshot.json",
        started_utc=_utc_now(),
        started_mono=started,
        deadline_mono=started + 300,
        expected_questions=2,
        expected_papers=8,
        expected_eligible_questions=1,
        expected_groups=1,
        stop_after_completed_pairs=stop_after,
    )


def test_synthetic_entrypoint_runs_without_emitting_source_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The command-line synthetic path stays local and emits aggregate-only text."""
    assert _run_synthetic() == 0
    output = capsys.readouterr().out
    assert "completed 2 paired questions" in output
    assert "Synthetic evidence anchor" not in output
    assert "exact phrase" not in output


def test_denominators_exclusions_pairing_and_recompute(tmp_path: Path) -> None:
    """Both arms use the same pre-retrieval denominator and archive recomputes."""
    snapshot = _execute(tmp_path)

    assert snapshot["status"] == "completed"
    assert snapshot["coverage"]["all_questions_expected"] == 2
    assert snapshot["coverage"]["questions_completed_both_arms"] == 2
    assert snapshot["coverage"]["eligible_strict_denominator"] == 1
    assert snapshot["coverage"]["mapping_exclusion_counts"] == {"unanswerable_only": 1}
    assert snapshot["metrics"]["arms"]["parent_1000"]["strict_denominator"] == 1
    assert snapshot["metrics"]["arms"]["parent_1800"]["strict_denominator"] == 1
    assert snapshot["metrics"]["cluster_bootstrap"]["valid_replicates"] == 10_000
    assert snapshot["rows"][0]["paired_cause"] in {
        "rank_improved_1800",
        "rank_worsened_1800",
        "window_only_delta",
        "no_observed_pair_delta",
        "top50_reachability_delta",
        "partial_top50_delta",
        "not_reachable_both_arms",
    }

    encoded = (tmp_path / "snapshot.json").read_text(encoding="ascii")
    assert "Synthetic evidence anchor" not in encoded
    assert "exact phrase" not in encoded
    assert "question_id" not in encoded
    loaded = load_snapshot(tmp_path / "snapshot.json")
    recomputed = recompute_snapshot(tmp_path / "snapshot.json")
    assert loaded["coverage"]["eligible_strict_denominator"] == 1
    assert recomputed["eligible_denominator"] == 1
    assert recomputed["arms"]["parent_1000"]["denominator"] == 1


def test_recompute_command_reads_only_sanitized_snapshot(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The offline CLI recomputes a synthetic archive without opening source data."""
    _execute(tmp_path)
    assert parent_run.main(["--recompute", str(tmp_path / "snapshot.json")]) == 0
    output = capsys.readouterr().out
    assert '"eligible_denominator": 1' in output
    assert "question_id" not in output


def test_interrupt_retains_completed_pairs_and_marks_fixed_missing_total(tmp_path: Path) -> None:
    """A stopped run keeps a completed pair and the full fixed denominator."""
    snapshot = _execute(tmp_path, stop_after=1)

    assert snapshot["status"] == "interrupted"
    assert snapshot["failure_code"] == "synthetic_interruption"
    assert snapshot["coverage"]["questions_completed_both_arms"] == 1
    assert snapshot["coverage"]["questions_missing"] == 1
    rows = (tmp_path / "rows.jsonl").read_text(encoding="ascii").splitlines()
    assert len(rows) == 1
    assert json.loads(rows[0])["eligible"] is True


@pytest.mark.parametrize(
    ("normal_arm_seconds", "partial_arm_seconds", "expected"),
    [
        pytest.param((0.0, 0.0), 0.0100004999999, (10.0005, 0.010001), id="round_up_boundary"),
        pytest.param((0.0, 0.0), 0.0100015000001, (10.0015, 0.010001), id="round_down_boundary"),
        pytest.param((0.002, 0.003), 0.005, (7.0, 0.007), id="normal_and_partial_separation"),
    ],
)
def test_mid_arm_interrupt_retains_completed_row_and_partial_arm_wall(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    normal_arm_seconds: tuple[float, float],
    partial_arm_seconds: float,
    expected: tuple[float, float],
) -> None:
    """A stop inside one arm preserves prior pairs and accounts for partial call time."""
    work_ms, end_seconds = expected
    actual_run_arm = parent_run._run_arm
    now = 0.0
    calls = 0

    def interrupt_mid_arm(case: object, arm: object) -> dict[str, object]:
        nonlocal calls, now
        calls += 1
        if calls == 3:
            now += partial_arm_seconds
            raise parent_run.RunError("wall_clock_deadline_exceeded")
        result = actual_run_arm(case, arm)
        now += normal_arm_seconds[calls - 1]
        return result

    monkeypatch.setattr(parent_run.time, "perf_counter", lambda: now)
    monkeypatch.setattr(parent_run, "_run_arm", interrupt_mid_arm)
    snapshot = _execute(tmp_path)

    assert snapshot["status"] == "interrupted"
    assert snapshot["coverage"]["questions_completed_both_arms"] == 1
    assert snapshot["coverage"]["questions_missing"] == 1
    assert len((tmp_path / "rows.jsonl").read_text(encoding="ascii").splitlines()) == 1
    costs = snapshot["metrics"]["arms"]
    completed_work = {
        arm_id: snapshot["rows"][0]["arms"][arm_id]["arm_work_elapsed_ms"]
        for arm_id in ("parent_1000", "parent_1800")
    }
    assert completed_work["parent_1000"] == round(normal_arm_seconds[0] * 1000.0, 6)
    assert completed_work["parent_1800"] == round(normal_arm_seconds[1] * 1000.0, 6)
    assert costs["parent_1000"]["total_arm_work_elapsed_ms"] == work_ms
    assert costs["parent_1000"]["total_arm_work_elapsed_ms"] > completed_work["parent_1000"]
    assert costs["parent_1800"]["total_arm_work_elapsed_ms"] == completed_work["parent_1800"]
    assert costs["parent_1000"]["costs"]["end_to_end_elapsed_seconds"] == end_seconds
    load_snapshot(tmp_path / "snapshot.json")


def test_exclusive_marker_is_not_reusable_after_a_run_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one-shot lock blocks a second formal attempt in the same partition."""
    root = tmp_path / "partition"
    monkeypatch.setattr(parent_run, "DEFAULT_MEASUREMENT_ROOT", root)
    lock_path, lock_hash = _take_exclusive_run_lock(
        root,
        registration_sha256=parent_run.canonical_registration_sha256(
            parent_run.load_registration()
        ),
        execution_hashes=parent_run._execution_hashes(),
    )
    assert lock_path == root / "snapshot.json"
    assert len(lock_hash) == 64
    with pytest.raises(parent_run.RunError, match="measurement_root_already_exists"):
        _take_exclusive_run_lock(
            root,
            registration_sha256=parent_run.canonical_registration_sha256(
                parent_run.load_registration()
            ),
            execution_hashes=parent_run._execution_hashes(),
        )


def test_lock_refuses_existing_partition_without_changing_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing measurement directory is rejected without chmod or overwrite."""
    root = tmp_path / "existing"
    root.mkdir(mode=0o755)
    sentinel = root / "keep.txt"
    sentinel.write_text("synthetic marker", encoding="ascii")
    monkeypatch.setattr(parent_run, "DEFAULT_MEASUREMENT_ROOT", root)

    with pytest.raises(parent_run.RunError, match="measurement_root_already_exists"):
        _take_exclusive_run_lock(
            root,
            registration_sha256=parent_run.canonical_registration_sha256(
                parent_run.load_registration()
            ),
            execution_hashes=parent_run._execution_hashes(),
        )
    assert sentinel.read_text(encoding="ascii") == "synthetic marker"


def test_rank_and_stop_window_cause_examples_are_stable() -> None:
    """Paired attribution separates rank movement from window-only movement."""
    common = {"top50_complete": True, "top50_partial": False}
    improved = parent_run._pair_cause(
        {**common, "top50_complete_rank": 19, "strict_complete": False},
        {**common, "top50_complete_rank": 2, "strict_complete": True},
    )
    window_only = parent_run._pair_cause(
        {**common, "top50_complete_rank": 2, "strict_complete": False},
        {**common, "top50_complete_rank": 2, "strict_complete": True},
    )
    assert improved == "rank_improved_1800"
    assert window_only == "window_only_delta"


def test_prefix_rank_uses_monotonic_search_and_returns_earliest_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 50-candidate prefix reaches at rank 18 without repeated range resolution."""
    target = parent_run.CharRange("synthetic-doc", 170, 180)
    hits = [type("SyntheticHit", (), {"rank": rank})() for rank in range(1, 51)]
    ranges = [() for _ in range(17)] + [(target,)] + [() for _ in range(32)]
    actual_coverage = parent_run.classify_context_coverage
    coverage_calls = 0

    def counted_coverage(*args: object, **kwargs: object) -> object:
        nonlocal coverage_calls
        coverage_calls += 1
        return actual_coverage(*args, **kwargs)

    monkeypatch.setattr(parent_run, "classify_context_coverage", counted_coverage)
    assert parent_run._covering_prefix_rank(((target,),), hits, ranges) == 18
    assert coverage_calls <= 8
    coverage_calls = 0
    assert (
        parent_run._covering_prefix_rank(((parent_run.CharRange("other", 2, 8),),), hits, ranges)
        is None
    )
    assert coverage_calls == 1


def test_first_item_overflow_is_native_only_and_stays_strict_failure(tmp_path: Path) -> None:
    """CJK token overflow is reported separately from native fallback success."""
    papers = {}
    for index in range(8):
        paragraphs = ["neutral synthetic context."]
        questions = []
        if index == 0:
            evidence = "Exact evidence marker."
            paragraphs = ["界" * 1500, evidence]
            questions = [
                {
                    "question_id": "synthetic-overflow-q",
                    "question": "What is the exact evidence marker?",
                    "answers": [{"answer": {"unanswerable": False, "evidence": [evidence]}}],
                }
            ]
        papers[f"overflow-paper-{index}"] = {
            "full_text": [{"section_name": "Synthetic", "paragraphs": paragraphs}],
            "qas": questions,
        }
    started = parent_run.time.monotonic()
    snapshot = execute_dataset(
        papers,
        archive_path=tmp_path / "overflow.json",
        started_utc=_utc_now(),
        started_mono=started,
        deadline_mono=started + 300,
        expected_questions=1,
        expected_papers=8,
        expected_eligible_questions=1,
        expected_groups=1,
    )

    row = snapshot["rows"][0]
    overflow_arm = row["arms"]["parent_1800"]
    assert overflow_arm["top50_complete"] is True
    assert overflow_arm["overflow_first"] is True
    assert overflow_arm["native_complete"] is True
    assert overflow_arm["strict_complete"] is False
    assert overflow_arm["cause"] == "native_overflow_only"
    assert overflow_arm["extra_estimated_tokens"] > 0


def test_duplicate_question_ids_fail_before_any_pair_is_written(tmp_path: Path) -> None:
    """A duplicate opaque ID blocks scoring before the first paired row."""
    papers = parent_run._synthetic_dataset()
    questions = papers["synthetic-paper-00"]["qas"]
    questions[1]["question_id"] = questions[0]["question_id"]
    started = parent_run.time.monotonic()
    snapshot = execute_dataset(
        papers,
        archive_path=tmp_path / "invalid.json",
        started_utc=_utc_now(),
        started_mono=started,
        deadline_mono=started + 300,
        expected_questions=2,
        expected_papers=8,
        expected_eligible_questions=1,
        expected_groups=1,
    )

    assert snapshot["status"] == "failed"
    assert snapshot["failure_code"] == "question_id_invalid_or_duplicate"
    assert snapshot["rows"] == []
    assert not (tmp_path / "rows.jsonl").exists()


def test_cpu_cost_ignores_bm25_returned_wall_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registered query cost uses process CPU even when search wall time is skewed."""
    real_search = parent_run.BM25Index.search
    call_count = 0

    def skewed_search(self: object, query: str, *, top_n: int) -> tuple[list[object], float]:
        nonlocal call_count
        hits, _elapsed = real_search(self, query, top_n=top_n)
        call_count += 1
        return hits, 1_000_000_000.0 if call_count % 2 else 0.0

    monkeypatch.setattr(parent_run.BM25Index, "search", skewed_search)
    snapshot = _execute(tmp_path)
    row = next(item for item in snapshot["rows"] if item["eligible"])
    arm_1000 = row["arms"]["parent_1000"]
    arm_1800 = row["arms"]["parent_1800"]
    ratio = snapshot["metrics"]["cost_checks"]["bm25_query_cpu_ms_ratio_1800_vs_1000"]

    assert arm_1000["query_elapsed_ms"] == 1_000_000_000.0
    assert arm_1800["query_elapsed_ms"] == 0.0
    assert arm_1000["query_cpu_ms"] > 0
    assert arm_1800["query_cpu_ms"] > 0
    total_cpu_1000 = snapshot["metrics"]["arms"]["parent_1000"]["total_bm25_query_cpu_ms"]
    total_cpu_1800 = snapshot["metrics"]["arms"]["parent_1800"]["total_bm25_query_cpu_ms"]
    assert ratio == round(total_cpu_1800 / total_cpu_1000, 12)
    load_snapshot(tmp_path / "snapshot.json")
    for arm_id in ("parent_1000", "parent_1800"):
        costs = snapshot["metrics"]["arms"][arm_id]["costs"]
        arm_seconds = (
            costs["arm_setup_elapsed_ms"]
            + snapshot["metrics"]["arms"][arm_id]["total_arm_work_elapsed_ms"]
        ) / 1000
        assert costs["end_to_end_elapsed_seconds"] == round(arm_seconds, 6)
        assert costs["end_to_end_elapsed_seconds"] < snapshot["elapsed_seconds"]


def test_snapshot_projection_rejects_forbidden_field_names(tmp_path: Path) -> None:
    """The read-only verifier rejects projections containing forbidden raw fields."""
    path = tmp_path / "raw.json"
    path.write_text(
        json.dumps(
            {
                "schema": "parent-target-run-snapshot.v1",
                "rows": [{"question_text": "synthetic raw content"}],
            }
        ),
        encoding="ascii",
    )

    with pytest.raises(parent_run.SnapshotValidationError, match="snapshot_top_fields_invalid"):
        load_snapshot(path)


def test_recompute_rejects_same_count_pair_tamper_and_changed_attribution(
    tmp_path: Path,
) -> None:
    """A win/tie swap and a changed per-question cause fail independent recomputation."""
    snapshot = _execute(tmp_path)
    path = tmp_path / "snapshot.json"
    snapshot["metrics"]["paired"]["wins_1800"] += 1
    snapshot["metrics"]["paired"]["ties"] -= 1
    path.write_text(json.dumps(snapshot), encoding="ascii")
    with pytest.raises(parent_run.SnapshotValidationError, match="snapshot_pair_counts_mismatch"):
        load_snapshot(path)

    snapshot = _execute(tmp_path / "cause")
    path = tmp_path / "cause" / "snapshot.json"
    row = next(item for item in snapshot["rows"] if item["eligible"])
    replacement = next(
        cause for cause in snapshot_schema.PAIR_CAUSES if cause != row["paired_cause"]
    )
    row["paired_cause"] = replacement
    (path.with_name("rows.jsonl")).write_text(
        "".join(
            json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n"
            for item in snapshot["rows"]
        ),
        encoding="ascii",
    )
    path.write_text(json.dumps(snapshot), encoding="ascii")
    with pytest.raises(parent_run.SnapshotValidationError, match="snapshot_pair_cause_mismatch"):
        load_snapshot(path)


def test_cli_invalid_parameter_does_not_echo_its_value(capsys: pytest.CaptureFixture[str]) -> None:
    """Rejected output-directory arguments never disclose a caller-supplied path."""
    assert parent_run.main(["--run-local", "--measurement-root", "synthetic-secret-path"]) == 2
    output = capsys.readouterr().out
    assert "synthetic-secret-path" not in output
    assert "cli_arguments_invalid" in output
