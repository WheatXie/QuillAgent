"""独立逐题复算的数据契约，业务模块不可接触本次汇总。"""

from dataclasses import dataclass
from typing import Literal

from qa_lib.attribution import Row

type Groups = dict[tuple[str, str], list[Row]]


@dataclass(frozen=True)
class Reading:
    """独立算出的值与实际分母，来源和核验层级互相独立。"""

    value: int | float
    denominator: int | None
    level: Literal["trial", "scalar", "frozen"]
    source: Literal["current", "frozen_replay"] = "current"


@dataclass(frozen=True)
class Bounds:
    """新增观测的闭区间，按数据集和字段登记。"""

    lower: int | float
    upper: int | float
    integer: bool = False
