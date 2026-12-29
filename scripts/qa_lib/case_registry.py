"""统一离线逐题接缝。仅静态登记套件可投影，任何缺口都不回显原始异常。"""

import json

from qa_lib.attribution import require, unique_fields
from qa_lib.case_projection import Adapter, Gap, Row, project_group
from qa_lib.cases_state import ADAPTERS as STATE

ADAPTERS: dict[str, Adapter] = {**STATE}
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
        groups = adapter.project(obj)
        require(adapter.capable and 0 < sum(len(g.rows) for g in groups) <= adapter.max_trials)
        result["groups"] = [project_group(g) for g in groups]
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


def case_summary(detail: Row, path: str) -> Row:
    """摘要大小仅随口径数量增长，不内联任务、观测或控制项。"""
    return detail | {
        "path": path,
        "groups": [
            {
                "run": g["ledger"]["run"],
                "grading_source": g["grading_source"],
                "summary": g["summary"],
            }
            for g in detail["groups"]
        ],
    }
