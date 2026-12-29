"""负控的独立候选规模登记。只依赖已通过题次计划校验的任务集合。"""

from collections.abc import Iterable

from qa_lib.attribution import Row, require
from qa_lib.metric_types import Bounds

_CHECK = "memory.check.v1"
_DEV = "memory.dev_104.v1"
_BLIND = "memory.blind_40.v1"
# 固定数据集内无目标题的 len(older)，按 #71 已核验的 task_id 升序。
# 返回组和回退组保留全部题次，含缺返与排除，禁止只按已计分子集对齐。
_BLIND_SIZES = (6, 7, 6, 8, 8, 7, 6, 7, 9, 6, 8, 7, 9, 9, 8)
_SIZES = {
    _CHECK: (4, 4, 5, 5),
    _DEV: (
        6,
        7,
        5,
        6,
        8,
        6,
        7,
        8,
        7,
        6,
        9,
        6,
        6,
        6,
        5,
        6,
        5,
        6,
        6,
        5,
        4,
        4,
        5,
        5,
        7,
        7,
        8,
        6,
        7,
        7,
        7,
        8,
        8,
        7,
    ),
    _BLIND: _BLIND_SIZES,
    _BLIND + ".returned": _BLIND_SIZES,
    _BLIND + ".fallback": _BLIND_SIZES,
}
LEGACY = {(_CHECK, "memory"), (_BLIND, "208dbaa")}
SCALARS = {
    (dataset, key): Bounds(0, upper, integer=True)
    for dataset, sizes in _SIZES.items()
    for key, upper in (
        ("targets", {_CHECK: 18, _BLIND: 33}.get(dataset, 0)),
        ("picked", 3),
        ("hits", 2),
        ("candidates", max(sizes)),
    )
}


def candidate_sizes(dataset: str, controls: Iterable[str]) -> dict[str, int]:
    """按身份恢复固定候选规模，不读取本机原始材料。"""
    return dict(zip(sorted(controls), _SIZES[dataset], strict=True))


def check_selection(key: tuple[str, str], status: str, m: Row, size: int | None) -> str:
    """核验无目标题的读数与声明。旧两组允许沿用三项协议。"""
    legacy = key in LEGACY
    if "candidates" in m:
        require(m.keys() == {"targets", "picked", "hits", "candidates"})
        require(m["candidates"] == size)
    else:
        require(legacy and m.keys() == {"targets", "picked", "hits"})
    require(all(type(n) is int for n in m.values()))
    require(m["targets"] == m["hits"] == 0)
    limit = 3 if key[1] in {"last_five", "naive_last_five"} else 2
    require(0 <= m["picked"] <= min(limit, m.get("candidates", limit)))
    require(status == ("passed" if m["picked"] == 0 else "failed"))
    return "memory_counts" if legacy else "memory_selection"
