"""离线复核删词与定位行为。所有变造都在内存内进行。"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "eval")]

import annotation_eval as ann  # noqa: E402
from qa_lib.attachments import read_attachments  # noqa: E402
from qa_lib.attribution import Row, digest  # noqa: E402
from qa_lib.control_evidence import verify_controls  # noqa: E402
from qa_lib.metric_evidence import verify_metrics  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402


@pytest.fixture(scope="module")
def package(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """运行合成页，缺少本机公开论文快照时仍覆盖定位。"""
    plan = build_plan(SelectionRequest(evals=("annotation", "edit-bench")))
    _, report = execute_plan(plan, out_root=tmp_path_factory.mktemp("retrieval"))
    return Path(report["report_dir"]) / "summary.json"


def _group(details: Row, suite: str, variant: str) -> Row:
    if suite == "edit-bench" and details[suite]["reason"] == "missing_resource":
        pytest.skip("本机缺少公开快照")
    return next(g for g in details[suite]["groups"] if g["ledger"]["run"]["variant"] == variant)


def _records(summary: Row, details: Row, suite: str) -> list[Row]:
    result = verify_controls(summary, details)
    assert "PRIVATE" not in json.dumps(result)
    return [r for r in result["records"] if r["suite"] == suite]


def test_exact_hits_and_unknown_fuzzy(package: Path) -> None:
    """实际删词命中决定负控，不能从耗时或 BM25 回推。"""
    s, d = read_attachments(package)
    name = "edit-bench"
    direct = _group(d, name, "direct_miss")
    indexed = _group(d, name, "index_miss")
    fuzzy = _group(d, name, "bm25_miss")
    rows = _records(s, d, name)
    assert len(rows) == 144 and all(r["finding"] == "satisfied" for r in rows)
    assert {r["variant"] for r in rows} == {"direct_miss", "index_miss"}
    assert fuzzy["summary"]["unknown_judgment"] == 72 and not fuzzy["controls"]
    m = direct["observations"][0]["measurements"]
    assert m["removed_hit"] == 0
    indexed["observations"][0]["measurements"] = m.copy()
    direct["observations"][1]["measurements"] = m.copy()
    m["removed_hit"] = 1
    assert sum(r["finding"] == "contradiction" for r in _records(s, d, name)) == 3
    row = direct["ledger"]["rows"][0]
    row.update(
        status="failed",
        failure={
            "earliest_stage": "retrieval",
            "unknown_items": [],
            "category": "RETRIEVAL",
            "evidence_sha256": digest([row["task_id"], "direct_miss", True]),
        },
    )
    assert _records(s, d, name)[0]["finding"] == "failed"
    m["removed_hit"] = True
    assert not _records(s, d, name)
    m["removed_hit"] = 2
    assert not _records(s, d, name)


def test_forbid_fuzzy_injection(package: Path) -> None:
    """单独向模糊组移入合法精确读数也应阻断。"""
    s, d = read_attachments(package)
    name = "edit-bench"
    direct = _group(d, name, "direct_miss")
    fuzzy = _group(d, name, "bm25_miss")
    assert verify_metrics(s, d)["suites"][name]["verified"]
    fuzzy["observations"][0]["measurements"] = direct["observations"][0]["measurements"]
    assert "invalid_evidence" in verify_metrics(s, d)["suites"][name]["issues"]
    assert "contradiction" in verify_controls(s, d)["issues"]


def test_legacy_and_unregistered(package: Path) -> None:
    """旧包缺证只留未核，伪造判据和未登记标签阻断。"""
    s, d = read_attachments(package)
    for name in ("annotation", "edit-bench"):
        for g in d[name]["groups"]:
            for o in g["observations"]:
                m = o["measurements"]
                o["measurements"] = {"latency_ms": m["latency_ms"]} if "latency_ms" in m else {}
    result = verify_controls(s, d)
    assert len(result["records"]) >= 68
    assert all(r["finding"] == "unverified" for r in result["records"])
    group = _group(d, "annotation", "rotation")
    group["controls"][next(iter(group["controls"]))] = "PRIVATE"
    assert not _records(s, d, "annotation")


def _negative(group: Row) -> tuple[Row, Row]:
    row = next(r for r in group["ledger"]["rows"] if r["negative_control"])
    obs = next(o for o in group["observations"] if o["trial_id"] == row["trial_id"])
    return row, obs["measurements"]


def test_rotations_and_false_mark(package: Path) -> None:
    """定位器有返回时只能记误标，且必须有对应失败摘要。"""
    s, d = read_attachments(package)
    group = _group(d, "annotation", "rotation")
    records = _records(s, d, "annotation")
    assert len(records) == 68 and all(r["finding"] == "satisfied" for r in records)
    row, m = _negative(group)
    m.update(has_regions=1, ambiguous=0)
    assert "contradiction" in verify_controls(s, d)["issues"]
    row.update(
        status="failed",
        failure={
            "earliest_stage": "locator",
            "category": "LOCATOR",
            "unknown_items": [],
            "evidence_sha256": digest([row["task_id"], row["attempt"], "false_mark"]),
        },
    )
    assert "failed" in verify_controls(s, d)["issues"]
    del m["has_regions"]
    assert "contradiction" in verify_controls(s, d)["issues"]
    m["has_regions"] = 1
    row["failure"]["evidence_sha256"] = "0" * 64
    assert "contradiction" in verify_controls(s, d)["issues"]


@pytest.mark.parametrize(
    "change",
    [
        {"lines_equal": 0},
        {"has_regions": 1},
        {"ambiguous": 0},
        {"rotation": 90},
        {"source_page": 65},
        {"ambiguous": True},
        {"ambiguous": 1.0},
        {"ambiguous": 2},
        {"rotation": -1},
        {"PRIVATE": 1},
    ],
)
def test_locator_binding_and_types(package: Path, change: Row) -> None:
    """源行、页号、方向、异常与返回不可错绑或超域。"""
    s, d = read_attachments(package)
    row, m = _negative(_group(d, "annotation", "rotation"))
    m.update(change)
    assert not any(
        r["trial_id"] == row["trial_id"] and r["finding"] == "satisfied"
        for r in _records(s, d, "annotation")
    )


def test_native_errors_do_not_count_as_ambiguity(monkeypatch: pytest.MonkeyPatch) -> None:
    """只有定位歧义可被记为拒绝，源行错误或异常空返回均不可。"""
    item = ann.Case("fixture", ("x",), "y")
    page = ann.passages.Page(61, 1, 1, (), ())
    with pytest.raises(ValueError):
        ann.assess(page, item, 0)
    page = ann.passages.Page(61, 1, 1, (ann.passages.Line(1, "x", (0, 0, 1, 1), ()),), ())

    def unexpected(*_: object) -> None:
        raise ValueError("invalid_parse")

    monkeypatch.setattr(ann.passages, "locate", unexpected)
    with pytest.raises(ValueError, match="invalid_parse"):
        ann.assess(page, item, 0)
    monkeypatch.setattr(ann.passages, "locate", lambda *_: ann.passages.Passage("", []))
    with pytest.raises(ValueError):
        ann.assess(page, item, 0)
    monkeypatch.setattr(ann.passages, "locate", lambda *_: ann.passages.Passage("", [(0, 0, 1, 1)]))
    mark, signals = ann.assess(page, item, 0)
    assert mark == "false_mark" and signals["has_regions"] == 1 and signals["ambiguous"] == 0
