"""三策略对照：全 PyMuPDF、全 MinerU、块级融合。

融合逻辑在产品里（`quill_agent.merge.fuse`），这里只把它接到跑批产物上。
做法是逐页保留 PyMuPDF 的块与行框，把 MinerU 的公式块与表格块换进来，
正文一个字都不动，所以行级高亮不会退化。

跑法：
    backend/.venv/bin/python eval/hybrid.py --all
    backend/.venv/bin/python eval/score.py --engine hybrid --all
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

from papers import PAPERS  # noqa: E402
from quill_agent.blocks import upgrade_doc  # noqa: E402
from quill_agent.merge import fuse  # noqa: E402
from schema import RunPayload, to_eval, validate  # noqa: E402

RUNS = EVAL_DIR / "runs"


def build(alias: str) -> RunPayload | None:
    """把两路产物融成一份，转回评测格式。"""
    pm_path = RUNS / "pymupdf" / f"{alias}.json"
    mu_path = RUNS / "mineru" / f"{alias}.json"
    if not (pm_path.exists() and mu_path.exists()):
        return None
    pm = upgrade_doc(json.loads(pm_path.read_text(encoding="utf-8")))
    mu = upgrade_doc(json.loads(mu_path.read_text(encoding="utf-8")))

    fused = fuse(pm, mu)
    blocks, notes = to_eval(fused["blocks"], alias)
    replaced = sum(1 for block in fused["blocks"] if block["replaced_block_ids"])
    elapsed = int(pm["elapsed_ms"] + mu["elapsed_ms"])
    payload: RunPayload = {
        "doc": alias,
        "engine": "hybrid",
        "tier": "basic",
        "page_count": int(pm["page_count"]),
        "page_sizes": {str(page["page"]): [page["width"], page["height"]] for page in pm["pages"]},
        "elapsed_ms": elapsed,
        "wall_ms": elapsed,
        "blocks": blocks,
        "notes": [
            f"替换 {replaced} 个公式或表格块",
            "正文与行框全部来自 PyMuPDF",
            "耗时按两路全篇相加，不用页数摊算",
            *notes,
        ],
    }
    problems = validate(payload)
    if problems:
        print(f"{alias}: 结构校验不过 {problems[:3]}")
        return None
    return payload


def main(argv: list[str] | None = None) -> int:
    """命令行入口：按篇生成融合产物，写进 eval/runs/hybrid。"""
    parser = argparse.ArgumentParser(description="块级融合两路解析")
    parser.add_argument("--alias", action="append")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args(argv)

    targets = [p.alias for p in PAPERS if args.all or (args.alias and p.alias in args.alias)]
    if not targets:
        parser.error("给 --all 或至少一个 --alias")

    out_dir = RUNS / "hybrid"
    out_dir.mkdir(parents=True, exist_ok=True)
    for alias in targets:
        payload = build(alias)
        if not payload:
            continue
        (out_dir / f"{alias}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        print(
            f"{alias}: {payload['page_count']} 页，{len(payload['blocks'])} 块，"
            f"{payload['notes'][0]}，{payload['elapsed_ms'] / 1000:.1f}s"
        )
    print(f"\n产物在 {out_dir.relative_to(EVAL_DIR.parent)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
