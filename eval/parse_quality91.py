"""独立重建与短测 parse-quality91 合成配对 PDF。

默认只运行 synthetic-check；fast_parse / MinerU 只能经显式的 run 子命令调用。
标准答案始终来自 pre-generation 注册，不从 PDF 提取结果生成。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import itertools
import json
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, cast

import pymupdf

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
REGISTRY_PATH = EVAL_DIR / "registrations" / "parse-quality91.v1.json"
REGISTRY_ID = "parse-quality91.v1"
REGISTRY_SHA256 = "6944aaff141194e40942b772b5efe7a2c8e0a59dd9eaece9fd97f3c0e358f305"
VARIANTS = ("vector_text", "raster_scan")
REGION_FONT_SIZE = 9.5
REGION_LINE_GAP = 14.0
TEXT_TYPES = frozenset({"text", "title"})

sys.path.insert(0, str(EVAL_DIR))
sys.path.insert(0, str(ROOT / "backend" / "src"))

import convert  # noqa: E402
import mineru_api  # noqa: E402
import schema  # noqa: E402
import score  # noqa: E402
from schema import RunPayload  # noqa: E402


def _canonical(text: str) -> str:
    """Registry contract: NFC, collapsed whitespace, punctuation and case retained."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text or "")).strip()


def _load_registry() -> dict[str, Any]:
    registry_bytes = REGISTRY_PATH.read_bytes()
    if hashlib.sha256(registry_bytes).hexdigest() != REGISTRY_SHA256:
        raise ValueError("registry_fingerprint")
    registry = json.loads(registry_bytes)
    if registry.get("registration_id") != REGISTRY_ID:
        raise ValueError("registry_id")
    if registry.get("status") != "frozen-before-generation":
        raise ValueError("registry_not_frozen")
    if registry.get("truth_source", "").find("生成 PDF 或任何解析器产物反推") < 0:
        raise ValueError("truth_source_contract")
    docs = registry.get("documents")
    if not isinstance(docs, list) or len(docs) != 2:
        raise ValueError("document_count")

    seen_docs: set[str] = set()
    seen_segments: set[str] = set()
    expected_page_size = registry["pairing"]["page_size_pt"]
    source_font = pymupdf.Font("china-s")
    for doc in docs:
        doc_id = doc.get("id")
        if not isinstance(doc_id, str) or doc_id in seen_docs:
            raise ValueError("document_id")
        seen_docs.add(doc_id)
        pages = doc.get("pages")
        if not isinstance(pages, list) or len(pages) != 2:
            raise ValueError("page_count")
        order = 0
        for expected_page, page in enumerate(pages, 1):
            if page.get("page") != expected_page or not page.get("segments"):
                raise ValueError("page_order")
            for segment in page["segments"]:
                segment_id = segment.get("id")
                box = segment.get("box")
                text = segment.get("text")
                if not isinstance(segment_id, str) or segment_id in seen_segments:
                    raise ValueError("segment_id")
                if not isinstance(text, str) or not _canonical(text):
                    raise ValueError("segment_text")
                if not isinstance(box, list) or len(box) != 4:
                    raise ValueError("segment_box")
                x0, y0, x1, y1 = [float(value) for value in box]
                width, height = [float(value) for value in expected_page_size]
                if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
                    raise ValueError("segment_box_bounds")
                lines = text.splitlines()
                if any(
                    not source_font.has_glyph(ord(character))
                    for line in lines
                    for character in line
                    if not character.isspace()
                ):
                    raise ValueError("segment_font_glyph")
                if any(
                    source_font.text_length(line, cast(int, REGION_FONT_SIZE)) > x1 - x0
                    for line in lines
                ):
                    raise ValueError("segment_line_overflow")
                if y0 + 13 + max(0, len(lines) - 1) * REGION_LINE_GAP + REGION_FONT_SIZE > y1:
                    raise ValueError("segment_height_overflow")
                order += 1
                if segment.get("order") != order:
                    raise ValueError("segment_order")
                seen_segments.add(segment_id)
    if len(seen_segments) != 16:
        raise ValueError("segment_count")
    return registry


def _page_size(registry: dict[str, Any]) -> tuple[float, float]:
    width, height = registry["pairing"]["page_size_pt"]
    return float(width), float(height)


def _make_vector_pdf(doc_spec: dict[str, Any], registry: dict[str, Any], out_path: Path) -> None:
    width, height = _page_size(registry)
    document = pymupdf.open()
    for page_spec in doc_spec["pages"]:
        page = document.new_page(width=width, height=height)
        for segment in page_spec["segments"]:
            x0, y0, _, _ = [float(value) for value in segment["box"]]
            for line_index, line in enumerate(segment["text"].splitlines()):
                page.insert_text(
                    (x0, y0 + 13 + line_index * REGION_LINE_GAP),
                    line,
                    fontname="china-s",
                    fontsize=REGION_FONT_SIZE,
                    color=(0, 0, 0),
                )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(out_path, garbage=4, deflate=True)
    document.close()


def _make_scan_pdf(vector_path: Path, out_path: Path, dpi: int) -> None:
    source = pymupdf.open(vector_path)
    scan = pymupdf.open()
    scale = float(dpi) / 72.0
    for source_page in source:
        pixmap = source_page.get_pixmap(
            matrix=pymupdf.Matrix(scale, scale),
            colorspace=pymupdf.csRGB,
            alpha=False,
        )
        page = scan.new_page(width=source_page.rect.width, height=source_page.rect.height)
        page.insert_image(page.rect, pixmap=pixmap)
    scan.save(out_path, garbage=4, deflate=True)
    scan.close()
    source.close()


