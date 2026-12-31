"""只测试最后一次阅读。默认离线预览，显式 --live 才使用已配置的本机代理。

每题两次调用，输入为公开论文回放的同一批只读工具结果，摘要以外条件一致。
不请求模型做中间决策，不执行任何工具，不读取项目会话或文献。
"""

import argparse
import asyncio
import json
import time
from typing import Any
from urllib.parse import urlsplit

from agent_eval import (
    DEFAULT_RUNS_DIR,
    _load_corpus_blocks,
    _match_gold_evidences,
    _resolve_cited_locators,
)
from chunking_eval import parse_dataset
from context_eval import simulate
from quill_agent.agent.anchors import mark_anchors
from quill_agent.agent.graph import (
    NO_EVIDENCE_REPLY,
    UNVERIFIED_REPLY,
    _build_system_prompt,
    _verify_final_answer,
)
from quill_agent.agent.prompts import AGENT_FORCE_FINAL_INSTRUCTION
from quill_agent.agent.tools import EvidenceRegistry
from quill_agent.model_providers.client import ToolChatMessage, complete_with_tools
from quill_agent.model_providers.settings import load_settings
from replay_tools import DATASET, OUTPUT, READ_TOOLS, SNAPSHOT

# 3 道恢复可见性的题、1 道仍缺原文的题、1 道应拒答题。挑选后的机制检查，不能外推正确率。
CASES = ("q11", "q13", "q14", "q20", "q23")
ANCHOR_CASES = ("q11", "q12", "q14", "q23", "q24")


def build_final_messages(question: str, history: list[ToolChatMessage]) -> list[ToolChatMessage]:
    """Preserve the original question and frozen tool history for one final read."""
    return [
        {"role": "system", "content": _build_system_prompt("project", None, None)},
        {"role": "user", "content": question},
        *history,
        {"role": "user", "content": AGENT_FORCE_FINAL_INSTRUCTION},
    ]


async def compare_final(*, live: bool, anchors: bool = False, compact: bool = False) -> None:
    """交替先后次序，同一份报告支持断点续跑。"""
    dataset = parse_dataset(json.loads(DATASET.read_text(encoding="utf-8")))
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    questions = {q.id: q for q in dataset.questions}
    results: list[dict[str, Any]] = []
    report = OUTPUT / (
        "compact_pair.v1.json"
        if compact
        else ("anchors.v2.json" if anchors else "final_read.v2.json")
    )
    if report.is_file():
        results = json.loads(report.read_text(encoding="utf-8"))
    settings = load_settings() if live else None
    if settings and urlsplit(settings.base_url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("此实验仅支持配置好的本机模型代理")
    blocks = _load_corpus_blocks(dataset, runs_dir=DEFAULT_RUNS_DIR, blocks_by_doc=None)
    lookup = {key: {b["id"]: b for b in doc[0]["blocks"]} for key, doc in blocks.items()}
    chosen = ("q11", "q12", "q23") if compact else (ANCHOR_CASES if anchors else CASES)
    for idx, qid in enumerate(chosen):
        key = next(k for k in snapshot["questions"] if k.startswith(qid + "-"))
        case = snapshot["questions"][key]
        q = questions[key]
        if not all(item["name"] in READ_TOOLS for item in case["calls"]):
            raise ValueError("只允许只读工具记录")
        registry = EvidenceRegistry.from_dict(case["registry"])
        policies = (
            ("previous", "current")
            if compact
            else (("current", "marked") if anchors else ("prefix", "current"))
        )
        for policy in policies if idx % 2 == 0 else reversed(policies):
            history, counters = simulate(
                "current" if anchors else policy, case["calls"], q.question, registry
            )
            messages = build_final_messages(q.question, history)
            if anchors:
                marked = mark_anchors(messages, registry)
                if marked == messages:
                    print(qid, "没有可区分的标注，跳过")
                    break
                if policy == "marked":
                    messages = marked
            if compact:
                messages = mark_anchors(messages, registry)
            marks = sum((m.get("content") or "").count("⟦") for m in messages[1:])
            if settings is None:
                print(qid, policy, "最后一轮工具正文", counters["final_chars"], "原句标注", marks)
                continue
            if any(r["model"] != settings.model for r in results):
                raise ValueError("切换模型请另存实验报告")
            if any(r["question"] == key and r["policy"] == policy for r in results):
                continue
            start = time.perf_counter()
            output = await complete_with_tools(settings, messages, tools=None, timeout_seconds=90)
            answer, refs, missing = _verify_final_answer(output.text, registry, case["calls"])
            hits, complete, _ = _match_gold_evidences(
                q, dataset, _resolve_cited_locators(refs, registry), snapshot["files"], lookup
            )
            results.append(
                {
                    "question": key,
                    "policy": policy,
                    "marks": marks,
                    "model": settings.model,
                    "usage": output.usage,
                    "seconds": round(time.perf_counter() - start, 2),
                    "answer": answer,
                    "cited_gold": hits,
                    "complete": complete,
                    "unknown_ids": missing,
                    "refused": answer == NO_EVIDENCE_REPLY,
                    "unverified": answer == UNVERIFIED_REPLY,
                }
            )
            report.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
            print(
                qid,
                policy,
                "cited",
                len(hits),
                "complete",
                complete,
                "refused",
                answer == NO_EVIDENCE_REPLY,
                "missing",
                len(missing),
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="真实请求本机模型代理，消耗模型用量")
    parser.add_argument("--anchors", action="store_true", help="配对比较同一上下文中的定位原句标记")
    parser.add_argument("--compact", action="store_true", help="比较本轮模型可见副本和之前的压缩")
    args = parser.parse_args()
    if args.anchors and args.compact:
        parser.error("请分别运行原句标注和紧凑视图对照")
    asyncio.run(compare_final(live=args.live, anchors=args.anchors, compact=args.compact))
