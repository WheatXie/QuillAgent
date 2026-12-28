"""对固定的合成题比较“共词定位”和“按意思找旧问题”。不读任何真实会话。

随库分数可离线重算。仅显式传 --live 时才调用已配置的 Embedding 服务，另存现场分数。
在 check 上选定门槛后，对 holdout、paper 只报告冻结的门槛结果。默认不联网。
"""

import argparse
import asyncio
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from memory_eval import _summary, measure
from quill_agent.model_providers.embeddings import embed_texts
from quill_agent.model_providers.settings import load_retrieval_settings
from quill_agent.retrieval.hybrid import cosine_similarity

BASE = Path(__file__).parent
OUTPUT = Path(os.environ.get("QUILL_EVAL_OUT_DIR") or (BASE / "report" / "context"))
LIMIT = 2
SPLITS = ("check", "holdout", "paper", "field", "blind")


async def scores_for(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """按输入去重，仅发合成提问。标签不进入模型，向量不写磁盘。"""
    settings = load_retrieval_settings().embedding
    if not settings.configured:
        raise ValueError("未配置向量服务")
    texts = list(dict.fromkeys(text for row in cases for text in [row["query"], *row["older"]]))
    start = time.perf_counter()
    data = await embed_texts(settings, texts, timeout_seconds=25)
    elapsed = time.perf_counter() - start
    table = dict(zip(texts, data, strict=True))
    return {
        "model": settings.model,
        "dimensions": settings.dimensions,
        "inputs": len(texts),
        "seconds": round(elapsed, 2),
        "scores": {
            row["id"]: [
                round(cosine_similarity(table[row["query"]], table[old]), 6) for old in row["older"]
            ]
            for row in cases
        },
    }


def compare(
    cases: list[dict[str, Any]], scores: dict[str, list[float]], threshold: float
) -> dict[str, Any]:
    """事先固定每题上限。给语义方案与共词方案相同的候选、相同的计分口径。"""
    lexical = measure(cases)
    rows = lexical["details"]
    for row in rows:
        values = scores[row["id"]]
        ranked = sorted(range(len(values)), key=lambda i: (values[i], i), reverse=True)
        top = [i for i in ranked if values[i] >= threshold][:LIMIT]
        row["semantic"] = sorted(top)
        row["agree"] = [i for i in top if i in row["lexical"]]
        row["fallback"] = row["lexical"] or sorted(top)
    return {
        "threshold": threshold,
        "last_five": lexical["last_five"],
        "lexical": lexical["lexical"],
        "memory": lexical["memory"],
        **{name: _summary(rows, name) for name in ("semantic", "agree", "fallback")},
        "rows": rows,
    }


def choose(cases: list[dict[str, Any]], scores: dict[str, list[float]]) -> float:
    """调试集按相同权重折中漏带与误带（F1），平分选误带更少、门槛更高的一档。"""

    def quality(threshold: float) -> tuple[float, int, float]:
        result = compare(cases, scores, threshold)["semantic"]
        f1 = 2 * result["matched"] / (result["selected"] + result["expected"])
        return f1, -result["selected"], threshold

    return max((k / 100 for k in range(30, 91, 5)), key=quality)


def evaluate(split: str, *, live: bool, threshold: float | None) -> None:
    """分数文件绑定题集哈希，同一个版本默认复用已有结果。"""
    dataset = BASE / "datasets" / f"memory-{split}.v1.json"
    raw = dataset.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    cases = json.loads(raw)
    OUTPUT.mkdir(exist_ok=True, parents=True)
    directory = OUTPUT if live else BASE / "datasets" / "memory-scores"
    cache = directory / f"semantic-{split}-scores.json"
    if cache.is_file():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data["sha256"] != digest:
            raise ValueError("试题已更改，请为新版单独保存分数")
    elif live:
        data = asyncio.run(scores_for(cases))
        data["sha256"] = digest
        cache.write_text(json.dumps(data, indent=2), encoding="utf-8")
    else:
        raise ValueError("缺少合成题相似度文件，按需显式传 --live")
    scores = data["scores"]
    if threshold is None:
        if split != "check":
            raise ValueError("独立验证集需事先指定 --threshold")
        threshold = choose(cases, scores)
    report = compare(cases, scores, threshold)
    report["source"] = {k: v for k, v in data.items() if k != "scores"}
    (OUTPUT / f"semantic-{split}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(split, report["source"], "threshold", threshold)
    for policy in ("last_five", "lexical", "memory", "semantic", "agree", "fallback"):
        item = report[policy]
        print(
            policy,
            "命中",
            item["matched"],
            "/",
            item["expected"],
            "误带",
            item["selected"] - item["matched"],
            "集合全对",
            item["exact_sets"],
            "无关激活",
            item["false_alarms"],
            "/",
            item["negative"],
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", choices=SPLITS)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--threshold", type=float)
    args = parser.parse_args()
    if args.split != "check" and args.threshold is None:
        parser.error("请先在 check 冻结阈值")
    evaluate(args.split, live=args.live, threshold=args.threshold)
