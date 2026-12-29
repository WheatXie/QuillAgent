"""测修改当下的可见性和成本。编辑真实论文的内存副本，语义测试只使用独立的手写短例。

backend/.venv/bin/python eval/edit_bench.py
加 --live 仅在没有分数时调用向量服务，不发真实论文和用户文件。
"""

import argparse
import asyncio
import gc
import hashlib
import json
import math
import statistics
import time
import tracemalloc
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agent_eval import DEFAULT_RUNS_DIR, _load_corpus_blocks, parse_dataset
from chunking_eval import input_fingerprints
from quill_agent.model_providers.embeddings import embed_texts
from quill_agent.model_providers.settings import load_retrieval_settings
from quill_agent.reading_doc import build_reading_doc
from quill_agent.retrieval.hybrid import cosine_similarity
from quill_agent.studio.search import fold, literal_search, search_draft
from replay_tools import DATASET, OUTPUT

SUITE = Path(__file__).parent / "datasets" / "revision.v1.json"
FROZEN = SUITE.with_name("revision-scores.v1.json")
ROUNDS = 16
type Rows = list[tuple[str, str]]


def _triples(text: str) -> set[str]:
    return {text[i : i + 3] for i in range(len(text) - 2)}


class Trigrams:
    """增量倒排对照。长短句分别走候选交集与直接匹配，最后用原句核对。"""

    def __init__(self, rows: Rows) -> None:
        self.data: dict[str, str] = {}
        self.index: dict[str, set[str]] = defaultdict(set)
        for key, text in rows:
            self.put(key, text)

    def put(self, key: str, text: str) -> None:
        """仅更新被修改的段。"""
        for term in _triples(self.data.get(key, "")):
            self.index[term].discard(key)
            if not self.index[term]:
                del self.index[term]
        self.data[key] = fold(text)
        for term in _triples(self.data[key]):
            self.index[term].add(key)

    def find(self, query: str) -> list[str]:
        """先求交集再做字面匹配。"""
        target = fold(query)
        sets = [self.index.get(t, set()) for t in _triples(target)]
        options = set.intersection(*sorted(sets, key=len)) if sets else set(self.data)
        return sorted(key for key in options if target in self.data[key])


def _times(values: list[float]) -> dict[str, float]:
    return {
        "p50_ms": round(statistics.median(values), 4),
        "p95_ms": round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 4),
    }


def _measure[T](durations: list[float], act: Callable[[], T]) -> T:
    start = time.perf_counter()
    result = act()
    durations.append(1000 * (time.perf_counter() - start))
    return result


def _papers() -> dict[str, Rows]:
    corpus = _load_corpus_blocks(
        parse_dataset(json.loads(DATASET.read_text())),
        runs_dir=DEFAULT_RUNS_DIR,
        blocks_by_doc=None,
    )
    documents = {}
    for name, (data, *_) in corpus.items():
        doc = build_reading_doc(data)
        blocks: dict[str, list[str]] = defaultdict(list)
        for span in doc.spans:
            blocks[span.block_id].append(doc.markdown[span.start : span.end])
        documents[name] = [(key, "\n".join(lines)) for key, lines in blocks.items()]
    return documents


def _mutation(size: int, offset: int, step: int) -> tuple[int, str, str]:
    # 有些位置被再次修改，观察过时结果的生命期。
    pos = (offset + (step % 8) * 17) % size
    return pos, f"更新标识 QL-{offset:03d}-{step:03d}", f"更新标识 QL-{offset:03d}-{step - 8:03d}"


