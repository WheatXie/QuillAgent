"""批注合成四旋转与真实 PDF 逐行抽查。"""

from collections import Counter

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Gap, Group, Row
from qa_lib.evidence_checks import fields, trial
from qa_lib.retrieval_signals import REJECT as _REJECT
from qa_lib.retrieval_signals import check_locator

_CASES = "cefd026aa102286f3fe83f5e76486672e8b3c014d46a6fe145393e8b55b96a67"
_VALID = [
    "simple",
    "cross-line",
    "cjk",
    "cjk-lines",
    "cjk-number",
    "full-width",
    "decimal",
    "grouped",
    "signed",
    "spaces",
    "using-line",
    "column",
    "range",
    "precise-number",
    "precise-word",
]
# 依次冻结 {论文: PDF 字节 SHA256} 与 {论文: 有序页行 ID 列表}。判分不在指纹内。
_PDFS = "8a56f97070264f5ea6383de66aa5f1853ac608a39bb0873b66d887652ac1f011"
_LINES = "0222697e22d658188101424853fe57c22228067093fe34ad4e97f9a9dbc1e5c1"


def _papers(data: Row) -> Group:
    samples = data["samples"]
    if not samples:
        raise Gap("missing_resource")
    ids = {key: list(lines.keys()) for key, lines in samples.items()}
    if digest(data["fingerprints"]) != _PDFS or digest(ids) != _LINES:
        raise Gap("fingerprint_mismatch")
    require(data["papers"].keys() == ids.keys())
    totals: Counter[str] = Counter()
    rows = []
    tasks = {}
    for name, lines in samples.items():
        pages = len({task.split(".")[1] for task in lines})
        counts = Counter(pages=pages, with_lines=pages)
        for task, mark in lines.items():
            require(mark in ("exact", "wrong", "missed"))
            tasks[task] = 1
            rows.append(
                trial(task, mark == "exact", "locator", [task, mark], refused=mark == "missed")
            )
            counts[mark] += 1
        require(digest(counts) == digest(data["papers"][name]))
        totals.update(counts)
    require(len(tasks) == 1152 and digest(totals) == digest(data["paper_totals"]))
    return Group(
        "annotation-papers.v1",
        digest([_PDFS, _LINES]),
        "v1",
        "line",
        "local_execution",
        tasks,
        rows,
    )


def annotation(data: Row, *, papers: bool = False) -> list[Group]:
    """核对合成独立题、各方向结论和可选的八篇 PDF 抽样。"""
    if "marks" not in data:
        raise Gap("aggregate_only")
    fields(
        data,
        "cases_sha256 marks observations samples fingerprints independent rotations total_pages counts cases papers paper_totals",
    )
    if data["cases_sha256"] != _CASES:
        raise Gap("fingerprint_mismatch")
    require(
        digest([data["independent"], data["rotations"], data["total_pages"]])
        == digest([32, [0, 90, 180, 270], 128])
    )
    tasks = dict.fromkeys(_VALID + _REJECT, 4)
    require(data["marks"].keys() == tasks.keys())
    observed = data["observations"]
    require(observed.keys() == set(_REJECT))
    require(all(type(v) is list and len(v) == 4 for v in observed.values()))
    rows = []
    cases = {}
    for task in tasks:
        marks = data["marks"][task]
        require(isinstance(marks, list) and len(marks) == 4)
        allowed = (
            ("correct", "missed", "wrong_location")
            if task in _VALID
            else ("rejected", "false_mark")
        )
        for i, mark in enumerate(marks, 1):
            require(mark in allowed)
            rows.append(
                trial(
                    task,
                    mark == allowed[0],
                    "locator",
                    [task, i, mark],
                    refused=mark in ("rejected", "missed"),
                )
                | {"attempt": i}
            )
            if task in _REJECT:
                m = observed[task][i - 1]
                require(m and check_locator(rows[-1], task, m) is (mark == "rejected"))
                rows[-1]["measurements"] = m
        cases[task] = marks[0] if len(set(marks)) == 1 else "inconsistent"
    require(cases == data["cases"] and digest(Counter(cases.values())) == digest(data["counts"]))
    synthetic = Group(
        "annotation.v1", _CASES, "v1", "rotation", "synthetic", tasks, rows, {k: k for k in _REJECT}
    )
    if papers:
        return [synthetic, _papers(data)]
    require(all(data[key] == {} for key in ("samples", "papers", "fingerprints", "paper_totals")))
    return [synthetic]
