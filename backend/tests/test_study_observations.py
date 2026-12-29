"""待挂载实验的来源绑定和计数白名单。"""

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from scripts import study_history as history
from scripts import study_observations as observations
from scripts.study_evidence import (
    _FEEDBACK133_CHECKPOINTS,
    EXPERIMENTS,
    OBSERVATIONS,
    _catalog165,
    _feedback133,
    _focus162,
    _memory57,
    _parse,
    _sandbox92,
    _steer106,
)


def _feedback_report() -> dict:
    return {
        "revision": "99c1abf",
        "protocol": "procedure_lifecycle.1",
        "source": "local_http_sse_synthetic_model_sqlite",
        "inputs": "two_sessions_same_synthetic_pdf",
        "grade": "observed_mechanism_only",
        "sessions": 2,
        "comparisons": "sequential_not_randomized",
        "assay": {
            name: {
                "requests": 4,
                "advice_hits": hits,
                "memory_excluded": excluded,
                "feedback_receipt": receipt,
            }
            for name, _, _, hits, excluded, receipt in _FEEDBACK133_CHECKPOINTS
        },
        "ledger": {"feedback_remaining": 0, "decisions_remaining": 0},
        "submission_before_optin": 409,
    }


def _feedback_hashes() -> dict[str, str]:
    experiment = OBSERVATIONS["feedback133-99c1abf"]
    return {
        f"eval/runs/{experiment.batch}/{name}": "f" * 64
        for name in experiment.files
    }


def _advice_report() -> tuple[dict, dict, dict, dict, dict]:
    fields = {f"field_{index}": True for index in range(5)}
    summary = {
        "revision": "9ab9e42",
        "protocol": "suggestion_exploratory.1",
        "status": "partial_unpublished",
        "stop": "http_503",
        "planned": 4,
        "sent": 3,
        "completed": 2,
        "missing": 2,
        "unattempted": ["S2-A"],
        "hashes": dict.fromkeys(("S1-A.json", "S1-B.json", "S2-B.json"), "f" * 64),
        "matched_response_input_tokens": [258, 283],
        "matched_response_output_tokens_provider_reported": [584, 638],
        "max_output_tokens_requested": 600,
        "wins_A": 0,
        "wins_B": 0,
        "ties": 1,
        "unresolved": 1,
        "possible_A_wins": [0, 1],
        "possible_B_wins": [0, 1],
        "pairs": [{"pair": "tie", "fields": 5}, {"pair": "unresolved"}],
    }
    a, b = (
        {
            "request_id": f"S1-{arm}",
            "status": 200,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
            "judgement": {"result": "correct", "field_pass": fields.copy()},
        }
        for arm, input_tokens, output_tokens in (("A", 258, 584), ("B", 283, 638))
    )
    stopped = {
        "request_id": "S2-B",
        "status": 503,
        "usage": {"input_tokens": None, "output_tokens": None, "total_tokens": None},
        "judgement": {"result": "unscorable", "field_pass": {}},
    }
    hashes = {f"advice134-9ab9e42/{name}": "f" * 64 for name in ("summary.json", "S1-A.json", "S1-B.json", "S2-B.json")}
    return summary, a, b, stopped, hashes


def _runtime_batch(group: str, arms: tuple[str, ...], *, status: str = "passed") -> dict:
    observations = []
    reviewed = []
    for arm in arms:
        for index in range(4):
            case = f"synthetic-{index}"
            observations.append(
                {
                    "case_key": case,
                    "arm": arm,
                    "attempt_state": "projected",
                    "projection": {
                        "case_key": case,
                        "arm": arm,
                        "group_key": group,
                        "usage": {"input_chars": 10 + index},
                    },
                }
            )
            reviewed.append(
                {
                    "case_key": case,
                    "arm": arm,
                    "review": {
                        "case_key": case,
                        "arm": arm,
                        "group_key": group,
                        "status": status,
                        "mechanism_conformant": True,
                        "negative_control": False,
                    },
                }
            )
    return {"group_key": group, "observations": observations, "reviewed_observations": reviewed}


def test_catalog_append(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """临时登记一份合成报告，缺件、跨组、文本冒充计数均须拒绝。"""
    key = "tools95-fbb5b85-b3d77cc"
    exp = OBSERVATIONS[key]
    old = history.snapshot()
    old.pop(key, None)
    monkeypatch.setattr(history, "snapshot", old.copy)
    monkeypatch.setattr(history, "ROOT", tmp_path)
    monkeypatch.setitem(history.EXPERIMENTS, key, exp)
    paths = [tmp_path / "eval/runs" / exp.batch / name for name in exp.files]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="missing"):
        history.append_snapshot()

    batches = [
        _runtime_batch("18.tools", ("fixed5", "minimal")),
        _runtime_batch("18.tools", ("fixed5", "minimal"), status="failed"),
    ]
    for path, batch in zip(paths, batches, strict=True):
        path.write_text(json.dumps(batch))
    updated = json.loads(history.append_snapshot())
    proof = updated.pop(key)
    assert updated == old
    view = history.display(key, proof)
    assert [row["value"] for row in view["readings"]] == [
        "通过 4 · 失败 0 · 缺失 0 / 4",
        "通过 4 · 失败 0 · 缺失 0 / 4",
        "通过 0 · 失败 4 · 缺失 0 / 4",
        "通过 0 · 失败 4 · 缺失 0 / 4",
    ]
    assert all("输入字符" in row["note"] for row in view["readings"])
    other = _runtime_batch("18.skill", ("fixed5", "minimal"))
    paths[1].write_text(json.dumps(other))
    with pytest.raises(ValueError, match="binding"):
        history.append_snapshot()
    batches[1]["reviewed_observations"][0]["review"]["mechanism_conformant"] = "true"
    paths[1].write_text(json.dumps(batches[1]))
    with pytest.raises(ValueError, match="binding"):
        history.append_snapshot()


