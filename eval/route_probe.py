"""逐页比较两路解析，给按页路由找判据。

思路是不预设哪种页该走哪条路，先把每页的得分和页面特征摆出来，
看 MinerU 到底在什么样的页面上赢、赢多少，再定阈值。

跑法：
    backend/.venv/bin/python eval/route_probe.py --all
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

from papers import PAPERS  # noqa: E402
from score import gram_dice, page_texts  # noqa: E402

RUNS = EVAL_DIR / "runs"
GOLD_DIR = EVAL_DIR / "gold"
OUT = EVAL_DIR / "report" / "route-probe.json"

# 公式常用符号，用来估这一页有多少数学内容
MATH_CHARS = set("∑∫√≤≥≠≈±×÷∞∂∇αβγδεζηθλμνξπρστφχψωΓΔΘΛΞΠΣΦΨΩ∈∉⊂⊆∪∩∀∃")


def page_features(payload: dict[str, Any], page: int) -> dict[str, float]:
    """一页的形态特征。只用 PyMuPDF 那边的产物算，因为路由判定发生在还没有 MinerU 结果之前。"""
    blocks = [b for b in payload["blocks"] if b["page"] == page]
    text = "".join(b["text"] for b in blocks)
    math_hits = sum(1 for ch in text if ch in MATH_CHARS)
    caption = sum(1 for b in blocks if b["type"] == "caption")
    figure_area = sum(
        max(0.0, b["bbox"][2] - b["bbox"][0]) * max(0.0, b["bbox"][3] - b["bbox"][1])
        for b in blocks
        if b["type"] == "figure"
    )
    widths = payload.get("page_sizes", {}).get(str(page)) or [612.0, 792.0]
    page_area = float(widths[0]) * float(widths[1])
    return {
        "chars": float(len(text)),
        "math_per_1k": math_hits * 1000.0 / max(1, len(text)),
        "captions": float(caption),
        "figure_ratio": figure_area / page_area if page_area else 0.0,
        "blocks": float(len(blocks)),
    }


def probe(alias: str) -> dict[str, Any] | None:
    """逐页比两路的块数、字数与字号，判断谁更适合这一页。"""
    pm_path = RUNS / "pymupdf" / f"{alias}.json"
    mu_path = RUNS / "mineru" / f"{alias}.json"
    gold_path = GOLD_DIR / f"{alias}.json"
    if not (pm_path.exists() and mu_path.exists() and gold_path.exists()):
        return None
    pm = json.loads(pm_path.read_text(encoding="utf-8"))
    mu = json.loads(mu_path.read_text(encoding="utf-8"))
    gold = json.loads(gold_path.read_text(encoding="utf-8"))

    gold_pages, _ = page_texts(gold)
    pm_pages, _ = page_texts(pm)
    mu_pages, _ = page_texts(mu)

    rows: list[dict[str, Any]] = []
    for page in sorted(gold_pages):
        truth = gold_pages[page]
        if len(truth) < 40:
            continue
        a = gram_dice(truth, pm_pages.get(page, ""))
        b = gram_dice(truth, mu_pages.get(page, ""))
        # U+FFFD 是解码失败的替换字符，MinerU 的中文识别会出这个
        weird = mu_pages.get(page, "").count("\ufffd")
        rows.append(
            {
                "page": page,
                "pm": a,
                "mu": b,
                "gap": b - a,
                "weird": weird,
                **page_features(pm, page),
            }
        )

    if not rows:
        return None
    better = [r for r in rows if r["gap"] > 0.02]
    worse = [r for r in rows if r["gap"] < -0.02]
    tie = len(rows) - len(better) - len(worse)

    def bucket(key: str, edges: list[float]) -> list[dict[str, Any]]:
        out = []
        for lo, hi in zip(edges, [*edges[1:], math.inf], strict=False):
            picked = [r for r in rows if lo <= r[key] < hi]
            if not picked:
                continue
            out.append(
                {
                    "range": f"[{lo}, {hi if hi != math.inf else 'inf'})",
                    "pages": len(picked),
                    "mu_better": sum(1 for r in picked if r["gap"] > 0.02),
                    "mean_gap": sum(r["gap"] for r in picked) / len(picked),
                }
            )
        return out

    return {
        "doc": alias,
        "pages": len(rows),
        "mu_better": len(better),
        "pm_better": len(worse),
        "tie": tie,
        "mean_gap": sum(r["gap"] for r in rows) / len(rows),
        "by_math": bucket("math_per_1k", [0, 2, 5, 10, 20, 40]),
        "by_caption": bucket("captions", [0, 1, 2, 4]),
        "by_figure": bucket("figure_ratio", [0, 0.05, 0.15, 0.35]),
        "worst_pages": sorted(rows, key=lambda r: r["gap"])[:5],
    }


def main(argv: list[str] | None = None) -> int:
    """命令行入口：打印逐页对比表与分页路由的判定结果。"""
    parser = argparse.ArgumentParser(description="逐页比较两路解析")
    parser.add_argument("--alias", action="append", help="只做指定样本，可重复")
    parser.add_argument("--all", action="store_true", help="做全部八篇")
    args = parser.parse_args(argv)

    targets = [p.alias for p in PAPERS if args.all or (args.alias and p.alias in args.alias)]
    if not targets:
        parser.error("给 --all 或至少一个 --alias")

    results = [r for r in (probe(alias) for alias in targets) if r]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")

    total = sum(r["pages"] for r in results)
    mu_better = sum(r["mu_better"] for r in results)
    pm_better = sum(r["pm_better"] for r in results)
    print(f"{total} 页参与比较：MinerU 更好 {mu_better} 页，PyMuPDF 更好 {pm_better} 页，其余持平")
    for r in results:
        print(
            f"\n{r['doc']}: {r['pages']} 页，MinerU 好 {r['mu_better']}，"
            f"PyMuPDF 好 {r['pm_better']}，平均差 {r['mean_gap']:+.3f}"
        )
        for label, key in (
            ("数学符号密度", "by_math"),
            ("图注数", "by_caption"),
            ("图片面积占比", "by_figure"),
        ):
            cells = "；".join(
                f"{b['range']} {b['pages']}页/胜{b['mu_better']}/{b['mean_gap']:+.3f}"
                for b in r[key]
            )
            print(f"  {label}: {cells}")
    print(f"\n明细见 {OUT.relative_to(EVAL_DIR.parent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
