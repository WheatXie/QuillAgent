"""单条失败的只读复核。归档探针和已核验 QA 互不合并。"""

import json
import re
from datetime import datetime
from hashlib import sha256

from qa_lib.attribution import Row, digest
from qa_lib.catalog import REPO_ROOT
from qa_lib.coverage_plan import verify_coverage

# isort: split
from eval.case_ledger import FAILURE, SUCCESS, UNSCORED, validate_ledger

_PROBES = REPO_ROOT / "eval/badcases-v1"


def _probe(name: str, pin: str) -> Row:
    path = _PROBES / f"{name}.json"
    if path.is_symlink() or _PROBES.is_symlink() or not path.is_file():
        raise ValueError("probe_mismatch")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("probe_mismatch")
    return json.loads(raw)


def _intake(history: bool) -> Row:
    pin = "5612366b2fcae57e8c5047df9cd607c73b58147e723fbc039a58490e2067a75c"
    pair = _probe("73-pair-1573cec", pin)
    inputs = digest([pair["input_fingerprints"], pair["pdfs_sha256"], history])
    rows = []
    for obs in pair["observations"]:
        if obs["history"] != history:
            continue
        rejected = obs["outcome"] == "rejected_alias_title"
        evidence = digest([inputs, obs])
        rows.append(
            {
                "commit": obs["commit"],
                "source_sha256": obs["source_sha256"],
                "observed_at": pair["observed_at"],
                "artifact_sha256": pin,
                "evidence_sha256": evidence,
                "input_sha256": inputs,
                "source": "local_execution",
                "grading_source": "local_execution",
                "status": "failed" if rejected else "passed",
                "failure": {
                    "category": "ALIAS_TITLE",
                    "earliest_stage": "corpus_identity",
                    "unknown_items": [],
                    "evidence_sha256": evidence,
                }
                if rejected
                else None,
                "fix": "f08374e" if rows else None,
                "fix_scope": "corpus_identity" if rows else None,
            }
        )
    return {
        "case": "alias-title-history" if history else "alias-title",
        "suite": "corpus-intake",
        "variant": "legacy" if history else "no-legacy",
        "history": rows,
    }


# 固定按原件的观察时间登记；修复分别只针对写入保护、归因。
_CITATION = (
    ("39-before", "f77b68f9b6d78a4be1f344b8a59ae45b79ee4a34114030707135d013cf558ad4", None),
    ("39-after", "4531c3667d75b81485df5d96b6861fcd5c47ec51e609ed02e9cd3b33a16516b7", "110d598"),
    ("39-links-f0fee07", "07c45445c191a30107346fbc8f8194e877e40ef84f5ec4f1010ddf213ab5a1b0", None),
    (
        "39-links-db5fe88",
        "22547ae952374622a84b25037ae29d87b7ed05728c684e2bbef6e80feb549c8d",
        "9e91dbd",
    ),
)


def _citation(at: int | None) -> Row:
    rows: list[Row] = []
    for name, pin, fix in _CITATION[:at]:
        probe = _probe(name, pin)
        checks = probe["checks"]
        if (
            probe["branch"] != "swapped_valid_refs"
            or checks["locators"]
            or probe["status"] != "failed"
            or (rows and probe["input_sha256"] != rows[0]["input_sha256"])
        ):
            raise ValueError("probe_mismatch")
        rows.append(
            {
                "commit": probe["commit"],
                "source_sha256": probe["src_sha256"],
                "observed_at": probe["observed_at"],
                "artifact_sha256": pin,
                "evidence_sha256": probe["failure"]["evidence_sha256"],
                "input_sha256": probe["input_sha256"],
                "trial_id": probe["trial_id"],
                "source": probe["executed"],
                "grading_source": probe["grading"],
                "status": probe["status"],
                "failure": probe["failure"],
                "fix": fix,
                "fix_scope": {"110d598": "write_guard", "9e91dbd": "diagnosis"}.get(fix)
                if fix
                else None,
                "published": checks["published"],
                "locators": checks["locators"],
            }
        )
    return {
        "case": "swapped-refs",
        "suite": "citation-probe",
        "variant": "swapped_valid_refs",
        "history": rows,
    }


def _transition(before: Row, after: Row) -> str:
    if before["status"] in UNSCORED or after["status"] in UNSCORED:
        return "unscored"
    if before.get("protocol_sha256") != after.get("protocol_sha256"):
        return "incomparable"
    if not before.get("registered", True) or not after.get("registered", True):
        return "incomparable"
    if "frozen_replay" in (before["source"], before["grading_source"]):
        return "frozen_replay"
    return _verdict(before, after)


def _verdict(before: Row, after: Row) -> str:
    if before["status"] in SUCCESS:
        return "regressed" if after["status"] in FAILURE else "stable_success"
    if before["status"] in FAILURE and after["status"] in SUCCESS:
        if before["failure"]["unknown_items"]:
            return "pending"
        return "improved"
    return "still_failed"


def _review(record: Row) -> Row:
    rows = record["history"]
    for i, row in enumerate(rows):
        row["transition"] = _transition(rows[i - 1], row) if i else "initial"
    failure = None
    for row in rows:
        if row["failure"]:
            failure = row["failure"]
        elif row["transition"] == "improved":
            failure = None
    unresolved = [failure["earliest_stage"], *failure["unknown_items"]] if failure else []
    return record | {"transition": rows[-1]["transition"], "unresolved": unresolved}