def test_runtime_observation_catalog_is_fixed_to_nine_experiments() -> None:
    """Nine grouped experiments preserve all fifteen admitted batch sources."""
    keys = {
        "tools95-fbb5b85-b3d77cc",
        "skill95-fbb5b85",
        "compression96-c48f7ff-b3d77cc",
        "memory97-c48f7ff-4f98203",
        "steering98-b3d77cc",
        "cursor99-c48f7ff",
        "terminal99-c48f7ff",
        "heartbeat99-c48f7ff-aa7c052",
        "collaboration100-c48f7ff-c7a8527",
    }
    selected = {key: OBSERVATIONS[key] for key in keys}
    assert sum(len(experiment.files) for experiment in selected.values()) == 15
    assert selected["compression96-c48f7ff-b3d77cc"].files[1] == "runtime96-b0f0145/19-compression-02/batch.json"
    assert all("runtime98-21aae93" not in " ".join(experiment.files) for experiment in selected.values())
    assert OBSERVATIONS["memory97-c48f7ff-4f98203"].topic == "memory"
    assert OBSERVATIONS["steering98-b3d77cc"].node == "steering-delivery"
    assert OBSERVATIONS["terminal99-c48f7ff"].node == "terminal-state-write-runtime"


def test_catalog_node_bindings_are_unique() -> None:
    """Candidate nodes do not collide with experiment or static history bindings."""
    experiment_nodes = {experiment.node for experiment in EXPERIMENTS.values()}
    observed_nodes = [experiment.node for experiment in OBSERVATIONS.values()]
    binding_nodes = set(history.BINDINGS)
    assert len(experiment_nodes) == len(EXPERIMENTS)
    assert len(observed_nodes) == len(set(observed_nodes))
    assert experiment_nodes <= binding_nodes
    assert binding_nodes.isdisjoint(observed_nodes)
    assert OBSERVATIONS["runtime98-21aae93"].node == "steering-rollback"
    assert OBSERVATIONS["steering98-b3d77cc"].node == "steering-delivery"


def test_feedback_lifecycle_projection_preserves_mechanism_boundaries() -> None:
    """Render all eight checkpoints without implying independent efficacy evidence."""
    experiment = OBSERVATIONS["feedback133-99c1abf"]
    report = _feedback_report()
    result = experiment.project(report, hashes=_feedback_hashes())
    view = experiment.view(result)
    assert result["requests"] == 32 and result["advice_hits"] == 4
    assert [row["value"] for row in view["readings"]] == ["0/4"] * 4 + ["4/4"] + ["0/4"] * 3
    assert view["series"] == [
        {"label": "请求", "value": 32, "unit": "次"},
        {"label": "建议命中", "value": 4, "unit": "次"},
        {"label": "遗忘后待处理反馈", "value": 0, "unit": "条"},
        {"label": "遗忘后待处理决策", "value": 0, "unit": "条"},
    ]
    assert "顺序" in view["scope"]
    assert view["readings"][2]["label"] == "来源会话 B"
    assert "非独立" in view["scope"]
    assert "无排除标记" in view["readings"][0]["note"]
    assert "记忆排除" in view["readings"][4]["note"]
    assert "回执" in view["readings"][6]["note"]
    assert "409" in view["readings"][0]["note"]
    assert type(result["checkpoints"]["approved_match"]["memory_excluded"]) is int
    assert result["checkpoints"]["approved_match"]["memory_excluded"] == 1


