"""Synthetic checks for the public long-evidence evaluation seam."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from eval import long_evidence09
from eval.long_evidence09 import (
    RunParameters,
    _registration_v3,
    _safe_external_root,
    _write_incomplete_result,
    map_locator_span,
    reserve_once,
    verified_dev_selection,
)
from eval.long_evidence09_protocol import (
    EncodedOffsets,
    EvidenceSpan,
    PageText,
    RetrievalWindow,
    choose_confirmation_strategy,
    choose_development_strategy,
    encoder_visible_end_offsets,
    evaluate_span,
    make_windows,
    rank_bundle,
    safe_case_projection,
    select_budgeted_evidence,
    selected_strategy_or_none,
    strategy_arms_for_phase,
)
from eval.long_evidence09_report import _shorten_system_window_ids


def test_windows_keep_full_page_local_text_and_offsets() -> None:
    """Verify windows keep full page local text and offsets on synthetic inputs."""
    page = PageText("P001", 3, "x" * 1_700)
    windows = make_windows([page])

    assert [(window.start, window.end) for window in windows] == [
        (0, 900),
        (680, 1_580),
        (1_360, 1_700),
    ]
    assert all(window.text == page.text[window.start : window.end] for window in windows)
    assert all(window.paper_id == "P001" and window.page == 3 for window in windows)


def test_single_window_primary_hit_is_distinct_from_union_diagnostic() -> None:
    """Verify single window primary hit is distinct from union diagnostic on synthetic inputs."""
    windows = make_windows([PageText("P001", 1, "a" * 1_600)])
    span = EvidenceSpan("P001", 1, 600, 920, "mapped")

    measured = evaluate_span(
        span,
        windows,
        branch_top40=windows,
        strategy_top5=windows[:2],
        delivered=windows[:2],
    )

    assert measured.single_window_hit is False
    assert measured.union_hit is True
    assert measured.failure_stage == "single_window_unreachable"


def test_budget_sends_only_complete_prefix_windows() -> None:
    """Verify budget sends only complete prefix windows on synthetic inputs."""
    windows = [
        RetrievalWindow("P001:1:0", "P001", 1, 0, 900, "甲" * 900),
        RetrievalWindow("P001:1:680", "P001", 1, 680, 1_580, "乙" * 900),
        RetrievalWindow("P002:1:0", "P002", 1, 0, 900, "甲" * 900),
    ]

    selected = select_budgeted_evidence("q", windows, token_limit=1_010)

    assert selected.window_ids == ("P001:1:0",)
    assert selected.truncated_at == "P001:1:680"
    assert selected.estimated_tokens <= 1_010
    assert selected.complete_windows == 1


def test_selection_uses_complete_case_then_span_recall_and_fixed_ties() -> None:
    """Verify selection uses complete case then span recall and fixed ties on synthetic inputs."""
    strategy = choose_development_strategy(
        {
            "bm25": (5, 8, 12, 16),
            "e5_dense": (6, 9, 12, 16),
            "rrf_03_07": (6, 10, 12, 16),
        }
    )

    assert strategy == "rrf_03_07"
    assert (
        choose_development_strategy(
            {"bm25": (6, 10, 12, 16), "e5_dense": (6, 10, 12, 16), "rrf_03_07": (6, 10, 12, 16)}
        )
        == "bm25"
    )


def test_confirmation_freezes_one_challenger_without_reselection() -> None:
    """Verify confirmation freezes one challenger without reselection on synthetic inputs."""
    metrics = {
        "bm25": (8, 14, 12, 18),
        "e5_dense": (7, 12, 12, 18),
        "rrf_03_07": (7, 13, 12, 18),
    }

    assert choose_confirmation_strategy("bm25", metrics) == ("rrf_03_07", True)
    assert choose_confirmation_strategy("e5_dense", metrics) == ("e5_dense", False)


def test_confirmation_arm_binding_excludes_unselected_strategies() -> None:
    """Bind confirmation to BM25 and exactly the preregistered challenger."""
    assert strategy_arms_for_phase("dev") == ("bm25", "rrf_03_07", "e5_dense")
    assert strategy_arms_for_phase("holdout", {"confirmation_strategy": "e5_dense"}) == (
        "bm25",
        "e5_dense",
    )
    with pytest.raises(ValueError, match="frozen development selection"):
        strategy_arms_for_phase("holdout")


def test_failure_stage_is_earliest_observable_stage() -> None:
    """Verify failure stage is earliest observable stage on synthetic inputs."""
    windows = make_windows([PageText("P001", 1, "甲" * 1_600)])
    span = EvidenceSpan("P001", 1, 100, 130, "mapped")

    result = evaluate_span(
        span,
        windows,
        branch_top40=[],
        strategy_top5=windows[1:2],
        delivered=windows[1:2],
    )

    assert result.single_window_hit is False
    assert result.failure_stage == "candidate_not_top40"


def test_dense_span_beyond_the_512_token_view_is_a_separate_diagnostic() -> None:
    """Record E5 input visibility separately from the observed ranking stage."""

    class EncodedFake(EncodedOffsets):
        """Minimal token offset response for deterministic cut-off coverage."""

        def __init__(self) -> None:
            self.offsets: Sequence[tuple[int, int]] = [(0, 0), (9, 20)]

    class TokenizerFake:
        """Minimal tokenizer fake whose last visible source character is eleven."""

        def encode(self, text: str) -> EncodedFake:
            del text
            return EncodedFake()

    windows = make_windows([PageText("P001", 1, "x" * 100)])
    visible_ends = encoder_visible_end_offsets(TokenizerFake(), windows)
    span = EvidenceSpan("P001", 1, 40, 50, "mapped")

    dense = evaluate_span(
        span,
        windows,
        branch_top40=(),
        strategy_top5=(),
        delivered=(),
        method="e5_dense",
        encoder_visible_ends=visible_ends,
    )
    lexical = evaluate_span(
        span,
        windows,
        branch_top40=(),
        strategy_top5=(),
        delivered=(),
        method="bm25",
        encoder_visible_ends=visible_ends,
    )

    assert dense.encoder_span_truncated is True
    assert dense.failure_stage == "candidate_not_top40"
    assert lexical.encoder_span_truncated is False
    assert lexical.failure_stage == "candidate_not_top40"


def test_locator_mapping_preserves_offsets_through_casefold_expansion_and_pdf_hyphen_join() -> None:
    """Verify locator mapping preserves offsets through casefold expansion and pdf hyphen join on synthetic inputs."""
    text = "Straße uses inter- national evidence."

    expanded = map_locator_span("P001", 2, "STRASSE", {("P001", 2): text})
    joined = map_locator_span("P001", 2, "international", {("P001", 2): text})

    assert (expanded.start, expanded.end, expanded.mapping_status) == (0, 6, "mapped")
    start = text.index("inter-")
    end = start + len("inter- national")
    assert (joined.start, joined.end, joined.mapping_status) == (start, end, "mapped")


def test_one_retrieve_call_serves_only_registered_strategy_arms() -> None:
    """Verify one retrieve call serves only registered strategy arms on synthetic inputs."""

    class IndexFake:
        calls = 0

        def retrieve(
            self, query: str, vector: object
        ) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
            del query, vector
            self.calls += 1
            lexical = [("shared", 1.0), ("lexical-only", 0.5)]
            dense = [("shared", 0.8), ("dense-only", 0.7)]
            return lexical, dense

    index = IndexFake()
    ranked = rank_bundle(index, "q", object(), ("bm25", "rrf_03_07"))

    assert index.calls == 1
    assert set(ranked["top5"]) == {"bm25", "rrf_03_07"}
    assert ranked["top40"]["bm25"] == ("shared", "lexical-only")
    assert ranked["branch_union_top40"] == ("shared", "lexical-only", "dense-only")


def test_persisted_rank_coordinates_use_short_paper_codes_only() -> None:
    """Keep page-local top-five coordinates while dropping internal paper IDs."""
    windows = make_windows([PageText("internal-paper-key", 7, "x" * 900)])
    projected = _shorten_system_window_ids(
        {
            "bm25": {
                "ranked_top5": [windows[0].window_id],
                "delivered_window_ids": [windows[0].window_id],
                "budget_truncated_at": windows[0].window_id,
            }
        },
        {window.window_id: window for window in windows},
        {"internal-paper-key": "P001"},
    )

    assert projected["bm25"]["ranked_top5"] == ["P001:7:0"]
    assert projected["bm25"]["delivered_window_ids"] == ["P001:7:0"]
    assert projected["bm25"]["budget_truncated_at"] == "P001:7:0"
    assert "internal-paper-key" not in str(projected)


def test_selection_refuses_zero_or_missing_denominators() -> None:
    """Verify selection refuses zero or missing denominators on synthetic inputs."""
    metrics = {
        "bm25": (0, 0, 0, 0),
        "e5_dense": (0, 0, 0, 0),
        "rrf_03_07": (0, 0, 0, 0),
    }

    with pytest.raises(ValueError, match="positive eligible denominators"):
        choose_development_strategy(metrics)


def test_safe_projection_rejects_unregistered_text_fields() -> None:
    """Verify safe projection rejects unregistered text fields on synthetic inputs."""
    with pytest.raises(ValueError, match="unregistered system result field"):
        safe_case_projection(
            "D001",
            "single_paper",
            "answerable",
            (),
            {"bm25": {"question_zh": "synthetic private text"}},
        )


def test_incomplete_or_zero_denominator_run_cannot_choose_a_strategy() -> None:
    """Verify incomplete or zero denominator run cannot choose a strategy on synthetic inputs."""
    metrics = {
        "bm25": (3, 5, 6, 9),
        "e5_dense": (4, 6, 6, 9),
        "rrf_03_07": (5, 7, 6, 9),
    }

    assert selected_strategy_or_none("incomplete", 1, metrics) is None
    assert selected_strategy_or_none("complete", 0, dict.fromkeys(metrics, (0, 0, 0, 0))) is None


def test_one_shot_marker_rejects_a_second_consumer(tmp_path: Path) -> None:
    """Verify one shot marker rejects a second consumer on synthetic inputs."""
    marker = tmp_path / "dev-consumed.json"
    reserve_once(marker, "synthetic-registration", "dev")

    with pytest.raises(FileExistsError):
        reserve_once(marker, "synthetic-registration", "dev")


def test_timeout_and_failure_results_cover_both_registered_splits(tmp_path: Path) -> None:
    """Keep both one-shot phases in missing-unknown state after interruption."""
    for split, reason in (
        ("dev", "hard_budget_timeout"),
        ("holdout", "execution_failure_state_unknown"),
    ):
        output = tmp_path / f"{split}.json"
        marker = tmp_path / f"{split}-consumed.json"
        registration = {
            "registration_id": "synthetic-registration",
            "run_limits": {
                "development_unique_cases": 24,
                "confirmation_unique_cases": 24,
            },
        }
        params = RunParameters(
            split=split,
            data_dir=tmp_path,
            library_dir=tmp_path,
            model_dir=tmp_path,
            output_path=output,
            run_root=tmp_path,
            registration=registration,
            lock_results={},
            frozen_dev_selection=None,
            registration_sha256="synthetic-pin",
            started_wall=0.0,
            started_cpu=0.0,
            safe_completed_cases=[],
        )
        reserve_once(marker, "synthetic-registration", split)
        incomplete = _write_incomplete_result(params, reason)

        assert incomplete["run"]["status"] == "incomplete"
        assert incomplete["run"]["stop_reason"] == reason
        assert incomplete["input"]["missing_unknown"] == 24
        assert incomplete["selection"]["status"] == "not_selected"
        with pytest.raises(FileExistsError):
            reserve_once(marker, "synthetic-registration", split)


def test_mid_run_incomplete_keeps_only_completed_safe_projections(tmp_path: Path) -> None:
    """Preserve finished cases while marking unfinished trials unknown and one-shot."""
    for split, code in (("dev", "D001"), ("holdout", "H001")):
        output = tmp_path / f"partial-{split}.json"
        marker = tmp_path / f"partial-{split}-consumed.json"
        registration = {
            "registration_id": "synthetic-registration",
            "run_limits": {
                "development_unique_cases": 24,
                "confirmation_unique_cases": 24,
            },
        }
        completed = safe_case_projection(code, "abstain", "abstain", (), {})
        params = RunParameters(
            split=split,
            data_dir=tmp_path,
            library_dir=tmp_path,
            model_dir=tmp_path,
            output_path=output,
            run_root=tmp_path,
            registration=registration,
            lock_results={},
            frozen_dev_selection=None,
            registration_sha256="synthetic-pin",
            started_wall=0.0,
            started_cpu=0.0,
            safe_completed_cases=[completed],
        )
        reserve_once(marker, "synthetic-registration", split)
        incomplete = _write_incomplete_result(params, "hard_budget_timeout")

        assert incomplete["run"]["status"] == "incomplete"
        assert incomplete["input"]["completed_trials"] == 1
        assert incomplete["input"]["missing_unknown"] == 23
        assert incomplete["cases"] == [completed]
        assert set(incomplete["cases"][0]) == {
            "case_code",
            "case_type",
            "answerability",
            "evidence_spans",
            "systems",
            "paper_locator",
            "unknown_judgment",
            "run_status",
        }
        assert "_case_id_internal" not in incomplete["cases"][0]
        assert "_disputed_internal" not in incomplete["cases"][0]
        assert incomplete["selection"]["status"] == "not_selected"
        with pytest.raises(FileExistsError):
            reserve_once(marker, "synthetic-registration", split)


def test_v3_registration_inherits_v2_protocol_and_updates_only_runner_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Carry v2 choices forward while repinning only the interrupted-run implementation."""
    prior_path = tmp_path / "synthetic-v2.json"
    output = tmp_path / "synthetic-v3.json"
    prior = {
        "registration_id": "synthetic-v2",
        "schema_version": 2,
        "scope": {"development_runs": 1, "confirmation_runs": 1},
        "strategies": {"rrf_03_07": {"rrf_k": 60}},
        "evidence_budget": {"per_query_estimated_token_limit": 5000},
        "metrics": {"primary": "full span"},
        "resource_budget": {"max_wall_seconds": 900},
        "selection": {"development_only": True},
        "run_limits": {"development_unique_cases": 24, "evidence_budget_estimated_tokens": 5000},
        "paths": {
            "external_root_relative_to_home": ".local/share/folio/evals/long-evidence09-v2",
            "development_output_relative": "09-dev-result.v2.json",
            "development_consumed_marker_relative": "09-dev-consumed.v2.json",
            "development_selection_lock_relative": "09-dev-selection.v2.lock.json",
            "confirmation_input_relative": "09-confirmation-input/evidence-v4",
            "confirmation_output_relative": "09-confirmation-result.v2.json",
            "confirmation_consumed_marker_relative": "09-confirmation-consumed.v2.json",
        },
        "assets": {
            "runner_versions": {"evidence_runner_sha256": "old-runner"},
            "e5_model_sha256": "unchanged-model",
        },
        "locks": {"dev_jsonl_sha256": "unchanged-dev"},
    }
    prior_path.write_text(json.dumps(prior), encoding="utf-8")
    monkeypatch.setattr(long_evidence09, "V2_REGISTRATION_PATH", prior_path)
    monkeypatch.setattr(
        long_evidence09,
        "V2_REGISTRATION_SHA256",
        hashlib.sha256(prior_path.read_bytes()).hexdigest(),
    )

    generated = _registration_v3(output)
    v3 = json.loads(output.read_text(encoding="utf-8"))

    assert (
        generated["supersedes_registration_sha256"]
        == hashlib.sha256(prior_path.read_bytes()).hexdigest()
    )
    assert v3["scope"] == prior["scope"]
    assert v3["strategies"] == prior["strategies"]
    assert v3["run_limits"] == prior["run_limits"]
    assert v3["locks"] == prior["locks"]
    assert v3["assets"]["e5_model_sha256"] == prior["assets"]["e5_model_sha256"]
    assert v3["assets"]["runner_versions"]["evidence_runner_sha256"] != "old-runner"
    assert (
        v3["paths"]["external_root_relative_to_home"]
        == prior["paths"]["external_root_relative_to_home"]
    )
    assert v3["paths"]["development_output_relative"] == "09-dev-result.v3.json"


