"""只读历史试验索引。冻结快照和可选的历史策略实跑不能用于候选准入。"""

import argparse
import hashlib
import importlib
import json
import sys
from pathlib import Path
from statistics import fmean
from typing import Any

import agent_reliability
import case_ledger
import history_manifest
import industry_score
import memory_paired
import qasper_evidence
import rag_score
import rag_transfer

type Record = dict[str, Any]
BASE = Path(__file__).resolve().parent

# 直接运行本脚本时也使用 QA 的同一套逐题投影。
if str(BASE.parent / "scripts") not in sys.path:
    sys.path.insert(0, str(BASE.parent / "scripts"))
case_registry = importlib.import_module("qa_lib.case_registry")


def _read(path: Path, digest: str) -> Record:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("historical snapshot changed")
    return json.loads(raw)


def _digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _trial(task, ok, stage, evidence, *, pending=(), attempt=1, refused=False) -> Record:
    success, failure = ("abstained_correct", "abstained_wrong") if refused else ("passed", "failed")
    row: Record = {"task_id": task, "attempt": attempt, "status": success if ok else failure}
    if not ok:
        row["failure"] = {
            "earliest_stage": stage,
            "evidence_sha256": _digest(evidence),
            "unknown_items": list(pending),
        }
    return row


def _record(
    out: Record,
    name: str,
    rows: list[Record],
    total: int,
    *,
    dataset: str,
    digest: str,
    scope: str,
    metric: str,
    variant: str,
    version: str = "v1",
    source: str = "frozen_replay",
    grading: str = "local_execution",
    **details: object,
) -> None:
    run = {
        "run_id": name,
        "dataset": dataset,
        "dataset_sha256": digest,
        "scope": scope,
        "comparability_key": metric,
        "unit": "trial",
        "environment": "offline",
        "variant": variant,
        "version": version,
        "source": source,
    }
    report = case_ledger.build_ledger(run, rows, total)
    case_ledger.validate_ledger(report)
    out["ledgers"][name] = report
    out["summaries"][name] = dict(
        unique_cases=len({r["task_id"] for r in rows}),
        total_trials=total,
        eligible=sum(r["status"] not in case_ledger.UNSCORED for r in rows),
        grading_source=grading,
        **details,
    )


def _pair(out: Record, before: str, after: str) -> None:
    out["pairs"][f"{before}--{after}"] = case_ledger.pair_ledgers(
        out["ledgers"][before], out["ledgers"][after]
    )


def _reliability(out: Record) -> None:
    snapshot = _read(
        agent_reliability.SNAPSHOT,
        "a92ea93ad77ca830e75c0a82b735ed1830a9f4c01250c786bc1ee56ba9cd6d41",
    )
    scored = agent_reliability.score(snapshot)
    for version, key in zip(agent_reliability.VERSIONS, ("before", "after"), strict=True):
        by_task = scored[key]["by_task"]
        rows = []
        for obs in snapshot["runs"][version]:
            task, attempt = obs["task_id"], obs["trial"]
            reason = by_task[task][attempt - 1]
            if reason not in ("pass", "retrieval_gap"):
                raise ValueError("unmapped reliability failure")
            rows.append(
                _trial(
                    task,
                    reason == "pass",
                    "locator",
                    obs,
                    attempt=attempt,
                    refused=obs["refusal"],
                    pending=("retrieval", "parse", "grading"),
                )
            )
        _record(
            out,
            f"reliability.{version}",
            rows,
            24,
            dataset="agent-reliability-v1",
            digest=snapshot["dataset_sha256"],
            scope="eight-by-three",
            metric="locator-or-abstain.v1",
            variant="agent",
            version=version,
            all_attempts_passed=sum(reasons == ["pass"] * 3 for reasons in by_task.values()),
        )
    _pair(out, "reliability.c4ae3db", "reliability.208dbaa")


def _empty_archive() -> Record:
    return {
        "schema_version": "historical-cases.v1",
        "intent": "historical_replay",
        "ledgers": {},
        "pairs": {},
        "summaries": {},
    }


def build_frozen(suite: str) -> Record:
    """仅复算指定历史套件，QA 不加载其他套件的数据或运行可选策略。"""
    out = _empty_archive()
    {
        "rag-transfer": _transfer,
        "industry": _industry,
        "rag-scifact": _scifact_qa,
        "agent-reliability": _reliability,
    }[suite](out)
    return out