def test_feedback_lifecycle_append_uses_registered_source_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the real registered path through the temporary append flow."""
    key = "feedback133-99c1abf"
    experiment = OBSERVATIONS[key]
    monkeypatch.setattr(history, "snapshot", dict)
    monkeypatch.setattr(history, "ROOT", tmp_path)
    monkeypatch.setattr(history, "EXPERIMENTS", {key: experiment})
    source = tmp_path / "eval" / "runs" / experiment.batch / experiment.files[0]
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps(_feedback_report()))

    proof = json.loads(history.append_snapshot())[key]
    registered = f"eval/runs/{experiment.batch}/{experiment.files[0]}"
    assert list(proof["refs"]) == [registered]
    assert proof["result"]["advice_hits"] == 4

    wrong = experiment._replace(files=("invented.json",))
    monkeypatch.setitem(history.EXPERIMENTS, key, wrong)
    (source.parent.parent / "invented.json").write_text(json.dumps(_feedback_report()))
    with pytest.raises(ValueError, match="binding"):
        history.append_snapshot()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda report: report["assay"]["approved_match"].__setitem__("requests", True),
        lambda report: report["assay"]["approved_match"].pop("feedback_receipt"),
        lambda report: report["assay"]["approved_match"].__setitem__("advice_hits", 5),
        lambda report: report["ledger"].__setitem__("feedback_remaining", False),
        lambda report: report.__setitem__("source", "invented_execution"),
        lambda report: report["assay"]["source_session_a"].__setitem__("advice_hits", 1),
    ],
)
def test_feedback_lifecycle_rejects_malformed_or_unsupported_counts(
    mutate: Callable[[dict], None],
) -> None:
    """Reject bool-as-int, missing fields, out-of-range hits, and unsupported source claims."""
    report = _feedback_report()
    mutate(report)
    with pytest.raises(ValueError, match="binding"):
        _feedback133(report, hashes=_feedback_hashes())


def test_feedback_lifecycle_rejects_an_unregistered_source_path() -> None:
    """Keep the projection bound to its single registered report path."""
    with pytest.raises(ValueError, match="binding"):
        _feedback133(
            _feedback_report(),
            hashes={"eval/runs/folio-20261229/made-up.json": "f" * 64},
        )


def test_advice_partial_pair_retains_counts_usage_and_terminal_missing() -> None:
    """Recompute only the complete first pair and preserve the 503 stop as missing."""
    summary, a, b, stopped, hashes = _advice_report()
    experiment = OBSERVATIONS["advice134-9ab9e42"]
    result = experiment.project(summary, a, b, stopped, hashes=hashes)
    view = experiment.view(result)
    assert result == {
        "fields_no_advice": 5,
        "fields_with_advice": 5,
        "usage": {"no_advice": {"input": 258, "output": 584}, "with_advice": {"input": 283, "output": 638}},
        "output_requested": 600,
        "stop_status": 503,
        "sent": 3,
        "completed": 2,
        "missing": 2,
        "unattempted": 1,
        "unknown_pairs": 1,
        "wins": {"no_advice": 0, "with_advice": 0, "ties": 1, "unresolved": 1},
        "possible_wins": {"no_advice_min": 0, "no_advice_max": 1, "with_advice_min": 0, "with_advice_max": 1},
    }
    assert view["readings"][0]["value"] == "5/5 对 5/5"
    assert "超请求上限 38" in view["readings"][3]["note"]
    assert view["readings"][2]["label"] == "无建议"
    assert view["readings"][3]["label"] == "带建议"
    assert "未发送 1" in view["readings"][4]["note"]
    assert "1 项未评分" in view["readings"][4]["note"]
    assert "S2-A" not in str(view)


def test_advice_summary_output_digests_must_match_the_three_rows() -> None:
    """Cross-check summary-declared digests against the three registered outputs."""
    summary, a, b, stopped, hashes = _advice_report()
    summary["hashes"]["S1-B.json"] = "x" * 64
    with pytest.raises(ValueError, match="binding"):
        OBSERVATIONS["advice134-9ab9e42"].project(summary, a, b, stopped, hashes=hashes)


def test_skill_missing_reviews_are_not_rendered_as_zero_success_rate() -> None:
    """Unjudged skill conditions remain visibly missing instead of looking like failures."""
    experiment = OBSERVATIONS["skill95-fbb5b85"]
    result = experiment.project(
        _runtime_batch("18.skill", ("off", "on"), status="missing_unknown"),
        hashes=dict.fromkeys(experiment.files, "f" * 64),
    )
    values = [row["value"] for row in experiment.view(result)["readings"]]
    assert values == ["通过 0 · 失败 0 · 缺失 4 / 4"] * 2


def test_skill_signals_require_complete_coverage_independently_of_reviews() -> None:
    """仅累计四次均有记录的字段，人工风格评审仍然缺失。"""
    experiment = OBSERVATIONS["skill95-fbb5b85"]
    batch = _runtime_batch("18.skill", ("off", "on"), status="missing_unknown")
    for i, row in enumerate(batch["observations"]):
        row["projection"]["signals"] = {"skill_attached": i % 2 == 0, "scope_delta": 1}
    signals = batch["observations"][0]["projection"]["signals"]
    del signals["skill_attached"]
    hashes = dict.fromkeys(experiment.files, "f" * 64)
    result = experiment.project(batch, hashes=hashes)
    off, on = result["batch_0"].values()
    assert "skill_attached" not in off and off["scope_delta"] == 4
    assert on["missing"] == 4 and on["input_chars"] == 46
    assert [row["value"] for row in experiment.view(result)["readings"][1::2]] == ["缺测", "2/4"]
    signals["skill_attached"] = 1
    with pytest.raises(ValueError, match="binding"):
        experiment.project(batch, hashes=hashes)


def test_compression_adapter_errors_are_unscored_with_unknown_usage() -> None:
    """适配器整臂出错时不显示零分或零消耗。"""
    experiment = OBSERVATIONS["compression96-c48f7ff-b3d77cc"]
    arms = ("rolling", "protected", "clear_only", "raw")
    valid = _runtime_batch("19.compression", arms)
    errors = _runtime_batch("19.compression", arms)
    errors["reviewed_observations"] = []
    for row in errors["observations"]:
        row.update(attempt_state="adapter_error", projection=None)
    result = experiment.project(
        valid, errors, valid, hashes=dict.fromkeys(experiment.files, "f" * 64)
    )
    rows = experiment.view(result)["readings"][4:8]
    assert [(row["value"], row["note"]) for row in rows] == [("适配器错误 4 次", "未评分，消耗未知")] * 4


def test_selection_pairing() -> None:
    """配对表逐项核验，歧义与留出样本独立于精确匹配分母。"""
    obs = {
        "cases": [
            {"status": "measured", "ambiguous": False, "id": "a", "top_set_exact": False},
            {"status": "measured", "ambiguous": True, "id": "b"},
            {"status": "held-out-not-run"},
        ],
        "case_count": 3,
        "measured_case_count": 2,
        "top_set_exact": {"numerator": 0, "denominator": 1},
        "slash_holdout_not_run": {"count": 1},
        "caps": {"injected_prompt_limit_violations": 0},
    }
    pairs = [
        {"id": "a", "before_exact": False, "after_exact": False},
        {"id": "b", "before_exact": None, "after_exact": None},
    ]
    exp = OBSERVATIONS["skill93-686b766"]
    refs = dict.fromkeys(exp.files, "x")
    result = exp.project(obs, obs, pairs, hashes=refs)
    assert result["before"]["ambiguous"] == result["after"]["not_run"] == 1
    assert result["wins"] == result["losses"] == 0
    pairs[0]["after_exact"] = True
    with pytest.raises(ValueError, match="binding"):
        exp.project(obs, obs, pairs, hashes=refs)


def test_three_numeric_observation_views() -> None:
    """三项新投影分列限制口径，并保留序号次序。"""
    arms = {
        name: {
            "episodes": 8,
            "expected_steps": 4,
            "steps_covered": covered,
            "expected_preferences": 4,
            "preferences_covered": preferences,
            "repeated_correction_opportunities": 1,
            "repeated_correction_static_misses": misses,
        }
        for name, covered, preferences, misses in (
            ("A", 0, 0, 1), ("B", 0, 4, 1), ("C", 4, 4, 0)
        )
    }
    memory = _memory57(
        {
            "static_only": True,
            "formal_collection": False,
            "independent_review_eligible": False,
            "static_prompt_assessment": {
                "arms": arms,
                "paired_C_vs_B": {"pairs": 8, "wins": 4, "ties": 4, "losses": 0},
            },
        },
        {
            "formal_collection": False,
            "independent_review_eligible": False,
            "eligible_for_product_launch": False,
        },
        {"frozen": True, "eligible_for_independent_review": False, "cases": 8},
        hashes={"a": "x", "b": "y", "c": "z"},
    )
    assert memory["cases"] == 8 and memory["repeat_opportunities"] == 1
    assert memory["steps_covered"] == {"A": 0, "B": 0, "C": 4}
    assert any(row["value"] == "0/4" for row in OBSERVATIONS["memory57-f6c8907"].view(memory)["readings"])

    steer = _steer106(
        {
            "status": "observed",
            "cases": {
                "resume_order": {
                    "rounds": [
                        {"accepted_input_sequences": [2, 1, 2], "received_sequences": [2, 1], "applied_sequences": [1, 2]},
                        {"accepted_input_sequences": [2, 1, 2], "received_sequences": [2, 1], "applied_sequences": [1, 2]},
                    ],
                    "model_sequence_views": [
                        {"provider_ordinal": 1, "requests": []},
                        {
                            "provider_ordinal": 2,
                            "requests": [
                                {"sequence_view": [1, 2]},
                                {"sequence_view": [1, 2, 1, 2]},
                                {"sequence_view": [1, 2, 1, 2]},
                            ],
                        },
                    ],
                },
                "gap_block": {
                    "predecessor_gap_blocked": True,
                    "applied_sequences": [],
                    "received_sequences": [1, 3],
                },
            },
        },
        hashes={"a": "x"},
    )
    assert steer["received_orders"] == [[2, 1], [2, 1]]
    assert steer["applied_orders"] == [[1, 2], [1, 2]]
    assert steer["resumed_model_visible_order"] == [1, 2] and steer["gap_applied_count"] == 0
    assert steer["last_model_visible_order"] == [1, 2, 1, 2]
    assert any(
        row["label"] == "恢复后的首个请求" and row["value"] == "[1, 2]"
        for row in OBSERVATIONS["steer106-a2dc471"].view(steer)["readings"]
    )
    assert any(
        row["label"] == "最后一次请求" and row["value"] == "[1, 2, 1, 2]"
        for row in OBSERVATIONS["steer106-a2dc471"].view(steer)["readings"]
    )

    sandbox = _sandbox92(
        [{"matches_expected": match} for match in (True, True, True, False, True, True)],
        {"matches_expected": True},
        [{"truncated": True}, {"truncated": False}],
        hashes={"a": "x", "b": "y", "c": "z"},
    )
    assert sandbox["observed_matches"] == 5 and sandbox["observed_mismatches"] == 1
    assert sandbox["error_case_retests"] == sandbox["error_case_retest_matches"] == 1
    assert sandbox["traceback_truncated"] == sandbox["traceback_not_truncated"] == 1
    assert [row["value"] for row in OBSERVATIONS["sandbox92-5f1ddd7"].view(sandbox)["readings"][:2]] == [
        "5/6", "1/1"
    ]


def _focus_fixture() -> tuple[dict, dict, dict, dict]:
    codes = ("A", "B", "C", "D")
    before_rows, after_rows, pairs = [], [], []
    for code, changed in zip(codes, (True, True, False, True), strict=True):
        before_follow = int(not changed)
        after_follow = 1
        checks = dict.fromkeys(("pointer", "unit", "veto", "budget", "pairs"), 1)
        before_rows.append({
            "code": code, "pass": changed is False, "changed_focus": changed,
            "checks": {**checks, "follow_up": before_follow},
            "chars": {"initial": 2000, "follow_up": 2100, "budget": 48000},
        })
        after_rows.append({
            "code": code, "pass": True, "changed_focus": changed,
            "checks": {**checks, "follow_up": after_follow},
            "chars": {"initial": 2000, "follow_up": 2143 if changed else 2100, "budget": 48000},
        })
        pairs.append({
            "id": code,
            "category": "missing_after_subject_change" if changed else "unaffected_control",
            "before": before_follow, "after": after_follow,
            "follow_up_added_chars": 43 if changed else 0,
        })
    before = {"revision": "old", "cases": 4, "passed": 1, "rows": before_rows}
    corrected = {"revision": "new", "cases": 4, "passed": 4, "rows": after_rows}
    summary = {
        "protocol": "ctx160.pair.1", "before": "old", "corrected": "new", "pairs": pairs,
        "retrofit": {
            "restore_phrasings": 3, "unmodified_state": True,
            "initial": {"restore": 0}, "fixed": {"restore": 3},
        },
    }
    exp = OBSERVATIONS["focus162-ff29571"]
    hashes = {f"eval/runs/{exp.batch}/{name}": "a" * 64 for name in exp.files}
    return before, corrected, summary, hashes


def _catalog_fixture() -> tuple[dict, dict, dict, dict, dict, dict]:
    def item(name: str, prompt: int, completion: int, latency: int) -> dict:
        return {
            "id": name, "matched": True, "status": 200, "executed": 0,
            "latency_ms": latency,
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion},
        }

    list_fixed, list_minimal = item("L-F", 947, 35, 1629), item("L-M", 710, 35, 10935)
    search_minimal, search_fixed = item("S-M", 712, 49, 3329), item("S-F", 949, 58, 2488)
    summary = {
        "protocol": "catalog_pair_1", "mode": "real_hy_synthetic_unexecuted",
        "order": ["fixed5", "minimal3"], "calls": 4, "planned": 4,
        "complete_pairs": 2, "executions": 0, "stopped": False,
        "pairs": [
            {"case": "L", "resolved": True, "prompt_tokens": [947, 710], "completion_tokens": [35, 35], "latency_ms": [1629, 10935]},
            {"case": "S", "resolved": True, "prompt_tokens": [949, 712], "completion_tokens": [58, 49], "latency_ms": [2488, 3329]},
        ],
        "prompt_tokens": [1896, 1422], "completion_tokens": [93, 84], "ok": [2, 2],
        "hashes": dict.fromkeys(("L-F.json", "L-M.json", "S-M.json", "S-F.json"), "b" * 64),
    }
    exp = OBSERVATIONS["catalog165-aac9184"]
    hashes = {f"eval/runs/{exp.batch}/{name}": "b" * 64 for name in exp.files}
    return summary, list_fixed, list_minimal, search_minimal, search_fixed, hashes


def test_focus_and_catalog_observations_recompute_numeric_projections() -> None:
    """Recompute counts and reject unsupported usage or paired outcomes."""
    before, corrected, summary, hashes = _focus_fixture()
    focus = _focus162(before, corrected, summary, hashes=hashes)
    assert (focus["before_visible"], focus["after_visible"]) == (0, 3)
    assert (focus["control_before"], focus["control_after"]) == (1, 1)
    assert (focus["added_chars_min"], focus["added_chars_max"], focus["added_chars_total"]) == (
        43,
        43,
        129,
    )
    assert all(value == 4 for group in (focus["before"], focus["after"]) for value in group.values())
    assert all(
        type(value) is int
        for key, value in focus.items()
        if key not in ("before", "after")
    )
    assert OBSERVATIONS["focus162-ff29571"].view(focus)["readings"][0]["value"] == "0/3 → 3/3"

    catalog_inputs = _catalog_fixture()
    catalog = _catalog165(*catalog_inputs[:-1], hashes=catalog_inputs[-1])
    assert (catalog["fixed5"]["choices"], catalog["minimal3"]["choices"]) == (2, 2)
    assert (catalog["fixed5"]["input"], catalog["minimal3"]["input"]) == (1896, 1422)
    assert catalog["list_pair"] == {"fixed_ms": 1629, "minimal_ms": 10935}
    assert catalog["search_pair"] == {"fixed_ms": 2488, "minimal_ms": 3329}
    assert all(type(value) is int for group in catalog.values() for value in group.values())


def test_new_observation_projections_reject_bool_counts_and_duplicate_pairs() -> None:
    """Reject boolean counts and duplicated pair identities."""
    before, corrected, summary, hashes = _focus_fixture()
    before["rows"][0]["checks"]["follow_up"] = True
    with pytest.raises(ValueError, match="binding"):
        _focus162(before, corrected, summary, hashes=hashes)

    inputs = list(_catalog_fixture())
    inputs[1]["usage"]["prompt_tokens"] = True
    with pytest.raises(ValueError, match="binding"):
        _catalog165(*inputs[:-1], hashes=inputs[-1])

    inputs = list(_catalog_fixture())
    inputs[0]["hashes"]["L-F.json"] = "c" * 64
    with pytest.raises(ValueError, match="binding"):
        _catalog165(*inputs[:-1], hashes=inputs[-1])

    inputs = list(_catalog_fixture())
    inputs[0]["pairs"][1]["case"] = "L"
    with pytest.raises(ValueError, match="binding"):
        _catalog165(*inputs[:-1], hashes=inputs[-1])

    before, corrected, summary, hashes = _focus_fixture()
    summary["pairs"][1]["id"] = summary["pairs"][0]["id"]
    with pytest.raises(ValueError, match="binding"):
        _focus162(before, corrected, summary, hashes=hashes)


def test_new_observations_append_through_registered_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise both source registrations through append_snapshot without writes."""
    keys = ("focus162-ff29571", "catalog165-aac9184")
    experiments = {key: OBSERVATIONS[key] for key in keys}
    monkeypatch.setattr(history, "snapshot", dict)
    monkeypatch.setattr(history, "ROOT", tmp_path)
    monkeypatch.setattr(history, "EXPERIMENTS", experiments)

    sources: dict[str, dict] = {}
    before, corrected, focus_summary, _ = _focus_fixture()
    sources[keys[0]] = {"before.json": before, "corrected.json": corrected, "summary.json": focus_summary}
    catalog_summary, list_fixed, list_minimal, search_minimal, search_fixed, _ = _catalog_fixture()
    catalog_reports = {
        "L-F.json": list_fixed, "L-M.json": list_minimal,
        "S-M.json": search_minimal, "S-F.json": search_fixed,
    }
    catalog_summary["hashes"] = {
        name: hashlib.sha256(json.dumps(report).encode()).hexdigest()
        for name, report in catalog_reports.items()
    }
    sources[keys[1]] = {
        "summary.json": catalog_summary,
        **catalog_reports,
    }
    for key, experiment in experiments.items():
        for name in experiment.files:
            path = tmp_path / "eval" / "runs" / experiment.batch / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(sources[key][Path(name).name]))

    appended = json.loads(history.append_snapshot())
    assert set(appended) == set(keys)
    assert list(appended[keys[0]]["refs"]) == [
        f"eval/runs/folio-20261229/{name}" for name in experiments[keys[0]].files
    ]
    assert list(appended[keys[1]]["refs"]) == [
        f"eval/runs/folio-20261229/{name}" for name in experiments[keys[1]].files
    ]
    assert appended[keys[0]]["result"]["after_visible"] == 3
    assert appended[keys[1]]["result"]["fixed5"]["input"] == 1896


