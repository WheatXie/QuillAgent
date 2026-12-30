"""按登记题目检查记忆选择，空集与缺失分开处理。"""

import json
from hashlib import sha256
from pathlib import Path
from typing import Any

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.catalog import REPO_ROOT
from qa_lib.memory_signals import LEGACY

# isort: split
from eval.memory_metrics import POLICIES, summary, table
from eval.memory_paired import _build_suite

DATA = REPO_ROOT / "eval/datasets"
SPLITS = {
    "check": "33810f2cfd5f2a5942830636b62b108b16739d4757018c6745f57ef42f85be91",
    "holdout": "220e162946539ab467254075bb073fbb6a0a19ad8c656a7561692201b5d8e13c",
    "paper": "be60d51b4810d5d2195256c52b3726745e59c0969fffb42466fe0ac4f32cb744",
    "field": "32ac2ac779da9d6ac61f46321ae79d376fba26fb71b46bb99a54f7e6446a2d75",
    "blind": "43c0c5e62b263607320a17bee3b42c5aee590b8e1926c8a8b697142ef9f0f33a",
}
LOCAL = "local_execution"
CHECK = ("last_five", "lexical", "memory")


def verified(path: Path, expected: str) -> Any:
    """只接受登记的离线资源。"""
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise Gap("missing_resource") from exc
    if sha256(raw).hexdigest() != expected:
        raise Gap("fingerprint_mismatch")
    return json.loads(raw)


def _cases(splits: tuple[str, ...]) -> list[Row]:
    cases = []
    for split in splits:
        data = verified(DATA / f"memory-{split}.v1.json", SPLITS[split])
        require(isinstance(data, list))
        cases.extend(c | {"split": split} for c in data)
    return cases


def _validate(case: Row, row: Row, policies: tuple[str, ...]) -> None:
    require(row["id"] == case["id"])
    require(digest(row["expected"]) == digest(sorted(case["expected"])))
    for p in policies:
        values = row[p]
        require(isinstance(values, list) and len(set(values)) == len(values))
        require(all(type(i) is int and 0 <= i < len(case["older"]) for i in values))


def _group(
    dataset: str,
    splits: tuple[str, ...],
    rows: list[Row],
    policy: str,
    *,
    excluded: set[str] | None = None,
) -> Group:
    version = {
        "previous": "99b4a65",
        "semantic": "scores.v1",
        "llm_or_local": "choice.v1",
        "agree": "workspace.scores.v1",
        "gated_semantic": "workspace.scores.v1",
    }.get(policy, policy if policy in PAIRED else "workspace")
    source = (
        FROZEN
        if policy in ("previous", "semantic", "llm_or_local") and not dataset.endswith("fallback")
        else LOCAL
    )
    if dataset.endswith("fallback"):
        version = "workspace"
    trials: list[Row] = []
    for row in rows:
        cid = row["id"]
        if excluded and cid in excluded:
            trials.append(
                {
                    "task_id": cid,
                    "status": "skipped",
                    "reason": "missing_result"
                    if policy == "llm_or_local" and source == FROZEN
                    else "excluded",
                }
            )
            continue
        if sorted(row[policy]) == row["expected"]:
            trials.append({"task_id": cid, "status": "passed"})
        else:
            trials.append(
                {
                    "task_id": cid,
                    "status": "failed",
                    "failure": {
                        "earliest_stage": "memory",
                        "evidence_sha256": digest([cid, policy, row[policy], row["expected"]]),
                    },
                }
            )
        if not row["expected"] or (dataset, policy) in LEGACY:
            expected, picked = set(row["expected"]), set(row[policy])
            trials[-1]["measurements"] = {
                "targets": len(expected),
                "picked": len(picked),
                "hits": len(expected & picked),
            }
            if not expected:
                trials[-1]["measurements"]["candidates"] = row["candidates"]
    return Group(
        dataset,
        digest({s: SPLITS[s] for s in splits}),
        version,
        policy,
        source,
        {r["id"]: 1 for r in rows},
        trials,
        {r["id"]: "irrelevant_recall" for r in rows if not r["expected"]},
    )


def _with_sizes(cases: list[Row], rows: list[Row]) -> list[Row]:
    sizes = {c["id"]: len(c["older"]) for c in cases}
    return [r | {"candidates": sizes[r["id"]]} for r in rows]


