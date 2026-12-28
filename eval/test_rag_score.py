"""Guard the frozen SciFact split, lock, metric definitions and paired decision."""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rag_score as rs


def test_positive_ranks() -> None:
    """Zero represents missing documents, AP divides by all positives even beyond ten."""
    assert not any(rs.metrics([0, 0]).values())
    scores = rs.metrics([2, 1, 11] + [0] * 10)
    assert scores["map_cut_10"] == 2 / 13
    assert scores["P_5"] == 2 / 5
    assert scores["recall_40"] == 3 / 13
    assert scores["mrr_10"] == 1
    assert scores["complete_10"] == 0
    for bad in ([], [1, 1], [41], [-1]):
        with pytest.raises(ValueError):
            rs.metrics(bad)


def test_selection_and_transitive_links() -> None:
    """Smallest weight wins ties and the cluster sensitivity includes indirect links."""
    assert rs.choose({"q": [[1], [1]]}, [0.9, 0.1])[0] == 0.1
    assert rs._clusters([["a"], ["b", "a"], ["b"], ["c"]]) == [[0, 1, 2], [3]]


def test_registered_split() -> None:
    """The archived report commits to the complete training lock and all test ranks."""
    raw = (rs.FROZEN / "rag-scifact.json").read_bytes()
    assert (
        hashlib.sha256(raw).hexdigest()
        == "a9dca0ebd4f8e55d49b3cf32a8389acd76dfcb37251edaee30a1bfc0ce96bb65"
    )
    result = rs.replay()
    assert (result["train_queries"], result["train_judgments"]) == (809, 919)
    assert (result["queries"], result["judgments"]) == (300, 339)
    assert max(result["trec_max_error"].values()) < 1e-12
    assert result["weight"] == 0.5
    pair = result["paired"]
    assert (pair["wins"], pair["ties"], pair["losses"]) == (45, 221, 34)
    assert pair["components"] == 247
    assert pair["delta"] == pytest.approx(0.01609733567)
    assert pair["query_ci"][0] < 0 < pair["query_ci"][1]
    assert pair["cluster_ci"][0] < 0 < pair["cluster_ci"][1]
    assert pair["p"] > 0.05 and not pair["better"]