def generate_pairs(registry: dict[str, Any], out_dir: Path) -> dict[tuple[str, str], Path]:
    """Generate paired files from only the frozen registration and shared layout code."""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError("output_directory_not_empty")
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs: dict[tuple[str, str], Path] = {}
    dpi = int(registry["pairing"]["render_dpi"])
    for doc_spec in registry["documents"]:
        doc_id = doc_spec["id"]
        vector_path = out_dir / f"{doc_id}-vector.pdf"
        scan_path = out_dir / f"{doc_id}-scan.pdf"
        _make_vector_pdf(doc_spec, registry, vector_path)
        _make_scan_pdf(vector_path, scan_path, dpi)
        pairs[(doc_id, "vector_text")] = vector_path
        pairs[(doc_id, "raster_scan")] = scan_path
    _assert_pairs(registry, pairs)
    return pairs


def _assert_pairs(registry: dict[str, Any], pairs: dict[tuple[str, str], Path]) -> None:
    if len(pairs) != 4:
        raise ValueError("pair_count")
    for doc_spec in registry["documents"]:
        doc_id = doc_spec["id"]
        vector = pymupdf.open(pairs[(doc_id, "vector_text")])
        scan = pymupdf.open(pairs[(doc_id, "raster_scan")])
        if len(vector) != len(doc_spec["pages"]) or len(scan) != len(vector):
            raise ValueError("paired_page_count")
        for page_index in range(len(vector)):
            vector_page = vector[page_index]
            scan_page = scan[page_index]
            if not math.isclose(vector_page.rect.width, scan_page.rect.width, abs_tol=0.01):
                raise ValueError("paired_page_width")
            if not math.isclose(vector_page.rect.height, scan_page.rect.height, abs_tol=0.01):
                raise ValueError("paired_page_height")
            if not scan_page.get_images(full=True) or cast(str, scan_page.get_text()).strip():
                raise ValueError("scan_not_image_only")
        vector.close()
        scan.close()


def _gold_payload(doc_spec: dict[str, Any], registry: dict[str, Any]) -> RunPayload:
    doc_id = str(doc_spec["id"])
    width, height = _page_size(registry)
    blocks: list[schema.Block] = []
    page_sizes: dict[str, list[float]] = {}
    for page_spec in doc_spec["pages"]:
        page_number = int(page_spec["page"])
        page_sizes[str(page_number)] = [width, height]
        for index, segment in enumerate(page_spec["segments"]):
            blocks.append(
                schema.make_block(
                    doc=doc_id,
                    page=page_number,
                    index=index,
                    bbox=[float(value) for value in segment["box"]],
                    type="text",
                    text=str(segment["text"]),
                    source="pymupdf",
                )
            )
    return {
        "doc": doc_id,
        "engine": "gold",
        "tier": "-",
        "page_count": len(doc_spec["pages"]),
        "page_sizes": page_sizes,
        "elapsed_ms": 0,
        "wall_ms": 0,
        "blocks": blocks,
        "notes": [],
    }


def _box_union(boxes: list[list[float]]) -> list[float] | None:
    valid = [box for box in boxes if len(box) == 4 and box[2] > box[0] and box[3] > box[1]]
    if not valid:
        return None
    return [
        min(box[0] for box in valid),
        min(box[1] for box in valid),
        max(box[2] for box in valid),
        max(box[3] for box in valid),
    ]


def _intersects(a: list[float] | None, b: list[float]) -> bool:
    return bool(a and min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1]))


def _page_streams(payload: RunPayload) -> tuple[dict[int, str], dict[int, list[dict[str, Any]]]]:
    pages: dict[int, str] = {}
    blocks_by_page: dict[int, list[dict[str, Any]]] = {}
    for index, block in enumerate(payload["blocks"]):
        if block["type"] not in TEXT_TYPES:
            continue
        text = _canonical(block["text"])
        if not text:
            continue
        page = int(block["page"])
        existing = pages.get(page, "")
        sep = " " if existing else ""
        start = len(existing) + len(sep)
        pages[page] = existing + sep + text
        line_spans: list[dict[str, Any]] = []
        line_cursor = 0
        for line in block.get("lines", []):
            line_text = _canonical(str(line.get("text", "")))
            if not line_text:
                continue
            line_start = text.find(line_text, line_cursor)
            if line_start < 0:
                continue
            line_spans.append(
                {
                    "start": start + line_start,
                    "end": start + line_start + len(line_text),
                    "bbox": line.get("bbox"),
                }
            )
            line_cursor = line_start + len(line_text)
        blocks_by_page.setdefault(page, []).append(
            {
                "index": index,
                "start": start,
                "end": start + len(text),
                "bbox": block["bbox"],
                "lines": line_spans,
            }
        )
    return pages, blocks_by_page


def _all_occurrences(haystack: str, needle: str) -> list[int]:
    if not needle:
        return []
    found: list[int] = []
    start = 0
    while True:
        position = haystack.find(needle, start)
        if position < 0:
            return found
        found.append(position)
        start = position + max(1, len(needle))


