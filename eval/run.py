"""跑批入口。

把样本分别喂给两路解析器，产物落到 `eval/runs/<engine>/<alias>.json`，
原始产物留在同目录的 `_raw/` 下，方便事后回看某个块到底长什么样。

    python eval/run.py --engine pymupdf --all
    python eval/run.py --engine mineru --tier basic --all
    python eval/run.py --engine mineru --alias 09-short
"""

import argparse
import json
import sys
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
sys.path.insert(0, str(EVAL_DIR))
sys.path.insert(0, str(REPO_ROOT / "backend" / "src"))

import pymupdf  # noqa: E402

import mineru_api  # noqa: E402
from convert import from_mineru, from_pymupdf  # noqa: E402
from papers import PAPERS, find, paper_path  # noqa: E402
from quill_agent.parse import fast_parse  # noqa: E402
from schema import (  # noqa: E402
    RunPayload,
    summarize,
    validate,
    write_run,
)

RUNS_DIR = EVAL_DIR / "runs"


def page_sizes_of(pdf_path: Path) -> dict[str, list[float]]:
    """每页的 pt 尺寸。PyMuPDF 的 blocks.json 只存了首页，这里补齐。"""
    with pymupdf.open(pdf_path) as doc:
        return {
            str(index + 1): [round(page.rect.width, 2), round(page.rect.height, 2)]
            for index, page in enumerate(doc.pages())
        }


def run_pymupdf(paper_alias: str) -> RunPayload:
    """跑 PyMuPDF 一路。"""
    paper = find(paper_alias)
    pdf = paper_path(paper)
    raw_dir = RUNS_DIR / "pymupdf" / "_raw" / paper.alias
    fast_parse(pdf, raw_dir, file_id=paper.alias, parse_revision=1)
    raw = json.loads((raw_dir / "blocks.json").read_text(encoding="utf-8"))
    payload = from_pymupdf(raw, paper.alias, page_sizes_of(pdf))
    write_run(RUNS_DIR / "pymupdf" / f"{paper.alias}.json", payload)
    return payload


def run_mineru(paper_alias: str, tier: str) -> RunPayload:
    """跑 MinerU 一路，产物 zip 解到 _raw 下留着。"""
    paper = find(paper_alias)
    pdf = paper_path(paper)
    raw_dir = RUNS_DIR / "mineru" / "_raw" / paper.alias
    wall_started = time.perf_counter()
    blob, duration_ms = mineru_api.parse_pdf(pdf, tier=tier)
    mineru_api.unpack(blob, raw_dir)
    wall_ms = int((time.perf_counter() - wall_started) * 1000)
    middle_path = raw_dir / "middle_json.json"
    if not middle_path.is_file():
        raise RuntimeError(
            f"{paper.alias} 的产物里没有 middle_json.json：{list(raw_dir.iterdir())}"
        )
    middle = json.loads(middle_path.read_text(encoding="utf-8"))
    payload = from_mineru(middle, paper.alias, tier=tier, elapsed_ms=duration_ms, wall_ms=wall_ms)
    write_run(RUNS_DIR / "mineru" / f"{paper.alias}.json", payload)
    return payload


def main() -> int:
    """命令行入口：按引擎跑一批样本，逐篇打印耗时与校验问题。"""
    parser = argparse.ArgumentParser(description="跑一批解析，产物落到 eval/runs")
    parser.add_argument("--engine", choices=("pymupdf", "mineru"), required=True)
    parser.add_argument("--tier", default="basic", help="MinerU 档位，默认 basic")
    parser.add_argument("--alias", action="append", default=[], help="只跑指定样本，可重复")
    parser.add_argument("--all", action="store_true", help="跑全部八篇")
    args = parser.parse_args()

    if not args.all and not args.alias:
        parser.error("要么 --all，要么用 --alias 指定样本")

    aliases = [p.alias for p in PAPERS] if args.all else args.alias
    failed: list[str] = []

    for alias in aliases:
        started = time.perf_counter()
        try:
            if args.engine == "pymupdf":
                payload = run_pymupdf(alias)
            else:
                payload = run_mineru(alias, args.tier)
        except Exception as error:  # noqa: BLE001  单篇失败不该拖垮整批
            failed.append(f"{alias}: {error}")
            print(f"[失败] {alias} {error}", flush=True)
            continue

        problems = validate(payload)
        print(f"[{int((time.perf_counter() - started) * 1000)}ms] {summarize(payload)}", flush=True)
        if problems:
            failed.append(f"{alias}: 结构校验 {len(problems)} 项")
            for problem in problems[:5]:
                print(f"    ! {problem}", flush=True)

    # 记一份清单，方便复现这批产物是哪天、什么档位跑出来的
    manifest_path = RUNS_DIR / "manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    )
    key = f"{args.engine}-{args.tier}" if args.engine == "mineru" else args.engine
    manifest[key] = {
        "engine": args.engine,
        "tier": args.tier if args.engine == "mineru" else None,
        "aliases": aliases,
        "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "failed": failed,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    if failed:
        print(f"\n{len(failed)} 篇没跑顺：")
        for item in failed:
            print(f"  {item}")
        return 1
    print(f"\n{len(aliases)} 篇全部完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
