"""QASPER's pinned paragraph retrieval snapshot projected into the shared case ledger."""

import gzip
import json
from hashlib import sha256

from qa_lib.attribution import require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.catalog import REPO_ROOT

_PROTOCOL_PATH = REPO_ROOT / "eval/datasets/qasper-evidence.v1.protocol.json"
_SNAPSHOT_PATH = REPO_ROOT / "eval/baselines/qasper-evidence.v1.json.gz"
_PROTOCOL_SHA = "2fd5c86af68c0388027d02e17e47db8e0adf2356b9d7bb088257e5756b5e1321"
_SNAPSHOT_SHA = "a79c6ebb2f47ac393fbaae142e3f980a29965fe3037fb1206036785c3d84f6f3"
_DATA_SHA = "2ae7ee62a65b1c4225791c70de80c2aad4e8998cf1fd4f09a53103db4f21af93"
_COMPARABILITY_KEY = "qasper-evidence-v1-dev1005-bm25-top5"
_PAPERS = 281
_QUESTIONS = 1005
_ELIGIBLE = 888
_EXCLUDED = {
    "ambiguous_only": 0,
    "unmapped_only": 4,
    "float_only": 35,
    "unanswerable_or_empty": 78,
}


def _load_pinned_snapshot() -> Row:
    if not _SNAPSHOT_PATH.is_file() or not _PROTOCOL_PATH.is_file():
        raise Gap("missing_resource")
    raw = _SNAPSHOT_PATH.read_bytes()
    if sha256(raw).hexdigest() != _SNAPSHOT_SHA:
        raise Gap("fingerprint_mismatch")
    protocol = _PROTOCOL_PATH.read_bytes()
    if sha256(protocol).hexdigest() != _PROTOCOL_SHA:
        raise Gap("fingerprint_mismatch")
    snapshot = json.loads(gzip.decompress(raw))
    require(isinstance(snapshot, dict))
    return snapshot


def _verify_report(report: Row, snapshot: Row) -> None:
    if report.get("snapshot_sha256") != _SNAPSHOT_SHA:
        raise Gap("fingerprint_mismatch")
    require(snapshot.get("source") == "local_execution")
    dataset = snapshot.get("dataset")
    coverage = snapshot.get("coverage")
    if not isinstance(dataset, dict) or not isinstance(coverage, dict):
        raise ValueError("QASPER snapshot metadata is missing")
    require(dataset.get("name") == "QASPER" and dataset.get("version") == "0.3.0")
    require(dataset.get("split") == "dev" and dataset.get("papers") == _PAPERS)
    require(dataset.get("questions") == _QUESTIONS and dataset.get("dataset_sha256") == _DATA_SHA)
    require(dataset.get("protocol_sha256") == _PROTOCOL_SHA)
    if report.get("dataset") != dataset or dataset.get("dataset_sha256") != _DATA_SHA:
        raise Gap("fingerprint_mismatch")
    if report.get("coverage") != coverage or report.get("metrics") != snapshot.get("metrics"):
        raise Gap("fingerprint_mismatch")
    if report.get("budget") != snapshot.get("budget"):
        raise Gap("fingerprint_mismatch")
    require(coverage.get("all_dev_questions") == _QUESTIONS)
    require(coverage.get("eligible_retrieval_denominator") == _ELIGIBLE)
    require(coverage.get("partition") == {"eligible_text": _ELIGIBLE, **_EXCLUDED})
    cases = snapshot.get("cases")
    if cases == []:
        raise Gap("no_details")
    if not isinstance(cases, list):
        raise ValueError("QASPER snapshot cases are missing")
    if len(cases) != _QUESTIONS:
        raise ValueError("QASPER snapshot case denominator mismatch")


