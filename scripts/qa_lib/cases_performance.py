"""检索与编辑基准。只给有金标且有逐项观测的题打分。"""

import json
import math
import re
import statistics
from hashlib import sha256

from qa_lib.attribution import digest, require
from qa_lib.case_projection import Adapter, Gap, Group, Row
from qa_lib.catalog import REPO_ROOT
from qa_lib.metrics_performance import RANK_VARIANT, discounts

# isort: split
from eval.rank_metrics import summarize

BENCH = "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1"
SNAPSHOTS = "84d54f370b252080ae41a23eb20e7b9c74e246bd3a61ad02b0240a92d50dd563"
LOCAL = "local_execution"
FROZEN = "frozen_replay"


def _locked(name: str, expected: str) -> bytes:
    try:
        raw = (REPO_ROOT / "eval" / name).read_bytes()
    except FileNotFoundError as exc:
        raise Gap("missing_resource") from exc
    if sha256(raw).hexdigest() != expected:
        raise Gap("fingerprint_mismatch")
    return raw


def _benchmark(data: Row) -> Row:
    if data.get("dataset_sha256") != BENCH or data.get("snapshots_sha256") != SNAPSHOTS:
        raise Gap("fingerprint_mismatch")
    return json.loads(_locked("datasets/research-benchmark.v2.json", BENCH))


def _number(n: object) -> None:
    require(type(n) in (int, float) and isinstance(n, (int, float)) and math.isfinite(n) and n >= 0)


def _search(data: Row) -> list[Group]:
    if "trials" not in data:
        raise Gap("aggregate_only")
    dataset = _benchmark(data)
    ids = [q["id"] for q in dataset["questions"] if q["project_id"] == "deep-learning"]
    times: list[float] = data["times_ms"]
    require(type(times) is list and len(times) == 66)
    for n in times:
        _number(n)
    fingerprints = data["fingerprints"]
    require(fingerprints.keys() == set(ids))
    require(all(re.fullmatch("[a-f0-9]{64}", v) for v in fingerprints.values()))
    warm = times[1:]
    expected = {
        "docs": 8,
        "children": 3059,
        "questions": 22,
        "rounds": 3,
        "warm_count": 65,
        "times_ms": times,
        "cold_ms": times[0],
        "p50_ms": statistics.median(warm),
        "p95_ms": sorted(warm)[61],
        "dataset_sha256": BENCH,
        "snapshots_sha256": SNAPSHOTS,
        "fingerprints": fingerprints,
        "trials": [[q, fingerprints[q]] for q in ids] * 3,
    }
    require(digest(data) == digest(expected))
    rows = [
        {
            "task_id": q[:3],
            "attempt": i // 22 + 1,
            "status": "skipped",
            "reason": "measurement_only",
            "measurements": {"latency_ms": times[i]},
        }
        for i, q in enumerate(ids * 3)
    ]
    return [Group("search.v1", BENCH, "workspace", "bm25", LOCAL, {q[:3]: 3 for q in ids}, rows)]


def _grade(task: str, success: bool, stage: str, evidence: object) -> Row:
    row: Row = {"task_id": task, "status": "passed" if success else "failed"}
    if not success:
        row["failure"] = {
            "earliest_stage": stage,
            "evidence_sha256": digest(evidence),
            "unknown_items": [],
        }
    return row


def _passages(data: Row) -> list[Group]:
    if "rows" not in data:
        raise Gap("aggregate_only")
    labels = _benchmark(data)["evidence"]
    require(data.keys() == {"dataset_sha256", "snapshots_sha256", "summary", "rows"})
    keys = ("old", "first", "any_window", "together", "formula")
    plans = {key: {} for key in keys}
    rows: dict[str, list[Row]] = {key: [] for key in keys}
    require(isinstance(data["rows"], list))
    for i, (ev, row) in enumerate(zip(labels, data["rows"], strict=True), 1):
        require(row.keys() == {"id", *keys} and row["id"] == ev["id"])
        require(not row["first"] or row["any_window"])
        task = f"ev{i:02}"
        for key in keys:
            if key == "formula" and not ev.get("locator", {}).get("equation"):
                require(row[key] is None)
                continue
            require(type(row[key]) is bool)
            plans[key][task] = 1
            rows[key].append(
                _grade(task, row[key], "locator" if key == "formula" else "context", [key, row])
            )
    summary = data["summary"]
    chars = {"before_chars", "first_chars", "max_chars", "continued_pages"}
    require(summary.keys() == {"documents", "pages", "labels", *keys, *chars})
    require(all(type(v) is int and v >= 0 for v in summary.values()))
    require((summary["documents"], summary["pages"], summary["labels"]) == (9, 307, 51))
    require(all(summary[k] == sum(r["status"] == "passed" for r in rows[k]) for k in keys))
    return [Group("passages.v2", BENCH, "workspace", k, LOCAL, plans[k], rows[k]) for k in keys]


