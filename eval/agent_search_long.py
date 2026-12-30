"""在内存库中复现长文档离线检索实验，按十三档预算与条数统计页内定位覆盖。"""

import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from importlib import import_module
from pathlib import Path
from typing import Any

import eval.agent_search as e
from eval.long_evidence09 import _encode_without_progress, _hard_time_limits
from eval.long_evidence09_protocol import RetrievalWindow
from eval.rag_encode import Encoder
from sqlalchemy.ext.asyncio import async_sessionmaker

from quill_agent.db.base import Base
from quill_agent.db.engine import build_engine
from quill_agent.retrieval.hybrid import PgHybridRetriever, SearchRequest, _truncate_to_budget

DATASET_PATH = e.EVAL_DIR / "datasets" / "agent-search-long.v1.json"
GOLD_PATH = e.EVAL_DIR / "registrations" / "agent-search-long.v1.json"
DATASET_SHA256 = "3391ba441ea0416546a03be95d13babcfb2ec877fdb84b8cf3d324dea32b4efb"
GOLD_SHA256 = "e754703ecb0bfe77770a9b42ba2a55ad8646e28a6990b9ff61906f9a90031355"
WINDOW_WIDTH, WINDOW_STRIDE = 900, 680
TIERS: tuple[tuple[int, int], ...] = (
    (1800, 6),
    (1800, 10),
    (3000, 10),
    (6000, 10),
    (6000, 6),
    (6000, 20),
    (3000, 30),
    (6000, 30),
    (10000, 30),
    (15000, 30),
    (6000, 40),
    (10000, 40),
    (15000, 40),
)


def _covers(w: RetrievalWindow, t: Mapping[str, Any]) -> bool:
    return (
        w.paper_id == t["paper"]
        and w.page == t["page"]
        and w.start <= t["start"]
        and t["end"] <= w.end
    )


def _load_and_verify() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """校验题面与金标摘要，并核对来源与题目标识顺序及唯一性。"""
    e._check_digest(DATASET_PATH, DATASET_SHA256)
    e._check_digest(GOLD_PATH, GOLD_SHA256)
    dataset: dict[str, Any] = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    reg: dict[str, Any] = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    sources: list[dict[str, Any]] = dataset["sources"]
    questions: list[dict[str, Any]] = dataset["questions"]
    gold: list[dict[str, Any]] = reg["gold"]
    src_ids = [s["id"] for s in sources]
    q_ids = [q["id"] for q in questions]
    if not src_ids or len(set(src_ids)) != len(src_ids):
        raise ValueError("invalid source ids")
    if not q_ids or q_ids != [g["id"] for g in gold] or len(set(q_ids)) != len(q_ids):
        raise ValueError("question/gold id mismatch")
    return sources, questions, gold


def _build_windows(
    sources: Sequence[Mapping[str, Any]], library: Path, gold: Sequence[Mapping[str, Any]]
) -> tuple[list[str], int, list[RetrievalWindow]]:
    """核验 PDF 摘要、页数与字符数，按宽 900 步 680 切窗并确认金标可覆盖。"""
    pymupdf: Any = import_module("pymupdf")
    paper_ids: list[str] = []
    windows: list[RetrievalWindow] = []
    by_page: dict[tuple[str, int], list[RetrievalWindow]] = {}
    total_pages = 0
    for src in sources:
        pid: str = src["id"]
        matches = [p for p in library.glob(f"{pid}*.pdf") if p.is_file()]
        if len(matches) != 1:
            raise ValueError(f"expected unique pdf for {pid}")
        e._check_digest(matches[0], src["pdf_sha256"])
        paper_ids.append(pid)
        char_count = 0
        with pymupdf.open(matches[0]) as doc:
            if len(doc) != src["pages"]:
                raise ValueError(f"page count mismatch for {pid}")
            total_pages += len(doc)
            for page_no, page in enumerate(doc, start=1):
                text = " ".join(page.get_text("text", sort=True).split())
                char_count += len(text)
                start = 0
                while start < len(text):
                    end = min(len(text), start + WINDOW_WIDTH)
                    win = RetrievalWindow(
                        window_id=f"{pid}:{page_no}:{start}",
                        paper_id=pid,
                        page=page_no,
                        start=start,
                        end=end,
                        text=text[start:end],
                    )
                    windows.append(win)
                    by_page.setdefault((pid, page_no), []).append(win)
                    if end >= len(text):
                        break
                    start += WINDOW_STRIDE
        if char_count != src["normalized_chars"]:
            raise ValueError(f"normalized_chars mismatch for {pid}")
    for item in gold:
        for t in item["targets"]:
            page_wins = by_page.get((t["paper"], t["page"]), ())
            if not any(_covers(w, t) for w in page_wins):
                raise ValueError(f"uncovered target in {item['id']}")
    return paper_ids, total_pages, windows


async def run_experiment(library: Path, model_dir: Path) -> dict[str, Any]:
    """在内存库中执行全部子查询，检索完成后按十三档预算与条数统计命中。"""
    sources, questions, gold = _load_and_verify()
    paper_ids, total_pages, windows = _build_windows(sources, library, gold)
    encoder = Encoder(model_dir)
    vectors: Any = _encode_without_progress(encoder, [w.text for w in windows], "passage: ")
    win_map = {w.window_id: w for w in windows}
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    candidates_by_q: dict[str, list[list[Any]]] = {}
    calls = 0
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
        await e._populate_db(session_factory, paper_ids, windows, vectors.tolist())

        async def _embed(texts: Sequence[str]) -> list[list[float]]:
            batch: Any = _encode_without_progress(encoder, list(texts), "query: ")
            return batch.tolist()

        async def _no_rerank(_query: str, _docs: Sequence[str], _top_n: int) -> list[Any]:
            return []

        retriever = PgHybridRetriever(
            embed_fn=_embed, embedding_model_id=e.MODEL_ID, rerank_fn=_no_rerank
        )
        async with session_factory() as session:
            for q in questions:
                part_candidates: list[list[Any]] = []
                for part in q["parts"]:
                    req = SearchRequest(
                        project_id=e.PROJECT_ID, query=part["query"], file_ids=(part["paper"],)
                    )
                    res = await retriever.search(session, req)
                    if not res.candidates:
                        raise ValueError(f"no candidates for {q['id']} ({part['paper']})")
                    part_candidates.append(list(res.candidates))
                    calls += 1
                candidates_by_q[q["id"]] = part_candidates
    finally:
        await engine.dispose()

    rows: list[dict[str, Any]] = []
    for q, g in zip(questions, gold, strict=True):
        qid: str = q["id"]
        targets: list[dict[str, Any]] = g["targets"]
        for cap, k in TIERS:
            batches = [_truncate_to_budget(cands, cap)[0][:k] for cands in candidates_by_q[qid]]
            hit_wins = [win_map[cid] for cid in {c.chunk_id for h in batches for c in h}]
            found = [any(_covers(w, t) for w in hit_wins) for t in targets]
            rows.append(
                {"id": qid, "cap": cap, "k": k, "found": found, "returned": sum(map(len, batches))}
            )
    return {
        "papers": len(paper_ids),
        "pages": total_pages,
        "windows": len(windows),
        "calls": calls,
        "rows": rows,
    }


def main(argv: Sequence[str] | None = None) -> None:
    """解析三个路径参数，限时运行离线实验并独占写出 JSON 结果。"""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3:
        raise SystemExit("usage: python -m eval.agent_search_long <library> <model_dir> <output>")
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
