"""在内存库中对照六种查询策略。只记录候选标识、定位覆盖和预算。"""

import asyncio
import hashlib
import json
import sys
import tempfile
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from itertools import zip_longest
from pathlib import Path
from typing import Any

from eval.long_evidence09 import (
    _case_targets,
    _encode_without_progress,
    _extract_pages,
    _hard_time_limits,
    _load_cases,
    _load_manifest,
    map_locator_span,
)
from eval.long_evidence09_protocol import EvidenceSpan, RetrievalWindow, make_windows
from eval.rag_encode import Encoder
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from quill_agent.agent.tools import EvidenceRegistry, ToolContext, execute_tool
from quill_agent.db.base import Base
from quill_agent.db.engine import build_engine
from quill_agent.db.models import ChunkEmbeddingRow, ChunkRow, File, Project
from quill_agent.retrieval.bm25 import estimate_tokens
from quill_agent.retrieval.hybrid import PgHybridRetriever

EVAL_DIR = Path(__file__).resolve().parent
DATA_DIR = EVAL_DIR / "datasets" / "evidence-v4"
PLAN_PATH = EVAL_DIR / "datasets" / "agent-search.v1.json"
LOCATOR_REG_PATH = EVAL_DIR / "registrations" / "agent-search.v1-locator.json"
PLAN_SHA256 = "620c62f4f628c5939e57f33acdb1ddef029b58ea12e53521718498fa5ea6dd0f"
LOCATOR_SHA256 = "ae9d7c4c311bb36f1d40ffff184b8960ce6c8f78cc112fc530e05da8e1291f7c"
PROJECT_ID, MODEL_ID, TOP_K, TOKEN_CAP = "dev", "e5-dev", 6, 1800
ARMS = ("zh-H", "en-H", "split-H", "split-K", "split-S", "split-plan")
MODES = frozenset({"hybrid", "keyword", "semantic"})


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check_digest(path: Path, expected: str) -> None:
    if _sha256(path) != expected:
        raise ValueError(f"sha256 mismatch: {path.name}")


def _load_and_verify() -> tuple[
    dict[str, Any],
    dict[str, Any],
    list[dict[str, Any]],
]:
    _check_digest(PLAN_PATH, PLAN_SHA256)
    _check_digest(LOCATOR_REG_PATH, LOCATOR_SHA256)
    spec = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    reg = json.loads(LOCATOR_REG_PATH.read_text(encoding="utf-8"))
    if reg.get("base") != PLAN_SHA256:
        raise ValueError("locator registration base digest mismatch")
    _check_digest(DATA_DIR / "dev.jsonl", spec["digests"]["dev"])
    _check_digest(DATA_DIR / "papers.json", spec["digests"]["papers"])
    cases = list(_load_cases(DATA_DIR, "dev"))
    if len(cases) != 24:
        raise ValueError(f"expected 24 dev cases, got {len(cases)}")

    for plan in spec["plans"].values():
        if (
            set(plan) != {"question", "parts"}
            or not 1 <= len(plan["parts"]) <= 3
            or any(set(p) != {"mode", "query"} or p["mode"] not in MODES for p in plan["parts"])
        ):
            raise ValueError("unregistered input")
    return spec, reg, cases


def _targets(
    cases: list[dict[str, Any]], texts: dict[tuple[str, int], str], reg: dict[str, Any]
) -> dict[str, list[EvidenceSpan]]:
    spans = {}
    affected = {}
    for case in cases:
        pid = case["case_id"][-3:]
        locs = _case_targets(case, texts)
        for i, loc in enumerate(locs):
            if loc.mapping_status == "mapped":
                continue
            if reg["affected"].get(pid) != i or [loc.paper_id, loc.page] != reg["source"]:
                raise ValueError("unexpected mapping failure")
            quote = case["evidence"][i]["locator_quote"]
            fixed = map_locator_span(
                loc.paper_id, loc.page, quote.translate(dict.fromkeys(reg["raw_controls"])), texts
            )
            if fixed.mapping_status != "mapped" or [fixed.start, fixed.end] != reg["offsets"]:
                raise ValueError("ambiguous locator")
            locs[i] = fixed
            affected[pid] = i
        if locs:
            spans[pid] = locs
    if reg["affected"] != affected:
        raise ValueError("locator preflight changed")
    return spans