def _check(data: Row) -> list[Group]:
    if "details" not in data:
        raise Gap("aggregate_only")
    require(data.keys() == {*CHECK, "details", "questions", "stress_chars"})
    stress = data["stress_chars"]
    require(
        stress.keys() == {"last_five", "memory"}
        and all(type(v) is int and v >= 0 for v in stress.values())
    )
    rows = data["details"]
    require(type(data["questions"]) is int and data["questions"] == len(rows) == 20)
    cases = _cases(("check",))
    for case, row in zip(cases, rows, strict=True):
        require(row.keys() == {"id", "expected", *CHECK})
        _validate(case, row, CHECK)
    for policy in CHECK:
        require(digest(summary(rows, policy)) == digest(data[policy]))
    rows = _with_sizes(cases, rows)
    return [_group("memory.check.v1", ("check",), rows, p) for p in CHECK]


DEV = ("check", "holdout", "paper", "field")
BLIND = ("blind",)
PAIRED = ("naive_last_five", "c4ae3db", "208dbaa")


def _paired(data: Row) -> list[Group]:
    require(data.keys() == {"protocol", "sources", "datasets"})
    # 固定提交、两个源码指纹、门控版本、窗口与离线协议。
    require(
        digest([data["protocol"], data["sources"]])
        == "a31fb5c72d00ccd82a4e91bd86493500f43b6e1152e1921dd68669d0c2ed1190"
    )
    require(data["datasets"].keys() == {"dev_104", "blind_40"})
    groups = []
    for key, splits in (("dev_104", DEV), ("blind_40", BLIND)):
        suite = data["datasets"][key]
        if "predictions" not in suite:
            raise Gap("aggregate_only")
        rows = suite["predictions"]
        cases = _cases(splits)
        for c, r in zip(cases, rows, strict=True):
            _validate(c, r, PAIRED)
            require(type(r["gate_open_candidate"]) is bool)
            require(r["gate_open_candidate"] or not r["208dbaa"])
        # 同一份逐题观测需能复原所有分母、配对、差异原因及分片。
        expected = _build_suite(
            splits,
            {s: [c for c in cases if c["split"] == s] for s in splits},
            {s: SPLITS[s] for s in splits},
            {"predictions": {r["id"]: r["c4ae3db"] for r in rows}},
            {
                "predictions": {r["id"]: r["208dbaa"] for r in rows},
                "gate_open": {r["id"]: r["gate_open_candidate"] for r in rows},
            },
            old_rev="c4ae3db",
            new_rev="208dbaa",
            include_by_kind=splits == BLIND,
        )
        require(digest(expected) == digest(suite))
        rows = _with_sizes(cases, rows)
        groups.extend(_group("memory." + key + ".v1", splits, rows, p) for p in PAIRED)
    return groups


SCORES = {
    "choice-blind.json": "272e91e9c867f36febd2a366a0fda66d3ea56bbd16f6d910d27c8c91be0eeecc",
    "local-99b4a65.json": "6c5835da59e64057c6cd69bee270f6f720509184ec7d2346667a12534bce0e86",
    "semantic-blind-scores.json": "9e028752f48b81c71dd5c658f93380825234a796b3eea9ff02e491c79494eff5",
    "semantic-check-scores.json": "e08c139cedda0acd7ce2bb8f1fe8be8e031679b1eedc8269099c7b10d6d1abf2",
    "semantic-field-scores.json": "b03253f71efb684c8c43076634374b2c492283c5fb9df55199ca23e45580ed16",
    "semantic-holdout-scores.json": "c16bd52c90c02b8ce22fbd47068ef2bf8a3ffea87f88cd7826dd8d7faaf57312",
    "semantic-paper-scores.json": "581fea1ad7212485cb71b96dc1e1c374e1b912b6f51cb198f1b199c37bf6586f",
}
FROZEN = "frozen_replay"


def _scores(name: str) -> Row:
    return verified(DATA / "memory-scores" / name, SCORES[name])