def _edit_file(rows: Rows, offset: int) -> dict[str, Any]:
    timings: dict[str, list[float]] = defaultdict(list)
    observations: dict[str, list[bool]] = defaultdict(list)
    reverse = _measure(timings["init"], lambda: Trigrams(rows))
    base = list(rows)
    found: dict[str, int] = defaultdict(int)
    stale: dict[str, int] = defaultdict(int)
    for i in range(ROUNDS):
        pos, tag, last = _mutation(len(rows), offset, i)
        key, body = base[pos]
        revised = f"{body}\n{tag}。"
        rows[pos] = (key, revised)
        _measure(timings["patch"], lambda key=key, revised=revised: reverse.put(key, revised))
        if i % 4 == 0:
            rebuilt = _measure(timings["rebuild"], lambda: Trigrams(rows))
            if rebuilt.data != reverse.data or rebuilt.index != reverse.index:
                raise AssertionError("增量与全量不一致")
        for mode in ("direct", "index", "bm25"):

            def find(q: str, mode: str = mode) -> list[str]:
                if mode == "index":
                    return reverse.find(q)
                if mode == "bm25":
                    return [h["block_id"] for h in search_draft(rows, q, mode="keywords", limit=5)]
                return [h["block_id"] for h in literal_search(rows, q, limit=5)]

            fresh = _measure(timings[mode], lambda tag=tag, find=find: find(tag))
            observations[mode].append(fresh[:1] == [key])
            found[mode] += int(fresh[:1] == [key])
            if i >= 8:
                gone = _measure(timings[mode + "_miss"], lambda last=last, find=find: find(last))
                observations[mode + "_miss"].append(bool(gone))
                stale[mode] += int(bool(gone))
    # 原稿中每隔若干段取真实的连续 36 个字符做对照。替换标记不能代表所有输入。
    natural = 0
    for key, body in base[:: max(1, len(base) // 40)]:
        phrase = fold(body)[5:41]
        if len(phrase) < 24:
            continue
        exact = _measure(
            timings["natural"], lambda q=phrase: literal_search(rows, q, limit=len(rows))
        )
        lookup = _measure(timings["natural_index"], lambda q=phrase: reverse.find(q))
        observations["natural"].append(
            key in lookup and sorted(h["block_id"] for h in exact) == lookup
        )
        if not observations["natural"][-1]:
            raise AssertionError("原句查找不一致")
        natural += 1
    return {
        "blocks": len(rows),
        "chars": sum(len(t) for _, t in base),
        "found": dict(found),
        "any_hit_on_removed": dict(stale),
        "natural": natural,
        "timings": timings,
        "observations": observations,
    }


def edits(*, qa_stdout: bool = False) -> dict[str, Any]:
    """统计实际查找、写入索引、重建的耗时。内存单独测，避免分配追踪影响计时。"""
    docs = _papers()
    totals: dict[str, list[float]] = defaultdict(list)
    details = {}
    largest = max(docs.values(), key=len)
    gc.collect()
    tracemalloc.start()
    index = Trigrams(largest)
    retained, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del index
    for i, (key, rows) in enumerate(docs.items()):
        detail = _edit_file(list(rows), i * 11)
        timing = detail.pop("timings")
        if qa_stdout:
            detail["samples"] = timing
        else:
            detail.pop("observations")
        for k, values in timing.items():
            totals[k].extend(values)
        details[key] = {**detail, "timing": {k: _times(val) for k, val in timing.items()}}
    return {
        "documents": len(docs),
        "blocks": sum(map(len, docs.values())),
        "changes": ROUNDS * len(docs),
        "natural_queries": sum(x["natural"] for x in details.values()),
        "largest_file_blocks": len(largest),
        "trigram_retained_bytes": retained,
        "peak_bytes": peak,
        "found": {
            k: sum(x["found"][k] for x in details.values()) for k in ("direct", "index", "bm25")
        },
        "removed_queries": len(docs) * (ROUNDS - 8),
        "any_hit_on_removed": {
            k: sum(x["any_hit_on_removed"][k] for x in details.values())
            for k in ("direct", "index", "bm25")
        },
        "timing": {k: _times(v) for k, v in totals.items()},
        "details": details,
    }


async def vector_sample(items: list[dict[str, str]]) -> dict[str, Any]:
    """同一批问题在旧快照与改后快照上求相似度，并对一次增量和一次全量做计时。"""
    settings = load_retrieval_settings().embedding
    before = [x["before"] for x in items]
    after = [x["after"] for x in items]
    queries = [x["query"] for x in items]
    initial = await embed_texts(settings, [*before, *queries])
    old = initial[: len(items)]
    query = initial[len(items) :]
    start = time.perf_counter()
    partial = await embed_texts(settings, after[:1])
    one_ms = (time.perf_counter() - start) * 1000
    start = time.perf_counter()
    fresh = await embed_texts(settings, after)
    many_ms = (time.perf_counter() - start) * 1000
    return {
        "sha256": hashlib.sha256(SUITE.read_bytes()).hexdigest(),
        "model": settings.model,
        "dimensions": settings.dimensions,
        "one_ms": one_ms,
        "many_ms": many_ms,
        "check_cosine": cosine_similarity(partial[0], fresh[0]),
        "scores": {
            version: [[round(cosine_similarity(vec, block), 6) for block in bank] for vec in query]
            for version, bank in (("before", old), ("after", fresh))
        },
    }


def concepts(*, live: bool) -> dict[str, Any]:
    """只报告修改后能否定位正确段落，旧版本仅作诊断，禁止拿它回答新稿。"""
    raw = SUITE.read_bytes()
    items = json.loads(raw)
    cache = OUTPUT / FROZEN.name if live else FROZEN
    if live and not cache.exists():
        payload = asyncio.run(vector_sample(items))
        cache.write_text(json.dumps(payload, indent=2) + "\n")
    saved = json.loads(cache.read_bytes())
    if saved["sha256"] != hashlib.sha256(raw).hexdigest():
        raise ValueError("语义分数与题集不匹配")
    rows = [(x["id"], x["after"]) for x in items]
    results = []
    for idx, item in enumerate(items):

        def vector_order(name: str, i: int = idx) -> list[str]:
            return [
                items[j]["id"]
                for j in sorted(range(len(rows)), key=lambda j: -saved["scores"][name][i][j])[:5]
            ]

        ranked = {
            mode: [h["block_id"] for h in search_draft(rows, item["query"], mode=mode, limit=5)]
            for mode in ("literal", "keywords")
        }
        results.append(
            {
                "id": item["id"],
                **ranked,
                "old_vectors": vector_order("before"),
                "new_vectors": vector_order("after"),
            }
        )
    return {
        **{k: v for k, v in saved.items() if k != "scores"},
        "total": len(items),
        "metrics": {
            key: {f"hit@{n}": sum(r["id"] in r[key][:n] for r in results) for n in (1, 3, 5)}
            for key in ("literal", "keywords", "old_vectors", "new_vectors")
        },
        "cases": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--qa-stdout", action="store_true")
    args = parser.parse_args()
    if not args.qa_stdout:
        OUTPUT.mkdir(exist_ok=True, parents=True)
    semantic = concepts(live=args.live)
    if not args.qa_stdout:
        print({k: v for k, v in semantic.items() if k != "cases"}, flush=True)
    editing = edits(qa_stdout=args.qa_stdout)
    report: dict[str, Any] = {"changes": editing, "meaning": semantic}
    if args.qa_stdout:
        report.update(input_fingerprints(DATASET, DEFAULT_RUNS_DIR))
        report["scores_sha256"] = hashlib.sha256(FROZEN.read_bytes()).hexdigest()
        print(json.dumps(report))
        raise SystemExit(0)
    print({k: v for k, v in editing.items() if k != "details"})
    (OUTPUT / "edits.json").write_text(json.dumps(report, indent=2) + "\n")
