"""检索与性能指标的独立逐题复算。"""

from qa_lib.attribution import require
from qa_lib.metric_types import Bounds, Groups, Reading

SCALARS: dict[tuple[str, str], Bounds] = {}


def recompute(suite: str, groups: Groups) -> dict[str, Reading]:
    """切块策略 D 只计有判定的常规题，未判干扰题留空。"""
    if suite != "chunking":
        return {}
    rows = groups["chunking.v1", "D"]
    eligible = [r for r in rows if r["reason"] is None]
    require(all(r["status"] in ("passed", "failed") for r in eligible))
    passed = sum(r["status"] == "passed" for r in eligible)
    return {"strategy_d_satisfied": Reading(passed, len(eligible), "trial")}