def _evaluate_sample(
    doc_spec: dict[str, Any],
    payload: RunPayload,
    registry: dict[str, Any],
) -> dict[str, Any]:
    gold = _gold_payload(doc_spec, registry)
    gold_pages, _ = score.page_texts(gold)
    predicted_pages, block_spans = _page_streams(payload)
    tr = score.text_metrics(gold_pages, predicted_pages)["TR"]
    score_ro = score.reading_order(gold, payload, min_len=12)
    performance = score.perf_metrics(payload)

    segments = [segment for page in doc_spec["pages"] for segment in page["segments"]]
    exact_hits = 0
    missing_segments = 0
    duplicate_extra = 0
    location_hits = 0
    location_failures = 0
    line_location_hits = 0
    line_location_failures = 0
    line_location_unavailable = 0
    block_location_hits = 0
    positions: dict[str, tuple[int, int]] = {}
    segment_pages: dict[str, int] = {}
    unique_counts: dict[str, int] = {}

    for segment in segments:
        page_number = next(
            int(page["page"]) for page in doc_spec["pages"] if segment in page["segments"]
        )
        expected = _canonical(str(segment["text"]))
        page_text = predicted_pages.get(page_number, "")
        occurrences = _all_occurrences(page_text, expected)
        unique_counts[str(segment["id"])] = len(occurrences)
        if not occurrences:
            missing_segments += 1
            continue
        exact_hits += 1
        duplicate_extra += max(0, len(occurrences) - 1)
        occurrence = occurrences[0]
        spans = block_spans.get(page_number, [])
        participants = [
            span
            for span in spans
            if span["start"] < occurrence + len(expected) and span["end"] > occurrence
        ]
        first_participant = (
            min(participants, key=lambda span: int(span["index"])) if participants else None
        )
        if first_participant is not None:
            positions[str(segment["id"])] = (
                int(first_participant["index"]),
                max(0, occurrence - int(first_participant["start"])),
            )
        segment_pages[str(segment["id"])] = page_number
        segment_end = occurrence + len(expected)
        exact_line_boxes = [
            line["bbox"]
            for span in participants
            for line in span["lines"]
            if line["bbox"] and int(line["start"]) < segment_end and int(line["end"]) > occurrence
        ]
        truth_box = [float(value) for value in segment["box"]]
        block_box = _box_union([span["bbox"] for span in participants])
        if _intersects(block_box, truth_box):
            location_hits += 1
            block_location_hits += 1
        else:
            location_failures += 1
        if exact_line_boxes:
            if _intersects(_box_union(exact_line_boxes), truth_box):
                line_location_hits += 1
            else:
                line_location_failures += 1
        else:
            line_location_unavailable += 1

    ordered_pairs = 0
    order_inversions = 0
    page_order_inversions = 0
    missing_order_pairs = 0
    duplicate_order_pairs = 0
    for left, right in itertools.pairwise(segments):
        left_id = str(left["id"])
        right_id = str(right["id"])
        left_count = unique_counts.get(left_id, 0)
        right_count = unique_counts.get(right_id, 0)
        if left_count == 0 or right_count == 0:
            missing_order_pairs += 1
            continue
        if left_count != 1 or right_count != 1:
            duplicate_order_pairs += 1
            continue
        ordered_pairs += 1
        if positions[left_id] > positions[right_id]:
            order_inversions += 1
            if segment_pages[left_id] != segment_pages[right_id]:
                page_order_inversions += 1

    expected_pages = [int(page["page"]) for page in doc_spec["pages"]]
    present_pages = [page for page in expected_pages if predicted_pages.get(page, "").strip()]
    empty_pages = len(expected_pages) - len(present_pages)
    no_text = not predicted_pages
    return {
        "status": "empty_result" if no_text else "scored",
        "expected_pages": len(expected_pages),
        "pages_with_content": len(present_pages),
        "empty_pages": empty_pages,
        "missing_pages": empty_pages,
        "expected_segments": len(segments),
        "exact_text_hits": exact_hits,
        "missing_segments": missing_segments,
        "duplicate_extra_occurrences": duplicate_extra,
        "location_hits": location_hits,
        "location_failures": location_failures,
        "line_location_hits": line_location_hits,
        "line_location_failures": line_location_failures,
        "line_location_unavailable": line_location_unavailable,
        "block_location_hits": block_location_hits,
        "reading_order_pairs": ordered_pairs,
        "reading_order_total_pairs": max(0, len(segments) - 1),
        "reading_order_unscorable_pairs": missing_order_pairs + duplicate_order_pairs,
        "reading_order_missing_pairs": missing_order_pairs,
        "reading_order_duplicate_pairs": duplicate_order_pairs,
        "reading_order_inversions": order_inversions,
        "reading_order_accuracy": (
            round((ordered_pairs - order_inversions) / ordered_pairs, 6) if ordered_pairs else None
        ),
        "page_order_inversions": page_order_inversions,
        "TR_length_weighted": round(float(tr), 6),
        "score_RO": score_ro.get("RO"),
        "elapsed_ms": int(payload["elapsed_ms"]),
        "wall_ms": int(payload["wall_ms"]),
        "PERF": performance["PERF"],
    }


def _fake_payload_with_order(
    doc_spec: dict[str, Any], registry: dict[str, Any], swap_pair: bool = False
) -> RunPayload:
    gold = _gold_payload(doc_spec, registry)
    if swap_pair:
        first_page = int(doc_spec["pages"][0]["page"])
        indices = [
            index for index, block in enumerate(gold["blocks"]) if block["page"] == first_page
        ]
        gold["blocks"][indices[0]], gold["blocks"][indices[1]] = (
            gold["blocks"][indices[1]],
            gold["blocks"][indices[0]],
        )
    return gold