def verified_snapshot(report: Row) -> Row:
    """Require the same closed frozen report for metric extraction and case projection."""
    require(
        set(report)
        == {
            "source",
            "snapshot_sha256",
            "dataset",
            "coverage",
            "metrics",
            "budget",
            "recomputed",
            "raw_source_required",
        }
    )
    require(report["recomputed"] is True and report["raw_source_required"] is False)
    require(report.get("source") == "frozen_replay")
    snapshot = _load_pinned_snapshot()
    _verify_report(report, snapshot)
    return snapshot


def paragraph_readings(ranked: list[int], references: list[list[int]]) -> dict[str, int]:
    """按标注分别取最大召回，并列沿用首项。首命中可来自另一份标注。"""
    top = list(dict.fromkeys(ranked))[:5]
    refs = [set(ref) for ref in references if ref]
    require(bool(refs) and bool(top))
    hits, n = max(
        ((len(ref.intersection(top)), len(ref)) for ref in refs), key=lambda pair: pair[0] / pair[1]
    )
    first = next((i for i, p in enumerate(top, 1) if any(p in ref for ref in refs)), 0)
    return {"reference_hits": hits, "reference_size": n, "first_hit": first}


def _project_variant_rows(cases: list[Row], ledger: Row, arm: str) -> list[Row]:
    raw_rows = ledger.get("rows")
    if not isinstance(raw_rows, list) or len(raw_rows) != _QUESTIONS:
        raise ValueError("QASPER variant ledger denominator mismatch")
    ledger_by_id: dict[str, Row] = {
        row["task_id"]: row for row in raw_rows if isinstance(row, dict)
    }
    require(len(ledger_by_id) == _QUESTIONS)
    rows: list[Row] = []
    for case in cases:
        task_id = case["task_id"]
        require(case["coverage_category"] in {"eligible_text", *_EXCLUDED})
        source_row = ledger_by_id.get(task_id)
        if not isinstance(source_row, dict):
            raise ValueError("QASPER case is missing a ledger row")
        is_eligible = case["coverage_category"] == "eligible_text"
        require((source_row["status"] != "skipped") is is_eligible)
        row: Row = {"task_id": task_id, "attempt": 1, "status": source_row["status"]}
        latency = case["latency_ms"][arm]
        require(type(latency) in (float, int) and latency >= 0)
        row["measurements"] = {"latency_ms": latency}
        if is_eligible:
            row["measurements"].update(
                paragraph_readings(
                    case["ranked_paragraph_ids"][arm], case["reference_paragraph_ids"]
                )
            )
        else:
            row["reason"] = "excluded"
        if "failure" in source_row:
            row["failure"] = source_row["failure"]
        rows.append(row)
    return rows


def _variant_group(snapshot: Row, arm: str) -> Group:
    cases = snapshot["cases"]
    ledgers = snapshot["case_ledgers"]
    if not isinstance(ledgers, dict) or not isinstance(ledgers.get(arm), dict):
        raise ValueError("QASPER variant ledger is missing")
    rows = _project_variant_rows(cases, ledgers[arm], arm)
    tasks = {row["task_id"]: 1 for row in rows}
    return Group(
        dataset="qasper-dev-v0.3",
        dataset_sha256=_DATA_SHA,
        version="0.3.0",
        variant=arm,
        source="frozen_replay",
        tasks=tasks,
        rows=rows,
        grading_source="local_execution",
        comparability_key=_COMPARABILITY_KEY,
    )


def _qasper(report: Row) -> list[Group]:
    snapshot = verified_snapshot(report)
    ledgers = snapshot.get("case_ledgers")
    if not isinstance(ledgers, dict) or set(ledgers) != {"body", "section_context"}:
        raise ValueError("QASPER snapshot ledgers are missing")
    groups = [_variant_group(snapshot, arm) for arm in ("body", "section_context")]
    require(sum(len(group.rows) for group in groups) == 2 * _QUESTIONS)
    return groups


ADAPTERS = {"qasper-evidence": Adapter(_qasper, 2 * _QUESTIONS, "frozen_replay")}