def build_archive(*, memory: bool = False) -> Record:
    """以独立台账保留每组执行来源、口径、切分和版本。"""
    out = _empty_archive()
    _reliability(out)
    _transfer(out)
    _scifact(out)
    _industry(out)
    _compression(out)
    if memory:
        _memory(out)
    _coverage(out)
    return out


def _windows(row, system, strategy, positions):
    windows = []
    for index in row["top"][system]:
        key, length, offset, *costs = row["windows"][index]
        if strategy == "center":
            offset = max(0, length - 450) // 2
        elif strategy == "semantic":
            offset = positions[key][0]
        windows.append([key, length, offset, *costs])
    return windows


def _location(task, row, system, strategy, positions):
    windows = _windows(row, system, strategy, positions)
    hits = rag_transfer.measure(row["target"], windows)
    hit = hits[strategy if strategy in ("full", "prefix") else "query"]
    stage = "crop" if hits["full"] else "locator" if hits["page"] else "retrieval"
    return _trial(task, hit, stage, [strategy, row["target"], windows])


def _transfer(out: Record) -> None:
    rag_transfer.replay()  # 锁原窗、两份协议、追加截取偏移及来源切分
    raw = rag_transfer.SNAPSHOT.read_bytes()
    rows = json.loads(raw)["rows"]
    positions = json.loads((BASE / "baselines/rag-crop.json").read_bytes())["positions"]
    for split, n in (("D16", 16), ("H32", 32)):
        for system in rag_transfer.SYSTEMS:
            key = f"{split}.{system}"
            followup = system in ("convex", "rrf")
            for strategy in (
                "full",
                "prefix",
                "query",
                *(("center", "semantic") if followup else ()),
            ):
                extra = strategy in ("center", "semantic")
                trials = [
                    _location(q, row, system, strategy, positions[q])
                    for q, row in rows.items()
                    if q.startswith(split[0])
                ]
                _record(
                    out,
                    f"{key}.{strategy}",
                    trials,
                    n,
                    dataset="rag-transfer-v1",
                    digest=hashlib.sha256(raw).hexdigest(),
                    scope=split + (".posthoc" if extra else ".original"),
                    metric="intact.top5.window900.overlap220"
                    + (".full" if strategy == "full" else ".clip450"),
                    variant=f"{system}.{strategy}",
                )
            _pair(out, f"{key}.prefix", f"{key}.query")
            if followup:
                _pair(out, f"{key}.center", f"{key}.semantic")
        for strategy in ("full", "prefix", "query", "center", "semantic"):
            _pair(out, f"{split}.rrf.{strategy}", f"{split}.convex.{strategy}")


def _scifact_qa(out: Record) -> None:
    """QA 加列选型九档。原全量历史索引仍只收录确认集。"""
    out["ndcg_by_task"] = {}
    _scifact(out)
    digest = "bae8846855242e8701be0d37a8729e97c931e786fc916690c7fadd7142abb101"
    choice = _read(BASE / "baselines/rag-choice.json", digest)
    protocol = _read(rag_score.PROTOCOL, choice["protocol"])
    weights = protocol["bm25_weights"]
    grid = choice["grid"]
    weight, means = rag_score.choose(grid, weights)
    if weight != choice["weight"] or any(
        abs(a - b) > 1e-14 for a, b in zip(means, choice["scores"], strict=True)
    ):
        raise ValueError("unexpected SciFact selection")
    for index, w in enumerate(weights):
        name = f"scifact.selection.bm25_{w}"
        trials = []
        scores = {}
        for task, row in grid.items():
            metrics = rag_score.metrics(row[index])
            trials.append(_trial(task, metrics["complete_10"], "retrieval", [task, w, row[index]]))
            scores[task] = metrics[rag_score.PRIMARY]
        out["ndcg_by_task"][name] = scores
        _record(
            out,
            name,
            trials,
            809,
            dataset="rag-scifact-v1",
            digest=digest,
            scope="selection",
            metric="complete.at10",
            variant=f"bm25_{w}",
            ndcg_at_10=fmean(scores.values()),
        )