def _validate_arena(
    splits: tuple[str, ...], rows: list[Row], *, blind: bool
) -> tuple[set[int], list[Row]]:
    old = _scores("local-99b4a65.json")
    vectors = {s: _scores(f"semantic-{s}-scores.json")["scores"] for s in splits}
    frozen = _scores("choice-blind.json") if blind else {}
    failed = {
        i
        for run in frozen.get("runs", [])
        if run.get("error")
        for i in range(run["offset"], run["offset"] + frozen["batch"])
    }
    cases = _cases(splits)
    for idx, (case, r) in enumerate(zip(cases, rows, strict=True)):
        cid, split = case["id"], case["split"]
        extra = {"llm_error", "llm_or_local"} if blind else set()
        require(r.keys() == {"id", "expected", "split", "fallback", *POLICIES, *extra})
        _validate(case, r, (*POLICIES, "llm_or_local") if blind else tuple(POLICIES))
        require(r["split"] == split and r["previous"] == old[split]["predictions"][cid])
        scores = vectors[split][cid]
        top = sorted(
            (i for i, v in enumerate(scores) if v >= 0.65),
            key=lambda i: (scores[i], i),
            reverse=True,
        )[:2]
        require(r["semantic"] == sorted(top) and r["gated_semantic"] in ([], sorted(top)))
        require(r["agree"] == [i for i in top if i in r["lexical"]])
        require(digest(r["fallback"]) == digest(r["lexical"] or sorted(top)))
        if blind:
            require(r["llm_error"] is (idx in failed))
            actual = r["memory"] if idx in failed else frozen["predictions"][cid]
            require(digest(r["llm_or_local"]) == digest(actual))
    return failed, _with_sizes(cases, rows)


def _arena(data: Row, *, blind: bool) -> list[Group]:
    splits = BLIND if blind else DEV
    name = "memory.blind_40.v1" if blind else "memory.dev_104.v1"
    extras = {"returned_only", "llm_returned"} if blind else set()
    if "rows" not in data:
        raise Gap("aggregate_only")
    require(data.keys() == {"size", "results", "rows", *extras})
    rows = data["rows"]
    require(type(data["size"]) is int and data["size"] == len(rows))
    failed, rows = _validate_arena(splits, rows, blind=blind)
    require(digest(data["results"]) == digest(table(rows)))

    def groups_for(dataset: str, policies: list[str], excluded: set[str]) -> list[Group]:
        groups = []
        for p in policies:
            groups.append(_group(dataset, splits, rows, p, excluded=excluded))
        return groups

    groups = groups_for(name, POLICIES, set())
    if blind:
        returned = [r for r in rows if not r["llm_error"]]
        require(type(data["llm_returned"]) is int and data["llm_returned"] == len(returned))
        require(digest(data["returned_only"]) == digest(table(returned)))
        groups.extend(
            groups_for(
                name + ".returned", [*POLICIES, "llm_or_local"], {rows[i]["id"] for i in failed}
            )
        )
        groups.append(
            _group(
                name + ".fallback",
                splits,
                rows,
                "llm_or_local",
                excluded={r["id"] for r in returned},
            )
        )
    return groups


SNAPSHOT = "14790eb009c3aa18ef053bf38d8acea72c96fed3eaf9cd7fce6c6ce21b12bda2"
BENCHMARK = "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1"
TOOLS = "e84c693d54b46651e7ef0ae07456458bc71aa244a270eb088a3cff90dc4c0830"


def _visibility(qid: str, policy: str, row: Row, raw: Row) -> Row:
    # q11–q24 的数字前缀在登记集合内唯一，长描述不进入台账。
    task: Row = {"task_id": qid[:3]}
    if policy in ("208dbaa_default", "duplicates", "current"):
        m = {"approx_tokens": row["approx_tokens"]}
        if row["answerable"] and policy == "208dbaa_default":
            m["visible"] = row["visible_count"]
            m["required"] = row["required_count"]
        elif row["answerable"]:
            m["visible"] = len(row["visible"])
            m["required"] = len(row["missing"]) + m["visible"]
        task["measurements"] = m
    if not row["answerable"]:
        return task | {"status": "skipped", "reason": "measurement_only"}
    if row["all"]:
        return task | {"status": "passed"}
    # 原始上下文已不完整时，不能把上游缺口归咎于压缩。
    return task | {
        "status": "failed",
        "failure": {
            "earliest_stage": "compression" if raw["all"] else "context",
            "unknown_items": [] if raw["all"] else ["retrieval", "tool", "grading"],
            "evidence_sha256": digest([qid, policy, row, raw]),
        },
    }


def _compression_groups(strategies: Row, source: str) -> list[Group]:
    groups = []
    for policy, entry in strategies.items():
        questions = entry["questions"]
        rows = [
            _visibility(qid, policy, r, strategies["raw"]["questions"][qid])
            for qid, r in questions.items()
        ]
        groups.append(
            Group(
                "compression.holdout.v2",
                BENCHMARK,
                entry.get("commit", "workspace"),
                policy,
                source,
                {f"q{i}": 1 for i in range(11, 25)},
                rows,
            )
        )
    return groups


