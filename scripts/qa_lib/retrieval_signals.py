"""复核精确删词命中和定位器返回，旧包的耗时与判决不补作证据。"""

from qa_lib.attribution import Row, digest, require
from qa_lib.metric_types import Bounds

REJECT = [
    "absent",
    "two-lines",
    "same-line",
    "wrong-start",
    "wrong-end",
    "inside-184",
    "decimal-tail",
    "decimal-head",
    "thousands",
    "dropped-minus",
    "inside-word",
    "unit-code",
    "digits-apart",
    "word-apart",
    "cross-column",
    "page-gap",
    "column-range",
]

_BIT = Bounds(0, 1, integer=True)
SCALARS = {
    ("edit.v1", "removed_hit"): _BIT,
    ("edit.v1", "indexed"): _BIT,
    ("edit.v1", "document_no"): Bounds(1, 10, integer=True),
    ("edit.v1", "deletion_no"): Bounds(1, 8, integer=True),
    ("annotation.v1", "lines_equal"): _BIT,
    ("annotation.v1", "ambiguous"): _BIT,
    ("annotation.v1", "has_regions"): _BIT,
    ("annotation.v1", "source_page"): Bounds(61, 128, integer=True),
    ("annotation.v1", "rotation"): Bounds(0, 270, integer=True),
}


def check_locator(row: Row, control: str, m: Row) -> bool | None:
    """合成 PDF 前 15 题是正例，后 17 题各按四个方向顺序生成。"""
    task, attempt = row["task_id"], row["attempt"]
    require(task == control and 1 <= attempt <= 4)
    ok = row["status"] == "abstained_correct"
    require(ok or row["status"] == "failed")
    if not m:
        return None
    require(task in REJECT)
    require(m.keys() == {"source_page", "rotation", "lines_equal", "ambiguous", "has_regions"})
    require(m["source_page"] == (15 + REJECT.index(task)) * 4 + attempt)
    require(m["rotation"] == (attempt - 1) * 90 and m["lines_equal"] == 1)
    require((m["ambiguous"], m["has_regions"]) in {(0, 1), (1, 0)})
    rejected = m["ambiguous"] == 1
    require(ok == rejected)
    if not ok:
        require(row["failure"]["evidence_sha256"] == digest([task, attempt, "false_mark"]))
    return rejected


def check_removed(variant: str, row: Row, control: str, m: Row) -> bool | None:
    """只认两路精确查找的原始布尔命中，按文档和删除序号对齐。"""
    require(variant in ("direct_miss", "index_miss") and control == "removed_literal")
    require(row["status"] in ("passed", "failed") and row["attempt"] == 1)
    if m.keys() == {"latency_ms"}:
        return None
    require(m.keys() == {"latency_ms", "removed_hit", "indexed", "document_no", "deletion_no"})
    require(m["indexed"] == int(variant == "index_miss"))
    task = row["task_id"]
    require(task == f"d{m['document_no']:02}.{m['deletion_no']:02}")
    ok = m["removed_hit"] == 0
    require(ok == (row["status"] == "passed"))
    if not ok:
        require(row["failure"]["evidence_sha256"] == digest([task, variant, True]))
    return ok


def retrieval_finding(variant: str, row: Row, control: str, m: Row) -> tuple[str, str]:
    """只输出登记短码。读数域与身份已由题次计划核验。"""
    locator = variant == "rotation"
    evidence = "locator_response" if locator else "removed_hit"
    try:
        ok = check_locator(row, control, m) if locator else check_removed(variant, row, control, m)
    except (LookupError, ValueError, TypeError):
        return evidence, "contradiction"
    if ok is None:
        return "identity_only", "unverified"
    return evidence, "satisfied" if ok else "failed"
