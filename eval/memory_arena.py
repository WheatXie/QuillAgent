"""同一批历史问题比较选择策略。开发集默认不打开盲测。无 --live 时不使用网络。

backend/.venv/bin/python eval/memory_arena.py
backend/.venv/bin/python eval/memory_arena.py --blind [--live]
"""

import argparse
import asyncio
import hashlib
import json
import math
import random
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

from memory_eval import _summary
from memory_semantic import BASE, LIMIT, OUTPUT, SPLITS, compare
from quill_agent.agent.memory import RECALL_CHARS, _excerpt, _terms, needs_older_context
from quill_agent.agent.retrieval import json_payload
from quill_agent.model_providers.client import ProviderError, complete
from quill_agent.model_providers.settings import load_settings

DATA = BASE / "datasets"
SCORES = DATA / "memory-scores"
THRESHOLD = 0.65  # 第一轮在 check 冻结
POLICIES = [
    "last_five",
    "previous",
    "lexical",
    "bm25",
    "semantic",
    "agree",
    "gated_semantic",
    "memory",
]
RESAMPLES = 2000
BATCH = 5
PICK = """任务是为一次文献阅读追问选择必需的旧问题，互相独立的多组测试，没有共同话题。
每组包含本轮 query 和按从旧到新排列的候选 older。每组从 0 开始编号。
只在当前问题确实依赖较早的假设、数字、对象、个人计划、改口或省略指代时，选出帮助还原这些条件的至多两个编号。
与主题相近不够。能够单独理解的问题、无对应候选、无法区分时一律返回 []。不要回答问题本身。
仅输出 JSON 二维数组，每组按输入顺序对应一个数组，如 [[0,2],[],[1]]。"""


def bm25(questions: list[str], question: str) -> list[int]:
    """无持久索引的短文 BM25。使用相同分词与候选数，不看答案。"""
    docs = [_terms(_excerpt(q, RECALL_CHARS)) for q in questions]
    query = _terms(question)
    total = len(docs)
    freq = Counter(t for d in docs for t in d)
    avg = max(1.0, statistics.mean(map(len, docs)))
    ranking = []
    for i, d in enumerate(docs):
        score = sum(
            math.log1p((total - freq[t] + 0.5) / (freq[t] + 0.5))
            * 2.2
            / (1 + 1.2 * (0.25 + 0.75 * len(d) / avg))
            for t in sorted(query & d)
        )
        if score > 0:
            ranking.append((score, i))
    return [i for _, i in sorted(ranking, reverse=True)[:LIMIT]]