def _fake_payload_with_same_block_reversal(
    doc_spec: dict[str, Any], registry: dict[str, Any]
) -> RunPayload:
    """Combine the first two registered segments into one reversed text block."""
    payload = _gold_payload(doc_spec, registry)
    page_spec = doc_spec["pages"][0]
    first, second = page_spec["segments"][:2]
    page_number = int(page_spec["page"])
    first_box = [float(value) for value in first["box"]]
    second_box = [float(value) for value in second["box"]]
    merged = schema.make_block(
        doc=str(doc_spec["id"]),
        page=page_number,
        index=0,
        bbox=_box_union([first_box, second_box]) or first_box,
        type="text",
        text=f"{second['text']}\n{first['text']}",
        source="synthetic-counterexample",
    )
    payload["blocks"] = [
        merged,
        *[
            block
            for index, block in enumerate(payload["blocks"])
            if not (block["page"] == page_number and index < 2)
        ],
    ]
    return payload


def synthetic_check(registry: dict[str, Any]) -> dict[str, Any]:
    """Rebuild only the synthetic pair and prove the known counterexamples classify."""
    with tempfile.TemporaryDirectory(prefix="parse-quality91-check-") as temporary:
        generated = generate_pairs(registry, Path(temporary) / "pdfs")
        if len(generated) != 4:
            raise AssertionError("paired_fixture_count")

    doc = registry["documents"][0]
    baseline = _fake_payload_with_order(doc, registry)
    baseline_result = _evaluate_sample(doc, baseline, registry)
    expected = baseline_result["expected_segments"]
    if (
        baseline_result["exact_text_hits"] != expected
        or baseline_result["missing_segments"] != 0
        or baseline_result["duplicate_extra_occurrences"] != 0
        or baseline_result["location_hits"] != expected
        or baseline_result["reading_order_inversions"] != 0
        or baseline_result["TR_length_weighted"] != 1.0
    ):
        raise AssertionError("baseline_counterexample")

    reversed_payload = _fake_payload_with_order(doc, registry, swap_pair=True)
    reversed_result = _evaluate_sample(doc, reversed_payload, registry)
    if reversed_result["reading_order_inversions"] < 1 or "out_of_order" not in {
        item["class"] for item in _badcase_summary(reversed_result)
    }:
        raise AssertionError("order_counterexample")

    same_block_reversed = _fake_payload_with_same_block_reversal(doc, registry)
    same_block_result = _evaluate_sample(doc, same_block_reversed, registry)
    if (
        same_block_result["exact_text_hits"] != expected
        or same_block_result["reading_order_pairs"] != expected - 1
        or same_block_result["reading_order_inversions"] != 1
    ):
        raise AssertionError("same_block_order_counterexample")

    cross_page_reversed = _gold_payload(doc, registry)
    cross_page_reversed["blocks"] = [
        block for block in cross_page_reversed["blocks"] if block["page"] == 2
    ] + [block for block in cross_page_reversed["blocks"] if block["page"] == 1]
    cross_page_result = _evaluate_sample(doc, cross_page_reversed, registry)
    if cross_page_result["page_order_inversions"] != 1:
        raise AssertionError("cross_page_order_counterexample")

    missing_page = _gold_payload(doc, registry)
    missing_page["blocks"] = [block for block in missing_page["blocks"] if block["page"] != 2]
    missing_result = _evaluate_sample(doc, missing_page, registry)
    missing_classes = {item["class"] for item in _badcase_summary(missing_result)}
    if (
        missing_result["missing_pages"] != 1
        or missing_result["missing_segments"] != 4
        or missing_result["reading_order_missing_pairs"] != 4
        or missing_result["reading_order_duplicate_pairs"] != 0
        or not {"missing_page", "missing_segment"}.issubset(missing_classes)
    ):
        raise AssertionError("missing_page_counterexample")

    duplicate = _gold_payload(doc, registry)
    repeated = cast(schema.Block, dict(duplicate["blocks"][0]))
    repeated["id"] = "D1:duplicate-counterexample"
    duplicate["blocks"].append(repeated)
    duplicate_result = _evaluate_sample(doc, duplicate, registry)
    if (
        duplicate_result["exact_text_hits"] != expected
        or duplicate_result["duplicate_extra_occurrences"] != 1
        or duplicate_result["reading_order_missing_pairs"] != 0
        or duplicate_result["reading_order_duplicate_pairs"] != 1
        or "duplicate_text" not in {item["class"] for item in _badcase_summary(duplicate_result)}
    ):
        raise AssertionError("duplicate_counterexample")

    empty = _gold_payload(doc, registry)
    empty["blocks"] = []
    empty_result = _evaluate_sample(doc, empty, registry)
    if (
        empty_result["status"] != "empty_result"
        or empty_result["missing_pages"] != 2
        or "empty_result" not in {item["class"] for item in _badcase_summary(empty_result)}
    ):
        raise AssertionError("empty_counterexample")

    clean_samples = [
        _evaluate_sample(doc_spec, _gold_payload(doc_spec, registry), registry)
        for doc_spec, _variant in _sample_specs(registry)
    ]
    clean_runs = [
        {
            "sample": f"{doc_spec['id']}{'V' if variant == 'vector_text' else 'R'}",
            "status": "scored",
        }
        for doc_spec, variant in _sample_specs(registry)
    ]
    denominators = _aggregate(clean_samples, clean_runs, registry, len(clean_runs))
    if (
        denominators["document"]["completed_documents"] != 2
        or denominators["page"]["expected_pages"] != 8
        or denominators["segment"]["expected_segments"] != 32
    ):
        raise AssertionError("denominator_counterexample")

    return {
        "registration": REGISTRY_ID,
        "registration_short": REGISTRY_SHA256[:12],
        "status": "passed",
        "fixture_pairs": 4,
        "registered_documents": len(registry["documents"]),
        "registered_pages": sum(len(doc_spec["pages"]) for doc_spec in registry["documents"]),
        "registered_segments": sum(
            len(page["segments"])
            for doc_spec in registry["documents"]
            for page in doc_spec["pages"]
        ),
        "engine_run_denominators": {
            "document_variants": len(clean_runs),
            "pages": denominators["page"]["expected_pages"],
            "segments": denominators["segment"]["expected_segments"],
        },
        "negative_controls": {
            "order_swap": "detected",
            "same_block_order": "detected",
            "cross_page_order": "detected",
            "page_omission": "detected",
            "missing_order_pairs": "reported",
            "duplicate_text": "detected",
            "duplicate_order_pairs": "reported",
            "empty_result": "detected",
        },
        "result_boundary": "synthetic-only; no parser execution; no raw text or paths",
    }


