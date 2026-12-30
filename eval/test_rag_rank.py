"""Reconstruction checks on a toy corpus without inference or model downloads."""

import sys
from importlib import import_module
from pathlib import Path

import pytest

sys.path[:0] = [
    str(Path(__file__).resolve().parent),
    str(Path(__file__).resolve().parents[1] / "backend/src"),
]
bm25_rank = import_module("quill_agent.retrieval.bm25").bm25_rank

np = pytest.importorskip("numpy")
pytest.importorskip("onnxruntime")
rank = import_module("rag_rank")
Index, convex, rrf = rank.Index, rank.convex, rank.rrf


def test_production_equivalence() -> None:
    """Reusable postings match public BM25 and weighted RRF matches the 1-based formula."""
    docs = {"2": "E-5 论文", "10": "E-5 论文", "3": "Other"}
    index = Index(docs, np.ones((3, 384)))
    a, b = index.retrieve("论文 e-5", np.ones(384))
    assert a == bm25_rank(list(docs.items()), "论文 e-5", top_k=40)
    assert [doc for doc, _ in b] == ["10", "2", "3"]
    assert rrf(a, b) == [("10", 0.3 / 61 + 0.7 / 61), ("2", 0.3 / 62 + 0.7 / 62), ("3", 0.7 / 63)]
    dense = [(str(i), float(40 - i)) for i in range(40)]
    assert [d for d, _ in rrf([("only", 100.0)], dense)] == [d for d, _ in dense]


def test_convex_ties_and_absence() -> None:
    """Keep zero-score union members, normalize constant branches to one."""
    assert convex([("2", 5.0), ("10", 5.0)], [("3", 9.0), ("4", 6.0)], 0.5) == [
        ("10", 0.5),
        ("2", 0.5),
        ("3", 0.5),
        ("4", 0.0),
    ]
    assert convex([], [("a", -2.0)], 0.3) == [("a", 0.7)]
