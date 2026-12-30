"""统一离线逐题接缝。仅静态登记套件可投影，任何缺口都不回显原始异常。"""

import json
from hashlib import sha256
from pathlib import Path

from qa_lib.attribution import digest, require, unique_fields
from qa_lib.case_projection import Adapter, Gap, Row, project_group
from qa_lib.cases_evidence import ADAPTERS as EVIDENCE
from qa_lib.cases_frozen import ADAPTERS as FROZEN
from qa_lib.cases_memory import ADAPTERS as MEMORY
from qa_lib.cases_performance import ADAPTERS as PERFORMANCE
from qa_lib.cases_qasper import ADAPTERS as QASPER
from qa_lib.cases_state import ADAPTERS as STATE
from qa_lib.chunk_stages import check_stage_audit, stage_audit

ADAPTERS: dict[str, Adapter] = {**STATE, **QASPER, **EVIDENCE, **MEMORY, **FROZEN, **PERFORMANCE}
_GAPS = {
    "aggregate_only",
    "fingerprint_mismatch",
    "no_details",
    "missing_resource",
    "measurement_only",
}


def project_cases(suite: str, report: bytes | None) -> Row:
    """读取内存中的单份报告，分区保留已核验的逐题明细。"""
    adapter = ADAPTERS[suite]
    result: Row = {"schema_version": 1, "suite": suite, "reason": None, "groups": []}
    if not report or not report.strip():
        return result | {"reason": "report_missing"}
    try:
        obj = json.loads(report, object_pairs_hook=unique_fields)
        require(isinstance(obj, dict))
        signals = obj.pop("stage_signals", None) if suite == "chunking" else None
        groups = adapter.project(obj)
        require(adapter.capable and 0 < sum(len(g.rows) for g in groups) <= adapter.max_trials)
        keys = {
            (
                g.dataset,
                g.scope,
                g.version,
                g.variant,
                g.source,
                g.grading_source,
                g.comparability_key or g.dataset,
            )
            for g in groups
        }
        require(len(keys) == len(groups))
        projected = [project_group(g) for g in groups]
        if suite == "chunking":
            if not isinstance(signals, dict):
                raise ValueError("missing_stage")
            result["stage_audit"] = stage_audit(
                projected, sha256(report).hexdigest(), signals, obj["strategies"]
            )
        result["groups"] = projected
        if any(
            g["ledger"]["counts"]["missing_unknown"] or g["ledger"]["counts"]["not_run"]
            for g in result["groups"]
        ):
            result["reason"] = "incomplete_trials"
    except Gap as exc:
        result["reason"] = str(exc) if str(exc) in _GAPS else "invalid_report"
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RecursionError,
        ArithmeticError,
        OSError,
    ):
        result["reason"] = "invalid_report"
    return result


def write_cases(detail: Row, run_dir: Path, index: int) -> Row:
    """摘要大小仅随口径数量增长，不内联任务、观测或控制项。"""
    path = f"artifacts/{index}/cases.json"
    if "stage_audit" in detail or (detail["suite"] == "chunking" and detail["groups"]):
        require(detail["suite"] == "chunking")
        require(detail.keys() == {"suite", "schema_version", "groups", "reason", "stage_audit"})
        check_stage_audit(detail)
    raw = (json.dumps(detail, ensure_ascii=False, allow_nan=False) + "\n").encode()
    (run_dir / path).parent.mkdir()
    (run_dir / path).write_bytes(raw)
    return case_index(detail, raw, index)


def case_index(detail: Row, raw: bytes, index: int) -> Row:
    """按实际落盘字节投影可复核的索引，路径仅从步骤编号派生。"""
    path = f"artifacts/{index}/cases.json"
    index_data = detail.copy()
    if "stage_audit" in detail:
        index_data["stage_audit_sha256"] = digest(index_data.pop("stage_audit"))
    return index_data | {
        "path": path,
        "sha256": sha256(raw).hexdigest(),
        "groups": [
            {
                "run": g["ledger"]["run"],
                "grading_source": g["grading_source"],
                "summary": g["summary"],
            }
            for g in detail["groups"]
        ],
    }
