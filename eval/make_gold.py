"""生成标准答案初版。

标准答案不能反过来用被测解析器的结果去框，所以这里只做两件事：
把 PyMuPDF 的抽取整理成 gold 形状当底稿，再把必须人眼确认的条目抽成清单
（行框、公式、表格）。清单里 verified 一律 false，核对过才改 true，
打分脚本只认 verified=true 的条目，没核对就跳过并记一条说明。

用法：
    python eval/make_gold.py --all
    python eval/make_gold.py --alias 07-twocol
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

import fitz  # PyMuPDF

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

from papers import CORPUS_DIR, PAPERS, Paper  # noqa: E402
from schema import Block, read_run, validate, write_run  # noqa: E402

GOLD_DIR = EVAL_DIR / "gold"
REVIEW_DIR = GOLD_DIR / "review" / "pages"
RUNS = EVAL_DIR / "runs" / "pymupdf"

# 每篇抽多少行、多少个公式、多少张表给人核对
LINES_PER_DOC = 20
FORMULAS = 10
TABLES = 10


def _survey_lines(blocks: Sequence[Block], want: int) -> list[dict]:
    """均匀抽行。

    只在正文块里抽：多行、每行够长、行宽够宽。图里的坐标轴标签和图例也会
    被抽成文字块，那些行框不适合当定位基准。按页均匀分布，避免全落在一页。
    """
    candidates: dict[int, list[dict]] = {}
    for block in blocks:
        if block["type"] not in ("text", "title"):
            continue
        lines = [
            line
            for line in block["lines"]
            if len(line["text"]) >= 25 and line["bbox"][2] - line["bbox"][0] >= 100
        ]
        if len(lines) < 2:
            continue
        candidates.setdefault(block["page"], []).append({**block, "lines": lines})

    pages = sorted(candidates)
    if not pages:
        return []

    picked: list[dict] = []
    # 先按页均匀铺一遍，再按需要回头多取
    step = max(1, len(pages) // want)
    for page in pages[::step]:
        if len(picked) >= want:
            break
        block = candidates[page][0]
        line = block["lines"][0]
        picked.append(
            {
                "page": page,
                "bbox": line["bbox"],
                "text": line["text"],
                "block_id": block["id"],
                "block_bbox": block["bbox"],
                "verified": False,
            }
        )

    # 页数不够就补，从每页第二块继续取
    idx = 1
    while len(picked) < want:
        added = False
        for page in pages:
            if len(picked) >= want:
                break
            blocks_here = candidates[page]
            if idx < len(blocks_here):
                block = blocks_here[idx]
                line = block["lines"][0]
                picked.append(
                    {
                        "page": page,
                        "bbox": line["bbox"],
                        "text": line["text"],
                        "block_id": block["id"],
                        "block_bbox": block["bbox"],
                        "verified": False,
                    }
                )
                added = True
        if not added:
            break
        idx += 1
    return picked


def _render_pages(paper: Paper, pages: list[int], dpi: int = 150) -> list[str]:
    """把要核对的页渲染成图，返回相对路径列表。"""
    pdf_path = CORPUS_DIR / paper.filename
    if not pdf_path.exists():
        return []
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out: list[str] = []
    with fitz.open(pdf_path) as doc:
        for page_no in sorted(set(pages)):
            if not 1 <= page_no <= doc.page_count:
                continue
            target = REVIEW_DIR / f"{paper.alias}-p{page_no}.png"
            if not target.exists():
                pix = doc[page_no - 1].get_pixmap(dpi=dpi)
                pix.save(target)
            out.append(str(target.relative_to(GOLD_DIR)))
    return out


def annotate(paper: Paper, samples: list[dict], dpi: int = 140) -> list[str]:
    """把抽样行框画到页面上，给人核对。

    看一张带框的图，比对着文字在页上找位置快得多；框不贴行就是框错了。
    """
    pdf_path = CORPUS_DIR / paper.filename
    if not pdf_path.exists() or not samples:
        return []
    out_dir = GOLD_DIR / "review" / "marked"
    out_dir.mkdir(parents=True, exist_ok=True)

    by_page: dict[int, list[tuple[int, dict]]] = {}
    for index, sample in enumerate(samples):
        by_page.setdefault(sample["page"], []).append((index, sample))

    out: list[str] = []
    with fitz.open(pdf_path) as doc:
        for page_no, items in sorted(by_page.items()):
            if not 1 <= page_no <= doc.page_count:
                continue
            page = doc[page_no - 1]
            for index, sample in items:
                rect = fitz.Rect(sample["bbox"])
                page.draw_rect(rect, color=(1, 0, 0), width=1.2)
                page.insert_text(
                    (rect.x0, max(rect.y0 - 2, 6)),
                    f"#{index}",
                    fontsize=7,
                    color=(1, 0, 0),
                )
            target = out_dir / f"{paper.alias}-p{page_no}.png"
            page.get_pixmap(dpi=dpi).save(target)
            out.append(str(target.relative_to(GOLD_DIR)))
    return out


def _collect_candidates(alias: str, kind: str, want: int) -> list[dict]:
    """从 MinerU 的产物里挑待核对的公式或表格，并给出 PyMuPDF 在同一位置的文本。

    候选来自 MinerU 只是因为它有 LaTeX 与 HTML，改起来比从零写省力，
    最终答案仍要人对着渲染图确认，所以不算用解析结果框标准。
    """
    mu_path = EVAL_DIR / "runs" / "mineru" / f"{alias}.json"
    pm_path = RUNS / f"{alias}.json"
    if not mu_path.exists() or not pm_path.exists():
        return []
    mu = read_run(mu_path)
    pm = read_run(pm_path)

    targets = [b for b in mu["blocks"] if b["type"] == kind]
    if not targets:
        return []
    step = max(1, len(targets) // want)
    picked = targets[::step][:want]

    out: list[dict] = []
    for block in picked:
        bx0, by0, bx1, by1 = block["bbox"]
        # 找 PyMuPDF 里与它重叠最多的块，给人一个对照
        best, best_area = None, 0.0
        for cand in pm["blocks"]:
            if cand["page"] != block["page"]:
                continue
            cx0, cy0, cx1, cy1 = cand["bbox"]
            w = max(0.0, min(bx1, cx1) - max(bx0, cx0))
            h = max(0.0, min(by1, cy1) - max(by0, cy0))
            if w * h > best_area:
                best, best_area = cand, w * h
        out.append(
            {
                "page": block["page"],
                "bbox": block["bbox"],
                "mineru": block["text"],
                "pymupdf": best["text"] if best else "",
                "verified": False,
                # 人工核对后填标准答案，LaTeX 或单元格二维数组
                "gold": "",
            }
        )
    return out


def build(paper: Paper) -> dict[str, str]:
    """做一篇的 gold 与清单，返回一句结果摘要。"""
    src = RUNS / f"{paper.alias}.json"
    if not src.exists():
        return {paper.alias: "跳过，没有 PyMuPDF 产物"}

    payload = read_run(src)
    # 底稿就是 PyMuPDF 那一路的产物，同源但独立标记，人核对时改它不动原产物
    payload["engine"] = "gold"
    payload["tier"] = "-"
    payload["notes"] = [
        "由 PyMuPDF 抽取整理成底稿，未经人工逐块核对。",
        "打分时两侧都会过同一套 clean，所以这里保留页眉页脚原貌。",
        f"待核对：行框 {LINES_PER_DOC} 条，公式与表格见 gold/formulas.json、gold/tables.json。",
    ]
    problems = validate(payload)
    if problems:
        return {paper.alias: f"gold 结构有问题：{problems[:3]}"}

    write_run(GOLD_DIR / f"{paper.alias}.json", payload)

    lines = _survey_lines(payload["blocks"], LINES_PER_DOC)
    # 重跑时继承已核对过的标记，不然每次重建都要重新看一遍图
    lines_path = GOLD_DIR / "lines" / f"{paper.alias}.json"
    if lines_path.exists():
        old = json.loads(lines_path.read_text(encoding="utf-8")).get("samples", [])
        verified = {
            (s["page"], tuple(round(v, 1) for v in s["bbox"]), s["text"])
            for s in old
            if s.get("verified")
        }
        for sample in lines:
            key = (sample["page"], tuple(round(v, 1) for v in sample["bbox"]), sample["text"])
            if key in verified:
                sample["verified"] = True
    write_run(
        lines_path,
        {"doc": paper.alias, "samples": lines},  # type: ignore[arg-type]
    )

    rendered = _render_pages(paper, [*(s["page"] for s in lines), 1, 2])
    return {
        paper.alias: f"{len(payload['blocks'])} 块，行样本 {len(lines)} 条，渲染 {len(rendered)} 页"
    }


def mark_verified(alias: str, indexes: list[int] | None = None) -> str:
    """把核对过的行样本标记为可信。

    缺省标记全部：看图逐条核过一遍后整篇置 true。给了 indexes 就只标那几条，
    适合发现个别框偏了、改完再单独放行。
    """
    path = GOLD_DIR / "lines" / f"{alias}.json"
    if not path.exists():
        return f"{alias}: 没有行样本文件"
    payload = json.loads(path.read_text(encoding="utf-8"))
    samples = payload.get("samples", [])
    if indexes is None:
        target = range(len(samples))
    else:
        target = [i for i in indexes if 0 <= i < len(samples)]
    for index in target:
        samples[index]["verified"] = True
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    done = sum(1 for s in samples if s.get("verified"))
    return f"{alias}: 已核对 {done}/{len(samples)} 条"


def main(argv: list[str] | None = None) -> int:
    """命令行入口：抽样页、渲染截图，写出待人工修订的 gold 初版。"""
    parser = argparse.ArgumentParser(description="生成标准答案初版")
    parser.add_argument("--alias", action="append", help="只做指定样本，可重复")
    parser.add_argument("--all", action="store_true", help="做全部八篇")
    parser.add_argument("--annotate", action="store_true", help="额外生成带行框标注的核对图")
    parser.add_argument("--verify", metavar="ALIAS", help="把某篇的行样本标记为已核对")
    parser.add_argument(
        "--indexes",
        metavar="N",
        help="配合 --verify，只标这几条，逗号分隔",
    )
    args = parser.parse_args(argv)

    if args.verify:
        picks = [int(x) for x in args.indexes.split(",")] if args.indexes else None
        print(mark_verified(args.verify, picks))
        return 0

    targets = [p for p in PAPERS if args.all or (args.alias and p.alias in args.alias)]
    if not targets:
        parser.error("给 --all 或至少一个 --alias")

    for paper in targets:
        for alias, msg in build(paper).items():
            print(f"{alias}: {msg}")
        if args.annotate:
            lines_path = GOLD_DIR / "lines" / f"{paper.alias}.json"
            if lines_path.exists():
                samples = json.loads(lines_path.read_text(encoding="utf-8")).get("samples", [])
                print(f"{paper.alias}: 标注图 {len(annotate(paper, samples))} 张")

    # 公式与表格的待核对清单单独存一份，篇目少，合起来好改。
    # 只从专测这两项的两篇里取，别撒到全部八篇，核对量要控得住。
    buckets = {"formulas": [], "tables": []}
    for item in _collect_candidates("02-formula", "formula", FORMULAS):
        buckets["formulas"].append({"doc": "02-formula", **item})
    for item in _collect_candidates("03-table", "table", TABLES):
        buckets["tables"].append({"doc": "03-table", **item})
    for name, items in buckets.items():
        path = GOLD_DIR / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"items": items}, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"gold/{name}.json：{len(items)} 条待核对")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