CANDIDATES = "c6e515e1b8a77eff53978f1349d01faf02b65699532d770b8ca219c7d50d6aa2"


def _recall(sets: list[list[str]], seen: list[str]) -> float:
    return max((len(set(g).intersection(seen)) / len(g) for g in sets), default=0.0)


def _rank_trial(q: Row, r: Row, budget: int, variant: str) -> Row:
    require(
        r.keys()
        == {
            "question",
            "answerable",
            "complete",
            "tool_complete",
            "candidate_visible",
            "visible",
            "tool_visible",
            "recall",
            "tokens",
            "overflow",
            "unique_parents",
            "duplicate_fraction",
            "mrr",
            "ndcg@3",
            "ndcg@10",
        }
    )
    require(r["question"] == q["id"])
    task = q["id"][:3]
    expected = q["expected"]
    sets = expected.get("evidence_sets", [])
    targets = set(expected.get("near_miss_evidence_ids", [])).union(*sets)
    for k in ("candidate_visible", "visible", "tool_visible"):
        require(r[k] == sorted(set(r[k])) and set(r[k]) <= targets)
    for k in ("tokens", "unique_parents"):
        require(type(r[k]) is int and r[k] >= 0)
    for k in ("recall", "duplicate_fraction", "mrr", "ndcg@3", "ndcg@10"):
        _number(r[k])
        require(r[k] <= 1)
    require(r["overflow"] is (r["tokens"] > budget))
    require(r["answerable"] is (expected["outcome"] == "answer"))
    require(r["recall"] == _recall(sets, r["visible"]))
    require(r["complete"] is (r["recall"] == 1))
    require(r["tool_complete"] is (_recall(sets, r["tool_visible"]) == 1))
    if not r["answerable"]:
        return {"task_id": task, "status": "unknown_judgment"}
    # 原候选、预算取舍和工具展示是独立检查点。取最后一次完整后首次丢失。
    stage = (
        "tool"
        if r["complete"]
        else "context"
        if _recall(sets, r["candidate_visible"]) == 1
        else "retrieval"
    )
    row = _grade(task, r["tool_complete"], stage, r)
    if variant == RANK_VARIANT:
        require(not r["tool_complete"] or r["complete"])
        row["measurements"] = {"budget_complete": int(r["complete"]), "approx_tokens": r["tokens"]}
    return row


def _rank(data: Row) -> list[Group]:
    if "results" not in data or any(
        "rows" not in b for m in data["results"].values() for b in m.values()
    ):
        raise Gap("aggregate_only")
    if data.get("data_sha") != BENCH or data.get("candidates_sha256") != CANDIDATES:
        raise Gap("fingerprint_mismatch")
    require(
        data.keys() == {"data_sha", "candidates_sha256", "missing_rerank", "results"}
        and data["missing_rerank"] == []
    )
    dataset = json.loads(_locked("datasets/research-benchmark.v2.json", BENCH))
    modes = ("bm25", "vector", "rrf", "rrf_rerank")
    require(data["results"].keys() == set(modes))
    groups = []
    for mode in modes:
        board = data["results"][mode]
        require(len(board) == 30)
        for split in ("dev", "holdout"):
            questions = [q for q in dataset["questions"] if q["split"] == split]
            tasks = {q["id"][:3]: 1 for q in questions}
            for budget in (1500, 1800, 2400):
                for strategy in ("prefix", "skip", "child", "mixed", "current"):
                    block = board[f"{split}/{budget}/{strategy}"]
                    require(block.keys() == {"rows", "summary"} and isinstance(block["rows"], list))
                    variant = f"{mode}.{split}.{budget}.{strategy}"
                    rows = [
                        _rank_trial(q, r, budget, variant)
                        for q, r in zip(questions, block["rows"], strict=True)
                    ]
                    require(digest(block["summary"]) == digest(summarize(block["rows"])))
                    groups.append(
                        Group(
                            "rank.v2",
                            BENCH,
                            "candidates.c6e515e1",
                            variant,
                            FROZEN,
                            tasks,
                            rows,
                        )
                    )
    return groups


