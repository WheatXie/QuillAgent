"""QA 子进程输出的单向投影。登记脚本的机器报告仅经 stdout 传递，不防范恶意进程自行写盘。"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from qa_lib.attribution import unique_fields
from qa_lib.catalog import OfflineEvalSpec
from qa_lib.parsers import parse_eval_metrics, safe_load_json


def fingerprint(raw: bytes | None) -> dict[str, int | str] | None:
    """对照相同字节流，不保存片段。区分未取得与取得空流。"""
    if raw is None:
        return None
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def project_metrics(spec: OfflineEvalSpec, report: bytes | None) -> list[dict[str, Any]]:
    """仅登记解析器负责生成指标标识与单位；报告提供的值必须为有限数值。"""
    if report is None:
        return []
    # 管道协议只允许一个完整对象；其余旧脚本兼容前置进度行。
    text = report.decode()
    data = (
        json.loads(text, object_pairs_hook=unique_fields)
        if "--qa-stdout" in spec.args
        else safe_load_json(text)
    )
    if not isinstance(data, dict):
        return []
    rows = parse_eval_metrics(spec.parser_key, data)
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