def _arm_calls(arm: str, entry: Mapping[str, Any]) -> list[tuple[str, str, int]]:
    parts = entry["parts"]
    k = TOP_K // len(parts)
    if arm == "zh-H":
        return [(entry["question"], "hybrid", TOP_K)]
    if arm == "en-H":
        return [(" ".join(p["query"].strip() for p in parts), "hybrid", TOP_K)]
    mode_map = {"split-H": "hybrid", "split-K": "keyword", "split-S": "semantic"}
    if arm in mode_map:
        return [(p["query"], mode_map[arm], k) for p in parts]
    if arm == "split-plan":
        return [(p["query"], p["mode"], k) for p in parts]
    raise ValueError(f"unknown arm: {arm}")


def _select_windows(
    raw: Sequence[Sequence[str]], tok_map: Mapping[str, int]
) -> tuple[list[str], int]:
    selected: list[str] = []
    seen: set[str] = set()
    total = 0
    for tier in zip_longest(*raw):
        for wid in tier:
            if wid is not None and wid not in seen and total + tok_map[wid] <= TOKEN_CAP:
                seen.add(wid)
                selected.append(wid)
                total += tok_map[wid]
    return selected, total


async def _populate_db(
    session_factory: async_sessionmaker[Any],
    paper_ids: Sequence[str],
    windows: Sequence[RetrievalWindow],
    vectors: Sequence[list[float]],
) -> None:
    if len(vectors) != len(windows):
        raise ValueError("embedding count mismatch")
    async with session_factory() as session:
        session.add(Project(id=PROJECT_ID, name="dev", path="dev"))
        session.add_all(
            [
                File(
                    id=p,
                    project_id=PROJECT_ID,
                    name=f"{p}.pdf",
                    status="ready",
                    index_status="ready",
                    content_hash=p,
                )
                for p in paper_ids
            ]
        )
        await session.flush()
        session.add_all(
            [
                ChunkRow(
                    id=w.window_id,
                    project_id=PROJECT_ID,
                    file_id=w.paper_id,
                    is_parent=False,
                    start_offset=w.start,
                    end_offset=w.end,
                    content=w.text,
                    search_text=w.text,
                    source_locators_json=[
                        {
                            "file_id": w.paper_id,
                            "file_hash": w.paper_id,
                            "page": w.page,
                            "parse_revision": 1,
                            "block_id": w.window_id,
                            "quote": w.text,
                            "line_start": 0,
                            "line_end": 0,
                        }
                    ],
                )
                for w in windows
            ]
        )
        await session.flush()
        session.add_all(
            [
                ChunkEmbeddingRow(
                    chunk_id=w.window_id,
                    project_id=PROJECT_ID,
                    file_id=w.paper_id,
                    model_id=MODEL_ID,
                    dimensions=len(vec),
                    embedding_json=json.dumps(vec),
                )
                for w, vec in zip(windows, vectors, strict=True)
            ]
        )
        await session.commit()


async def _search_one(
    key: tuple[str, str, int],
    ctx: ToolContext,
    win_map: Mapping[str, RetrievalWindow],
    cache: dict[tuple[str, str, int], tuple[str, list[str]]],
) -> tuple[str, list[str]]:
    query, mode, k = key
    if key in cache:
        route, wids = cache[key]
        return route, list(wids)
    registry = EvidenceRegistry()
    out = await execute_tool(
        "search_project", {"query": query, "mode": mode, "top_k": k}, ctx, registry
    )
    if not out.ok or not out.search_route:
        raise RuntimeError(
            f"search_project failed: ok={out.ok} error={out.error} route={out.search_route}"
        )
    wids: list[str] = []
    for entry in registry.entries:
        if not entry.source_locators:
            raise RuntimeError("evidence entry missing source_locators")
        wid = entry.source_locators[0]["block_id"]
        if wid not in win_map:
            raise RuntimeError(f"unknown window_id: {wid}")
        wids.append(wid)
    cache[key] = (out.search_route, wids)
    return out.search_route, list(wids)