CHUNK_VARIANTS = "ABCD"
CHUNK_WINDOW = {"token_budget": 1500, "top_n": 50}
PILOT = "d0b121a2c4f4acd8734c4e329252c98bd11569eb09ea3316345921a77bdf6cb7"
PILOT_SNAPSHOTS = "532179ffb722cdd45740048bc7092c80a947f4a31076e9c87f691422b2a7876b"
BUCKETS = {
    "解析缺失": ("parse", "missing_in_reading_doc"),
    "切块割裂": ("chunk", "split_across_chunks"),
    "召回漏检": ("retrieval", "missed_by_bm25"),
    "排序挤出预算": ("context", "retrieved_evidence_ids"),
}


def _chunk_trial(q: Row, r: Row, strategy: str) -> Row:
    common = {
        "question_id",
        "project_id",
        "tags",
        "used_tokens",
        "retrieved_count",
        "truncated_count",
        "latency_ms",
    }
    require((r["question_id"], r["project_id"], r["tags"]) == (q["id"], q["project_id"], q["tags"]))
    for key in ("used_tokens", "retrieved_count", "truncated_count"):
        require(type(r[key]) is int and r[key] >= 0)
    require(r["truncated_count"] <= r["retrieved_count"] <= 50)
    _number(r["latency_ms"])
    task = q["id"][:3]
    expected = q["expected"]
    if expected["outcome"] == "abstain":
        require(
            r.keys()
            == common
            | {"top_score", "near_miss_evidence_ids", "near_miss_hit_ids", "near_miss_hit"}
        )
        _number(r["top_score"])
        targets = expected["near_miss_evidence_ids"]
        hits = r["near_miss_hit_ids"]
        require(
            r["near_miss_evidence_ids"] == targets
            and hits == sorted(set(hits))
            and set(hits) <= set(targets)
        )
        require(r["near_miss_hit"] is bool(hits))
        return {"task_id": task, "status": "unknown_judgment"}
    if strategy == "D":
        common.update(r.keys() & {"hit_mask", "ideal_count"})
    require(
        r.keys()
        == common
        | {
            "satisfied",
            "evidence_recall",
            "mrr",
            "ndcg",
            "evidence_density",
            "first_hit_rank",
            "hit_evidence_ids",
            "matched_set_index",
            "badcase_bucket",
            "badcase_detail",
            "overflow_first",
            "locator_page_hits",
            "locator_page_total",
            "locator_line_hits",
            "locator_line_total",
        }
    )
    sets = expected["evidence_sets"]
    ids = r["hit_evidence_ids"]
    target = set().union(*sets)
    require(ids == sorted(set(ids)) and set(ids) <= target)
    idx = next((i for i, g in enumerate(sets) if set(g) <= set(ids)), None)
    require(digest(idx) == digest(r["matched_set_index"]) and r["satisfied"] is (idx is not None))
    _check_window(r, ids, sets)
    if idx is not None:
        require(r["badcase_bucket"] is None and r["badcase_detail"] == {})
        return {"task_id": task, "status": "passed"}
    return _chunk_failure(task, r, sets, target, ids)


def _check_window(r: Row, ids: list[str], sets: list[list[str]]) -> None:
    require(r["overflow_first"] is (r["used_tokens"] > 1500))
    require(not r["overflow_first"] or r["truncated_count"] == 1)
    require(not ids or (r["truncated_count"] > 0 and r["used_tokens"] > 0))
    for axis in ("page", "line"):
        hits, total = r[f"locator_{axis}_hits"], r[f"locator_{axis}_total"]
        require(type(hits) is type(total) is int and 0 <= hits <= total)
    for k in ("evidence_recall", "mrr", "ndcg", "evidence_density"):
        _number(r[k])
        require(r[k] <= 1)
    rank = r["first_hit_rank"]
    require((type(rank) is int and 1 <= rank <= r["retrieved_count"]) if ids else rank is None)
    require(r["evidence_recall"] == _recall(sets, ids) and r["mrr"] == (1 / rank if rank else 0))
    require(bool(ids) == bool(r["ndcg"]) == bool(r["locator_page_total"]))
    require(not ids or r["truncated_count"] > 1 or rank == 1)


