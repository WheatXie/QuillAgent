"""当前动作与终态评分。只核对两个判分维度，不约束工具调用顺序。"""

import json
from hashlib import sha256

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.catalog import REPO_ROOT

_DATA = "eval/datasets/state-trials.v1.json"
_SHA = "9ba7bd3b3d2fee15614959a298988bb7b0ddd052dc12dffff222f861c3a942b3"


def _verdict(part: Row) -> bool:
    violations = part["violations"]
    require(isinstance(violations, list) and all(isinstance(v, str) for v in violations))
    require(part["passed"] is (not violations))
    return part["passed"]


def _row(case: Row, spec: Row) -> Row:
    control = "defect_type" in spec
    require(case["negative_control"] is control and case["expected_grade_pass"] is (not control))
    trajectory, outcome = _verdict(case["trajectory"]), _verdict(case["outcome"])
    passed = trajectory and outcome
    require(case["grade_passed"] is passed)
    if control:
        require(case["defect_type"] == spec["defect_type"])
        passed = (
            not passed
            and trajectory is spec["expected_trajectory_pass"]
            and outcome is spec["expected_outcome_pass"]
        )
    require(case["passed"] is passed)
    row: Row = {"task_id": spec["id"], "status": "passed" if passed else "failed"}
    if passed and spec.get("outcome_spec", {}).get("answer_equals") in {
        "NO_EVIDENCE_REPLY",
        "UNVERIFIED_REPLY",
    }:
        row["status"] = "abstained_correct"
    if not passed:
        row["failure"] = {
            "earliest_stage": "grading" if control else "other",
            "evidence_sha256": digest(case),
            "unknown_items": [] if control else ["grading"],
        }
    return row


def _state(report: Row) -> list[Group]:
    raw = (REPO_ROOT / _DATA).read_bytes()
    if sha256(raw).hexdigest() != _SHA:
        raise Gap("fingerprint_mismatch")
    data = json.loads(raw)
    require(report["schema_version"] == data["schema_version"] and report["dataset"] == _DATA)
    require(report["execution_mode"] == "offline_scripted_model")
    specs = {s["id"]: s for s in data["trials"] + data["negative_controls"]}
    controls = {s["id"]: s["defect_type"] for s in data["negative_controls"]}
    cases = report["cases"]
    require(isinstance(cases, list) and len(cases) == len(specs))
    rows = [_row(case, specs[case["id"]]) for case in cases]
    return [
        Group(
            "state-trials.v1",
            _SHA,
            "v1",
            "scripted.v1",
            "synthetic",
            dict.fromkeys(specs, 1),
            rows,
            controls,
        )
    ]


ADAPTERS = {"agent-state": Adapter(_state, 15, "synthetic")}
