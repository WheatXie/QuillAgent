"""保证首个命中与多篇凑齐分开统计，避免把拒答当成检索满分。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import industry_score as ind


def test_partial_pair_first_hit() -> None:
    """第一篇命中但第二篇丢失时，倒数排名仍可满分。"""
    m = ind._rank_metrics({"a", "b"}, ["a", "x", "z"])
    assert m["rr"] == 1 and m["complete"] == 0
    assert m["precision"] == 1 / 3 and m["recall"] == 0.5
    assert 0.5 < m["ndcg"] < 1
    assert not any(ind._rank_metrics({"a"}, []).values())


def test_frozen_industry_split_and_corruption() -> None:
    """复核冻结集分母并拦截重复论文。"""
    data = json.loads(ind.SNAPSHOT.read_text())
    result = ind.score(data)
    assert result["answered_pool"] == 112 and result["negative_pool"] == 16
    assert result["right_but_unsupported"] == 2
    assert result["rrf_vs_keyword"] == {"win": 6, "tie": 106, "loss": 0}
    assert result["paired_count"] == sum(result["rewrite_rrf_vs_keyword"].values())
    data["cases"][0]["top3"]["rrf"] = ["P001"] * 2
    with pytest.raises(ValueError, match="去重"):
        ind.score(data)
