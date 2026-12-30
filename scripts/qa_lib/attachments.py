"""只读核对单次 QA 目录中的登记附件。所选子集自洽不代表质量、全量覆盖或上线资格。"""

import json
import stat
from pathlib import Path

from qa_lib.attachment_cases import check_cases, check_goal
from qa_lib.attachment_summary import check_step, check_summary
from qa_lib.attribution import Row, digest, require, unique_fields
from qa_lib.chunk_stages import StageError, audit_counts
from qa_lib.metric_evidence import verify_metrics


class _EvidenceError(ValueError):
    """只允许固定短码跨越输入边界。"""


def _load(path: Path) -> tuple[Row, bytes]:
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        raise _EvidenceError("unsafe_path")
    raw = path.read_bytes()
    data = json.loads(raw.decode(), object_pairs_hook=unique_fields)
    require(isinstance(data, dict))
    digest(data)  # 含 1e999 等解析为无限值的 JSON 也拒绝。
    return data, raw


def _directory(path: Path) -> None:
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise _EvidenceError("unsafe_path")


def _detail(folder: Path, step: Row, index: int) -> Row:
    _directory(folder)
    goal = step["name"] == "eval:research-goal"
    filename = "attribution.json" if goal else "cases.json"
    detail, raw = _load(folder / filename)
    if goal:
        if not {"diagnosis_version", "native_trace_version"} <= detail.keys():
            raise _EvidenceError("legacy_missing")
        check_goal(step, detail)
    else:
        check_cases(step, detail, raw, index)
    names = {filename}
    if step["metrics"]:
        names.add("metrics.json")
        metrics, _ = _load(folder / "metrics.json")
        require(digest(metrics) == digest({"name": step["name"], "metrics": step["metrics"]}))
    require({p.name for p in folder.iterdir()} == names)
    return detail


def _read(summary_path: Path) -> tuple[Row, dict[str, Row]]:
    if summary_path.name != "summary.json":
        raise _EvidenceError("unsafe_path")
    _directory(summary_path.parent)
    report, _ = _load(summary_path)
    steps = report.get("steps")
    if not steps:
        raise _EvidenceError("empty_selection")
    if any(s["kind"] == "offline_eval" and "case_summary" not in s for s in steps):
        raise _EvidenceError("legacy_missing")
    root = summary_path.parent / "artifacts"
    _directory(root)
    details = {}
    ids = set()
    folders = set()
    for index, step in enumerate(steps, 1):
        check_step(step, report["run_id"], index)
        if not step["name"].startswith("eval:"):
            continue
        suite = step["name"].removeprefix("eval:")
        require(suite not in details)
        folders.add(str(index))
        detail = _detail(root / str(index), step, index)
        details[suite] = detail
        for group in detail.get("groups", [detail]):
            key = group["ledger"]["run"]["run_id"]
            require(key not in ids)
            ids.add(key)
    if not details:
        raise _EvidenceError("empty_selection")
    require({p.name for p in root.iterdir()} == folders)
    check_summary(report, set(details))
    return report, details


def read_attachments(summary_path: Path) -> tuple[Row, dict[str, Row]]:
    """一次读取供后续清单与质量复核，调用方不得回显输入或再次从盘面加载。"""
    try:
        return _read(summary_path)
    except _EvidenceError:
        raise
    except StageError as exc:
        raise _EvidenceError(str(exc)) from None
    except FileNotFoundError:
        raise _EvidenceError("missing_attachment") from None
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ArithmeticError,
        RecursionError,
    ):
        raise _EvidenceError("invalid_evidence") from None


def _state(detail: Row) -> str:
    reason = detail.get("reason")
    if reason == "launch_error":
        return "not_run"
    if "cases" in detail:
        if not detail["cases"]:
            reason = "missing_evidence"
        return reason or (
            "incomplete_trials" if detail["ledger"]["counts"]["missing_unknown"] else "recorded"
        )
    if not detail["groups"]:
        return "measurement_only" if reason == "measurement_only" else "missing_evidence"
    reasons = {o["reason"] for g in detail["groups"] for o in g["observations"]}
    if reason == "incomplete_trials" or "missing_result" in reasons:
        return "incomplete_trials"
    return "measurement_only" if reasons == {"measurement_only"} else "recorded"


def verify_attachments(summary_path: Path, *, require_chunk_stages: bool = False) -> Row:
    """仅向外输出固定状态和短码。"""
    result: Row = {"scope": "selected_subset", "consistent": False, "issues": [], "suites": {}}
    try:
        report, details = read_attachments(summary_path)
    except _EvidenceError as exc:
        return result | {"issues": [str(exc)]}
    if require_chunk_stages:
        detail = details.get("chunking", {})
        if "stage_audit" not in detail:
            return result | {"issues": ["missing_stage"]}
        metrics = verify_metrics(report, details)["suites"]["chunking"]
        if not metrics["verified"]:
            return result | {"issues": metrics["issues"]}
        result["chunk_stages"] = audit_counts(detail)
    suites = {
        k: "skipped" if report["coverage"][k]["status"] == "skipped" else _state(d)
        for k, d in details.items()
    }
    return result | {"consistent": True, "suites": suites}