def test_team175_registered_counts_are_separate() -> None:
    """合成任务分臂保留各自读数，不把另行复核的调用混入工具数。"""
    exp = OBSERVATIONS["team175-05e4a94"]
    single = {
        "trials": 2,
        "matched": 1,
        "prompt_chars": 93,
        "tool_calls": 3,
        "recounted_model_calls": 5,
        "unauthorized_writes": 0,
        "provider_calls": 0,
    }
    team = dict(
        single,
        prompt_chars=119,
        timeout_recovered_conflict=1,
        same_source_dedup=2,
        write_intercepted=0,
    )
    data = {
        "protocol": "team175-local-1",
        "revision": "05e4a94",
        "engine_source": "local_graph_with_synthetic_tool_and_model",
        "scoring": "conditional_per_arm_registered_expectations",
        "recount": "local_calls_separate_identical_inputs",
        "arms": {"single": single, "team": team | {"unknown": 321}},
    }
    hashes = {exp.files[0]: "a" * 64}
    result = exp.project(data, hashes=hashes)
    assert result == {"single": single, "team": team}
    assert "1/2" in str(exp.view(result))
    for invalid in (True, -1):
        data["arms"]["team"]["write_intercepted"] = invalid
        with pytest.raises(ValueError, match="binding"):
            exp.project(data, hashes=hashes)


