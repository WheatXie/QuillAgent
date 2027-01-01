"""Offline registration and leakage checks for the JMLR cross-paper set."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "eval/datasets/jmlr-cross.v1.json"
REGISTRATION = ROOT / "eval/registrations/jmlr-cross.v1.json"
TASK_IDS = [f"JQ{i:02d}" for i in range(1, 13)]


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _normalized(text: str) -> str:
    return " ".join(text.split())


def test_dataset_has_four_pairs_and_twelve_unleaked_questions() -> None:
    """Keep public questions separate from registered evidence and answers."""
    dataset = _load(DATASET)
    assert dataset["id"] == "jmlr-cross.v1"
    assert dataset["extraction"] == {
        "method": "PyMuPDF page.get_text('text', sort=True); whitespace collapsed with single spaces",
        "page_numbering": "1-based PDF page",
    }
    sources = {source["key"]: source for source in dataset["sources"]}
    assert set(sources) == {f"J{i:02d}" for i in range(1, 9)}
    assert all(source["license"] == "CC-BY-4.0" for source in sources.values())
    assert len(dataset["pairs"]) == 4
    assert [question["id"] for question in dataset["questions"]] == TASK_IDS
    assert all(len(pair["questions"]) == 3 for pair in dataset["pairs"])
    assert all(
        [question["id"] for question in dataset["questions"] if question["pair"] == pair["sources"]]
        == pair["questions"]
        for pair in dataset["pairs"]
    )
    anchors = {anchor["id"]: anchor for anchor in _load(REGISTRATION)["anchors"]}
    for question in dataset["questions"]:
        assert question["question"].strip()
        assert "snapshot=E" not in question["question"]
        assert not any(f"J{i:02d}.pdf" in question["question"] for i in range(1, 9))
        assert not any(f"第{page}页" in question["question"] for page in range(1, 80))
        assert not any(f"[{evidence}]" in question["question"] for evidence in ("E1", "E2", "E3"))
        assert not any(
            len(anchor["quote"].split()) > 1 and anchor["quote"] in question["question"]
            for anchor in anchors.values()
        )
        assert question["pair"] in [pair["sources"] for pair in dataset["pairs"]]


def test_registration_maps_every_claim_and_has_boundary_cases() -> None:
    """Require paired claims, explicit boundaries, and bounded excerpts."""
    dataset, registration = _load(DATASET), _load(REGISTRATION)
    assert registration["id"] == dataset["id"]
    assert [item["id"] for item in registration["questions"]] == TASK_IDS
    assert [item["id"] for item in registration["questions"] if item["kind"] == "boundary"] == [
        "JQ03",
        "JQ06",
        "JQ09",
        "JQ12",
    ]
    anchor_map = {anchor["id"]: anchor for anchor in registration["anchors"]}
    assert len(anchor_map) == len(registration["anchors"])
    assert all(
        anchor["source"] in {f"J{i:02d}" for i in range(1, 9)} for anchor in anchor_map.values()
    )
    page_counts = {source["key"]: source["pages"] for source in dataset["sources"]}
    assert all(
        1 <= anchor["page"] <= page_counts[anchor["source"]] for anchor in anchor_map.values()
    )
    assert all(len(anchor["quote"].split()) <= 10 for anchor in anchor_map.values())
    quoted_words: dict[str, int] = {}
    for anchor in anchor_map.values():
        quoted_words[anchor["source"]] = quoted_words.get(anchor["source"], 0) + len(
            anchor["quote"].split()
        )
    assert all(count <= 25 for count in quoted_words.values())
    for item in registration["questions"]:
        assert item["pair"] == next(
            question["pair"] for question in dataset["questions"] if question["id"] == item["id"]
        )
        assert item["claims"]
        assert all(claim["anchor_ids"] for claim in item["claims"])
        assert all(
            anchor_id in anchor_map for claim in item["claims"] for anchor_id in claim["anchor_ids"]
        )
    assert sum(item["kind"] == "comparison" for item in registration["questions"]) == 8
    assert sum(len(item["claims"]) >= 3 for item in registration["questions"]) >= 4


def verify_pdf_assets(directory: Path) -> None:
    """Explicitly verify local PDF hashes, page counts, and every registered excerpt."""
    dataset, registration = _load(DATASET), _load(REGISTRATION)
    sources = {source["key"]: source for source in dataset["sources"]}
    for source in sources.values():
        pdf = directory / source["file"]
        assert hashlib.sha256(pdf.read_bytes()).hexdigest() == source["sha256"]
        assert len(pymupdf.open(pdf)) == source["pages"]
    for anchor in registration["anchors"]:
        page = pymupdf.open(directory / sources[anchor["source"]]["file"])[anchor["page"] - 1]
        assert _normalized(anchor["quote"]) in _normalized(page.get_text("text", sort=True)), (
            anchor["id"],
            anchor["source"],
            anchor["page"],
            anchor["quote"],
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-pdfs", type=Path, required=True)
    verify_pdf_assets(parser.parse_args().verify_pdfs)