def _chunk_failure(
    task: str, r: Row, sets: list[list[str]], target: set[str], ids: list[str]
) -> Row:
    detail = r["badcase_detail"]
    stage, field = BUCKETS[r["badcase_bucket"]]
    require(detail.keys() == {field})
    witness = detail[field]
    require(bool(witness) and witness == sorted(set(witness)) and set(witness) <= target)
    # 上游未找齐须有缺证依据，预算窗丢失须先证明候选仍有一整组。
    if stage == "context":
        require(set(ids) <= set(witness) and _recall(sets, witness) == 1)
    else:
        require(set(ids).isdisjoint(witness) and _recall(sets, list(target - set(witness))) < 1)
    return _grade(task, False, stage, [task, ids, detail, r["used_tokens"]])


def _check_chunk_metrics(
    s: Row, key: str, header: Row, answers: list[Row], rows: list[Row]
) -> None:
    bad = sum(r["status"] == "failed" for r in rows)
    breakdown = {}
    for bucket in BUCKETS:
        count = sum(a["badcase_bucket"] == bucket for a in answers)
        breakdown[bucket] = {
            "count": count,
            "ratio_of_answers": count / 9,
            "ratio_of_badcases": count / bad if bad else 0.0,
        }
    metrics = s["metrics"]
    for value in metrics.values():
        _number(value)
    other = {
        "chunk_count",
        "parent_count",
        "avg_chunk_chars",
        "p95_chunk_chars",
        "p50_ms",
        "p95_ms",
    }
    checked: Row = {
        "answer_question_count": 9,
        "abstain_question_count": 1,
        "satisfied_count": 9 - bad,
        "badcase_count": bad,
        "evidence_set_recall": (9 - bad) / 9,
    }
    for metric in ("mrr", "ndcg", "evidence_density", "evidence_recall"):
        checked[metric] = sum(a[metric] for a in answers) / 9
    for axis, metric in (("page", "locator_page_fidelity"), ("line", "locator_line_coverage")):
        total = sum(a[f"locator_{axis}_total"] for a in answers)
        checked[metric] = sum(a[f"locator_{axis}_hits"] for a in answers) / total if total else 0.0
    require(
        digest(s)
        == digest(
            {
                **header,
                "strategy": key,
                "metrics": {**checked, **{k: metrics[k] for k in other}},
                "badcase_breakdown": breakdown,
                "answer_questions": answers,
                "abstain_questions": s["abstain_questions"],
            }
        )
    )


def _positions(r: Row) -> Row:
    """只接收原榜位置。一个块即使命中多份证据也只能占一位。"""
    readings: Row = {}
    if "hit_mask" in r:
        mask = r["hit_mask"]
        require(type(mask) is int and 0 <= mask < 1 << r["retrieved_count"])
        require(mask.bit_count() <= min(r["truncated_count"], r["locator_page_total"]))
        require(((mask & -mask).bit_length() if mask else None) == r["first_hit_rank"])
        readings["hit_mask"] = mask
    if "ideal_count" in r:
        ideal = r["ideal_count"]
        require(type(ideal) is int and 0 <= ideal <= r["truncated_count"])
        if "hit_mask" in readings:
            ideal = max(ideal, readings["hit_mask"].bit_count())
            require(discounts(readings["hit_mask"], ideal) == r["ndcg"])
        readings["ideal_count"] = ideal
    return readings


