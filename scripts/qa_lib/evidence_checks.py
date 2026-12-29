"""证据套件只依据固定清单与可见判据评分。"""

from hashlib import sha256

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Gap, Row
from qa_lib.catalog import REPO_ROOT


def registered(path: str, expected: str) -> bytes:
    """按字节指纹核对仓库内的题目清单。"""
    try:
        data = (REPO_ROOT / path).read_bytes()
    except FileNotFoundError as exc:
        raise Gap("missing_resource") from exc
    if sha256(data).hexdigest() != expected:
        raise Gap("fingerprint_mismatch")
    return data


def fields(row: Row, keys: str) -> None:
    """拒绝多余或缺失的字段。"""
    require(row.keys() == set(keys.split()))


def trial(task: str, ok: bool, stage: str, evidence: object, *, refused: bool = False) -> Row:
    """把判分与拒答拆开，失败仅留下可复核的判据摘要。"""
    status = (
        ("abstained_correct" if ok else "abstained_wrong")
        if refused
        else ("passed" if ok else "failed")
    )
    result: Row = {"task_id": task, "status": status}
    if not ok:
        result["failure"] = {
            "earliest_stage": stage,
            "evidence_sha256": digest(evidence),
            "unknown_items": ["grading"] if stage == "other" else [],
        }
    return result