def _scifact(out: Record) -> None:
    # 用锁定的确认集顺序与原打分函数。无需重新执行十万次置换。
    digest = "a9dca0ebd4f8e55d49b3cf32a8389acd76dfcb37251edaee30a1bfc0ce96bb65"
    snapshot = _read(BASE / "baselines/rag-scifact.json", digest)
    if tuple(snapshot["systems"]) != rag_score.SYSTEMS:
        raise ValueError("unexpected rank order")
    for index, system in enumerate(rag_score.SYSTEMS, start=1):
        trials = []
        scores = {}
        for task, row in snapshot["rows"].items():
            metrics = rag_score.metrics(row[index])
            trials.append(_trial(task, metrics["complete_10"], "retrieval", [row[0], row[index]]))
            scores[task] = metrics[rag_score.PRIMARY]
        if "ndcg_by_task" in out:
            out["ndcg_by_task"][f"scifact.{system}"] = scores
        _record(
            out,
            f"scifact.{system}",
            trials,
            300,
            dataset="rag-scifact-v1",
            digest=digest,
            scope="confirmation",
            metric="complete.at10",
            variant=system,
            ndcg_at_10=fmean(scores.values()),
        )
    _pair(out, "scifact.rrf", "scifact.convex")


def _industry(out: Record) -> None:
    snapshot = _read(
        industry_score.SNAPSHOT, "c39ff2dd53c0bfd463858848b114ded8714dbab94773553c4c5e007f0055b42b"
    )
    failures = industry_score.score(snapshot)["failures"]
    cases = {row["id"]: row for row in snapshot["cases"]}
    gold = {
        q["id"]: {p["id"] for p in q["evidence"]}
        for q in json.loads(industry_score.DATA.read_bytes())["questions"]
    }
    strict = [
        _trial(
            task,
            task not in failures,
            "answer" if task in snapshot["disputed"] else "citation",
            row,
            pending=("grading",) if task in snapshot["disputed"] else (),
            refused=row["refused"],
        )
        for task, row in cases.items()
    ]
    _record(
        out,
        "industry.strict",
        strict,
        128,
        dataset="industry-v1",
        digest=snapshot["dataset_sha256"],
        scope="abstracts",
        metric="strict.or.abstain",
        variant="reader",
        version=snapshot["commit"],
        grading="frozen_replay",
    )
    for mode in industry_score.MODES:
        for label, n, field in (
            ("original", 112, "top3"),
            ("paired", 32, "top3"),
            ("rewrite", 32, "rewrite_top3"),
        ):
            trials = [
                _trial(
                    task,
                    expected <= set(cases[task][field][mode]),
                    "retrieval",
                    [sorted(expected), cases[task][field][mode]],
                )
                for task, expected in gold.items()
                if expected and (n == 112 or "rewrite_top3" in cases[task])
            ]
            _record(
                out,
                f"industry.{label}.{mode}",
                trials,
                n,
                dataset="industry-v1",
                digest=snapshot["dataset_sha256"],
                scope=f"positive.{n}",
                metric="complete.at3",
                variant=f"{label}.{mode}",
                version=snapshot["commit"],
            )
        _pair(out, f"industry.paired.{mode}", f"industry.rewrite.{mode}")
    _pair(out, "industry.original.bm25", "industry.original.rrf")


def _visibility(task, row, raw):
    # 长题名统一沿用可靠性报告的 qNN 标识，原始映射由冻结文件锁定。
    if not row["answerable"]:
        return {"task_id": task[:3], "attempt": 1, "status": "skipped"}
    return _trial(
        task[:3],
        row["all"],
        "compression" if raw["all"] else "context",
        [raw, row],
        pending=() if raw["all"] else ("retrieval", "context"),
    )


def _compression(out: Record) -> None:
    snapshot = _read(
        BASE / "datasets/compression-snapshot.v1.json",
        "14790eb009c3aa18ef053bf38d8acea72c96fed3eaf9cd7fce6c6ce21b12bda2",
    )
    meta = snapshot["source_meta"]
    raw = snapshot["strategies"]["raw"]["questions"]
    for variant, strategy in snapshot["strategies"].items():
        questions = strategy["questions"]
        trials = [_visibility(task, row, raw[task]) for task, row in questions.items()]
        _record(
            out,
            f"compression.{variant}",
            trials,
            14,
            dataset="compression-paired-v1",
            digest=meta["dataset_sha256"],
            scope="holdout",
            metric="visible.all",
            variant=variant,
            version=strategy["commit"],
            tool_calls=meta["tool_call_count"],
            visible=sum(r["visible_count"] for r in questions.values()),
            required=sum(r["required_count"] for r in questions.values()),
            approx_tokens=sum(r["approx_tokens"] for r in questions.values()),
            billing_equivalent=False,
        )
    _pair(out, "compression.c4ae3db", "compression.208dbaa_default")