def _frozen_compression(data: Row) -> list[Group]:
    if "snapshot_sha256" not in data:
        raise Gap("aggregate_only")
    if data["snapshot_sha256"] != SNAPSHOT:
        raise Gap("fingerprint_mismatch")
    record = verified(DATA / "compression-snapshot.v1.json", SNAPSHOT)
    verified(DATA / "research-benchmark.v2.json", BENCHMARK)
    strategies = record["strategies"]
    require(
        digest(data)
        == digest(
            {
                "verified": True,
                "kind": "frozen_recomputation_check",
                "snapshot_sha256": SNAPSHOT,
                "dataset_sha256": BENCHMARK,
                "tools_snapshot_sha256": TOOLS,
                "strategies": {k: v["aggregate"] for k, v in strategies.items()},
                "paired_deltas": record["paired_deltas"],
            }
        )
    )
    return _compression_groups(strategies, FROZEN)


COUNTERS = (
    "aliases",
    "tool_chars",
    "approx_tokens",
    "steps_compressed",
    "catalog_ids",
    "catalog_total",
    "final_chars",
)
MODES = ("raw", "prefix", "ends", "previous", "duplicates", "current")


def _validate_visibility(entry: Row, tasks: Row) -> None:
    require(entry.keys() == {"questions", "aggregate"})
    rows = entry["questions"]
    require(rows.keys() == tasks.keys())
    for qid, expected in tasks.items():
        row = rows[qid]
        require(
            row.keys()
            == {
                "answerable",
                "visible",
                "missing",
                "best_recall",
                "all",
                "peak_tool_chars",
                *COUNTERS,
            }
        )
        require(all(type(row[k]) is int and row[k] >= 0 for k in (*COUNTERS, "peak_tool_chars")))
        require(row["catalog_ids"] <= row["catalog_total"])
        require(row["answerable"] is (expected["outcome"] == "answer"))
        # 此版所有可答题恰好有一组必需证据。替代证据集需要新协议。
        sets = expected.get("evidence_sets", [])
        require(len(sets) == int(row["answerable"]))
        required = set(sets[0]) if sets else set()
        visible = set(row["visible"])
        require(visible <= required and row["visible"] == sorted(visible))
        require(row["missing"] == sorted(required - visible))
        require(row["all"] is (bool(required) and required == visible))
        require(
            type(row["best_recall"]) is float
            and row["best_recall"] == (len(visible) / len(required) if required else 0.0)
        )
    target = [r for r in rows.values() if r["answerable"]]
    require(
        digest(entry["aggregate"])
        == digest(
            {
                "questions": len(rows),
                "answerable": len(target),
                "complete": sum(r["all"] for r in target),
                "visible": sum(len(r["visible"]) for r in target),
                "required": 30,
                "peak_tool_chars": max(r["peak_tool_chars"] for r in rows.values()),
                **{k: sum(r[k] for r in rows.values()) for k in COUNTERS},
            }
        )
    )


def _local_compression(data: Row) -> list[Group]:
    if data.get("inputs") != {"dataset_sha256": BENCHMARK, "tools_sha256": TOOLS}:
        raise Gap("fingerprint_mismatch")
    require(data.keys() == {"inputs", *MODES})
    benchmark = verified(DATA / "research-benchmark.v2.json", BENCHMARK)
    ids = {f"q{i}" for i in range(11, 25)}
    tasks = {q["id"]: q["expected"] for q in benchmark["questions"] if q["id"][:3] in ids}
    for policy in MODES:
        _validate_visibility(data[policy], tasks)
    return _compression_groups({p: data[p] for p in MODES}, LOCAL)


ADAPTERS: dict[str, Adapter] = {
    "compression": Adapter(_local_compression, 84, LOCAL),
    "compression-paired": Adapter(_frozen_compression, 84, FROZEN),
    "memory-check": Adapter(_check, 60, LOCAL),
    "memory-paired": Adapter(_paired, 432, LOCAL),
    "memory-arena": Adapter(lambda d: _arena(d, blind=False), 832, LOCAL),
    "memory-arena-blind": Adapter(lambda d: _arena(d, blind=True), 720, LOCAL),
}