def paired(rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """按题配对重采样，仅反映此样本内的不确定性。"""

    def exact(r: dict[str, Any], p: str) -> int:
        return int(set(r[p]) == set(r["expected"]))

    delta = [exact(r, name) - exact(r, "previous") for r in rows]
    rng = random.Random(28)
    sims = sorted(sum(rng.choices(delta, k=len(rows))) for _ in range(RESAMPLES))
    return {
        "wins": delta.count(1),
        "losses": delta.count(-1),
        "delta": sum(delta),
        "ci95_count": [sims[RESAMPLES // 40], sims[-RESAMPLES // 40 - 1]],
    }


def table(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """每一栏共享相同的题集，输出原始计数和与上轮相比的变化。"""
    plans = [*POLICIES]
    if all("llm_or_local" in row for row in rows):
        plans.append("llm_or_local")
    return {p: {**_summary(rows, p), "pair": paired(rows, p)} for p in plans}


async def judge(cases: list[dict[str, Any]], digest: str, dest: Path) -> None:
    """仅使用合成题。省略题号、分类和标签，拒绝任何越界结果，记录失败批次。"""
    settings = load_settings()
    state: dict[str, Any] = {
        "sha256": digest,
        "prompt_sha256": hashlib.sha256(PICK.encode()).hexdigest(),
        "model": settings.model,
        "batch": BATCH,
        "runs": [],
        "predictions": {},
    }
    for offset in range(0, len(cases), BATCH):
        part = cases[offset : offset + BATCH]
        data = [
            {"query": row["query"], "older": [_excerpt(q, RECALL_CHARS) for q in row["older"]]}
            for row in part
        ]
        start = time.perf_counter()
        meta: dict[str, Any] = {"offset": offset}
        try:
            result = await complete(
                settings,
                [
                    {"role": "system", "content": PICK},
                    {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
                ],
                timeout_seconds=45,
            )
            meta["usage"] = result.usage
            payload = json_payload(result.text, "[", "]")
            if not isinstance(payload, list) or len(payload) != len(part):
                raise ValueError("missing rows")
            for picks, case in zip(payload, part, strict=True):
                if (
                    not isinstance(picks, list)
                    or len(picks) > LIMIT
                    or not all(type(i) is int and 0 <= i < len(case["older"]) for i in picks)
                    or len(set(picks)) != len(picks)
                ):
                    raise ValueError("invalid prediction")
        except (ProviderError, ValueError, TimeoutError) as exc:
            meta["error"] = type(exc).__name__
            payload = [[] for _ in part]
        meta["seconds"] = round(time.perf_counter() - start, 3)
        state["runs"].append(meta)
        state["predictions"].update(
            {r["id"]: picks for r, picks in zip(part, payload, strict=True)}
        )
        print(meta, flush=True)
        await asyncio.to_thread(dest.write_text, json.dumps(state, indent=2) + "\n")


def run(split: str, live: bool) -> list[dict[str, Any]]:
    """输入校验通过后才合并已保存的分数与当下预测。"""
    raw = (DATA / f"memory-{split}.v1.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    cases = json.loads(raw)
    old = json.loads((SCORES / "local-99b4a65.json").read_bytes())[split]
    vectors = json.loads((SCORES / f"semantic-{split}-scores.json").read_bytes())
    if old["sha256"] != digest or vectors["sha256"] != digest:
        raise ValueError(f"{split} 题集变更，请重新冻结")
    if any(len(vectors["scores"][c["id"]]) != len(c["older"]) for c in cases):
        raise ValueError("候选数量变更")
    results = compare(cases, vectors["scores"], THRESHOLD)["rows"]
    name = f"choice-{split}.json"
    output = OUTPUT / name
    if live and not output.exists():
        asyncio.run(judge(cases, digest, output))
    cached = output if output.exists() else SCORES / name
    frozen = json.loads(cached.read_bytes()) if cached.exists() else None
    if frozen and (
        frozen["sha256"] != digest
        or frozen["prompt_sha256"] != hashlib.sha256(PICK.encode()).hexdigest()
    ):
        raise ValueError("题集或提示发生变化")
    width = frozen["batch"] if frozen else BATCH
    failed = {
        index
        for run_info in (frozen["runs"] if frozen else [])
        if run_info.get("error")
        for index in range(run_info["offset"], run_info["offset"] + width)
    }
    for index, (r, c) in enumerate(zip(results, cases, strict=True)):
        r["previous"] = old["predictions"][r["id"]]
        r["bm25"] = bm25(c["older"], c["query"])
        r["gated_semantic"] = r["semantic"] if needs_older_context(c["query"]) else []
        if frozen:
            r["llm_error"] = index in failed
            r["llm_or_local"] = r["memory"] if index in failed else frozen["predictions"][r["id"]]
        r["split"] = split
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blind", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--qa-stdout", action="store_true")
    options = parser.parse_args()
    if options.live and not options.blind:
        parser.error("仅为封存的合成盲测做单次模型对照")
    if not options.qa_stdout:
        OUTPUT.mkdir(exist_ok=True, parents=True)
    suite = "blind" if options.blind else "dev"
    rows = [r for s in SPLITS if (s == "blind") == options.blind for r in run(s, options.live)]
    summary = table(rows)
    out = {"size": len(rows), "results": summary, "rows": rows}
    if "llm_or_local" in summary:
        valid = [r for r in rows if not r["llm_error"]]
        out["llm_returned"] = len(valid)
        out["returned_only"] = table(valid) if valid else {}
    if options.qa_stdout:
        print(json.dumps(out))
        raise SystemExit(0)
    for p, v in summary.items():
        print(
            p,
            f"{v['matched']}/{v['expected']}",
            "误带",
            v["selected"] - v["matched"],
            "全对",
            v["exact_sets"],
            "无关激活",
            f"{v['false_alarms']}/{v['negative']}",
            v["pair"],
        )
    if "llm_returned" in out:
        print(f"模型返回有效结果 {out['llm_returned']}/{len(rows)}，其余场景回到本地判断")
    (OUTPUT / f"memory-arena-{suite}.json").write_text(json.dumps(out, indent=2) + "\n")
