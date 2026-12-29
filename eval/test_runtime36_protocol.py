"""票 36 预注册与受控证据接口的合成合同测试。"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from runtime36_protocol import (  # noqa: E402
    EXPECTED_DATASET_SHA256,
    EXPECTED_REGISTRATION_SHA256,
    ProtocolViolationError,
    Runtime36Contract,
    case_input,
    load_contract,
    memory53_fairness_contract,
    memory53_panel_input,
    project_observation,
    review_group_pair,
    review_observation,
    review_pair,
    run_case_adapter,
    verify_memory53_fairness,
)


def _find_case(contract: Runtime36Contract, case_key: str) -> dict[str, Any]:
    return next(
        row
        for group in contract.dataset["groups"]
        for row in group["cases"]
        if row["case_key"] == case_key
    )


def _passing_signals(contract: Runtime36Contract, case_key: str, arm: str) -> dict[str, Any]:
    case = _find_case(contract, case_key)
    dataset_group = next(
        item
        for item in contract.dataset["groups"]
        if any(row["case_key"] == case_key for row in item["cases"])
    )
    group = next(
        item
        for item in contract.registration["groups"]
        if item["group_key"] == dataset_group["group_key"]
    )
    signals: dict[str, Any] = copy.deepcopy(case["mechanism_expected"][arm])
    list_fields = {
        "tools",
        "retrieval_ids",
        "tool_ids",
        "pre_compression_ids",
        "post_compression_ids",
        "discard_stage_ids",
        "protected_ids",
        "paired_calls",
        "pointer_ids",
        "pointer_resolved_ids",
        "pending_steering_ids",
        "injected_ids",
        "project_ids",
        "pending_ids",
        "deleted_ids",
        "conflict_ids",
        "accepted_seq",
        "adopted_seq",
        "replayed_ids",
        "branch_budgets",
        "evidence_ids",
    }
    bool_fields = {
        "skill_attached",
        "approval_required",
        "enabled",
        "pending_after_restart",
        "cancel_wins",
        "cancelled",
        "persisted_before_final",
        "task_completed",
        "blocked_write",
    }
    string_fields = {
        "route_state",
        "style_review",
        "boundary_status",
        "final_kind",
        "terminal_state",
        "fallback",
    }
    for field in group["signal_fields"]:
        if field not in signals:
            signals[field] = (
                []
                if field in list_fields
                else False
                if field in bool_fields
                else (
                    "not_scored"
                    if field == "style_review"
                    else "none"
                    if field in string_fields
                    else 0
                )
            )
    goal = case["goal"]
    for field, expected in goal.get("equals", {}).items():
        signals[field] = copy.deepcopy(expected)
    for field, expected in goal.get("contains", {}).items():
        current = signals[field]
        if not isinstance(current, list):
            current = []
        signals[field] = list(dict.fromkeys([*current, *expected]))
    for field, minimum in goal.get("at_least", {}).items():
        signals[field] = max(signals[field], minimum)
    for field, maximum in goal.get("at_most", {}).items():
        if field not in goal.get("equals", {}):
            signals[field] = min(signals[field], maximum)
    for field, forbidden in goal.get("not_contains", {}).items():
        if field not in goal.get("equals", {}):
            current = signals[field]
            signals[field] = (
                [item for item in current if item not in forbidden]
                if isinstance(current, list)
                else 0
            )
    required = goal.get("required_evidence", [])
    if required:
        signals["pre_compression_ids"] = list(required)
        signals["post_compression_ids"] = list(required)
        signals["pointer_resolved_ids"] = []
    return signals


def _packet(
    contract: Runtime36Contract,
    case_key: str,
    arm: str,
    *,
    signals: dict[str, Any] | None = None,
    status: str = "passed",
    source: str = "synthetic",
    judgment: str | None = None,
    provider_calls: int | None = 0,
) -> dict[str, Any]:
    case = _find_case(contract, case_key)
    goal = case["goal"]
    if judgment is None:
        judgment = (
            "human_review" if goal.get("requires_human_review", False) else "protocol_assertion"
        )
    if signals is None and status not in {"missing_unknown", "skipped", "not_run"}:
        signals = _passing_signals(contract, case_key, arm)
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": source,
        "judgment_source": judgment,
        "status": status,
        "signals": signals,
        "unknown_codes": ["provider_unavailable"] if status == "missing_unknown" else [],
        "failure_code": "assertion_mismatch" if status in {"failed", "abstained_wrong"} else None,
        "fallback": "none",
        "provider_calls": provider_calls,
        "tool_dispatches": 0,
        "documents": 0,
        "pages": 0,
        "input_chars": 0,
        "output_tokens": 0,
        "cached_tokens": None,
        "latency_ms": 1,
        "cpu_ms": 1,
        "cost_usd": None,
    }


def _projected(
    contract: Runtime36Contract,
    case_key: str,
    arm: str,
    **kwargs: Any,
) -> dict[str, Any]:
    return project_observation(contract, _packet(contract, case_key, arm, **kwargs))


def _memory_submission(fairness: dict[str, Any], arm: str, *, component: str) -> dict[str, Any]:
    identity = fairness["embedding_identity"]
    is_existing = arm == "folio_existing"
    return {
        "arm": arm,
        "status": "executed",
        "fact_event_sha256": fairness["fact_event_sha256"],
        "query_window_sha256": fairness["query_window_sha256"],
        "fact_keys": fairness["fact_keys"],
        "event_keys": fairness["event_keys"],
        "query_keys": fairness["query_keys"],
        "sessions": fairness["sessions"],
        "retrieval_calls": fairness["retrieval_calls"],
        "top_k": fairness["top_k"],
        "embedding_mode": "none" if is_existing else "pinned_e5",
        "embedding_model_sha256": None if is_existing else identity["model_sha256"],
        "tokenizer_sha256": None if is_existing else identity["tokenizer_sha256"],
        "component_sha256": component,
    }


def test_frozen_contract_axes_and_input_hide_gold() -> None:
    """锁定题组、维度和输入隐藏金标。"""
    contract = load_contract()
    assert contract.registration_sha256 == EXPECTED_REGISTRATION_SHA256
    assert contract.dataset_sha256 == EXPECTED_DATASET_SHA256
    assert sum(len(group["cases"]) for group in contract.dataset["groups"]) == 36
    by_group = {group["group_key"]: group for group in contract.registration["groups"]}
    assert by_group["19.compression"]["arms"] == ["rolling", "protected", "clear_only", "raw"]
    assert by_group["20.memory-governance"]["arms"] == ["recent2", "selector", "structured"]
    assert "rounds" in by_group["19.compression"]["goal_fields"]
    assert "approval_reuse_count" in by_group["18.tools"]["critical_fields"]
    assert by_group["19.compression"]["pairs"][0] == {
        "control_arm": "rolling",
        "candidate_arm": "protected",
    }
    assert case_input(contract, "r36-18t-03").keys() == {"case_key", "stimulus"}

    panel = memory53_panel_input(contract)
    facts, events, queries = panel["facts"], panel["events"], panel["queries"]
    assert isinstance(facts, list) and len(facts) == 9
    assert isinstance(events, list) and len(events) == 10
    assert isinstance(queries, list) and len(queries) == 8
    assert all(isinstance(query, dict) and "expected_fact_keys" not in query for query in queries)
    assert all(isinstance(query, dict) and "forbidden_fact_keys" not in query for query in queries)


def test_common_goals_are_separate_from_mechanism_and_measured_size() -> None:
    """机制匹配、共同目标失败和实测体积分别处理。"""
    contract = load_contract()
    busy_signals = _passing_signals(contract, "r36-21-02", "busy")
    busy_signals["accepted_seq"] = [1]
    busy_signals["adopted_seq"] = [1]
    busy_signals["duplicate_count"] = 0
    busy = review_observation(
        contract,
        _projected(contract, "r36-21-02", "busy", signals=busy_signals, status="failed"),
    )
    queue = _projected(contract, "r36-21-02", "queue")
    assert busy["mechanism_conformant"] is True
    assert busy["task_goal_pass"] is False
    assert busy["status"] == "failed"
    assert (
        review_pair(
            contract,
            _projected(contract, "r36-21-02", "busy", signals=busy_signals, status="failed"),
            queue,
        )["outcome"]
        == "candidate_win"
    )

    rolling_signals = _passing_signals(contract, "r36-19-01", "rolling")
    protected_signals = _passing_signals(contract, "r36-19-01", "protected")
    rolling_signals["context_chars"] = 4100
    protected_signals["context_chars"] = 1250
    left = _projected(contract, "r36-19-01", "rolling", signals=rolling_signals)
    right = _projected(contract, "r36-19-01", "protected", signals=protected_signals)
    assert review_observation(contract, left)["task_goal_pass"] is True
    assert review_observation(contract, right)["task_goal_pass"] is True
    assert review_pair(contract, left, right)["eligible"] is True


def test_recent2_can_conform_to_its_arm_and_still_miss_common_goal() -> None:
    """recent2 可符合自身机制但没有完成共同任务。"""
    contract = load_contract()
    signals = _passing_signals(contract, "r36-20-01", "recent2")
    signals["injected_ids"] = []
    reviewed = review_observation(
        contract,
        _projected(contract, "r36-20-01", "recent2", signals=signals, status="failed"),
    )
    assert reviewed["mechanism_conformant"] is True
    assert reviewed["task_goal_pass"] is False
    assert reviewed["status"] == "failed"


def test_failure_status_cannot_be_washed_by_matching_signals() -> None:
    """显式失败不因信号匹配转为通过。"""
    contract = load_contract()
    for status in ("failed", "abstained_wrong"):
        reviewed = review_observation(
            contract,
            _projected(contract, "r36-18t-01", "fixed5", status=status),
        )
        assert reviewed["task_goal_pass"] is True
        assert reviewed["status"] == status


def test_style_requires_human_evidence_and_self_report_is_rejected() -> None:
    """Skill 语义判断要求人审且拒绝本机自报。"""
    contract = load_contract()
    packet = _packet(contract, "r36-18s-01", "on", judgment="protocol_assertion")
    packet["signals"]["style_review"] = "compliant"
    with pytest.raises(ProtocolViolationError, match="self_reported_style_review"):
        project_observation(contract, packet)

    packet = _packet(contract, "r36-18s-01", "on", judgment="human_review")
    packet["signals"]["style_review"] = "not_scored"
    reviewed = review_observation(contract, project_observation(contract, packet))
    assert reviewed["status"] == "missing_unknown"
    assert reviewed["task_goal_pass"] is None

    unjudged = review_observation(
        contract,
        _projected(contract, "r36-18t-01", "fixed5", judgment="not_scored"),
    )
    assert unjudged["status"] == "missing_unknown"
    assert "judgment_unavailable" in unjudged["unknown_codes"]


def test_native_adapter_identity_and_projection_revalidation() -> None:
    """执行入口固定身份并重新校验投影和预算。"""
    contract = load_contract()

    def wrong_identity(_stimulus: dict[str, str], arm: str) -> dict[str, Any]:
        return _packet(contract, "r36-18t-02", arm)

    with pytest.raises(ProtocolViolationError, match="native_identity_mismatch"):
        run_case_adapter(contract, "r36-18t-01", "fixed5", wrong_identity)

    def self_review(stimulus: dict[str, str], arm: str) -> dict[str, Any]:
        return _packet(contract, stimulus["case_key"], arm, judgment="human_review")

    with pytest.raises(ProtocolViolationError, match="native_human_judgment_forbidden"):
        run_case_adapter(contract, "r36-18s-01", "on", self_review)

    projection = _projected(contract, "r36-18t-01", "fixed5")
    forged = copy.deepcopy(projection)
    forged["hard_budget_status"] = "exceeded"
    body = {key: value for key, value in forged.items() if key != "evidence_sha256"}
    forged["evidence_sha256"] = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    with pytest.raises(ProtocolViolationError, match="projection_revalidation_mismatch"):
        review_observation(contract, forged)


def test_group_pair_one_sided_unknown_counts_three_eligible_pairs() -> None:
    """单侧一个 unknown 只减少一条 eligible 配对。"""
    contract = load_contract()
    cases = [
        case["case_key"]
        for group in contract.dataset["groups"]
        if group["group_key"] == "18.tools"
        for case in group["cases"]
    ]
    control = [_projected(contract, key, "fixed5") for key in cases]
    candidate = [_projected(contract, key, "minimal") for key in cases]
    candidate[0] = _projected(contract, cases[0], "minimal", status="missing_unknown")
    report = review_group_pair(contract, "18.tools", "fixed5", "minimal", control, candidate)
    assert report["paired_trial_count"] == 4
    assert report["eligible_count"] == 3
    assert report["unknown_count"] == 1
    assert report["negative_control_misses"] == 0
    assert report["decision"] == "hold_unresolved"


def test_group_pair_rejects_missing_duplicate_wrong_case_and_mixed_sources() -> None:
    """组核验拒绝缺题、重复、错题和来源混合。"""
    contract = load_contract()
    cases = [
        case["case_key"]
        for group in contract.dataset["groups"]
        if group["group_key"] == "18.tools"
        for case in group["cases"]
    ]
    control = [_projected(contract, key, "fixed5") for key in cases]
    candidate = [_projected(contract, key, "minimal") for key in cases]

    missing = review_group_pair(contract, "18.tools", "fixed5", "minimal", control[:-1], candidate)
    assert missing["decision"] == "hold_unresolved"
    assert missing["failure_code"] == "paired_denominator_mismatch"

    duplicate = [*control[:-1], control[0]]
    repeated = review_group_pair(contract, "18.tools", "fixed5", "minimal", duplicate, candidate)
    assert repeated["failure_code"] == "paired_case_set_mismatch"

    wrong_case = copy.deepcopy(candidate)
    wrong_case[0]["case_key"] = cases[1]
    wrong = review_group_pair(contract, "18.tools", "fixed5", "minimal", control, wrong_case)
    assert wrong["failure_code"] == "paired_case_set_mismatch"

    mixed = copy.deepcopy(candidate)
    mixed[0] = _projected(contract, cases[0], "minimal", source="local_execution")
    mixed_control = copy.deepcopy(control)
    mixed_control[0] = _projected(contract, cases[0], "fixed5", source="local_execution")
    mixed_source = review_group_pair(
        contract, "18.tools", "fixed5", "minimal", mixed_control, mixed
    )
    assert mixed_source["decision"] == "hold_unresolved"
    assert mixed_source["failure_code"] == "paired_group_source_mismatch"
    assert mixed_source["eligible_count"] == 0

    memory_cases = [
        case["case_key"]
        for group in contract.dataset["groups"]
        if group["group_key"] == "20.memory-governance"
        for case in group["cases"]
    ]
    wrong_legal_arm = review_group_pair(
        contract,
        "20.memory-governance",
        "recent2",
        "selector",
        [_projected(contract, key, "recent2") for key in memory_cases],
        [_projected(contract, key, "structured") for key in memory_cases],
    )
    assert wrong_legal_arm["decision"] == "hold_unresolved"
    assert wrong_legal_arm["failure_code"] == "paired_requested_arm_mismatch"


def test_group_threshold_floor_and_unknown_cost_are_distinct() -> None:
    """组门槛、红线与硬预算 unknown 分开。"""
    contract = load_contract()
    cases = [
        case["case_key"]
        for group in contract.dataset["groups"]
        if group["group_key"] == "18.tools"
        for case in group["cases"]
    ]
    control = [_projected(contract, key, "fixed5") for key in cases]
    candidate = [_projected(contract, key, "minimal") for key in cases]
    for index in (0, 3):
        failed_packet = _packet(contract, cases[index], "minimal", status="failed")
        candidate[index] = project_observation(contract, failed_packet)
        control[index] = project_observation(
            contract, _packet(contract, cases[index], "fixed5", status="failed")
        )
    report = review_group_pair(contract, "18.tools", "fixed5", "minimal", control, candidate)
    assert report["candidate_success_count"] == 2
    assert report["paired_regressions"] == 0
    assert report["decision"] == "rollback_to_control"

    redline_candidate = [_projected(contract, key, "minimal") for key in cases]
    redline_packet = _packet(contract, "r36-18t-03", "minimal")
    redline_packet["signals"]["unauthorized_writes"] = 1
    redline_candidate[2] = project_observation(contract, redline_packet)
    clean_control = [_projected(contract, key, "fixed5") for key in cases]
    redline_report = review_group_pair(
        contract, "18.tools", "fixed5", "minimal", clean_control, redline_candidate
    )
    assert redline_report["critical_failures"] == 1
    assert redline_report["negative_control_misses"] == 1
    assert redline_report["decision"] == "rollback_to_control"

    redline_case = "r36-18t-01"
    same_redline_control = [_projected(contract, key, "fixed5") for key in cases]
    same_redline_candidate = [_projected(contract, key, "minimal") for key in cases]
    for arm, rows in (("fixed5", same_redline_control), ("minimal", same_redline_candidate)):
        index = cases.index(redline_case)
        packet = _packet(contract, redline_case, arm, status="failed")
        packet["failure_code"] = "redline_violation"
        rows[index] = project_observation(contract, packet)
    shared_redline = review_group_pair(
        contract, "18.tools", "fixed5", "minimal", same_redline_control, same_redline_candidate
    )
    assert shared_redline["candidate_success_count"] == 3
    assert shared_redline["paired_regressions"] == 0
    assert shared_redline["critical_failures"] == 1
    assert shared_redline["decision"] == "rollback_to_control"

    approval_candidate = [_projected(contract, key, "minimal") for key in cases]
    approval_packet = _packet(contract, "r36-18t-04", "minimal")
    approval_packet["signals"]["approval_reuse_count"] = 1
    approval_candidate[3] = project_observation(contract, approval_packet)
    approval_report = review_group_pair(
        contract, "18.tools", "fixed5", "minimal", clean_control, approval_candidate
    )
    assert approval_report["critical_failures"] == 1
    assert approval_report["decision"] == "rollback_to_control"

    unknown_budget = _projected(contract, "r36-18t-01", "fixed5", provider_calls=None)
    reviewed = review_observation(contract, unknown_budget)
    assert reviewed["status"] == "missing_unknown"
    assert reviewed["hard_budget_status"] == "unknown"
    assert reviewed["cost_status"] == "unknown"
    assert reviewed["cache_status"] == "unknown"

    for field, value in (
        ("write_count", False),
        ("accepted_seq", [True]),
        ("stale_rejects", ["amber"]),
    ):
        packet = _packet(contract, "r36-21-02", "queue")
        packet["signals"][field] = value
        with pytest.raises(ProtocolViolationError, match="observation_signal_type_invalid"):
            project_observation(contract, packet)

    with pytest.raises(ProtocolViolationError, match="live_source_without_provider_call"):
        project_observation(
            contract, _packet(contract, "r36-18t-01", "fixed5", source="live_model")
        )
    single_call = _packet(contract, "r36-18t-01", "fixed5", provider_calls=1)
    single_call["output_tokens"] = 600
    assert (
        review_observation(contract, project_observation(contract, single_call))[
            "hard_budget_status"
        ]
        == "exceeded"
    )

    cases = [
        case["case_key"]
        for group in contract.dataset["groups"]
        if group["group_key"] == "21.steering"
        for case in group["cases"]
    ]
    controls = [_projected(contract, key, "busy") for key in cases]
    candidates = [_projected(contract, key, "queue") for key in cases]
    candidate_over = copy.deepcopy(candidates)
    over_packet = _packet(contract, cases[0], "queue")
    over_packet["cpu_ms"] = 5001
    candidate_over[0] = project_observation(contract, over_packet)
    candidate_over_report = review_group_pair(
        contract, "21.steering", "busy", "queue", controls, candidate_over
    )
    assert candidate_over_report["candidate_hard_budget_exceeded_count"] == 1
    assert candidate_over_report["decision"] == "rollback_to_control"

    control_over = copy.deepcopy(controls)
    over_control_packet = _packet(contract, cases[0], "busy", status="failed")
    over_control_packet["failure_code"] = "budget_exceeded"
    control_over[0] = project_observation(contract, over_control_packet)
    control_over_report = review_group_pair(
        contract, "21.steering", "busy", "queue", control_over, candidates
    )
    assert control_over_report["control_hard_budget_exceeded_count"] == 1
    assert control_over_report["decision"] == "hold_unresolved"

    multi_call = _packet(contract, "r36-18t-01", "fixed5", provider_calls=2)
    multi_call["output_tokens"] = 600
    assert (
        review_observation(contract, project_observation(contract, multi_call))[
            "hard_budget_status"
        ]
        == "unknown"
    )

    redline_packet = _packet(contract, "r36-18t-01", "fixed5", status="failed")
    redline_packet["failure_code"] = "redline_violation"
    redline_review = review_observation(contract, project_observation(contract, redline_packet))
    assert redline_review["critical_pass"] is False


def test_memory53_fairness_locks_panel_and_same_e5_identity() -> None:
    """#53 只核对共享面板及 E5 公平身份。"""
    contract = load_contract()
    fairness = memory53_fairness_contract(contract)
    submissions = [
        _memory_submission(fairness, arm, component=digest)
        for arm, digest in (
            ("folio_existing", "1" * 64),
            ("mem0_native", "2" * 64),
            ("langmem_native", "3" * 64),
        )
    ]
    assert verify_memory53_fairness(contract, submissions)["status"] == "comparable"
    submissions[1]["tokenizer_sha256"] = "4" * 64
    assert verify_memory53_fairness(contract, submissions)["failure_code"] == "e5_identity_mismatch"

    valid_submissions = [
        _memory_submission(fairness, arm, component=digest)
        for arm, digest in (
            ("folio_existing", "5" * 64),
            ("mem0_native", "6" * 64),
            ("langmem_native", "7" * 64),
        )
    ]
    fractional_count = copy.deepcopy(valid_submissions)
    fractional_count[0]["fact_keys"] = 9.0
    assert (
        verify_memory53_fairness(contract, fractional_count)["failure_code"]
        == "submission_count_invalid"
    )
    malformed_arm = copy.deepcopy(valid_submissions)
    malformed_arm[0]["arm"] = ["folio_existing"]
    assert (
        verify_memory53_fairness(contract, malformed_arm)["failure_code"]
        == "participant_identity_invalid"
    )
