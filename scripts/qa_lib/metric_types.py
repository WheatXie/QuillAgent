"""独立逐题复算的数据契约，业务模块不可接触本次汇总。"""

from dataclasses import dataclass
from typing import Literal

from qa_lib.attribution import Row, require

type Groups = dict[tuple[str, str], list[Row]]


@dataclass(frozen=True)
class Reading:
    """独立算出的值与实际分母，来源和核验层级互相独立。"""

    value: int | float
    denominator: int | None
    level: Literal["trial", "scalar", "frozen"]
    source: Literal["current", "frozen_replay", "mixed"] = "current"

    def check_source(self, suite: str, key: str, sources: set[str]) -> None:
        """本次计算含合成与脚本。仅登记的返回组加本地回退兼容项允许混合。"""
        require(self.level in ("trial", "scalar", "frozen"))
        if (suite, key) == ("memory-arena-blind", "llm_or_local_exact_sets"):
            require(self.source == "mixed" and sources == {"current", "frozen_replay"})
        else:
            require(self.source in ("current", "frozen_replay") and self.source in sources)
        require(self.level != "frozen" or self.source == "frozen_replay")


@dataclass(frozen=True)
class Bounds:
    """新增观测的闭区间，按数据集和字段登记。"""

    lower: int | float
    upper: int | float
    integer: bool = False
