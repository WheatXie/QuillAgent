"""用 pdfplumber 造表格的标准答案初版。

pdfplumber 只在这一步出现，不参与产品代码，也不参与打分。它的产出经人工逐格
核对后才算 gold。核对方式是人对着渲染出来的裁切图看，不是拿某一路解析结果去
套另一路。

选 text 策略的原因：这批论文表格是三线表，只有顶线、表头下横线和底线，没有
竖线。pdfplumber 默认的 lines 策略在全部十张表上检出 0 张，text 策略按字符的
横坐标聚出列边界，才抽得出来。

x_tolerance 设成 1.5 而不是默认的 3：默认值会把同一格里词与词之间的空格吞掉，
"Number of Rows" 变成 "NumberofRows"，与 MinerU 那边的 HTML 对不上。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import pdfplumber
import pymupdf

from papers import CORPUS_DIR, PAPERS

RUNS = Path(__file__).parent / "runs"
GOLD = Path(__file__).parent / "gold"
OUT = GOLD / "tables2.json"
IMG_DIR = GOLD / "review" / "tables"

# 这批表的内部结构：三线表，没有竖线
SETTINGS = {"vertical_strategy": "text", "horizontal_strategy": "text"}
X_TOL = 1.5
# 表格块取哪一个样本的产物。表格目前只测 03 这一篇
DOC = "03-table"
WANT = 10

# 人工修正。键是表格 id，值可以改表头行数、单独覆盖某个格子、整行覆盖。
# 放在代码里而不是只写在 JSON 里，是为了重跑脚本时这些判断不丢。
FIX: dict[str, dict] = {
    # 表头两行：第一行是主标题，第二行是续行（Datasets / Size / Features …）
    "03-table:t0": {"header_rows": 2},
    # 末列表头在原文里是斜体数学记号 P 带下标 i-z-，pdfplumber 抽出来是 P¿—z—，
    # 判分时按一个普通表头字对待，并记下原文是什么
    "03-table:t5": {
        "header_rows": 1,
        "cells": {(0, 4): "P"},
        "note": "末列表头原文是数学记号 P 带斜体下标，gold 简记为 P",
    },
    # 两张表上下堆叠，中间那行是跨六列居中的小标题，pdfplumber 按列边界把它切碎了
    "03-table:t6": {
        "header_rows": 1,
        "fold": False,
        "rows": {15: ["Sampled to 1,000 Rows", "", "", "", "", ""]},
        "note": "p10 是两张表叠加，第 15 行是跨列小标题；上表的 Original 小标题在 bbox 之外",
    },
}


def _clean(matrix: list[list[str | None]]) -> tuple[list[list[str]], list[str]]:
    """去掉 pdfplumber 抽出来的全空行与全空列。

    text 策略会把表头下横线与第一行数据之间的空隙也当成一行，抽出来是一整行
    空格。这类行不是原文内容，删掉，并在 notes 里记下来，免得以为丢了数据。
    """
    notes: list[str] = []
    rows = [[(c or "").strip() for c in row] for row in matrix]
    if not rows:
        return [], notes

    kept = [r for r in rows if any(c for c in r)]
    dropped = len(rows) - len(kept)
    if dropped:
        notes.append(f"删掉 {dropped} 个全空行")

    width = max((len(r) for r in kept), default=0)
    kept = [r + [""] * (width - len(r)) for r in kept]
    col_keep = [i for i in range(width) if any(r[i] for r in kept)]
    if len(col_keep) != width:
        notes.append(f"删掉 {width - len(col_keep)} 个全空列")
        kept = [[r[i] for i in col_keep] for r in kept]
    return kept, notes


def _fold_continuation(
    matrix: list[list[str]], header_rows: int
) -> tuple[list[list[str]], list[str]]:
    """把被拆成多行的单元格并回上一行。

    多行文字的单元格在 text 策略下会被切成一格一行，抽出来像多了一条数据。
    t7 那三列表最明显：Description 换行之后，Name 与 Source 都是空的，看上去
    就是独立的一行。判据用最后一列是否为空，因为数据行的最后一列（来源或数字）
    都有值，空着只可能是上一行的延续。
    """
    notes: list[str] = []
    out: list[list[str]] = []
    for i, row in enumerate(matrix):
        if i < header_rows or not any(c for c in row):
            out.append(row)
            continue
        is_cont = bool(out) and not row[-1]
        # 首列有值也可能只是折行的后半截（例如 "Anomaly" 接在上一行末尾），
        # 所以只看末列。数据行的末列是来源编号或数字，空着就说明是延续。
        if is_cont:
            prev = out[-1]
            for c in range(len(prev)):
                if c < len(row) and row[c]:
                    prev[c] = f"{prev[c]} {row[c]}".strip()
            notes.append(f"第 {i} 行并入上一行")
            continue
        out.append(row)
    return out, notes


def _apply_fix(entry: dict, repair: dict) -> None:
    """把人工判断应用到矩阵上。"""
    matrix = entry["matrix"]
    for (r, c), value in repair.get("cells", {}).items():
        if r < len(matrix) and c < len(matrix[r]):
            matrix[r][c] = value
    for r, row in repair.get("rows", {}).items():
        if r < len(matrix):
            matrix[r] = list(row)
    if repair.get("note"):
        entry["notes"].append(repair["note"])


def _render_bbox(page_no: int, bbox: list[float], out: Path, pad: float = 6.0) -> None:
    """把表格所在的页面区域渲染成 PNG，供人工核对。"""
    doc = pymupdf.open(CORPUS_DIR / next(p for p in PAPERS if p.alias == DOC).filename)
    page = doc[page_no - 1]
    rect = pymupdf.Rect(bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad)
    rect = rect & page.rect
    page.get_pixmap(clip=rect, dpi=160).save(out)
    doc.close()


def build(annotate: bool = True) -> dict:
    """从 MinerU 产物挑出表格，拼成待人工核对的 gold 结构。"""
    payload = json.loads((RUNS / "mineru" / f"{DOC}.json").read_text())
    blocks = [b for b in payload["blocks"] if b["type"] == "table"][:WANT]

    old: dict[str, dict] = {}
    if OUT.exists():
        for t in json.loads(OUT.read_text())["tables"]:
            old[f"{t['page']}|{[round(v, 1) for v in t['bbox']]}"] = t

    IMG_DIR.mkdir(parents=True, exist_ok=True)
    tables: list[dict] = []
    path = CORPUS_DIR / next(p for p in PAPERS if p.alias == DOC).filename

    with pdfplumber.open(path) as pdf:
        for i, blk in enumerate(blocks):
            page = pdf.pages[blk["page"] - 1]
            crop = page.crop(tuple(blk["bbox"]))
            found = crop.find_tables(SETTINGS)
            if not found:
                tables.append(
                    {
                        "id": f"{DOC}:t{i}",
                        "page": blk["page"],
                        "bbox": blk["bbox"],
                        "matrix": [],
                        "notes": ["pdfplumber 没检出表格"],
                        "verified": False,
                    }
                )
                continue
            matrix, notes = _clean(found[0].extract(x_tolerance=X_TOL))
            tid = f"{DOC}:t{i}"
            repair = FIX.get(tid, {})
            header_rows = int(repair.get("header_rows", 1))
            if repair.get("fold", True):
                matrix, fold_notes = _fold_continuation(matrix, header_rows)
                notes = notes + fold_notes
            entry = {
                "id": tid,
                "page": blk["page"],
                "bbox": blk["bbox"],
                "header_rows": header_rows,
                "matrix": matrix,
                "notes": notes,
                "verified": False,
            }
            _apply_fix(entry, repair)
            key = f"{entry['page']}|{[round(v, 1) for v in entry['bbox']]}"
            if key in old:
                # 矩阵每次由 pdfplumber 确定性重建，只继承人工核对过的标记，
                # 这样 FIX 不会被反复叠加
                entry["verified"] = old[key].get("verified", False)
            tables.append(entry)

    if annotate:
        for t in tables:
            if not t["matrix"]:
                continue
            # 同一页可能有两张表，文件名带上序号，避免互相覆盖
            _render_bbox(t["page"], t["bbox"], IMG_DIR / f"{t['id'].replace(':', '-')}.png")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    data = {"doc": DOC, "source": "pdfplumber 0.11.11 text 策略", "tables": tables}
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    return data


def main() -> None:
    """命令行入口：生成表格 gold 并落盘。"""
    data = build(annotate="--no-annotate" not in sys.argv)
    print(f"{OUT}  {len(data['tables'])} 张")
    for t in data["tables"]:
        rows = len(t["matrix"])
        cols = max((len(r) for r in t["matrix"]), default=0)
        flag = "已核" if t["verified"] else "待核"
        head = t["matrix"][0][:3] if t["matrix"] else []
        print(f"  {t['id']:<14} p{t['page']:<3} {rows}x{cols:<3} {flag}  {head}  {t['notes']}")


if __name__ == "__main__":
    main()
