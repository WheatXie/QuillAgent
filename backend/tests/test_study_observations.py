"""待挂载实验的来源绑定和计数白名单。"""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from scripts import study_history as history
from scripts.study_evidence import (
    EXPERIMENTS,
    OBSERVATIONS,
    _feedback133,
    _feedback133_counts,
    _memory57,
    _sandbox92,
    _steer106,
)


def _feedback_report() -> dict:
    names = (
        "before_opt_in",
        "source_session_a",
        "source_session_b",
        "pending",
        "approved_match",
        "approved_different_intent",
        "revoked",
        "forgotten",
    )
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
                "advice_hits": 4 if name == "approved_match" else 0,
                "memory_excluded": name == "approved_match",
                "feedback_receipt": name not in {"before_opt_in", "approved_match"},
            }
            for name in names
        },
        "read_only_tools": ["list_files", "search_project", "read_file"],
        "ledger": {"feedback_remaining": 0, "decisions_remaining": 0},
        "submission_before_optin": 409,
        "hashes": {
            "provider.log": "d43362a2c5493d965b59c92ee2e684bb26f8d4c1a4f7f58af0c65f01809af9f3",
            "observed.json": "c64e62faea7d45be70cd6b210daf5f6a10d92c1f4129c5b19b82d1d1365e7a59",
            "../provider-132.py": "3d68793157b3246f8896e32217068d86957f47c5533704a3886cefb026da4293",
            "../work-132b.py": "f3fb13b6b678c35dbbe809072a0d58125469aa978c2250695f828c0e935cc9ef",
        },
    }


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
    """Nine grouped experiments preserve all fourteen admitted batch sources."""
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
    assert sum(len(experiment.files) for experiment in selected.values()) == 14
    assert all("b0f0145" not in " ".join(experiment.files) for experiment in selected.values())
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
    result = experiment.project(
        report,
        hashes={
            "feedback133-99c1abf/experiment.json":
            "9936ccde742a62b846ddeffe4609e73b558e0719713c1edad06a4a215cab8437"
        },
    )
    view = experiment.view(result)
    assert result["requests"] == 32 and result["advice_hits"] == 4
    assert [row["value"] for row in view["readings"]] == ["0/4"] * 4 + ["4/4"] + ["0/4"] * 3
    assert view["series"] == [
        {"label": "检查点", "value": 8, "unit": "个"},
        {"label": "请求", "value": 32, "unit": "次"},
        {"label": "建议命中", "value": 4, "unit": "次"},
        {"label": "记忆排除请求", "value": 4, "unit": "次"},
        {"label": "待审反馈", "value": 0, "unit": "条"},
        {"label": "待决策", "value": 0, "unit": "条"},
        {"label": "提交前拒绝", "value": 409, "unit": "HTTP 状态"},
    ]
    assert "非随机" in view["scope"]
    assert "与 A 非独立" in view["readings"][2]["note"]
    assert "意图不同则不命中" in view["readings"][5]["note"]
    assert "撤销后不命中" in view["readings"][6]["note"]
    assert "遗忘后不命中" in view["readings"][7]["note"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda report: report["assay"]["approved_match"].__setitem__("requests", True),
        lambda report: report["assay"]["approved_match"].pop("feedback_receipt"),
        lambda report: report["assay"]["approved_match"].__setitem__("advice_hits", 5),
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
        _feedback133_counts(report)


def test_feedback_lifecycle_rejects_forged_source_digest() -> None:
    """Require the registered source digest before accepting the observation."""
    with pytest.raises(ValueError, match="binding"):
        _feedback133(
            _feedback_report(),
            hashes={"feedback133-99c1abf/experiment.json": "0" * 64},
        )


def test_skill_missing_reviews_are_not_rendered_as_zero_success_rate() -> None:
    """Unjudged skill conditions remain visibly missing instead of looking like failures."""
    experiment = OBSERVATIONS["skill95-fbb5b85"]
    result = experiment.project(
        _runtime_batch("18.skill", ("off", "on"), status="missing_unknown"),
        hashes=dict.fromkeys(experiment.files, "f" * 64),
    )
    values = [row["value"] for row in experiment.view(result)["readings"]]
    assert values == ["通过 0 · 失败 0 · 缺失 4 / 4"] * 2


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
