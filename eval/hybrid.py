"""三策略对照：全 PyMuPDF、全 MinerU、按页混合。

混合的做法是逐页挑一路的块：命中页用 MinerU 的结构化结果，
其余页用 PyMuPDF 的快速结果，再按页重编号拼成一份产物。
这样同一套指标能直接比较三种策略，不必另立口径。

跑法：
    backend/.venv/bin/python eval/hybrid.py --all
    backend/.venv/bin/python eval/score.py --engine hybrid --all

命中判据默认取 MinerU 侧该页有没有公式块或表格块。这是事后判据，
只能给出混合策略的质量上限；在线可判定的版本另算。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

from papers import PAPERS  # noqa: E402
from schema import Block, RunPayload, validate  # noqa: E402

RUNS = EVAL_DIR / "runs"
HIT_TYPES = {"formula", "table"}

# 路由用到的信号，PyMuPDF 侧就能算出来，不需要先跑 MinerU
MATH_CHARS = set("∑∫√≤≥≠≈±×÷∞∂∇αβγδεζηθλμνξπρστφχψωΓΔΘΛΞΠΣΦΨΩ∈∉⊂⊆∪∩∀∃")


def _overlap(a: list[float], b: list[float]) -> float:
    """交集面积占 a 的比例。"""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    area = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    return w * h / area


def _merge_block_level(pm: dict[str, Any], mu: dict[str, Any], page: int) -> list[Block]:
    """只把公式与表格块换成 MinerU 的，正文仍用 PyMuPDF 的行块。

    页级替换会把整页正文也换成 MinerU 的段落块，文字一致性和行坐标一起丢掉。
    块级替换只动公式与表格，正文的行框原样保留。
    """
    pm_blocks = [b for b in pm["blocks"] if b["page"] == page]
    mu_hits = [b for b in mu["blocks"] if b["page"] == page and b["type"] in HIT_TYPES]
    kept = []
    for block in pm_blocks:
        if any(_overlap(block["bbox"], hit["bbox"]) > 0.5 for hit in mu_hits):
            continue
        kept.append(block)
    merged = kept + [dict(b) for b in mu_hits]
    merged.sort(key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
    out = []
    for index, block in enumerate(merged):
        copy = dict(block)
        copy["id"] = f"{pm['doc']}:p{page}:b{index}"
        out.append(copy)
    return out


def _merge_page(pm: dict[str, Any], page: int, source: dict[str, Any]) -> list[Block]:
    picked = [b for b in source["blocks"] if b["page"] == page]
    out = []
    for index, block in enumerate(picked):
        copy = dict(block)
        copy["id"] = f"{pm['doc']}:p{page}:b{index}"
        out.append(copy)
    return out


def build(alias: str, level: str = "block") -> RunPayload | None:
    """逐页挑一路的块并重排 id，做成混合产物。"""
    pm_path = RUNS / "pymupdf" / f"{alias}.json"
    mu_path = RUNS / "mineru" / f"{alias}.json"
    if not (pm_path.exists() and mu_path.exists()):
        return None
    pm = json.loads(pm_path.read_text(encoding="utf-8"))
    mu = json.loads(mu_path.read_text(encoding="utf-8"))

    hit_pages = {b["page"] for b in mu["blocks"] if b["type"] in HIT_TYPES}
    blocks: list[Block] = []
    for page in range(1, int(pm["page_count"]) + 1):
        if level == "block":
            blocks.extend(_merge_block_level(pm, mu, page))
        else:
            source = mu if page in hit_pages else pm
            blocks.extend(_merge_page(pm, page, source))

    # 耗时按命中页占比摊 MinerU 的时间，再加 PyMuPDF 全篇的时间。
    # 真实调用会带上模型加载与收尾开销，这里是偏乐观的估计，报告里标出来。
    share = len(hit_pages) / max(1, int(pm["page_count"]))
    elapsed = int(pm["elapsed_ms"] + mu["elapsed_ms"] * share)
    payload: RunPayload = {
        "doc": pm["doc"],
        "engine": "hybrid",
        "tier": mu.get("tier", "-"),
        "page_count": pm["page_count"],
        "page_sizes": pm["page_sizes"],
        "elapsed_ms": elapsed,
        "wall_ms": elapsed,
        "blocks": blocks,
        "notes": [
            f"命中 {len(hit_pages)}/{pm['page_count']} 页走 MinerU",
            f"合并粒度 {level}",
            "耗时按页数占比摊算，未实测",
        ],
    }
    problems = validate(payload)
    if problems:
        print(f"{alias}: 结构校验不过 {problems[:3]}")
        return None
    return payload


def main(argv: list[str] | None = None) -> int:
    """命令行入口：按篇生成混合产物，写进 eval/runs/hybrid。"""
    parser = argparse.ArgumentParser(description="按页混合两路解析")
    parser.add_argument("--alias", action="append")
    parser.add_argument("--all", action="store_true")
    parser.add_argument(
        "--level",
        choices=["block", "page"],
        default="block",
        help="block 只换公式与表格块，page 整页替换",
    )
    args = parser.parse_args(argv)

    targets = [p.alias for p in PAPERS if args.all or (args.alias and p.alias in args.alias)]
    if not targets:
        parser.error("给 --all 或至少一个 --alias")

    out_dir = RUNS / "hybrid"
    out_dir.mkdir(parents=True, exist_ok=True)
    for alias in targets:
        payload = build(alias, args.level)
        if not payload:
            continue
        (out_dir / f"{alias}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        print(
            f"{alias}: {payload['page_count']} 页，{len(payload['blocks'])} 块，"
            f"{payload['notes'][0]}，估计 {payload['elapsed_ms'] / 1000:.1f}s"
        )
    print(f"\n产物在 {out_dir.relative_to(EVAL_DIR.parent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