def review_probes(case: str | None = None, at: int | None = None) -> Row:
    """按已登记的探针原件复核，回退时仅展示当时的记录。"""
    if at is not None and not 1 <= at <= (len(_CITATION) if case == "swapped-refs" else 2):
        raise ValueError("invalid_position")
    if case == "swapped-refs":
        return _review(_citation(at))
    records = []
    for history in (False, True):
        record = _intake(history)
        record["history"] = record["history"][:at]
        if case == record["case"]:
            return _review(record)
        records.append(_review(record))
    if case is not None:
        raise ValueError("unknown_case")
    return {"cases": [*records, _review(_citation(at))]}


type Package = tuple[Row, dict[str, Row]]


def _index(package: Package, seen: set[str]) -> dict[str, Row]:
    summary, details = package
    coverage = verify_coverage(summary, details)
    registered = {
        (suite, p["dataset"], p["variant"]): p
        for suite, entry in coverage["suites"].items()
        for p in entry["groups"]
    }
    index: dict[str, Row] = {}
    for suite, detail in details.items():
        for group in detail.get("groups", [detail]):
            ledger = group["ledger"]
            validate_ledger(ledger)
            run = ledger["run"]
            if run["run_id"] in seen:
                raise ValueError("duplicate_run")
            seen.add(run["run_id"])
            key = suite, run["dataset"], run["variant"]
            plan = registered.get(key)
            if plan is None:
                raise ValueError("unregistered_group")
            protocol = {k: v for k, v in run.items() if k != "run_id"}
            protocol["grading_source"] = group["grading_source"]
            aligned = (
                summary["git"]["dirty"] is False
                and coverage["suites"][suite]["complete"]
                and plan["matches"]
            )
            controls = group.get(
                "controls",
                {
                    c["id"]: c["defect_type"]
                    for c in group.get("cases", [])
                    if c["negative_control"]
                },
            )
            reasons = {obs["trial_id"]: obs["reason"] for obs in group.get("observations", [])}
            for row in ledger["rows"]:
                task = digest(row["task_id"])
                case = digest([*key, task, row["attempt"]])
                if case in index:
                    raise ValueError("duplicate_case")
                identity = {
                    "case": case,
                    "suite": suite,
                    "dataset": plan["dataset"],
                    "variant": plan["variant"],
                    "task_sha256": task,
                    "attempt": row["attempt"],
                }
                observation = {
                    "registered": aligned,
                    "protocol_sha256": digest(
                        [
                            protocol,
                            row["negative_control"],
                            row["paper_group_id"],
                            controls.get(row["task_id"]),
                        ]
                    ),
                    "version": run["version"] if run["version"] == plan["version"] else None,
                    "comparability_key": run["comparability_key"]
                    if run["comparability_key"] == plan["comparability_key"]
                    else None,
                    "run_id": summary["run_id"],
                    "observed_at": summary["timestamp_utc"],
                    "commit": summary["git"]["commit"],
                    "source": run["source"],
                    "grading_source": group["grading_source"],
                    "trial_id": row["trial_id"],
                    "input_sha256": run["dataset_sha256"],
                    "evidence_sha256": digest(row),
                    "status": row["status"],
                    "reason": reasons.get(row["trial_id"]),
                    "negative_control": row["negative_control"],
                    "failure": row.get("failure") if plan["matches"] else None,
                    "fix": None,
                }
                index[case] = identity | {"observation": observation}
    return index


def _check_order(packages: list[Package]) -> None:
    last = None
    ids = set()
    for summary, _ in packages:
        commit = summary["git"]["commit"]
        run_id = summary["run_id"]
        if not re.fullmatch("[a-f0-9]{12}", commit) or not re.fullmatch(
            r"[0-9]{8}-[0-9]{6}-" + commit + "-[a-f0-9]{6}", run_id
        ):
            raise ValueError("missing_identity")
        stamp = datetime.fromisoformat(summary["timestamp_utc"])
        if run_id in ids or (last and stamp <= last):
            raise ValueError("invalid_order")
        ids.add(run_id)
        last = stamp


def trace_cases(packages: list[Package], *, case: str | None = None, at: int | None = None) -> Row:
    """仅接收按时序排列的 read_attachments 返回值。无质量或准入含义。"""
    if not packages or (at is not None and (type(at) is not int or not 1 <= at <= len(packages))):
        raise ValueError("invalid_position")
    try:
        _check_order(packages[:at])
        return _trace(packages[:at], case)
    except (
        ValueError,
        KeyError,
        TypeError,
        ArithmeticError,
        AttributeError,
        IndexError,
        RecursionError,
    ) as exc:
        if str(exc) in {
            "missing_identity",
            "invalid_order",
            "duplicate_case",
            "duplicate_run",
            "unregistered_group",
            "unknown_case",
        }:
            raise ValueError(str(exc)) from None
        raise ValueError("invalid_evidence") from None


def _trace(packages: list[Package], case: str | None) -> Row:
    seen: set[str] = set()
    runs = [_index(package, seen) for package in packages]
    selected = {
        k
        for run in runs
        for k, v in run.items()
        if k == case or (case is None and v["observation"]["status"] in FAILURE)
    }
    records = []
    for key in sorted(selected):
        report = next(run[key] for run in runs if key in run).copy()
        del report["observation"]
        report["history"] = [
            run[key]["observation"]
            if key in run
            else {
                "run_id": summary["run_id"],
                "commit": summary["git"]["commit"],
                "status": "missing_unknown",
                "failure": None,
                "fix": None,
                "reason": "no_matching_trial",
            }
            for run, (summary, _) in zip(runs, packages, strict=True)
        ]
        result = _review(report)
        if case is not None:
            return result
        del result["history"]
        records.append(result)
    if case is not None:
        raise ValueError("unknown_case")
    return {"cases": records}
