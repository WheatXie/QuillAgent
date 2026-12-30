"""票 42 合成引用校准的离线公开接口验收。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from eval.citation_calibration import (
    DATA_PATH,
    Observation,
    build_packets,
    evaluate_observations,
    render_requests,
    score_dimension,
)


def _gold_responses() -> dict[str, str]:
    cases = json.loads(DATA_PATH.read_text(encoding="utf-8"))["cases"]
    references = {case["item"]["question"]: case["reference"] for case in cases}
    return {
        request_key: json.dumps(
            {"marks": [references[item["question"]] for item in packet["items"]]},
            ensure_ascii=False,
        )
        for request_key, packet in build_packets().items()
    }


def test_requests_are_anonymous_and_change_only_the_citation_rule() -> None:
    """题号、预标和版本差异不进入请求，反序只改变题目顺序。"""
    packets = build_packets()
    assert list(packets) == ["request-01", "request-02", "request-03", "request-04"]

    old_forward = packets["request-01"]
    new_forward = packets["request-03"]

    for packet in packets.values():
        serialized = json.dumps(packet, ensure_ascii=False)
        assert '"case_id"' not in serialized
        assert '"cluster"' not in serialized
        assert '"reference"' not in serialized
        assert '"expected"' not in serialized
        assert all(value is None for item in packet["items"] for value in item["marks"].values())

    old_rubric = old_forward["rubric"]
    new_rubric = new_forward["rubric"]
    assert set(old_rubric) == set(new_rubric)
    assert {key: value for key, value in old_rubric.items() if key != "citation.i.j"} == {
        key: value for key, value in new_rubric.items() if key != "citation.i.j"
    }
    assert old_rubric["citation.i.j"] != new_rubric["citation.i.j"]

    requests = render_requests()
    prefixes = {request.split("Packet:\n", maxsplit=1)[0] for request in requests.values()}
    assert len(prefixes) == 1
    for request in requests.values():
        assert "Do not use tools" in request
        assert "only the top-level key marks" in request
        assert len(request) <= 18000
        assert "request-0" not in request
        assert "S01" not in request
        assert '"case_id"' not in request
        assert '"reference"' not in request


def test_request_pairs_keep_content_and_only_reverse_item_order() -> None:
    """正反序配对复用完全相同的 25 题和 46 个引用位置。"""
    packets = build_packets()
    old_forward = packets["request-01"]
    new_reverse = packets["request-02"]
    new_forward = packets["request-03"]
    old_reverse = packets["request-04"]

    assert len(old_forward["items"]) == 25
    assert (
        sum(key.startswith("citation.") for item in old_forward["items"] for key in item["marks"])
        == 46
    )
    assert old_forward["items"] == list(reversed(old_reverse["items"]))
    assert new_forward["items"] == list(reversed(new_reverse["items"]))
    assert old_forward["items"] == new_forward["items"]
    assert old_reverse["items"] == new_reverse["items"]


def test_registered_fingerprints_lock_the_rendered_request_files() -> None:
    """预登记 SHA-256 与匿名导出逐字节一致，路径保持可移植。"""
    root = Path(__file__).resolve().parents[2]
    registration_path = root / "eval/registrations/citation-calibration-42.v1.json"
    registration = json.loads(registration_path.read_text(encoding="utf-8"))
    requests = render_requests()

    assert registration["status"] == "registered_pre_execution"
    assert registration["execution_state"]["external_calls_made_by_author"] == 0
    for row in registration["requests"]:
        request = requests[row["file"].rsplit("/", maxsplit=1)[-1].removesuffix(".txt")]
        assert hashlib.sha256(request.encode("utf-8")).hexdigest() == row["sha256"]
        assert len(request) == row["unicode_characters"] <= 18000
        assert not row["file"].startswith("/")


def test_unknown_is_separate_from_failure_and_reduces_coverage() -> None:
    """未知预标被隔离，未知预测只降低覆盖率。"""
    metrics = score_dimension(
        ["pass", "condition", "unknown", "pass", "value_unit"],
        ["pass", "unsupported", "unsupported", "unknown", "pass"],
    )

    assert metrics["reference_known"] == 4
    assert metrics["reference_unknown"] == 1
    assert metrics["decided"] == 3
    assert metrics["missed_judgments"] == 1
    assert metrics["coverage"] == 0.75
    assert metrics["exact_correct"] == 1
    assert metrics["strict_reason_agreement"] == 1 / 3
    assert metrics["binary_agreement"] == 2 / 3
    assert metrics["false_accepts"] == 1
    assert metrics["false_rejects"] == 0
    assert metrics["unknown_correct"] == 0
    assert metrics["unknown_overconfident"] == 1


def test_four_trial_scoring_normalizes_reverse_order_and_drops_invalid_run() -> None:
    """反序按题目映射回去，非法响应整轮记缺测且不回显原文。"""
    cases = json.loads(DATA_PATH.read_text(encoding="utf-8"))["cases"]
    references = {case["item"]["question"]: case["reference"] for case in cases}
    observations: dict[str, Observation] = {}
    for request_key, packet in build_packets().items():
        response = {"marks": [references[item["question"]] for item in packet["items"]]}
        observations[request_key] = Observation(
            "completed", json.dumps(response, ensure_ascii=False)
        )

    observations["request-04"] = Observation("completed", "not-json private-marker")
    report = evaluate_observations(observations)

    assert report["unique_cases"] == 25
    assert report["planned_case_trials"] == 100
    assert report["valid_case_trials"] == 75
    assert report["valid_mark_cells"] == 288
    assert report["full_comparison_available"] is False
    assert report["trial_status"]["request-04"] == {
        "status": "missing_unknown",
        "cause": "invalid_response",
        "reason": "malformed_json",
        "cost": "unknown",
    }
    assert (
        report["per_trial"]["request-01"]["dimensions"]["citation"]["strict_reason_agreement"] == 1
    )
    assert (
        report["per_trial"]["request-02"]["dimensions"]["citation"]["strict_reason_agreement"] == 1
    )
    assert report["per_trial"]["request-02"]["dimensions"]["citation"]["unknown_correct"] == 2
    assert "private-marker" not in json.dumps(report)


def test_marks_only_parser_rejects_duplicate_keys_and_extra_content() -> None:
    """仅 marks 列表接受严格题数和键集，重复键与回显字段整轮无效。"""
    packet = build_packets()["request-01"]
    base = {"marks": [dict.fromkeys(item["marks"], "pass") for item in packet["items"]]}
    wrong_count = {"marks": base["marks"][:-1]}
    extra_mark = json.loads(json.dumps(base))
    extra_mark["marks"][0]["question"] = "should not be echoed"
    observations = {
        "request-01": json.dumps({**base, "items": []}),
        "request-02": json.dumps(wrong_count),
        "request-03": json.dumps(extra_mark),
        "request-04": '{"marks":[],"marks":[]}',
    }

    report = evaluate_observations(observations)

    expected_reasons = {
        "request-01": "root_shape",
        "request-02": "item_count",
        "request-03": "mark_keys",
        "request-04": "duplicate_key",
    }
    for request_key, reason in expected_reasons.items():
        assert report["trial_status"][request_key] == {
            "status": "missing_unknown",
            "cause": "invalid_response",
            "reason": reason,
            "cost": "unknown",
        }
    assert report["full_comparison_available"] is False


def test_all_unknown_trials_do_not_create_a_rubric_gain_or_order_conclusion() -> None:
    """全 unknown 不得伪造旧量表零分、候选增益或无顺序效应。"""
    observations = {
        request_key: json.dumps(
            {"marks": [dict.fromkeys(item["marks"], "unknown") for item in packet["items"]]}
        )
        for request_key, packet in build_packets().items()
    }

    report = evaluate_observations(observations)
    detailed = report["per_rubric"]["new"]["dimensions"]["citation"]

    assert report["full_comparison_available"] is True
    assert detailed["coverage"] == 0
    assert detailed["strict_reason_agreement"] is None
    assert detailed["unknown_correct"] == 4
    assert report["threshold_assessment"]["status"] == "not_assessable_insufficient_decisions"
    assert report["threshold_assessment"]["strict_reason_gain"] is None
    assert report["threshold_assessment"]["improvement_flag"] is None
    assert report["order_sensitivity"]["new"]["status"] == "not_assessable_insufficient_decisions"


def test_complete_valid_batch_computes_order_sensitivity() -> None:
    """完整四轮都得到金标短码时，正反序差值会被实际复算。"""
    report = evaluate_observations(_gold_responses())

    assert report["full_comparison_available"] is True
    assert report["order_sensitivity"]["old"]["status"] == "within_threshold"
    assert report["order_sensitivity"]["new"]["status"] == "within_threshold"
    assert report["order_sensitivity"]["new"]["absolute_differences"] == {
        "coverage": 0,
        "binary_agreement": 0,
        "strict_reason_agreement": 0,
    }


def test_order_difference_over_five_points_is_flagged() -> None:
    """正反序的引用分差超过预登记阈值时明确标记敏感。"""
    observations = _gold_responses()
    changed = json.loads(observations["request-01"])
    for item_index, mark_key in ((0, "citation.1.1"), (0, "citation.1.2"), (1, "citation.1.1")):
        changed["marks"][item_index][mark_key] = "unsupported"
    observations["request-01"] = json.dumps(changed, ensure_ascii=False)

    report = evaluate_observations(observations)

    old_order = report["order_sensitivity"]["old"]
    assert old_order["status"] == "order_sensitive"
    assert old_order["absolute_differences"]["strict_reason_agreement"] > 0.05
    assert old_order["exceeded"] is True


def test_detailed_rule_gain_requires_decisions_and_meets_registered_margin() -> None:
    """候选的可判严格增益达到阈值才出现诊断改进标记。"""
    packets = build_packets()
    observations = _gold_responses()
    for request_key in ("request-01", "request-04"):
        observations[request_key] = json.dumps(
            {
                "marks": [
                    dict.fromkeys(item["marks"], "pass") for item in packets[request_key]["items"]
                ]
            }
        )

    report = evaluate_observations(observations)

    assert report["threshold_assessment"]["status"] == "diagnostic_threshold_met"
    assert report["threshold_assessment"]["strict_reason_gain"] >= 0.05
    assert report["threshold_assessment"]["improvement_flag"] is True


def test_response_over_character_cap_is_rejected_as_a_whole() -> None:
    """超长响应被整轮拒收，不截断也不尝试解析子串。"""
    report = evaluate_observations({"request-01": " " * 8001})

    assert report["trial_status"]["request-01"] == {
        "status": "missing_unknown",
        "cause": "invalid_response",
        "reason": "response_character_limit",
        "cost": "unknown",
    }