def test_preamble169_projects_only_reviewed_counts() -> None:
    """只保留审核过的回灌与追踪计数。"""
    exp = OBSERVATIONS["preamble169-73ff2df"]
    counts = {"public": 1, "host_progress_reinjected": 2, "calls_first_comparison": 7}
    traces = {"traces": 8, "matches_in_traces": 1}
    pair = [6, 2]
    data = {
        "head": "73ff2df",
        "baseline": "ui129a-ac6774f",
        "model_preamble": counts | {"in_following_inputs_identical_3_tools": pair, "extra": 321},
        "redaction": traces | {"extra": 123},
    }
    hashes = {exp.files[0]: "b" * 64}
    result = exp.project(data, hashes=hashes)
    assert result == dict(counts, **traces, before=6, after=2)
    assert "6 → 2" in str(exp.view(result))
    for invalid in (False, -1):
        pair[0] = invalid
        with pytest.raises(ValueError, match="binding"):
            exp.project(data, hashes=hashes)


def _parse_recovery_report(engine: str, hits: tuple[int, int], location_denominator: int) -> dict:
    sample_specs = (
        ("doc1V", "scored", hits[0], 2, 2, 2, 2, location_denominator),
        ("doc1R", "empty_result", hits[1], 2, 0, 2, 0, 0),
    )
    samples = []
    for sample, status, exact, expected, _pages, page_total, page_content, location_den in sample_specs:
        samples.append(
            {
                "sample": sample,
                "status": status,
                "metrics": {
                    "segment": {
                        "exact_text_hits": exact,
                        "expected_segments": expected,
                        "missing_segments": expected - exact,
                        "location_hits": min(exact, location_den),
                        "location_failures": location_den - min(exact, location_den),
                    },
                    "page": {"pages_with_content": page_content, "expected_pages": page_total},
                },
            }
        )
    return {
        "engine": engine,
        "registration": "parse-recovery179.v1",
        "registration_short": "fixture",
        "planned_runs": 2,
        "attempted_runs": 2,
        "not_run": 0,
        "samples": samples,
        "metrics": {
            "document": {"empty_result_runs": 1, "visible_error_runs": 0},
            "page": {"pages_with_content": sum(row[6] for row in sample_specs), "expected_pages": 4},
            "segment": {
                "exact_text_hits": sum(hits),
                "missing_segments": 4 - sum(hits),
                "measured_segment_observations": 4,
                "location_hits": min(hits[0], location_denominator),
                "location_denominator": location_denominator,
            },
        },
    }