def test_registered_run_root_is_single_and_external(tmp_path: Path) -> None:
    """Allow only the one supplied external root for both registered phases."""

    expected = tmp_path / "run-root"

    assert _safe_external_root(expected, expected_root=expected) == expected.resolve()
    with pytest.raises(ValueError, match="single registered external phase directory"):
        _safe_external_root(tmp_path / "other", expected_root=expected)


def test_confirmation_selection_lock_checks_dev_fingerprint_without_reading_result_json(
    tmp_path: Path,
) -> None:
    """Verify confirmation selection lock checks dev fingerprint without reading result json on synthetic inputs."""
    root = tmp_path / "external"
    root.mkdir()
    dev_result = root / "dev.json"
    metrics = {
        "bm25": {
            "complete_cases": 1,
            "complete_spans": 1,
            "eligible_cases": 1,
            "eligible_spans": 1,
        },
        "e5_dense": {
            "complete_cases": 0,
            "complete_spans": 0,
            "eligible_cases": 1,
            "eligible_spans": 1,
        },
        "rrf_03_07": {
            "complete_cases": 1,
            "complete_spans": 1,
            "eligible_cases": 1,
            "eligible_spans": 1,
        },
    }
    rows = []
    system_fields = {
        "span_hits": [True],
        "union_hits": [True],
        "branch_union_hits": [True],
        "span_failure_stages": [None],
        "ranked_top5": ["P001:1:0"],
        "delivered_window_ids": ["P001:1:0"],
        "budget_tokens": 100,
        "budget_truncated": False,
        "budget_truncated_at": None,
        "encoder_span_truncated_count": 0,
    }
    systems = {
        "bm25": {**system_fields, "complete": True},
        "e5_dense": {**system_fields, "complete": False, "span_hits": [False]},
        "rrf_03_07": {**system_fields, "complete": True},
    }
    abstain_system = {
        "ranked_top5": [],
        "delivered_window_ids": [],
        "retrieved_window_count": 0,
        "retrieval_nonempty_diagnostic_only": False,
        "relevance_judgment": "not_scored",
        "budget_tokens": 1,
        "budget_truncated": False,
        "budget_truncated_at": None,
    }
    rows.append(
        safe_case_projection(
            "D001",
            "single_paper",
            "answerable",
            (EvidenceSpan("P001", 1, 4, 12),),
            systems,
        )
    )
    unknown_systems = {
        method: {
            **system_fields,
            "complete": False,
            "span_hits": [False],
            "union_hits": [False],
            "branch_union_hits": [False],
            "span_failure_stages": ["locator_unresolved"],
        }
        for method in metrics
    }
    rows.append(
        safe_case_projection(
            "D002",
            "single_paper",
            "answerable",
            (EvidenceSpan("P001", 1, 0, 0, "unresolved"),),
            unknown_systems,
            unknown_judgment=True,
        )
    )
    rows.extend(
        safe_case_projection(
            f"D{idx:03d}", "abstain", "abstain", (), dict.fromkeys(metrics, abstain_system)
        )
        for idx in range(3, 25)
    )
    result = {
        "registration_sha256": "registration-pin",
        "run": {"split": "dev", "status": "complete"},
        "input": {
            "missing_unknown": 0,
            "unique_cases": 24,
            "completed_trials": 24,
            "answerability_counts": {"abstain": 22, "answerable": 2},
            "unknown_judgment": 1,
        },
        "aggregate": {"full_corpus": {"systems": metrics}},
        "selection": {
            "status": "selected",
            "development_winner": "bm25",
            "confirmation_strategy": "rrf_03_07",
            "confirmation_is_challenger_diagnostic": True,
        },
        "cases": rows,
    }
    dev_result.write_text(json.dumps(result), encoding="utf-8")
    digest = hashlib.sha256(dev_result.read_bytes()).hexdigest()
    registration = {
        "run_limits": {"development_unique_cases": 24},
        "paths": {
            "development_output_relative": "dev.json",
            "development_selection_lock_relative": "dev-selection.json",
        },
    }
    lock = {
        "registration_sha256": "registration-pin",
        "dev_result_sha256": digest,
        "status": "selected",
        "run_status": "complete",
        "missing_unknown": 0,
        "eligible_cases": 1,
        "eligible_spans": 1,
        "selection_metrics": metrics,
        "development_winner": "bm25",
        "confirmation_strategy": "rrf_03_07",
        "confirmation_is_challenger_diagnostic": True,
    }
    (root / "dev-selection.json").write_text(json.dumps(lock), encoding="utf-8")

    assert (
        verified_dev_selection(root, registration, "registration-pin")["confirmation_strategy"]
        == "rrf_03_07"
    )