def _chunking(data: Row) -> list[Group]:
    strategies = data["strategies"]
    if not any("answer_questions" in s for s in strategies.values()):
        raise Gap("aggregate_only")
    if (
        data.get("dataset_sha256") != PILOT
        or data.get("snapshots_sha256") != PILOT_SNAPSHOTS
        or data.get("parent_target_chars") != 1000
    ):
        raise Gap("fingerprint_mismatch")
    header = {"schema_version": 1, **CHUNK_WINDOW}
    require(
        digest(data)
        == digest(
            {
                **header,
                "dataset": "chunking-pilot.v1.json",
                "from_stage": "chunks",
                "dataset_sha256": PILOT,
                "snapshots_sha256": PILOT_SNAPSHOTS,
                "parent_target_chars": 1000,
                "strategies": strategies,
            }
        )
    )
    questions = json.loads(_locked("datasets/chunking-pilot.v1.json", PILOT))["questions"]
    tasks = {q["id"][:3]: 1 for q in questions}
    groups = []
    require(strategies.keys() == set(CHUNK_VARIANTS))
    for key in CHUNK_VARIANTS:
        s = strategies[key]
        answers: list[Row] = s["answer_questions"]
        negative: list[Row] = s["abstain_questions"]
        require(
            type(answers) is list
            and type(negative) is list
            and len(answers) == 9
            and len(negative) == 1
        )
        rows = []
        for q, r in zip(questions, answers + negative, strict=True):
            row = _chunk_trial(q, r, key)
            row["measurements"] = {"latency_ms": r["latency_ms"]}
            if key == "D" and row["status"] != "unknown_judgment":
                row["measurements"].update(_positions(r))
            rows.append(row)
        _check_chunk_metrics(s, key, header, answers, rows)
        groups.append(
            Group(
                "chunking.v1",
                PILOT,
                "workspace.parent1000" if key == "D" else "workspace",
                key,
                LOCAL,
                tasks,
                rows,
            )
        )
    return groups


REVISION = "f8696196ade2b3813205fb7ccce1daba9fd38dabcd4f6a76a632cf3be2e0d265"
SCORES = "02e8bd9504fec5e4f9dcd8312f4200090654778ccdab75a578ad56bf505eb260"
# 文件编号 -> 块数、字符数、可用原句数。固定每篇的操作计划，不能随当次输出缩小分母。
DOCS = {
    "01": (2037, 287575, 38),
    "02": (300, 53448, 28),
    "03": (326, 74186, 28),
    "05": (1198, 76534, 19),
    "06": (3115, 222499, 15),
    "07": (371, 44610, 20),
    "08": (218, 43445, 24),
    "09": (116, 19868, 40),
    "10": (514, 40764, 14),
}
MODES = ("direct", "index", "bm25")


def _semantic(data: Row) -> list[Group]:
    items = json.loads(_locked("datasets/revision.v1.json", REVISION))
    saved = json.loads(_locked("datasets/revision-scores.v1.json", SCORES))
    scores = saved.pop("scores")
    if data.get("sha256") != REVISION:
        raise Gap("fingerprint_mismatch")
    cases = data["cases"]
    require(isinstance(cases, list))
    modes = ("literal", "keywords", "old_vectors", "new_vectors")
    ids = [item["id"] for item in items]
    for i, (task, row) in enumerate(zip(ids, cases, strict=True)):
        require(row.keys() == {"id", *modes} and row["id"] == task)
        for key in ("literal", "keywords"):
            hits = row[key]
            require(
                type(hits) is list and len(hits) == len(set(hits)) <= 5 and set(hits) <= set(ids)
            )
        for key, bank in (("old_vectors", "before"), ("new_vectors", "after")):
            order = sorted(range(20), key=lambda j: -scores[bank][i][j])
            require(row[key] == [ids[j] for j in order[:5]])
    metrics = {
        k: {f"hit@{n}": sum(r["id"] in r[k][:n] for r in cases) for n in (1, 3, 5)} for k in modes
    }
    require(digest(data) == digest({**saved, "total": 20, "metrics": metrics, "cases": cases}))
    groups = []
    for mode in modes:
        frozen = mode.endswith("_vectors")
        rows = [
            _grade(r["id"], r["id"] in r[mode][:3], "retrieval", [r["id"], mode, r[mode]])
            for r in cases
        ]
        groups.append(
            Group(
                "revision.v1",
                REVISION,
                "scores.02e8bd95" if frozen else "workspace",
                mode,
                FROZEN if frozen else LOCAL,
                dict.fromkeys(ids, 1),
                rows,
            )
        )
    return groups


def _quantiles(values: list[float]) -> Row:
    return {
        "p50_ms": round(statistics.median(values), 4),
        "p95_ms": round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 4),
    }


SIZES = {
    "init": 1,
    "patch": 16,
    "rebuild": 4,
    **dict.fromkeys(MODES, 16),
    **{m + "_miss": 8 for m in MODES},
    "natural": 0,
    "natural_index": 0,
}
OBSERVED = {*MODES, *(m + "_miss" for m in MODES), "natural"}