def _nonnegative_tree(value: object) -> bool:
    return (type(value) is int and value >= 0) or (
        isinstance(value, dict) and all(_nonnegative_tree(child) for child in value.values())
    )


def test_parse_recovery179_keeps_text_scan_and_zero_location_denominators_separate() -> None:
    """Retain strict hits and page counts by registered V/R sample suffix."""
    key = "parse179-2c498cd"
    exp = OBSERVATIONS[key]
    assert key not in EXPERIMENTS and exp.files == (
        "parse179-2c498cd/fast.json",
        "parse179-2c498cd/mineru.json",
    )
    fast = _parse_recovery_report("fast_parse", (2, 0), 2)
    mineru = _parse_recovery_report("mineru_basic", (1, 0), 0)
    hashes = dict.fromkeys(exp.files, "a" * 64)

    result = exp.project(fast, mineru, hashes=hashes)
    assert _nonnegative_tree(result)
    assert result["fast_parse"]["vector_text"] == {
        "exact_text_hits": 2,
        "expected_segments": 2,
        "pages_with_content": 2,
        "expected_pages": 2,
        "empty_result_runs": 0,
        "location_hits": 2,
        "location_denominator": 2,
    }
    assert result["fast_parse"]["raster_scan"]["empty_result_runs"] == 1
    assert result["mineru_basic"]["location_denominator"] == 0
    view = exp.view(result)
    assert "扫描版严格命中" in str(view)
    assert "无法判定" in str(view)
    assert "0/0" not in str(view)
    assert exp.day == "2026-12-30" and exp.node == "parse-recovery"
    with pytest.raises(ValueError, match="binding"):
        _parse(fast, mineru, hashes=hashes)


def test_parse91_default_registration_does_not_accept_recovery_source() -> None:
    """The original parser keeps its exact registration default."""
    fast = _parse_recovery_report("fast_parse", (1, 0), 1)
    mineru = _parse_recovery_report("mineru_basic", (1, 0), 1)
    with pytest.raises(ValueError, match="binding"):
        _parse(fast, mineru, hashes={"fast": "a" * 64, "mineru": "b" * 64})