def _memory(out: Record) -> None:
    pinned = {
        "dev_104": "fc9957abd1cbb390b1bf88170379b9f0d47859680760e1433f483ccf8ed997d7",
        "blind_40": "60984450b9135a440e7bf774ce16461f5786eb9a038a56144a7d9a1c5c0c095f",
    }
    report = memory_paired.evaluate()
    for split, n in (("dev_104", 104), ("blind_40", 40)):
        suite = report["datasets"][split]
        if _digest(suite["split_sha256"]) != pinned[split]:
            raise ValueError("historical memory split changed")
        for version in (memory_paired.OLD_REV, memory_paired.NEW_REV):
            stats = suite["policies"][version]
            trials = [
                _trial(
                    row["id"],
                    row["expected"] == row[version],
                    "memory",
                    [row["expected"], row[version]],
                )
                for row in suite["predictions"]
            ]
            _record(
                out,
                f"memory.{split}.{version}",
                trials,
                n,
                dataset="memory-paired-v1",
                digest=pinned[split],
                scope=split,
                metric="exact.set",
                variant="production",
                version=report["sources"][version]["commit"],
                source="local_execution",
                **{
                    key: stats[key]
                    for key in (
                        "negative_false_alarms",
                        "negative_questions",
                        "tp",
                        "expected_items",
                        "micro_f1",
                    )
                },
            )
        _pair(out, f"memory.{split}.c4ae3db", f"memory.{split}.208dbaa")


_MODULES = {
    "memory": ("memory-check-v1", "memory-arena-dev", "memory-arena-blind", "memory-paired-v1"),
    "retrieval": (
        "rank-replay-holdout-1800",
        "search-bench-bm25",
        "stage2-hybrid-dev",
        "rag-scifact-v1",
        "qasper-evidence-v1",
    ),
    "compression": ("compression-holdout", "compression-paired-v1"),
    "chunk": ("edit-bench-v1", "stage1-chunking-v1"),
    "locator": (
        "passages-v2",
        "annotation-synthetic",
        "annotation-papers",
        "rag-transfer-v1",
        "agent-reliability-v1",
    ),
    "numeric": ("numeric-check-v1", "numeric-challenge-v1", "numeric-replay-v1"),
    "collaboration": ("team-contrast-v1", "team-live-smoke"),
    "answer": ("stage3-agent-dev", "stage3-agent-holdout", "industry-v1"),
    "tool": ("reproduction-docker",),
    "ui": ("frontend-initial-bundle",),
    "trace": ("agent-state-v1",),
}


def _qasper(out: Record, item: Record) -> None:
    report = qasper_evidence.replay_snapshot()
    detail = case_registry.project_cases(
        item["eval_target"], json.dumps(report, allow_nan=False).encode()
    )
    groups = detail["groups"]
    if detail["reason"] or len(groups) != 2:
        raise ValueError("incomplete historical QASPER projection")
    for arm, group in zip(("body", "section_context"), groups, strict=True):
        ledger = group["ledger"]
        run = ledger["run"]
        if (
            run["dataset"] != "qasper-dev-v0.3"
            or run["variant"] != arm
            or run["version"] != item["scope"]["data_version"]
            or run["comparability_key"] != item["scope"]["comparability_key"]
            or ledger["total_trials"] != 1005
            or group["summary"]["eligible"] != 888
        ):
            raise ValueError("historical QASPER scope changed")
        # 44 为每次执行生成随机运行标识。历史查询用稳定名称重新构建题次标识。
        rows = [{k: v for k, v in row.items() if k != "trial_id"} for row in ledger["rows"]]
        _record(
            out,
            f"qasper.{arm}",
            rows,
            ledger["total_trials"],
            dataset=run["dataset"],
            digest=run["dataset_sha256"],
            scope=run["scope"],
            metric=run["comparability_key"],
            variant=arm,
            version=run["version"],
            source=run["source"],
            grading=group["grading_source"],
        )


