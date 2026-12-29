"""原生轨迹证据在现场和归档两个边界都要可核对。"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "eval")]

from eval.research_goal import DATA  # noqa: E402
from eval.trace_replay_checks import inject, native_receipt  # noqa: E402
from eval.trace_replay_flow import capture  # noqa: E402


def test_native_receipt_rejects_corrupted_real_turn(tmp_path: Path) -> None:
    """单次真实执行，独立注入坏帧、错链、截断和缺失回执。"""
    record = asyncio.run(capture(tmp_path, "approve", json.loads(DATA.read_bytes())))
    history = {k: v for k, v in record["detail"].items() if k != "nodes"}
    receipt = native_receipt(record, history)
    assert receipt["run_id"] == history["run_id"]
    for defect in (
        "lost_frame",
        "lost_tail",
        "duplicate_frame",
        "broken_parent",
        "wrong_run",
        "missing_detail",
        "missing_export",
        "truncated",
        "unconfirmed",
        "missing_done",
        "duplicate_done",
        "wrong_terminal",
        "write_failure",
        "dropped_node",
        "duplicate_span",
        "lost_read",
    ):
        with pytest.raises(ValueError):
            native_receipt(inject(record, defect), history)
    with pytest.raises(ValueError):
        native_receipt(record, history | {"run_id": "a" * 12})