def test_window84_basis_points_round_without_changing_the_gate() -> None:
    """展示精度不参与成本判定，非法值不能伪装成计数。"""
    assert observations._bp(0.01238) == 124
    assert observations._bp(1.15) == 11500
    for invalid in (True, -0.001, float("inf"), float("nan")):
        with pytest.raises(ValueError, match="binding"):
            observations._bp(invalid)


@pytest.mark.parametrize("key", ["window84-0694e3a", "content89-2ea30f7"])
def test_independent_counts_require_matching_source(key: str) -> None:
    """两份已登记的文件若内容摘要错绑，拒绝进入统计。"""
    exp = OBSERVATIONS[key]
    refs = {f"eval/runs/{exp.batch}/{file}": "a" * 64 for file in exp.files}
    with pytest.raises(ValueError, match="binding"):
        exp.project({}, {"source_sha256": "b" * 64, "sha256": "b" * 64}, hashes=refs)


def test_diagnostics_reject_partial_or_inconsistent_observations() -> None:
    """导入失败不能有正控读数，四格不能重复，也不能把未测项补成零。"""
    refs = {"one": "f" * 64}
    setup = {
        "status": "not_observed",
        "failure_stage": "runner_import_before_qualification",
        "qualification": 0,
    }
    with pytest.raises(ValueError, match="binding"):
        observations.memory192(setup, {}, hashes={**refs, "two": "a" * 64})
    summary = {
        "registration": "diagnostic181.v1",
        "status": "complete",
        "results": [{"engine": "fast_parse", "variant": "vector_text"}] * 4,
    }
    with pytest.raises(ValueError, match="binding"):
        observations.diagnostic181(summary, hashes=refs)
    report = {
        "version": "05e4a94",
        "mode": "docker",
        "source": "offline_image_lookup_replaced_by_none",
        "observation": {"outcome": "environment_missing", "error_code": "sandbox_unavailable"},
        "planned": 3,
        "image_lookups": 1,
        "subprocess_fallbacks": 0,
    }
    for invalid in (None, True, -1, 0):
        with pytest.raises(ValueError, match="binding"):
            observations.sandbox178({**report, "skipped_after_first": invalid}, hashes=refs)


def test_compact_rounds_require_registered_codes_and_unique_pairs() -> None:
    """能按指针恢复也不能补记直接可见，错臂、重复与伪计数均拒绝。"""
    scene = {"id": "a", "required": [["x"]] * 3, "decoys": [[], [], ["z"]]}
    rows = [
        {
            "case": "a",
            "arm": "production",
            "round": i,
            "closed_pair_count": i,
            "request_chars": 8,
            "remaining_chars": 2,
            "summary_count": 1,
            "pointer_count": 1,
            "restore_count": 1,
            "read_file_dispatch_count": 0,
            "direct_codes": [],
            "direct_count": 0,
            "decoy_codes": [],
            "error_type": "none",
            "error_function": "none",
        }
        for i in (1, 2, 3)
    ]
    first = observations._compact_arm(rows, scene, "production", 10)[0]
    assert first["direct_count"] == 0 and first["required"] == first["restore_count"] == 1
    for patch in (
        {"case": "b"},
        {"arm": "raw_messages"},
        {"round": 2},
        {"remaining_chars": 3},
        {"direct_codes": ["x", "x"], "direct_count": 2},
        {"decoy_codes": ["z"]},
        {"restore_count": True},
        {"pointer_count": -1},
    ):
        with pytest.raises(ValueError, match="binding"):
            observations._compact_arm([rows[0] | patch, *rows[1:]], scene, "production", 10)


def test_limits208_projection_separates_capacity_from_visibility() -> None:
    """Check before/after markers and keep the over-budget error separate."""
    prefix = "eval/runs/folio-20261229/limits208-9674587/"
    files = ("register", "baseline", "binding", "result")
    hashes = dict(zip((prefix + f"{f}.json" for f in files), ("a" * 64, "b" * 64, "c" * 64, "d" * 64), strict=True))
    ids = ("C1", "C2", "C3", "C4")

    def rows(new: bool) -> list[dict]:
        return [
            {"case": case, "marker_code": code, "chars_before": 3500, "chars_after": None if case == "C4" else 600,
             "marker_kept": (new and case != "C3") or case == "C3", "pointer_count": int(case != "C4"),
             "tool_role_preserved": case != "C4", "user_message_unchanged": case != "C4", "history_unchanged": True,
             "error_type": "ApiError" if case == "C4" else "none", "error_code": 40947 if case == "C4" else "none"}
            for case, code in zip(ids, ("ZH_COLD", "EN_UPRIGHT", "NUMERIC", "CAPACITY"), strict=True)
        ]

    register = {"registration_id": "probe208.v1", "status": "frozen-before-baseline", "checkout": "5f08aaf", "budget_chars": 1600,
                "scenarios": [{"id": case, "marker_code": code} for case, code in zip(ids, ("ZH_COLD", "EN_UPRIGHT", "NUMERIC", "CAPACITY"), strict=True)]}
    baseline = {"registration": "probe208.v1", "checkout": "5f08aaf", "rows": rows(False)}
    result = {"registration": "probe208.v1", "candidate_checkout": "9674587be84cfcce9499e6c81ae324a2a041b686", "registration_sha256": "a" * 64,
              "validator_sha256": "e" * 64, "baseline_sha256": "b" * 64, "budget_chars": 1600, "case_count": 4, "rows": rows(True)}
    binding = {k: result[k] for k in ("registration", "candidate_checkout", "registration_sha256", "validator_sha256", "baseline_sha256", "budget_chars", "case_count")}
    binding["baseline_checkout"] = "5f08aaf"
    got = observations.limits208(register, baseline, binding, result, hashes=hashes)
    assert got["zh"]["visible_before"] == 0 and got["zh"]["visible_after"] == 1
    assert got["numeric"]["visible_before"] == got["numeric"]["visible_after"] == 1
    assert got["zh"]["pointer_before"] == got["zh"]["pointer_after"] == 1
    assert got["capacity"] == {"input": 3500, "context_full": 1}
    assert got["successful"]["history_unchanged"] == 4
    for changed in (dict(result, registration_sha256="f" * 64), dict(result, case_count=True)):
        with pytest.raises(ValueError, match="binding"):
            observations.limits208(register, baseline, binding, changed, hashes=hashes)