def test_confirmation_selection_lock_rejects_empty_safe_dev_rows(tmp_path: Path) -> None:
    """A matching file hash cannot make an empty synthetic projection eligible."""

    root = tmp_path / "external"
    root.mkdir()
    dev_result = root / "dev.json"
    dev_result.write_text(
        json.dumps(
            {
                "registration_sha256": "pin",
                "run": {"split": "dev", "status": "complete"},
                "input": {"missing_unknown": 0},
                "cases": [],
            }
        ),
        encoding="utf-8",
    )
    lock = {
        "registration_sha256": "pin",
        "dev_result_sha256": hashlib.sha256(dev_result.read_bytes()).hexdigest(),
    }
    (root / "lock.json").write_text(json.dumps(lock), encoding="utf-8")
    registration = {
        "run_limits": {"development_unique_cases": 24},
        "paths": {
            "development_output_relative": "dev.json",
            "development_selection_lock_relative": "lock.json",
        },
    }

    with pytest.raises(ValueError, match="full registered case count"):
        verified_dev_selection(root, registration, "pin")


def test_safe_case_projection_contains_only_registered_fields() -> None:
    """Verify safe case projection contains only registered fields on synthetic inputs."""
    projected = safe_case_projection(
        "D001",
        "single_paper",
        "answerable",
        (EvidenceSpan("P001", 1, 4, 12),),
        {"bm25": {"complete": True, "budget_tokens": 41}},
    )

    encoded = json.dumps(projected, sort_keys=True)
    assert set(projected) == {
        "case_code",
        "case_type",
        "answerability",
        "evidence_spans",
        "systems",
        "paper_locator",
        "unknown_judgment",
        "run_status",
    }
    assert "locator_quote" not in encoded and "question_zh" not in encoded


def test_module_import_does_not_change_process_thread_environment() -> None:
    """Verify module import does not change process thread environment on synthetic inputs."""
    env = os.environ.copy()
    env["OPENBLAS_NUM_THREADS"] = "13"
    env["MKL_NUM_THREADS"] = "13"
    command = (
        "import os; import eval.long_evidence09; "
        "print(os.environ['OPENBLAS_NUM_THREADS'] + ':' + os.environ['MKL_NUM_THREADS'])"
    )
    run = subprocess.run(
        [sys.executable, "-B", "-c", command],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert run.stdout.strip() == "13:13"
