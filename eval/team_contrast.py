"""同题对照可重现的证据损耗。仓库根执行 backend/.venv/bin/python -B eval/team_contrast.py。

公开标注摘录 + 合成短文，临时库走无索引的生产 BM25。双分工实际运行 investigate，
仅以确定性查询和首两条逐字摘录替代模型。其它组统一最多四段。父级每个子问题取
词项交集最大的摘录，经生产引用校验后才按位置对金标。只测流程，不能估计模型准确率。
加 --json 将含原始分母、各题排名与失败原因的完整报告写到标准输出。
"""

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import Any, Never
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from early_stop import checkpoint, machine, reject

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend" / "src"))
# 禁止应用导入时读取工作区 .env。每次运行在新建临时目录单独构造数据库。
if __name__ == "__main__":
    os.environ.update(PYTHON_DOTENV_DISABLED="1", QUILL_DATABASE_URL="sqlite+aiosqlite:///:memory:")

from quill_agent.agent import graph, retrieval, team, tracing  # noqa: E402
from quill_agent.agent.tools import (  # noqa: E402
    EvidenceEntry,
    EvidenceRegistry,
    ToolContext,
    ToolOutput,
    execute_tool,
)
from quill_agent.db.engine import build_engine  # noqa: E402
from quill_agent.db.models import Base, File, Project  # noqa: E402
from quill_agent.markdown_source import parse_markdown  # noqa: E402
from quill_agent.model_providers.client import (  # noqa: E402
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings  # noqa: E402
from quill_agent.parse import load_blocks  # noqa: E402
from quill_agent.retrieval.hybrid import PgHybridRetriever  # noqa: E402

type Row = dict[str, Any]
type Hits = tuple[EvidenceEntry, ...]
type Position = tuple[str, str, int, int, str]
ARMS = ("one3", "wide6", "pooled", "team")
DEPTH, FOCUS, QUOTE = team._SEARCH_HITS, team._FOCUS_LIMIT, team._MAX_QUOTE


def _offline() -> Never:
    raise RuntimeError("评测不加载线上服务")


def _location(record: Mapping[str, Any]) -> Position:
    return (
        record["file_id"],
        record["file_hash"],
        record["parse_revision"],
        record["page"],
        record["block_id"],
    )


def _key(entry: EvidenceEntry) -> Position:
    (loc,) = entry.source_locators
    assert loc["file_id"] == entry.file_id and loc["parse_revision"] == entry.parse_revision, (
        reject("locator_binding")
    )
    return _location(loc)


async def _seed(ctx: ToolContext, fixture: Row) -> dict[Position, str]:
    """归一空白，每份论文一个文件，每条摘录一段。金标 ID 不放进可检索文本。"""
    data = json.loads((HERE / "datasets/research-benchmark.v2.json").read_text(encoding="utf-8"))
    docs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for e in data["evidence"]:
        docs["paper_" + e["document_id"]].append((e["id"], " ".join(e["quote"].split())))
    docs.update(fixture["synthetic"])
    names = {"iris": "甲站", "cedar": "乙站"}
    path = ctx.resolve_projects_dir() / ctx.project_id
    path.mkdir()
    labels: dict[Position, str] = {}
    async with ctx.session_factory() as db:
        db.add(Project(id=ctx.project_id, name="Replay", path=str(path)))
        await db.flush()
        for fid, samples in docs.items():
            source = path / (names.get(fid, fid) + ".md")
            source.write_text("\n\n".join(s[1] for s in samples), encoding="utf-8")
            out = ctx.resolve_derived_dir() / fid
            parsed = parse_markdown(source, out, fid, 1)
            db.add(
                File(
                    id=fid,
                    project_id=ctx.project_id,
                    name=source.name,
                    status="ready",
                    content_hash=parsed.digest,
                    size_bytes=parsed.size,
                )
            )
            for (label, text), block in zip(samples, load_blocks(out)["blocks"], strict=True):
                assert text == block["text"]
                labels[fid, parsed.digest, 1, block["page"], block["id"]] = label
                fixture["anchors"].setdefault(label, text)
                assert fixture["anchors"][label] in text
        await db.commit()
    assert len(labels) == len(set(labels.values())) == len(fixture["anchors"])
    return labels


@dataclass
class Packet:
    """排名保留每次查询的重复命中。父级只有实际送达的编号及短摘录。"""

    pools: list[Hits]
    registry: EvidenceRegistry
    excerpts: dict[str, str]
    notes: str | None = None


async def _search(ctx: ToolContext, query: str, depth: int) -> Hits:
    reg = EvidenceRegistry()
    out = await execute_tool("search_project", {"query": query, "top_k": depth}, ctx, reg)
    assert out.ok, reject("search_failed")
    return reg.entries


def _pool(pools: list[Hits]) -> Packet:
    """单查保序，双查按名次交替。先按实际位置去重，再填满四处。"""
    reg = EvidenceRegistry()
    seen: set[Position] = set()
    text: dict[str, str] = {}
    for rank in zip_longest(*pools):
        for hit in rank:
            if hit is None or _key(hit) in seen or len(reg) >= 2 * FOCUS:
                continue
            seen.add(_key(hit))
            ((loc, raw),) = team._quotes(hit)
            quote = raw[:QUOTE].strip()
            entry = reg.register(
                file_id=hit.file_id,
                file_name=hit.file_name,
                parse_revision=hit.parse_revision,
                source_locators=[loc],
                snippet=quote,
            )
            text[entry.evidence_id] = quote
    return Packet(pools, reg, text)


async def _team(ctx: ToolContext, question: str, queries: list[str]) -> Packet:
    """真实派发、检索、逐字核对、合并、重编号。只在工具外记录两支实际获得的结果。"""
    observed: dict[str, Hits] = {}

    async def tap(
        name: str, args: Row, context: ToolContext, registry: EvidenceRegistry
    ) -> ToolOutput:
        assert context is ctx and name == "search_project" and args["top_k"] == DEPTH
        out = await execute_tool(name, args, context, registry)
        observed[args["query"]] = registry.entries
        return out

    async def replay(
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        assert not settings.configured
        role = str(messages[0].get("content")).split(" · ")[0]
        if tools:
            assert role in {"evidence_scout", "claim_reviewer"} and len(queries) == 2
            query = queries[0 if role == "evidence_scout" else 1]
            call = ToolCallRequest(role, "search_project", json.dumps({"query": query}))
            return ToolCompletion("", "", (call,), None)
        payload = json.loads(str(messages[-1].get("content")))
        items = [{"id": k, "quote": v[0][:QUOTE].strip()} for k, v in payload["sources"].items()]
        return ToolCompletion(json.dumps({"findings": items[:FOCUS]}), "", (), None)

    reg = EvidenceRegistry()
    task = team.Assignment(question, ctx, ModelSettings("", "", ""), replay)
    with patch.object(team, "execute_tool", tap):
        result = await team.investigate(task, reg)
    assert result.report["searches"] == 2 and not result.report["tool_errors"], reject(
        "branch_search"
    )
    assert {result.report.get(k) for k in ("evidence_scout", "claim_reviewer")} <= {
        "completed",
        "empty",
    }, reject("branch_incomplete")
    assert all(query in observed for query in queries), reject("branch_incomplete")
    messages: list[ToolChatMessage] = [{"role": "user", "content": question}]
    team.attach_notes(messages, result.report, result.notes)
    rows = json.loads(str(messages[0].get("content")).rsplit("\n", 1)[-1])
    excerpts = {r["编号"].strip("[]"): r["摘录"][0] for r in rows}
    assert len(excerpts) == len(reg) == result.report["registered"], reject("branch_registry")
    return Packet([observed[q] for q in queries], reg, excerpts, result.notes)


def _choose(excerpts: dict[str, str], queries: list[str]) -> list[str | None]:
    # 只看送到父级的措辞。平分时优先尚未引用的来源，再按进入顺序。
    picks: list[str | None] = []
    for query in queries:
        terms = set(retrieval.extract_terms(query))
        scores = {
            k: len(terms.intersection(retrieval.extract_terms(v))) for k, v in excerpts.items()
        }
        best = max(scores, key=lambda k: (scores[k], k not in picks), default=None)
        picks.append(best if best and scores[best] else None)
    return picks


def _score(case: Row, packet: Packet, labels: dict[Position, str], anchors: dict[str, str]) -> Row:
    """先做父级抽取与核验，再按实际文档、指纹、版本、页、段落打分。"""
    picks = _choose(packet.excerpts, case["queries"])
    lines = [f"{packet.excerpts[eid]} [{eid}]" for eid in picks if eid]
    raw = json.dumps(
        {
            "answer": "\n".join(lines),
            "citations": [i for i in picks if i],
            "evidence_insufficient": not lines,
        },
        ensure_ascii=False,
    )
    step = tracing.Step()
    answer, refs, unknown = graph._verify_final_answer(
        raw, packet.registry, [], notes=packet.notes, step=step
    )
    used = {
        eid: labels[_location(ref)]
        for ref in refs
        if ref.get("locatable")
        for eid in ref.get("evidence_ids", [])
    }
    sent = {e.evidence_id: labels[_key(e)] for e in packet.registry.entries}
    assert set(sent) == set(packet.excerpts), reject("citation_registry")
    assert all(eid in sent and used[eid] == sent[eid] and f"[{eid}]" in answer for eid in used), (
        reject("citation_binding")
    )
    ranks = [[labels[_key(hit)] for hit in pool] for pool in packet.pools]
    found = set().union(*ranks)
    delivered = {label for eid, label in sent.items() if anchors[label] in packet.excerpts[eid]}
    cited = delivered & set(used.values())
    assigned = [used.get(eid or "") for eid in picks]
    need: list[str] = case["need"]
    assert set(used.values()) <= set(sent.values()) <= found, reject("citation_pool")
    stages: dict[str, str] = {}
    for index, label in enumerate(need):
        if label not in found:
            stages[label] = "retrieval"
        elif label not in sent.values():
            stages[label] = "selection"
        elif label not in delivered:
            stages[label] = "truncated"
        elif label not in [sent.get(p or "") for p in picks]:
            stages[label] = "unused"
        elif label not in cited:
            stages[label] = "verifier"
        elif assigned[index] != label:
            stages[label] = "wrong_slot"
        else:
            stages[label] = "aligned"
    refusal = answer == graph.NO_EVIDENCE_REPLY and not refs
    return {
        "refused": refusal,
        "delivered": sorted(delivered),
        "picked": [sent.get(eid or "") for eid in picks],
        "ranks": ranks,
        "sent": sent,
        "excerpt_chars": sum(map(len, packet.excerpts.values())),
        "used": assigned,
        "verification": step.reason or step.status,
        "unknown": len(unknown),
        "hits": [len(set(need) & group) for group in (found, delivered, cited)],
        "stages": stages,
        "ok": all(v == "aligned" for v in stages.values()) if need else refusal,
        "origins": team.origins(packet.notes, packet.registry) if packet.notes else None,
    }


async def _pair(
    case: Row, ctx: ToolContext, labels: dict[Position, str], anchors: dict[str, str]
) -> Row:
    with checkpoint("query"):
        queries = case["queries"]
        full = " ".join(queries)
        assert set(retrieval.extract_terms(full)) == set().union(
            *(retrieval.extract_terms(q) for q in queries)
        ), reject("query_terms")
        assert len(set(queries)) == 2 and len(case["need"]) in (0, 2), reject("query_fixture")
        assert set(case["need"]) <= set(labels.values()), reject("query_fixture")
    with checkpoint("one3_search"):
        solo = await _search(ctx, full, DEPTH)
    with checkpoint("wide6_search"):
        wide = await _search(ctx, full, 2 * DEPTH)
    sequential = []
    for side, query in zip(("pooled_left", "pooled_right"), queries, strict=True):
        with checkpoint(side):
            sequential.append(await _search(ctx, query, DEPTH))
    with checkpoint("branches"):
        dual = await _team(ctx, case["question"], queries)
    with checkpoint("pools"):
        assert sequential == dual.pools and solo == wide[:DEPTH], reject("pool_mismatch")
        packets = [_pool([solo]), _pool([wide]), _pool(sequential), dual]
    scores = {}
    for name, packet in zip(ARMS, packets, strict=True):
        with checkpoint(name):
            scores[name] = _score(case, packet, labels, anchors)
    return scores


def _summary(cases: list[Row], rows: Row, arm: str) -> Row:
    runs = [rows[q["id"]][arm] for q in cases]
    positive = [r for r in runs if r["stages"]]
    negative = [r for r in runs if not r["stages"]]
    units = sum(len(r["stages"]) for r in runs)
    stages = Counter(s for r in runs for s in r["stages"].values())
    edges = [rows[q["id"]][arm]["stages"][q["boundary"]] for q in cases if "boundary" in q]
    return {
        "searches": sum(len(r["ranks"]) for r in runs),
        "hits": sum(len(pool) for r in runs for pool in r["ranks"]),
        "sent": sum(len(r["sent"]) for r in runs),
        "excerpt_chars": sum(r["excerpt_chars"] for r in runs),
        "found_sent_used": [[sum(r["hits"][i] for r in runs), units] for i in range(3)],
        "aligned": [stages["aligned"], units],
        "boundary": [edges.count("aligned"), len(edges)],
        "complete": [sum(r["ok"] for r in positive), len(positive)],
        "refusal": [sum(r["ok"] for r in negative), len(negative)],
        "stages": dict(stages),
        "vs_team": {
            key: [
                q["id"]
                for q, r in zip(cases, runs, strict=True)
                if r["ok"] == own and rows[q["id"]]["team"]["ok"] != own
            ]
            for key, own in (("team_only", False), ("control_only", True))
        },
    }


async def _run(root: Path) -> Row:
    fixture = json.loads((HERE / "datasets/team-contrast.v1.json").read_text(encoding="utf-8"))
    engine = build_engine(f"sqlite+aiosqlite:///{root / 'replay.db'}")
    ctx = ToolContext(
        project_id="contrast",
        session_factory=async_sessionmaker(engine, expire_on_commit=False),
        derived_dir=root / "blocks",
        projects_dir=root,
        retriever_factory=lambda: PgHybridRetriever(settings_loader=_offline),
    )
    cases = fixture["cases"]
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        labels = await _seed(ctx, fixture)
        rows = {q["id"]: await _pair(q, ctx, labels, fixture["anchors"]) for q in cases}
        with checkpoint("integrity"):
            assert len(rows) == len(cases), reject("case_count")
    finally:
        await engine.dispose()
    return {
        "version": fixture["version"],
        "sources": len(labels),
        "summary": {arm: _summary(cases, rows, arm) for arm in ARMS},
        "questions": rows,
    }


def main() -> None:
    """只执行一次对照，机器模式保留失败退出。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", action="store_true", help="只输出逐题核验与原指标所需的机器报告")
    parser.add_argument("--json", action="store_true", help="输出完整对照结果")
    args = parser.parse_args()
    with machine("team-contrast", args.cases):
        with tempfile.TemporaryDirectory(prefix="quill-contrast-") as home:
            report = asyncio.run(_run(Path(home)))
        if args.cases:
            # 管道只传旧指标所需分母与逐题位置证据，不携带摘录或任意状态文本。
            fields = (
                "refused",
                "delivered",
                "picked",
                "ranks",
                "sent",
                "used",
                "hits",
                "stages",
                "ok",
            )
            for arms in report["questions"].values():
                for name, row in arms.items():
                    arms[name] = {key: row[key] for key in fields}
            for arm, metrics in report["summary"].items():
                report["summary"][arm] = {k: metrics[k] for k in ("complete", "refusal", "aligned")}
        elif not args.json:
            report = report["summary"]
        output = json.dumps(report, ensure_ascii=False, indent=2)
    print(output)


if __name__ == "__main__":
    main()