def _coverage(out: Record) -> None:
    history = history_manifest.load_history(BASE / "baselines/history.v1.json")
    modules = {key: stage for stage, keys in _MODULES.items() for key in keys}
    coverage: Record = {}
    for item in history["entries"]:
        key = item["id"]
        dataset = key
        if key == "qasper-evidence-v1":
            _qasper(out, item)
            dataset = "qasper-dev-v0.3"
        runs = [
            name for name, ledger in out["ledgers"].items() if ledger["run"]["dataset"] == dataset
        ]
        scope = item["scope"]
        coverage[key] = {
            "module": modules[key],
            "historical_source": item["category"],
            "historical_metrics": {
                m["key"]: {
                    field: m[field] for field in ("unit", "denominator", "before", "current")
                }
                for m in item["metrics"]
            },
            "denominator": scope["denominator"],
            "comparability_key": scope["comparability_key"],
            "runs": runs,
            "granularity": "per_trial" if runs else "aggregate_only",
            "category": None,
            "reason": None if runs else "no_matching_trial_snapshot",
        }
    if not coverage["memory-paired-v1"]["runs"]:
        coverage["memory-paired-v1"]["reason"] = "requires_local_git_execution"
    state = _read(
        BASE / "datasets/state-trials.v1.json",
        "9ba7bd3b3d2fee15614959a298988bb7b0ddd052dc12dffff222f861c3a942b3",
    )
    coverage["agent-state-v1"].update(
        reason="missing_historical_observations",
        registered_defects={r["id"]: r["defect_type"] for r in state["negative_controls"]},
    )
    out["coverage"] = coverage


_FIXED = (
    ("H32.convex.query", "H47", 1),
    ("scifact.rrf", "1", 1),
    ("industry.strict", "Q022", 1),
    ("compression.c4ae3db", "q11", 1),
    ("reliability.208dbaa", "q11", 1),
)


def _offsets(name, task):
    _, system, strategy = name.split(".")
    row = json.loads(rag_transfer.SNAPSHOT.read_bytes())["rows"][task]
    positions = json.loads((BASE / "baselines/rag-crop.json").read_bytes())["positions"][task]
    ranges = []
    for key, length, offset, *_ in _windows(row, system, strategy, positions):
        page, pos = key.rsplit(":", 1)
        if page == row["target"][0]:
            start = int(pos) + (0 if strategy in ("full", "prefix") else offset)
            ranges.append([start, start + (length if strategy == "full" else min(length, 450))])
    return {"target": row["target"], "ranges": ranges}


def _lookup(out: Record, args: argparse.Namespace) -> list[Record]:
    selected = []
    for name, report in out["ledgers"].items():
        for row in report["rows"]:
            task = row["task_id"]
            if args.task is not None:
                if args.task != task:
                    continue
            elif "failure" not in row:
                continue
            if args.pending and row["failure"]["category"] != "UNKNOWN_PENDING":
                continue
            if args.fixed and (name, task, row["attempt"]) not in _FIXED:
                continue
            item = dict(run_id=name, source=report["run"]["source"], **row)
            if args.task and report["run"]["dataset"] == "rag-transfer-v1":
                item.update(_offsets(name, task))
            selected.append(item)
    if args.fixed and len(selected) != len(_FIXED):
        raise ValueError("fixed failure set changed")
    return selected


def main() -> None:
    """默认输出完整报告，也可按题号或失败类型单查。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--memory", action="store_true", help="额外在临时目录执行两个历史提交的本地记忆策略"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--task", help="查原始题号，全文定位附目标页上实际保留的半开区间")
    mode.add_argument("--coverage", action="store_true", help="列出原始分母与缺口")
    mode.add_argument("--fixed", action="store_true", help="只看固定失败样本")
    mode.add_argument("--pending", action="store_true", help="只看已失败但根因未证的题次")
    mode.add_argument("--failures", action="store_true", help="列出所有失败题次")
    args = parser.parse_args()
    archive = build_archive(memory=args.memory)
    if args.coverage:
        result = archive["coverage"]
    elif args.task is not None or args.fixed or args.pending or args.failures:
        result = _lookup(archive, args)
    else:
        result = archive
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