def _page_sizes_of(pdf_path: Path) -> dict[str, list[float]]:
    document = pymupdf.open(pdf_path)
    sizes: dict[str, list[float]] = {}
    for index in range(len(document)):
        page = document[index]
        sizes[str(index + 1)] = [round(page.rect.width, 2), round(page.rect.height, 2)]
    document.close()
    return sizes


def _fast_worker(pdf_path: Path, raw_dir: Path, doc_id: str, payload_path: Path) -> None:
    from quill_agent.parse import fast_parse  # noqa: PLC0415

    started = time.perf_counter()
    fast_parse(pdf_path, raw_dir, file_id=doc_id, parse_revision=1)
    wall_ms = int((time.perf_counter() - started) * 1000)
    raw = json.loads((raw_dir / "blocks.json").read_text(encoding="utf-8"))
    payload = convert.from_pymupdf(raw, doc_id, _page_sizes_of(pdf_path))
    payload["wall_ms"] = wall_ms
    schema.write_run(payload_path, payload)


def _mineru_worker(
    pdf_path: Path,
    doc_id: str,
    base_url: str,
    payload_path: Path,
    timeout: float,
) -> None:
    mineru_api.DEFAULT_BASE = base_url
    started = time.perf_counter()
    blob, duration_ms = mineru_api.parse_pdf(pdf_path, tier="basic", timeout=timeout)
    wall_ms = int((time.perf_counter() - started) * 1000)
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        candidates = [name for name in archive.namelist() if name.endswith("middle_json.json")]
        if len(candidates) != 1:
            raise ValueError("middle_json_count")
        middle = json.loads(archive.read(candidates[0]))
    payload = convert.from_mineru(
        middle,
        doc_id,
        tier="basic",
        elapsed_ms=int(duration_ms),
        wall_ms=wall_ms,
    )
    schema.write_run(payload_path, payload)


def _worker_main(argv: list[str]) -> int | None:
    try:
        if len(argv) == 5 and argv[0] == "_worker_fast":
            _fast_worker(Path(argv[1]), Path(argv[2]), argv[3], Path(argv[4]))
            return 0
        if len(argv) == 6 and argv[0] == "_worker_mineru":
            _mineru_worker(
                Path(argv[1]),
                argv[2],
                argv[3],
                Path(argv[4]),
                float(argv[5]),
            )
            return 0
    except Exception:  # noqa: BLE001 worker stderr is discarded by the parent
        return 1
    return None


def _run_worker(
    command: list[str],
    payload_path: Path,
    timeout_seconds: int,
    environment: dict[str, str],
) -> tuple[RunPayload | None, str]:
    try:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=timeout_seconds,
            env=environment,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, "visible_error"
    if completed.returncode != 0 or not payload_path.is_file():
        return None, "visible_error"
    try:
        payload = schema.read_run(payload_path)
        problems = schema.validate(payload)
        if problems:
            return None, "visible_error"
        return payload, "scored"
    except Exception:  # noqa: BLE001 no exception payload or path reaches report
        return None, "visible_error"