def _memory212_fixture() -> tuple[dict, dict, dict[str, str]]:
    states = ("conflict", "stale", "removed", "first", "other_first", "other_last", "foreign")
    base = {"accepted": [], "enabled": 1, "history": [], "normalized_bound": 1, "recalled": 0,
            "receipt": [], "receipt_count": 0, "recent": 0, "rows": 1, "states": {}, "visible": []}
    variants = {
        "conflict": {"normalized_bound": 2, "rows": 2}, "removed": {"normalized_bound": 0, "rows": 0},
        "other_first": {"accepted": ["B"], "receipt": ["B"], "receipt_count": 1, "visible": ["B"]},
        "other_last": {"accepted": ["B"], "receipt": ["B"], "receipt_count": 1, "visible": ["B"]},
    }
    expected = {
        f"{branch}.{state}": 404 if state == "foreign" else base | variants.get(state, {})
        for branch in ("revision", "deletion") for state in states
    }
    expected["revision.unrelated"] = base | {"accepted": ["K"], "history": ["K"], "receipt": ["K"], "receipt_count": 1, "recent": 1, "visible": ["K"]}
    reg_hash, result_hash, observer_hash = "a" * 64, "b" * 64, "c" * 64
    register = {
        "schema": "source_bound_term.212.v1",
        "status": "frozen-before-run",
        "observer_sha256": observer_hash,
        "design": {"run_count": 1, "model_calls": 0},
        "expected": expected,
    }
    result = {
        "status": "observed",
        "registration_sha256": reg_hash,
        "observer_sha256": observer_hash,
        "missing": [],
        "mismatches": [],
        "observed": json.loads(json.dumps(expected)),
    }
    paths = (
        "eval/runs/folio-20261229/memory212-bc1f4c8/register.json",
        "eval/runs/folio-20261229/memory212-bc1f4c8/results.json",
    )
    hashes = {paths[0]: reg_hash, paths[1]: result_hash}
    return register, result, hashes


def test_memory212_projection_counts_registered_lifecycle_boundaries() -> None:
    """Project branch boundaries and reject source or type mismatches."""
    register, result, hashes = _memory212_fixture()
    experiment = OBSERVATIONS["memory212-bc1f4c8"]
    projected = experiment.project(register, result, hashes=hashes)
    assert projected == {
        "checkpoints": 15,
        "revision_checkpoints": 8,
        "deletion_checkpoints": 7,
        "conflict_no_injection": 2,
        "current_source_stale_no_injection": 2,
        "explicit_forget_cleared": 2,
        "unrelated_revision_unaffected": 1,
        "same_key_alias_normalized": 2,
        "other_project_views": 4,
        "cross_project_refused": 2,
    }
    view = OBSERVATIONS["memory212-bc1f4c8"].view(projected)
    assert view["readings"][0]["value"] == "15 项"
    assert "不代表独立问题数" in view["scope"]
    for invalid in ("hash", "missing", "bool", "value"):
        changed = json.loads(json.dumps(result))
        changed_hashes = dict(hashes)
        if invalid == "hash":
            changed["registration_sha256"] = "d" * 64
        elif invalid == "missing":
            del changed["observed"]["revision.conflict"]
        elif invalid == "bool":
            changed["observed"]["revision.conflict"]["enabled"] = True
        else:
            changed["observed"]["revision.conflict"]["enabled"] = 2
        with pytest.raises(ValueError, match="binding"):
            experiment.project(register, changed, hashes=changed_hashes)


def test_cancel215_projection_binds_sealed_edges_and_separates_start_failure():
    """Recompute the two sealed arms and keep the startup fault outside the sample."""
    exp = OBSERVATIONS["cancel215-9886ce8"]
    assert exp.topic == "backend" and exp.day == "2026-12-30"
    root = Path(os.environ.get("STUDY_SOURCE_ROOT", str(history.ROOT)))
    if "STUDY_SOURCE_ROOT" not in os.environ and not (root / "eval/runs" / exp.batch / "cancel215-9886ce8").exists():
        pytest.skip("本机未收录提交边界的封存原件")
    records, hashes = [], {}
    for name in exp.files:
        path = f"eval/runs/{exp.batch}/{name}"
        raw = history._local(root / path)
        records.append(json.loads(raw, object_pairs_hook=history._unique))
        hashes[path] = hashlib.sha256(raw).hexdigest()
    result = exp.project(*records, hashes=hashes)
    assert _nonnegative_tree(result)
    assert (result["preflight"]["reject_http"], result["preflight"]["tool_ok"]) == (200, 0)
    assert (result["preflight"]["tool_results"], result["preflight"]["done"]) == (1, 1)
    assert (result["before"]["http"], result["before"]["commits"]) == (200, 0)
    assert (result["after"]["http"], result["after"]["code"]) == (409, 40945)
    assert result["after"]["tool_ok"] == result["after"]["done"] == 1
    assert result["baseline"]["after_code_collected"] == 0
    assert result["startup_failure"]["entered"] == 0
    assert result["startup_failure"]["attempts"] == 1
    assert len(exp.view(result)["readings"]) == 5
    with pytest.raises(ValueError, match="binding"):
        exp.project(*records, hashes=hashes | {next(iter(hashes)): "0" * 64})
