"""预留独立逐题核验。尚无复算依据的指标一律留缺。"""

from qa_lib.metric_types import Bounds, Groups, Reading

SCALARS: dict[tuple[str, str], Bounds] = {}


def recompute(suite: str, groups: Groups) -> dict[str, Reading]:
    """不从汇总补值。"""
    del suite, groups
    return {}