def _sample_specs(registry: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    return [(doc_spec, variant) for doc_spec in registry["documents"] for variant in VARIANTS]


def _free_loopback_port(port: int) -> bool:
    if not 1 <= port <= 65535 or port == 8010:
        return False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _isolated_environment(tmp_root: Path) -> dict[str, str]:
    home = tmp_root / "home"
    temporary = tmp_root / "tmp"
    cache = tmp_root / "cache"
    for path in (home, temporary, cache):
        path.mkdir(parents=True, exist_ok=True)
    return {
        **os.environ,
        "HOME": str(home),
        "TMPDIR": str(temporary),
        "XDG_CACHE_HOME": str(cache),
        "HF_HOME": str(cache / "huggingface"),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "MINERU_DEVICE_MODE": "cpu",
        "PYTHON_DOTENV_DISABLED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _start_mineru(
    port: int, tmp_root: Path, startup_timeout: int
) -> subprocess.Popen[bytes] | None:
    command = ["bash", str(ROOT / "scripts" / "mineru.sh"), "--port", str(port)]
    try:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=_isolated_environment(tmp_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None
    mineru_api.DEFAULT_BASE = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + startup_timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return None
        try:
            result = mineru_api.health()
            if result:
                return process
        except Exception:  # noqa: BLE001 ignore only until startup deadline
            time.sleep(1)
    _stop_service(process)
    return None


def _stop_service(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _run_engine(
    registry: dict[str, Any],
    engine: str,
    port: int | None,
) -> dict[str, Any]:
    budget = registry["budget"]
    work_temp = tempfile.TemporaryDirectory(prefix="parse-quality91-run-")
    tmp_root = Path(work_temp.name)
    pdf_dir = tmp_root / "pdfs"
    pairs = generate_pairs(registry, pdf_dir)
    sample_specs = _sample_specs(registry)
    attempted = 0
    results: list[dict[str, Any]] = []
    measured: list[dict[str, Any]] = []
    service: subprocess.Popen[bytes] | None = None
    stop_after_failure = False
    engine_start = time.monotonic()
    batch_budget = int(budget["fast_parse"]["batch_wall_seconds"])
    if engine == "mineru_basic":
        batch_budget = int(budget["mineru_basic"]["batch_wall_seconds"])

    if engine == "mineru_basic":
        if port is None or not _free_loopback_port(port):
            return _not_run_result(registry, engine, sample_specs, work_temp)
        service = _start_mineru(port, tmp_root, int(budget["mineru_basic"]["startup_wall_seconds"]))
        if service is None:
            _stop_service(service)
            return _not_run_result(registry, engine, sample_specs, work_temp)

    try:
        for doc_spec, variant in sample_specs:
            doc_id = str(doc_spec["id"])
            code = f"{doc_id}{'V' if variant == 'vector_text' else 'R'}"
            if stop_after_failure:
                results.append({"sample": code, "status": "not_run", "failure_class": "not_run"})
                continue
            pdf = pairs[(doc_id, variant)]
            payload_path = tmp_root / f"{code}.payload.json"
            if engine == "fast_parse":
                one_timeout = int(budget["fast_parse"]["per_file_wall_seconds"])
                command = [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "_worker_fast",
                    str(pdf),
                    str(tmp_root / f"{code}.raw"),
                    code,
                    str(payload_path),
                ]
            else:
                one_timeout = int(budget["mineru_basic"]["per_file_wall_seconds"])
                command = [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "_worker_mineru",
                    str(pdf),
                    code,
                    f"http://127.0.0.1:{port}",
                    str(payload_path),
                    str(max(1, one_timeout - 15)),
                ]
            remaining = batch_budget - (time.monotonic() - engine_start)
            if remaining <= 0:
                stop_after_failure = True
                results.append({"sample": code, "status": "not_run", "failure_class": "not_run"})
                continue
            one_timeout = min(one_timeout, max(1, int(remaining)))
            attempted += 1
            payload, status = _run_worker(
                command,
                payload_path,
                one_timeout,
                _isolated_environment(tmp_root),
            )
            if status != "scored" or payload is None:
                results.append({"sample": code, "status": status, "failure_class": status})
                stop_after_failure = True
                continue
            sample_metrics = _evaluate_sample(doc_spec, payload, registry)
            measured.append(sample_metrics)
            results.append(
                {
                    "sample": code,
                    "status": sample_metrics["status"],
                    "metrics": _sample_metrics_payload(sample_metrics),
                    "badcases": _badcase_summary(sample_metrics),
                }
            )
    finally:
        _stop_service(service)
        work_temp.cleanup()

    if any(item["status"] in {"visible_error", "not_run"} for item in results) and attempted:
        status = "partial"
    elif all(item["status"] == "not_run" for item in results):
        status = "not_run"
    else:
        status = "scored"
    return {
        "registration": REGISTRY_ID,
        "registration_short": REGISTRY_SHA256[:12],
        "engine": engine,
        "status": status,
        "planned_runs": len(sample_specs),
        "attempted_runs": attempted,
        "not_run": sum(item["status"] == "not_run" for item in results),
        "samples": results,
        "metrics": _aggregate(measured, results, registry, attempted),
        "product_gate": "none",
    }


def _not_run_result(
    registry: dict[str, Any],
    engine: str,
    sample_specs: list[tuple[dict[str, Any], str]],
    work_temp: tempfile.TemporaryDirectory[str],
) -> dict[str, Any]:
    work_temp.cleanup()
    samples = [
        {
            "sample": f"{doc_spec['id']}{'V' if variant == 'vector_text' else 'R'}",
            "status": "not_run",
            "failure_class": "not_run",
        }
        for doc_spec, variant in sample_specs
    ]
    return {
        "registration": REGISTRY_ID,
        "registration_short": REGISTRY_SHA256[:12],
        "engine": engine,
        "status": "not_run",
        "planned_runs": len(samples),
        "attempted_runs": 0,
        "not_run": len(samples),
        "samples": samples,
        "metrics": _aggregate([], samples, registry, 0),
        "product_gate": "none",
    }


def _sample_metrics_payload(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "document": {
            "reading_order_pairs": item["reading_order_pairs"],
            "reading_order_total_pairs": item["reading_order_total_pairs"],
            "reading_order_unscorable_pairs": item["reading_order_unscorable_pairs"],
            "reading_order_missing_pairs": item["reading_order_missing_pairs"],
            "reading_order_duplicate_pairs": item["reading_order_duplicate_pairs"],
            "reading_order_inversions": item["reading_order_inversions"],
            "reading_order_accuracy": item["reading_order_accuracy"],
            "reading_order_primary_basis": "global block index, then normalized offset within block",
            "page_order_inversions": item["page_order_inversions"],
            "score_RO_block_level": item["score_RO"],
            "elapsed_ms": item["elapsed_ms"],
            "wall_ms": item["wall_ms"],
            "PERF_seconds": item["PERF"],
        },
        "page": {
            "expected_pages": item["expected_pages"],
            "pages_with_content": item["pages_with_content"],
            "empty_pages": item["empty_pages"],
            "missing_pages": item["missing_pages"],
            "TR_length_weighted": item["TR_length_weighted"],
        },
        "segment": {
            "expected_segments": item["expected_segments"],
            "exact_text_hits": item["exact_text_hits"],
            "missing_segments": item["missing_segments"],
            "duplicate_extra_occurrences": item["duplicate_extra_occurrences"],
            "location_primary_basis": "union of intersecting text/title block rectangles",
            "location_hits": item["location_hits"],
            "location_failures": item["location_failures"],
            "line_location_hits": item["line_location_hits"],
            "line_location_failures": item["line_location_failures"],
            "line_location_unavailable": item["line_location_unavailable"],
            "line_location_basis": "supplemental union of matched line rectangles",
            "block_location_hits": item["block_location_hits"],
        },
    }


def _badcase_summary(item: dict[str, Any]) -> list[dict[str, Any]]:
    counts = {
        "empty_result": int(item["status"] == "empty_result"),
        "missing_page": int(item["missing_pages"]),
        "missing_segment": int(item["missing_segments"]),
        "duplicate_text": int(item["duplicate_extra_occurrences"]),
        "out_of_order": int(item["reading_order_inversions"]),
        "location_failure": int(item["location_failures"]),
    }
    return [{"class": name, "count": count} for name, count in counts.items() if count]


def _aggregate(
    samples: list[dict[str, Any]],
    run_results: list[dict[str, Any]],
    registry: dict[str, Any],
    attempted_runs: int,
) -> dict[str, Any]:
    by_doc: dict[str, list[str]] = {str(doc["id"]): [] for doc in registry["documents"]}
    docs_by_id = {str(doc["id"]): doc for doc in registry["documents"]}

    def _run_denominator(result: dict[str, Any], key: str) -> int:
        doc_spec = docs_by_id.get(str(result["sample"])[:-1])
        if doc_spec is None:
            return 0
        if key == "pages":
            return len(doc_spec["pages"])
        segments = sum(len(page["segments"]) for page in doc_spec["pages"])
        if key == "segments":
            return segments
        return max(0, segments - 1)

    for result in run_results:
        code = str(result["sample"])
        doc_id = code[:-1]
        if doc_id in by_doc:
            by_doc[doc_id].append(str(result["status"]))

    completed_docs = sum(
        len(by_doc[doc_id]) == len(VARIANTS)
        and all(status in {"scored", "empty_result"} for status in by_doc[doc_id])
        for doc_id in by_doc
    )
    failed_docs = sum("visible_error" in statuses for statuses in by_doc.values())
    not_run_docs = sum(
        len(statuses) == len(VARIANTS) and all(status == "not_run" for status in statuses)
        for statuses in by_doc.values()
    )
    partial_docs = len(by_doc) - completed_docs - failed_docs - not_run_docs
    all_empty_docs = sum(
        len(statuses) == len(VARIANTS) and all(status == "empty_result" for status in statuses)
        for statuses in by_doc.values()
    )
    completed_results = [
        result for result in run_results if result["status"] in {"scored", "empty_result"}
    ]
    document_tr: dict[str, list[float]] = {doc_id: [] for doc_id in by_doc}
    for sample, result in zip(samples, completed_results, strict=False):
        doc_id = str(result["sample"])[:-1]
        if doc_id in document_tr:
            document_tr[doc_id].append(float(sample["TR_length_weighted"]))
    sample_tr_values = [float(item["TR_length_weighted"]) for item in samples]
    document_tr_means = {
        doc_id: sum(values) / len(values) for doc_id, values in document_tr.items() if values
    }
    not_run_runs = sum(result["status"] == "not_run" for result in run_results)
    visible_error_runs = sum(result["status"] == "visible_error" for result in run_results)
    empty_result_runs = sum(result["status"] == "empty_result" for result in run_results)
    planned_page_observations = sum(_run_denominator(item, "pages") for item in run_results)
    planned_segment_observations = sum(_run_denominator(item, "segments") for item in run_results)
    planned_order_pairs = sum(_run_denominator(item, "order_pairs") for item in run_results)
    not_run_page_observations = sum(
        _run_denominator(item, "pages") for item in run_results if item["status"] == "not_run"
    )
    failed_page_observations = sum(
        _run_denominator(item, "pages") for item in run_results if item["status"] == "visible_error"
    )
    not_run_segment_observations = sum(
        _run_denominator(item, "segments") for item in run_results if item["status"] == "not_run"
    )
    failed_segment_observations = sum(
        _run_denominator(item, "segments")
        for item in run_results
        if item["status"] == "visible_error"
    )
    not_run_order_pair_observations = sum(
        _run_denominator(item, "order_pairs") for item in run_results if item["status"] == "not_run"
    )
    failed_order_pair_observations = sum(
        _run_denominator(item, "order_pairs")
        for item in run_results
        if item["status"] == "visible_error"
    )
    order_pairs = sum(item["reading_order_pairs"] for item in samples)
    order_inversions = sum(item["reading_order_inversions"] for item in samples)
    order_unscorable = sum(item["reading_order_unscorable_pairs"] for item in samples)
    order_missing = sum(item["reading_order_missing_pairs"] for item in samples)
    order_duplicate = sum(item["reading_order_duplicate_pairs"] for item in samples)
    return {
        "document": {
            "registered_documents": len(by_doc),
            "completed_documents": completed_docs,
            "partial_documents": partial_docs,
            "failed_documents": failed_docs,
            "not_run_documents": not_run_docs,
            "all_empty_documents": all_empty_docs,
            "empty_result_runs": empty_result_runs,
            "visible_error_runs": visible_error_runs,
            "planned_document_variants": len(run_results),
            "attempted_document_variants": attempted_runs,
            "not_run_document_variants": not_run_runs,
            "document_variant_status_mismatch_count": abs(len(samples) - len(completed_results)),
            "planned_reading_order_pairs": planned_order_pairs,
            "measured_reading_order_pair_observations": sum(
                item["reading_order_total_pairs"] for item in samples
            ),
            "not_run_reading_order_pair_observations": not_run_order_pair_observations,
            "failed_reading_order_pair_observations": failed_order_pair_observations,
            "reading_order_pairs": order_pairs,
            "reading_order_primary_basis": "global block index, then normalized offset within block",
            "reading_order_unscorable_pairs": order_unscorable,
            "reading_order_missing_pairs": order_missing,
            "reading_order_duplicate_pairs": order_duplicate,
            "reading_order_inversions": order_inversions,
            "reading_order_accuracy": (
                round((order_pairs - order_inversions) / order_pairs, 6) if order_pairs else None
            ),
            "page_order_inversions": sum(item["page_order_inversions"] for item in samples),
            "elapsed_ms_total": sum(item["elapsed_ms"] for item in samples),
            "wall_ms_total": sum(item["wall_ms"] for item in samples),
            "denominator_note": "Each engine runs two registered source documents in both variants; page denominator is 8 and segment denominator is 32 when all four runs complete.",
        },
        "page": {
            "expected_pages": planned_page_observations,
            "measured_page_observations": sum(item["expected_pages"] for item in samples),
            "not_run_page_observations": not_run_page_observations,
            "failed_page_observations": failed_page_observations,
            "pages_with_content": sum(item["pages_with_content"] for item in samples),
            "empty_pages": sum(item["empty_pages"] for item in samples),
            "missing_pages": sum(item["missing_pages"] for item in samples),
            "sample_mean_TR_length_weighted": (
                round(sum(sample_tr_values) / len(sample_tr_values), 6)
                if sample_tr_values
                else None
            ),
            "document_macro_mean_TR_length_weighted": (
                round(sum(document_tr_means.values()) / len(document_tr_means), 6)
                if document_tr_means
                else None
            ),
            "document_macro_covered_documents": len(document_tr_means),
            "document_macro_registered_documents": len(by_doc),
            "document_macro_excluded_documents": len(by_doc) - len(document_tr_means),
            "document_TR_length_weighted_means": {
                doc_id: round(value, 6) for doc_id, value in sorted(document_tr_means.items())
            },
        },
        "segment": {
            "expected_segments": planned_segment_observations,
            "measured_segment_observations": sum(item["expected_segments"] for item in samples),
            "not_run_segment_observations": not_run_segment_observations,
            "failed_segment_observations": failed_segment_observations,
            "exact_text_hits": sum(item["exact_text_hits"] for item in samples),
            "missing_segments": sum(item["missing_segments"] for item in samples),
            "duplicate_extra_occurrences": sum(
                item["duplicate_extra_occurrences"] for item in samples
            ),
            "location_hits": sum(item["location_hits"] for item in samples),
            "location_failures": sum(item["location_failures"] for item in samples),
            "location_denominator": sum(item["exact_text_hits"] for item in samples),
            "location_primary_basis": "union of intersecting text/title block rectangles",
            "line_location_hits": sum(item["line_location_hits"] for item in samples),
            "line_location_failures": sum(item["line_location_failures"] for item in samples),
            "line_location_unavailable": sum(item["line_location_unavailable"] for item in samples),
            "line_location_denominator": sum(
                item["line_location_hits"] + item["line_location_failures"] for item in samples
            ),
            "block_location_hits": sum(item["block_location_hits"] for item in samples),
        },
    }


def _print_json(result: dict[str, Any]) -> None:
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


def main(argv: list[str] | None = None) -> int:
    """Run the synthetic acceptance path or an explicitly requested local parser path."""
    argv = list(sys.argv[1:] if argv is None else argv)
    worker_result = _worker_main(argv)
    if worker_result is not None:
        return worker_result

    parser = argparse.ArgumentParser(description="独立重建与验收 parse-quality91 合成 PDF")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("synthetic-check", help="只生成配对夹具并运行合成反例，不调用解析器")
    generate_parser = commands.add_parser("generate", help="从冻结注册生成 4 份配对 PDF")
    generate_parser.add_argument("--output", type=Path, required=True)
    run_parser = commands.add_parser("run", help="执行显式授权的本机解析器短测")
    run_parser.add_argument("--engine", choices=("fast_parse", "mineru_basic"), required=True)
    run_parser.add_argument("--execute-real-engine", action="store_true")
    run_parser.add_argument("--port", type=int)
    args = parser.parse_args(argv)
    registry = _load_registry()

    if args.command == "synthetic-check":
        _print_json(synthetic_check(registry))
        return 0
    if args.command == "generate":
        pairs = generate_pairs(registry, args.output)
        _print_json(
            {
                "registration": REGISTRY_ID,
                "registration_short": REGISTRY_SHA256[:12],
                "status": "generated",
                "fixture_pairs": len(pairs),
            }
        )
        return 0
    if not args.execute_real_engine:
        parser.error("run requires --execute-real-engine")
    if args.engine == "mineru_basic" and args.port is None:
        parser.error("mineru_basic requires a non-8010 loopback --port")
    if args.engine == "fast_parse" and args.port is not None:
        parser.error("--port applies only to mineru_basic")
    result = _run_engine(registry, args.engine, args.port)
    _print_json(result)
    return 1 if result["status"] in {"partial", "not_run"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