def _observations(
    doc: str,
    detail: Row,
    tasks: dict[str, dict[str, int]],
    rows: dict[str, list[Row]],
    samples: dict[str, list[float]],
) -> None:
    series, obs = detail["samples"], detail["observations"]
    natural = DOCS[doc][2]
    for key, count in SIZES.items():
        n = count or natural
        values = series[key]
        require(type(values) is list and len(values) == n)
        if key in OBSERVED:
            require(
                type(obs[key]) is list
                and len(obs[key]) == n
                and all(type(v) is bool for v in obs[key])
            )
        for i, ms in enumerate(values):
            _number(ms)
            task = f"d{doc}.{i + 1:02}"
            tasks[key][task] = 1
            if key not in OBSERVED:
                trial: Row = {
                    "task_id": task,
                    "status": "skipped",
                    "reason": "measurement_only",
                }
            elif key == "bm25_miss":
                # 模糊查询有返回不能证明仍能看到被删除的字面标记。
                trial = {"task_id": task, "status": "unknown_judgment"}
            else:
                hit = obs[key][i]
                trial = _grade(
                    task,
                    not hit if key.endswith("_miss") else hit,
                    "retrieval",
                    [task, key, hit],
                )
            trial["measurements"] = {"latency_ms": ms}
            if key in ("direct_miss", "index_miss"):
                trial["measurements"].update(
                    removed_hit=int(obs[key][i]),
                    indexed=int(key == "index_miss"),
                    document_no=int(doc),
                    deletion_no=i + 1,
                )
            rows[key].append(trial)
        samples[key].extend(values)


def _edits(data: Row) -> list[Group]:
    if (
        "cases" not in data["meaning"]
        or "details" not in data["changes"]
        or not any("observations" in d for d in data["changes"]["details"].values())
    ):
        raise Gap("aggregate_only")
    _benchmark(data)
    if data.get("scores_sha256") != SCORES:
        raise Gap("fingerprint_mismatch")
    require(
        data.keys() == {"dataset_sha256", "snapshots_sha256", "scores_sha256", "meaning", "changes"}
    )
    groups = _semantic(data["meaning"])
    ch = data["changes"]
    details = ch["details"]
    require(details.keys() == DOCS.keys())
    tasks: dict[str, dict[str, int]] = {k: {} for k in SIZES}
    rows: dict[str, list[Row]] = {k: [] for k in SIZES}
    samples: dict[str, list[float]] = {k: [] for k in SIZES}
    for doc, (blocks, chars, natural) in DOCS.items():
        detail = details[doc]
        obs = detail["observations"]
        series = detail["samples"]
        require(series.keys() == SIZES.keys() and obs.keys() == OBSERVED)
        _observations(doc, detail, tasks, rows, samples)
        require(
            digest(detail)
            == digest(
                {
                    "blocks": blocks,
                    "chars": chars,
                    "natural": natural,
                    "observations": obs,
                    "samples": series,
                    "found": {m: sum(obs[m]) for m in MODES},
                    "any_hit_on_removed": {m: sum(obs[m + "_miss"]) for m in MODES},
                    "timing": {k: _quantiles(v) for k, v in series.items()},
                }
            )
        )
    retained, peak = ch["trigram_retained_bytes"], ch["peak_bytes"]
    require(type(retained) is type(peak) is int and 0 <= retained <= peak)
    require(
        digest(ch)
        == digest(
            {
                "documents": 9,
                "blocks": 8195,
                "changes": 144,
                "natural_queries": 226,
                "largest_file_blocks": 3115,
                "trigram_retained_bytes": retained,
                "peak_bytes": peak,
                "removed_queries": 72,
                **{
                    k: {m: sum(d[k][m] for d in details.values()) for m in MODES}
                    for k in ("found", "any_hit_on_removed")
                },
                "timing": {k: _quantiles(v) for k, v in samples.items()},
                "details": details,
            }
        )
    )
    for key in SIZES:
        controls = (
            dict.fromkeys(tasks[key], "removed_literal")
            if key in ("direct_miss", "index_miss")
            else {}
        )
        groups.append(
            Group("edit.v1", BENCH, "workspace", key, LOCAL, tasks[key], rows[key], controls)
        )
    return groups


ADAPTERS = {
    "passages": Adapter(_passages, 207, LOCAL),
    "search-bench": Adapter(_search, 66, LOCAL),
    "rank-replay": Adapter(_rank, 1440, FROZEN),
    "chunking": Adapter(_chunking, 40, LOCAL),
    "edit-bench": Adapter(_edits, 1369, LOCAL),
}
