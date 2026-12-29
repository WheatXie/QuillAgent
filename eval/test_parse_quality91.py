"""Pure synthetic regressions for parse-quality91 order and denominator scoring."""

from __future__ import annotations

from typing import Any, cast

import parse_quality91 as quality


def _same_block_reversed(doc: dict[str, Any], registry: dict[str, Any]) -> quality.RunPayload:
    payload = quality._gold_payload(doc, registry)
    page_number = int(doc["pages"][0]["page"])
    first, second = doc["pages"][0]["segments"][:2]
    box = [
        min(float(first["box"][0]), float(second["box"][0])),
        min(float(first["box"][1]), float(second["box"][1])),
        max(float(first["box"][2]), float(second["box"][2])),
        max(float(first["box"][3]), float(second["box"][3])),
    ]
    combined = quality.schema.make_block(
        doc=str(doc["id"]),
        page=page_number,
        index=0,
        bbox=box,
        type="text",
        text=f"{second['text']}\n{first['text']}",
        source="synthetic-counterexample",
    )
    payload["blocks"] = [
        combined,
        *[
            block
            for index, block in enumerate(payload["blocks"])
            if not (block["page"] == page_number and index in {0, 1})
        ],
    ]
    return payload


def test_same_block_reverse_is_order_error_even_when_all_text_hits() -> None:
    """All exact hits remain, but the reversed text offsets expose one inversion."""
    registry = quality._load_registry()
    doc = registry["documents"][0]

    result = quality._evaluate_sample(doc, _same_block_reversed(doc, registry), registry)

    assert result["exact_text_hits"] == 8
    assert result["reading_order_pairs"] == 7
    assert result["reading_order_inversions"] == 1


def test_missing_and_duplicate_pairs_are_unscorable_for_separate_reasons() -> None:
    """Missing segments and duplicated segments reduce the pair denominator separately."""
    registry = quality._load_registry()
    doc = registry["documents"][0]

    missing = quality._gold_payload(doc, registry)
    missing["blocks"] = [block for block in missing["blocks"] if block["page"] != 2]
    missing_result = quality._evaluate_sample(doc, missing, registry)
    assert missing_result["reading_order_pairs"] == 3
    assert missing_result["reading_order_missing_pairs"] == 4
    assert missing_result["reading_order_duplicate_pairs"] == 0
    assert missing_result["reading_order_unscorable_pairs"] == 4

    duplicate = quality._gold_payload(doc, registry)
    repeated = cast(quality.schema.Block, dict(duplicate["blocks"][0]))
    repeated["id"] = "D1:duplicate-counterexample"
    duplicate["blocks"].append(repeated)
    duplicate_result = quality._evaluate_sample(doc, duplicate, registry)
    assert duplicate_result["reading_order_pairs"] == 6
    assert duplicate_result["reading_order_missing_pairs"] == 0
    assert duplicate_result["reading_order_duplicate_pairs"] == 1
    assert duplicate_result["reading_order_unscorable_pairs"] == 1


def test_location_primary_uses_block_union_and_reports_line_detail_separately() -> None:
    """The registered primary location uses block geometry; line geometry stays supplemental."""
    registry = quality._load_registry()
    doc = registry["documents"][0]
    payload = quality._gold_payload(doc, registry)
    payload["blocks"][0]["lines"] = [
        {"bbox": [560.0, 770.0, 580.0, 790.0], "text": doc["pages"][0]["segments"][0]["text"]}
    ]

    result = quality._evaluate_sample(doc, payload, registry)

    assert result["location_hits"] == 8
    assert result["location_failures"] == 0
    assert result["block_location_hits"] == 8
    assert result["line_location_hits"] == 0
    assert result["line_location_failures"] == 1
    assert result["line_location_unavailable"] == 7


def test_aggregate_separates_sample_macro_and_unrun_denominators() -> None:
    """Observed samples, document macro means, empty results, and missing runs stay distinct."""
    registry = quality._load_registry()

    def measured(tr: float) -> dict[str, Any]:
        return {
            "TR_length_weighted": tr,
            "expected_pages": 2,
            "pages_with_content": 2,
            "empty_pages": 0,
            "missing_pages": 0,
            "expected_segments": 8,
            "exact_text_hits": 8,
            "missing_segments": 0,
            "duplicate_extra_occurrences": 0,
            "location_hits": 8,
            "location_failures": 0,
            "line_location_hits": 0,
            "line_location_failures": 0,
            "line_location_unavailable": 8,
            "block_location_hits": 8,
            "reading_order_pairs": 7,
            "reading_order_total_pairs": 7,
            "reading_order_unscorable_pairs": 0,
            "reading_order_missing_pairs": 0,
            "reading_order_duplicate_pairs": 0,
            "reading_order_inversions": 0,
            "page_order_inversions": 0,
            "elapsed_ms": 0,
            "wall_ms": 0,
        }

    runs = [
        {"sample": "D1V", "status": "scored"},
        {"sample": "D1R", "status": "empty_result"},
        {"sample": "D2V", "status": "scored"},
        {"sample": "D2R", "status": "visible_error"},
    ]
    report = quality._aggregate([measured(0.2), measured(0.8), measured(0.4)], runs, registry, 4)

    assert report["document"]["completed_documents"] == 1
    assert report["document"]["failed_documents"] == 1
    assert report["document"]["empty_result_runs"] == 1
    assert report["document"]["visible_error_runs"] == 1
    assert report["page"]["expected_pages"] == 8
    assert report["page"]["measured_page_observations"] == 6
    assert report["page"]["failed_page_observations"] == 2
    assert report["page"]["sample_mean_TR_length_weighted"] == 0.466667
    assert report["page"]["document_macro_mean_TR_length_weighted"] == 0.45
    assert report["segment"]["expected_segments"] == 32
    assert report["segment"]["measured_segment_observations"] == 24
    assert report["segment"]["failed_segment_observations"] == 8

    not_run = [{"sample": code, "status": "not_run"} for code in ("D1V", "D1R", "D2V", "D2R")]
    not_run_report = quality._aggregate([], not_run, registry, 0)
    assert not_run_report["document"]["completed_documents"] == 0
    assert not_run_report["document"]["not_run_documents"] == 2
    assert not_run_report["page"]["expected_pages"] == 8
    assert not_run_report["page"]["measured_page_observations"] == 0
    assert not_run_report["page"]["not_run_page_observations"] == 8
    assert not_run_report["segment"]["expected_segments"] == 32
    assert not_run_report["segment"]["not_run_segment_observations"] == 32
    assert quality._free_loopback_port(8010) is False
