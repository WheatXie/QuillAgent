"""在同一批只读工具结果上比较摘要策略。先跑 eval/replay_tools.py，再跑本文件。

不重新做模型选择。评分器仅在截取结束后看人工标注，估算只含逐轮重复传输的工具正文。
"""

import json
import re
from collections.abc import Sequence
from itertools import groupby
from typing import Any

from chunking_eval import (
    EvalDataset,
    QuestionItem,
    evaluate_evidence_sets,
    match_evidence_in_text,
    parse_dataset,
)
from quill_agent.agent.compression import (
    COMPRESSED_MARKER,
    TOOL_CONTEXT_COMPRESS_CHARS,
    compress_early_tool_messages,
    split_evidence_sections,
)
from quill_agent.model_providers.client import ToolCallPayload, ToolChatMessage
from quill_agent.retrieval.bm25 import estimate_tokens
from replay_tools import DATASET, OUTPUT, SNAPSHOT

POLICIES = ("raw", "prefix", "ends", "current")
_HEADER = re.compile(r"^\[(E\d+)\]")


def _old_summary(text: str, *, ends: bool) -> str:
    """固定原先 200 字前缀策略。另设一个同等长度的首尾对照组。"""
    sections = split_evidence_sections(text)
    if not sections:
        excerpt = " ".join(text.split())[:200].rstrip()
        return f"{excerpt}…\n{COMPRESSED_MARKER}"

    def render(limit: int) -> str:
        blocks = []
        for header, body in sections:
            excerpt = body
            if len(body) > limit:
                if ends:
                    excerpt = body[: limit // 2] + "…" + body[-(limit // 2) :]
                else:
                    excerpt = body[:limit].rstrip() + "…"
            blocks.append(f"{header}\n{excerpt}" if excerpt else header)
        return "\n\n".join(blocks) + f"\n{COMPRESSED_MARKER}"

    rendered = render(200)
    if len(rendered) >= len(text):
        return render(max(40, 200 // max(len(sections), 2)))
    return rendered


def simulate(
    policy: str, calls: list[dict[str, Any]], question: str
) -> tuple[list[ToolChatMessage], dict[str, int]]:
    """每个工具批次后都要调用一次模型，因此每个观察点计一次历史输入。"""
    messages: list[ToolChatMessage] = []
    queries: dict[str, str] = {}
    catalogs: dict[str, list[str]] = {}
    volume = tokens = changes = visible_ids = total_ids = 0
    for _, batch in groupby(calls, key=lambda c: c["step"]):
        actions: list[ToolCallPayload] = []
        messages.append({"role": "assistant", "content": None, "tool_calls": actions})
        recent_start = len(messages)
        for call in batch:
            cid = f"call_{len(messages)}"
            actions.append(
                {
                    "id": cid,
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(call["args"], ensure_ascii=False),
                    },
                }
            )
            queries[cid] = str(call["args"].get("query", ""))
            if call["name"] == "list_files":
                catalogs[cid] = re.findall(r"^- file_id=(\S+)", call["output"], re.MULTILINE)
            messages.append(
                {
                    "role": "tool",
                    "name": call["name"],
                    "content": call["output"],
                    "tool_call_id": cid,
                }
            )
        if policy == "current":
            messages, changed = compress_early_tool_messages(
                messages, TOOL_CONTEXT_COMPRESS_CHARS, question=question, queries=queries
            )
            changes += int(changed)
        elif policy in ("prefix", "ends"):
            size = sum(len(m.get("content") or "") for m in messages if m["role"] == "tool")
            if size > 12000:
                changed = False
                for m in messages[:recent_start]:
                    text = m.get("content") or ""
                    if m["role"] == "tool" and len(text) > 400 and COMPRESSED_MARKER not in text:
                        m["content"] = _old_summary(text, ends=policy == "ends")
                        changed = True
                changes += int(changed)
        for m in messages:
            if m["role"] == "tool":
                body = m.get("content") or ""
                volume += len(body)
                tokens += estimate_tokens(body)
        # 统计此时能看到的文件目录，不把检索参数里的编号当成目录。
        for msg in messages[:recent_start]:
            if msg.get("name") != "list_files":
                continue
            ids = catalogs[msg.get("tool_call_id", "")]
            total_ids += len(ids)
            visible_ids += sum(fid in (msg.get("content") or "") for fid in ids)
    return messages, {
        "tool_chars": volume,
        "approx_tokens": tokens,
        "steps_compressed": changes,
        "catalog_ids": visible_ids,
        "catalog_total": total_ids,
        "final_chars": sum(len(m.get("content") or "") for m in messages if m["role"] == "tool"),
    }


def _grade(
    dataset: EvalDataset,
    q: QuestionItem,
    entry_docs: dict[str, str],
    messages: Sequence[ToolChatMessage],
) -> dict[str, Any]:
    required = {eid for group in q.expected.evidence_sets for eid in group}
    hits = set()
    for msg in messages:
        if msg.get("name") not in ("read_file", "search_project"):
            continue
        for header, body in split_evidence_sections(msg.get("content") or ""):
            match = _HEADER.match(header)
            if match is None:
                continue
            doc_id = entry_docs.get(match[1])
            for eid in required - hits:
                gold = dataset.evidence[eid]
                if gold.document_id == doc_id and match_evidence_in_text(gold, body):
                    hits.add(eid)
    complete, recall, _ = evaluate_evidence_sets(q.expected.evidence_sets, hits)
    return {
        "answerable": q.expected.outcome == "answer",
        "all": complete,
        "best_recall": recall,
        "visible": sorted(hits),
        "missing": sorted(required - hits),
    }


def compare() -> dict[str, Any]:
    """在每一道题上分别比较等输入下的成本与可见证据。"""
    dataset = parse_dataset(json.loads(DATASET.read_text(encoding="utf-8")))
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    questions = {q.id: q for q in dataset.questions}
    result = {}
    for policy in POLICIES:
        rows = {}
        for key, case in snapshot["questions"].items():
            question = questions[key]
            docs = {
                e["evidence_id"]: snapshot["files"][e["file_id"]]
                for e in case["registry"]["entries"]
            }
            messages, counters = simulate(policy, case["calls"], question.question)
            rows[key] = {**_grade(dataset, question, docs, messages), **counters}
        target = [row for row in rows.values() if row["answerable"]]
        result[policy] = {
            "aggregate": {
                "questions": len(rows),
                "answerable": len(target),
                "complete": sum(row["all"] for row in target),
                "visible": sum(len(row["visible"]) for row in target),
                "required": sum(len(row["visible"]) + len(row["missing"]) for row in target),
                **{
                    k: sum(row[k] for row in rows.values())
                    for k in (
                        "tool_chars",
                        "approx_tokens",
                        "steps_compressed",
                        "catalog_ids",
                        "catalog_total",
                        "final_chars",
                    )
                },
            },
            "questions": rows,
        }
    return result


if __name__ == "__main__":
    artifact = compare()
    (OUTPUT / "compression.json").write_text(
        json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for name, run in artifact.items():
        print(name, run["aggregate"])
    for qid in artifact["raw"]["questions"]:
        print(qid[:3], *(len(artifact[k]["questions"][qid]["visible"]) for k in POLICIES))
