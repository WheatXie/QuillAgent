"""Regression checks for position-based PDF diagnostics, independent of answer generation."""

import sys
from importlib import import_module
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend/src"))
import rag_transfer as transfer


def test_position_and_clipping() -> None:
    """Same-paper distractors and partial spans do not count as preserved quotes."""
    entries = [
        ["P001:9:0", 900, 150, 200, 100, 105],
        ["P001:8:0", 900, 0, 201, 101, 101],
        ["P002:9:0", 900, 0, 202, 102, 102],
    ]
    result = transfer.measure(["P001:9", 400, 600], entries)
    assert (result["paper"], result["page"], result["full"]) == (1, 1, 1)
    assert (result["prefix"], result["query"], result["gained"]) == (0, 1, 1)
    assert (result["redundant"], result["off_target"], result["wrong_page"]) == (1, 1, 1)
    assert result["clip_chars"] == 1350
    assert result["query_tokens"] == 308
    assert transfer.measure(["P001:9", 100, 450], entries)["net"] == -1
    assert not transfer.measure(["P001:9", 600, 901], entries)["full"]
    assert not transfer.measure(["P001:9", 50, 200], entries[1:])["page"]
    assert not transfer.measure(["P001:9", 1, 20], [])["full"]
    with pytest.raises(ValueError):
        transfer.measure(["P001:9", 10, 50], entries + entries[:1])


def test_literal_tie_and_windows() -> None:
    """No substring match inside longer words, no extra tail after a page-end."""
    pytest.importorskip("numpy")
    pytest.importorskip("onnxruntime")
    mod = import_module("rag_transfer_rebuild")
    texts = {"P:1": "a" * 900, "P:2": "b" * 901, "P:3": "c" * 1580}
    docs = mod.windows(texts)
    assert list(map(len, docs.values())) == [900, 900, 221, 900, 900]
    assert mod.best_start("abc", " " * 500 + "ABCDEF") == 0
    assert mod.best_start("ABC abc", " " * 500 + "abc " + " " * 50) == 53
    assert mod.best_start("abc", "abc" + " " * 500 + "abc") == 0
    assert mod.best_start("x", "short x") == 0
    assert mod.best_start("abc", "abc" + " " * 500 + "abc abc") == 60


def test_disjoint_transfer() -> None:
    """Each collection stays separate and query-aware clipping cannot exceed the original."""
    data = transfer.replay()
    assert data["corpus"] == {"pdfs": 85, "pages": 2220, "windows": 10898}
    assert data["weight"] == 0.5
    assert data["D"]["queries"] == 16 and data["H"]["queries"] == 32
    assert len(data["H_domains"]) == 8
    for split in (data["D"], data["H"], *data["H_domains"].values()):
        for row in split["systems"].values():
            assert row["query"] <= row["full"] <= row["page"] <= row["paper"] <= split["queries"]
            assert row["net"] == row["gained"] - row["lost"]
            assert row["net"] == row["query"] - row["prefix"]
            assert row["clip_chars"] <= 450 * row["windows"]
