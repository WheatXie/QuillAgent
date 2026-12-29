"""首轮盲评冻结回放的公开 CLI。"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "eval/review_order.py"


def _replay(*args: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", SCRIPT, *args], check=False, capture_output=True, text=True
    )


def test_isolated_order_replay() -> None:
    """二分一致与严格一致均排除未知，整答预标只用来评价整答。"""
    result = _replay()
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["unique_cases"] == 16 and report["trials"] == 32
    assert report["cells"] == {"model": 51, "reverse": 51}
    assert report["gap_seconds"] == 62
    assert set(report["needs_human_review"]) == set("ABCDEFGHIJKLMNOP")
    assert report["human_model"] is report["human_human"] is None
    assert report["citation_reference"] is None
    for role in ("model", "reverse"):
        assert set(report["synthetic_whole_answer"][role]) == {"complete", "supported"}
        assert report["synthetic_whole_answer"][role]["supported"]["agreed"] == 15
    for axis, expected in {
        "complete": (15, 14, 15, 1),
        "support": (15, 14, 15, 1),
        "citation": (13, 13, 16, 1),
        "refusal": (2, 2, 2, 0),
    }.items():
        pair = report["order"][axis]
        assert (
            pair["agreed"],
            pair["exact_agreed"],
            pair["eligible"],
            pair["excluded"],
        ) == expected
    citations = report["order"]["citation"]
    assert citations["kappa"] == 0.6
    assert citations["confusion"] == {
        "pass_pass": 9,
        "pass_fail": 3,
        "fail_pass": 0,
        "fail_fail": 4,
    }
    assert citations["unknown"] == ["O.citation.1.1"]
    assert citations["changes"] == {
        "D.citation.1.1": ["pass", "value_unit"],
        "E.citation.1.1": ["pass", "value_unit"],
        "P.citation.1.1": ["pass", "condition"],
    }
    for axis, key in (("complete", "E.complete"), ("support", "E.support.1")):
        assert report["order"][axis]["changes"] == {key: ["unsupported", "value_unit"]}