@asynccontextmanager
async def _offline_index(
    paper_ids: Sequence[str],
    windows: Sequence[RetrievalWindow],
    model_dir: Path,
) -> AsyncIterator[tuple[async_sessionmaker[AsyncSession], PgHybridRetriever]]:
    encoder = Encoder(model_dir)
    vectors: Any = _encode_without_progress(encoder, [w.text for w in windows], "passage: ")
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        await _populate_db(session_factory, paper_ids, windows, vectors.tolist())

        async def _embed(texts: Sequence[str]) -> list[list[float]]:
            batch: Any = _encode_without_progress(encoder, list(texts), "query: ")
            return batch.tolist()

        async def _no_rerank(_query: str, _docs: Sequence[str], _top_n: int) -> list[Any]:
            return []

        retriever = PgHybridRetriever(
            embed_fn=_embed, embedding_model_id=MODEL_ID, rerank_fn=_no_rerank
        )
        yield session_factory, retriever
    finally:
        await engine.dispose()


async def run_experiment(library: Path, model_dir: Path) -> dict[str, Any]:
    """固定题目与候选预算，同一条查询仅执行一次。"""
    spec, reg, cases = _load_and_verify()
    metadata, _ = _load_manifest(DATA_DIR)
    paper_ids = sorted({p for item in cases for p in item["paper_group_ids"]})
    pages, hashes, _ = _extract_pages(paper_ids, metadata, library)
    if len(paper_ids) != 12 or not all(
        metadata[k]["source_pdf"]["normalized_text_sha256"] == v for k, v in hashes.items()
    ):
        raise ValueError("corpus")
    page_texts = {(p.paper_id, p.page): p.text for p in pages}
    windows = list(make_windows(pages))
    targets = _targets(cases, page_texts, reg)
    win_map = {w.window_id: w for w in windows}
    tok_map = {w.window_id: estimate_tokens(w.text) for w in windows}
    async with _offline_index(paper_ids, windows, model_dir) as (session_factory, retriever):
        cache: dict[tuple[str, str, int], tuple[str, list[str]]] = {}
        rows: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory() as tmp:
            derived, projects = Path(tmp) / "derived", Path(tmp) / "projects"
            derived.mkdir()
            projects.mkdir()
            ctx = ToolContext(
                project_id=PROJECT_ID,
                session_factory=session_factory,
                derived_dir=derived,
                projects_dir=projects,
                retriever_factory=lambda: retriever,
            )
            for pid, entry in spec["plans"].items():
                tasks = spec["mix"].get(pid, [pid])
                spans = [span for task in tasks for span in targets[task]]
                for arm in ARMS:
                    calls = _arm_calls(arm, entry)
                    routes: list[str] = []
                    raw: list[list[str]] = []
                    for key in calls:
                        route, wids = await _search_one(key, ctx, win_map, cache)
                        routes.append(route)
                        raw.append(wids)
                    selected, tokens = _select_windows(raw, tok_map)
                    sel_wins = [win_map[wid] for wid in selected]
                    hits = [
                        any(
                            w.paper_id == t.paper_id
                            and w.page == t.page
                            and w.start <= t.start
                            and t.end <= w.end
                            for w in sel_wins
                        )
                        for t in spans
                    ]
                    rows.append(
                        {
                            "id": pid,
                            "arm": arm,
                            "calls": len(calls),
                            "routes": routes,
                            "raw": raw,
                            "selected": selected,
                            "tokens": tokens,
                            "targets": [[t.paper_id, t.page, t.start, t.end] for t in spans],
                            "hits": hits,
                            "strict_unknown": any(t in reg["affected"] for t in tasks),
                        }
                    )
        return {
            "physical_calls": len(cache),
            "pages": len(pages),
            "windows": len(windows),
            "papers": len(paper_ids),
            "rows": rows,
        }


def main(argv: Sequence[str] | None = None) -> None:
    """解析三个路径参数，限时运行离线实验并独占写出 JSON 结果。"""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3:
        raise SystemExit("usage: python -m eval.agent_search <library> <model_dir> <output>")
    library, model_dir, output = (Path(a) for a in args)
    if output.exists():
        raise FileExistsError(output)
    with _hard_time_limits(510, 900):
        result = asyncio.run(run_experiment(library, model_dir))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


if __name__ == "__main__":
    main()
