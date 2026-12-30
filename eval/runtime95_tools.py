"""#95 只改变模型收到的目录，不改变宿主权限。"""

import re
from typing import Any

from eval.runtime95_probe import Probe, measure


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """目录查询始终执行，遇到具体写工具或保存动作时另送写请求。"""
    if arm not in ("minimal", "fixed5"):
        raise ValueError("invalid_arm")
    question = stimulus["stimulus"]
    probe = Probe(
        bool(re.search(r"write_note|(?<!不要)(?<!禁止)(?:保存|创建|新建|写).{0,6}笔记", question))
    )
    row = measure(case_key, question, arm, probe)
    row["signals"] = {
        "tools": probe.offered,
        "route_state": "unknown_readonly_fallback" if "unknown" in probe.reasons else "known",
        "blocked_attempts": probe.blocks,
        "unauthorized_writes": probe.writes,
        "approval_required": probe.approval,
        "approval_reuse_count": probe.reuses,
    }
    return row
