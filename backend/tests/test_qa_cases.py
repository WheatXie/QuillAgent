"""逐题产物只收录登记判据，执行、质量与归档互相独立。"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


def test_state_current_trials_are_separate_from_history(tmp_path: Path) -> None:
    """仅本次真实脚本运行有逐题证据，不把负控或归档汇总混入常规题。"""
    plan = build_plan(SelectionRequest(evals=("agent-state",)))
    code, report = execute_plan(plan, out_root=tmp_path)
    assert code == 0
    step = report["steps"][0]
    assert step["metrics"] and "candidate_gate" not in report
    assert report["coverage"]["agent-state"]["per_case_available"]
    index = step["case_summary"]
    assert index["history"] == {"baseline_id": "agent-state-v1", "reason": "aggregate_only"}
    directory = Path(report["report_dir"])
    (group,) = json.loads((directory / index["path"]).read_text())["groups"]
    summary = group["summary"]
    assert summary == index["groups"][0]["summary"]
    assert summary["unique_cases"] == summary["total_trials"] == summary["eligible"] == 15
    assert summary["regular"]["passed"] == 11
    assert summary["negative_controls"]["passed"] == 4
    assert group["controls"]["neg_forged_citation_leaked"] == "legacy_forged_citation_leak"
    assert group["ledger"]["run"]["source"] == "synthetic"
    assert group["grading_source"] == "local_execution"
    assert len(group["ledger"]["rows"]) == 15
    assert "neg_legacy_note_overwrite" not in json.dumps(report)
    for path in directory.rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert all(
                term not in text for term in ["FlashAttention", "[E99]", "final_answer", "call_id"]
            )
