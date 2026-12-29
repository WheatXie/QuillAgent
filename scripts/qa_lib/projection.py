"""QA 子进程输出的单向投影。原始字节只在内存或一次性目录内出现。"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

from qa_lib.catalog import OfflineEvalSpec
from qa_lib.parsers import parse_eval_metrics, safe_load_json


def fingerprint(raw: bytes | None) -> dict[str, int | str] | None:
    """对照相同字节流，不保存片段。区分未取得与取得空流。"""
    if raw is None:
        return None
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def read_machine_report(spec: OfflineEvalSpec, stdout: bytes, scratch: Path) -> bytes | None:
    """按登记的单一来源读取，禁止跟随指向临时目录外的产物。"""
    if spec.output_kind == "stdout_json":
        return stdout
    if not spec.output_file:
        return None
    path = scratch / spec.output_file
    if path.resolve() != scratch.resolve() / spec.output_file or not path.is_file():
        return None
    return path.read_bytes()


def project_metrics(spec: OfflineEvalSpec, report: bytes | None) -> list[dict[str, Any]]:
    """仅登记解析器负责生成指标标识与单位；报告提供的值必须为有限数值。"""
    if report is None:
        return []
    rows = parse_eval_metrics(spec.parser_key, safe_load_json(report.decode()))
    result = []
    for row in rows:
        value = row["value"]
        denominator = row["denominator"]
        if type(value) not in (int, float) or not math.isfinite(value):
            return []
        if denominator is not None and (type(denominator) is not int or denominator < 0):
            return []
        result.append({k: row[k] for k in ("key", "label", "value", "unit", "denominator")})
    return result
