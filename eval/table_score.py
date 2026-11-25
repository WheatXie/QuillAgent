"""按二维对齐给表格还原打分。

三方来源：
- gold：eval/gold/tables2.json，pdfplumber 初版经人工核对
- pymupdf：PyMuPDF 的 find_tables()
- mineru：MinerU 表格块的 HTML

比较口径按用户的要求定：表格用什么形式呈现不重要，把两侧都归一成带边框的
单元格网格之后，看内容对不对。所以不比 HTML 结构，只比格子里的字。

表头处理：原文里跨两行的表头（例如 "# Classification" 换行写 "Datasets"），
gold 保留两行原样，但比较前会按 header_rows 合并成一行。这样能接受两种做法，
一是忠实保留两行，二是像 MinerU 那样直接合成一格。

行数不一致时的对齐：用行文本做序列匹配，匹配上的行逐格比，替换区按顺序配对，
gold 有而预测没有的行算全错，预测多出来的行不计入分母。
"""

from __future__ import annotations

import difflib
import json
import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import pymupdf

from papers import CORPUS_DIR, PAPERS
from score import squash

GOLD = Path(__file__).parent / "gold" / "tables2.json"
RUNS = Path(__file__).parent / "runs"
REPORT = Path(__file__).parent / "report"
DOC = "03-table"
NUMERIC = set("0123456789.-%")


# ---------- 三种来源都转成 list[list[str]] ----------


class _HTMLTable(HTMLParser):
    """只认 tr / td / th，顺带展开 rowspan 与 colspan。"""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self.spans: list[dict[int, tuple[int, int]]] = []
        self._row: list[str] | None = None
        self._span: dict[int, tuple[int, int]] = {}
        self._cell: list[str] | None = None
        self._is_header = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "tr":
            self._row, self._span = [], {}
        elif tag in ("td", "th") and self._row is not None:
            self._cell, self._is_header = [], tag == "th"
            rs = int(a.get("rowspan") or 1)
            cs = int(a.get("colspan") or 1)
            if rs > 1 or cs > 1:
                self._span[len(self._row)] = (rs, cs)
        elif tag == "table" and self.rows:
            pass

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self.spans.append(self._span)
            self._row = None

    def matrix(self) -> list[list[str]]:
        """把 rowspan / colspan 展开成等宽网格。"""
        grid: list[list[str]] = []
        carry: dict[tuple[int, int], str] = {}
        widths: list[int] = []
        for r, row in enumerate(self.rows):
            out: list[str] = []
            spans = self.spans[r]
            for c, cell in enumerate(row):
                rs, cs = spans.get(c, (1, 1))
                for dc in range(cs):
                    out.append(cell if dc == 0 else "")
                for dr in range(1, rs):
                    carry[(r + dr, len(out) - 1)] = cell
            widths.append(len(out))
            grid.append(out)
        width = max(widths, default=0)
        for r, row in enumerate(grid):
            for c in range(width):
                if (r, c) in carry and c >= len(row):
                    row.append(carry[(r, c)])
            grid[r] = row + [""] * (width - len(row))
        return grid


def from_mineru(html: str) -> list[list[str]]:
    """把 MinerU 给的 HTML 表格摊成二维文本矩阵，跨行跨列按位置填。"""
    p = _HTMLTable()
    p.feed(html)
    return p.matrix()


def from_pymupdf(doc: pymupdf.Document, page_no: int, bbox: list[float]) -> list[list[str]]:
    """取 find_tables 切出的网格，单元格文本自己按词拼。

    不直接用 table.extract()：它按字符块的默认顺序拼字，小数点这类单独定位的
    字符会跑到行尾，"673.75" 抽出来是 "67375\\n."，负号也会挪位。改成按 y 再
    按 x 排词，词之间补一个空格，得到的才是人看到的顺序。
    """
    page = doc[page_no - 1]
    target = pymupdf.Rect(*bbox)
    found = page.find_tables(clip=target)
    if not found or not found.tables:
        return []
    # 同一页可能有多张表，取与目标框重叠最多的那张，不取面积最大的
    table = max(found.tables, key=lambda t: (pymupdf.Rect(t.bbox) & target).get_area())
    # get_text("words") 的元素顺序是 x0,y0,x1,y1,词,块号,行号，这里只留能参与比较的部分
    words = [
        (float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4]))
        for w in page.get_text("words")
    ]

    def cell_text(rect: tuple[float, float, float, float] | None) -> str:
        if rect is None:
            return ""
        x0, y0, x1, y1 = rect
        picked = [
            w
            for w in words
            if w[0] >= x0 - 1.5 and w[2] <= x1 + 1.5 and w[1] >= y0 - 1.5 and w[3] <= y1 + 1.5
        ]
        picked.sort(key=lambda w: (round(w[1], 1), w[0]))
        return " ".join(w[4] for w in picked).strip()

    return [[cell_text(c) for c in row.cells] for row in table.rows]


# ---------- 归一与比较 ----------


def normalize(matrix: list[list[str]], header_rows: int) -> list[list[str]]:
    """把多行表头合并成一行，其余行原样保留。"""
    if not matrix or header_rows <= 1:
        return matrix
    head = matrix[:header_rows]
    width = max(len(r) for r in matrix)
    merged: list[str] = []
    for c in range(width):
        parts = [r[c] for r in head if c < len(r) and r[c]]
        merged.append(" ".join(parts))
    return [merged, *matrix[header_rows:]]


def _row_key(row: list[str]) -> str:
    return squash(" ".join(row))


def _trim_empty(matrix: list[list[str]]) -> list[list[str]]:
    """去掉全空的行与列。

    预测侧常多出整列空白（t7 上 find_tables 多认了一个空列），按列索引比会让
    后面每一格都错位。空列里没有内容，去掉不算替它掩盖错误。
    """
    if not matrix:
        return matrix
    rows = [list(r) for r in matrix if any(c for c in r)]
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    keep = [c for c in range(width) if any(r[c] for r in rows)]
    return [[r[c] for c in keep] for r in rows]


def _fold(matrix: list[list[str]], header_rows: int) -> list[list[str]]:
    """把被拆成多行的单元格并回上一行，规则与造 gold 时一致。

    t7 这类描述列多行的表，两种解析都会把一格拆成几行。要测的是最终单元格
    对不对，不是谁的后处理更少，所以两侧用同一条合并规则。
    """
    out: list[list[str]] = []
    for i, row in enumerate(matrix):
        if i < header_rows or not any(c for c in row):
            out.append(row)
            continue
        if out and not row[-1]:
            prev = out[-1]
            for c in range(len(prev)):
                if c < len(row) and row[c]:
                    prev[c] = f"{prev[c]} {row[c]}".strip()
            continue
        out.append(row)
    return out


def tidy(matrix: list[list[str]], header_rows: int) -> list[list[str]]:
    """对齐行列、合并表头，让两边的表格能逐格比较。"""
    return _fold(_trim_empty(matrix), header_rows)


def align_cols(gold: list[list[str]], pred: list[list[str]]) -> list[list[str]]:
    """把预测的列映射到 gold 的列上。

    切分方式不同会出现列数不一致，t7 上 find_tables 把三列表切成四列，多出
    一整列空白，按索引硬比会让后面每一格都错位。这里按整列文字算相似度做贪心
    匹配，列顺序不同也能对上；没被选中的预测列直接丢掉，它本来就不对应任何
    真实列。
    """
    if not gold or not pred:
        return pred
    gw = max(len(r) for r in gold)
    pw = max((len(r) for r in pred), default=0)
    gold_cols = [" ".join(r[c] for r in gold if c < len(r)) for c in range(gw)]
    pred_cols = [" ".join(r[c] for r in pred if c < len(r)) for c in range(pw)]

    used: set[int] = set()
    mapping: list[int | None] = []
    for g in gold_cols:
        best: int | None = None
        best_score = -1.0
        for j, p in enumerate(pred_cols):
            if j in used:
                continue
            score = difflib.SequenceMatcher(None, squash(g), squash(p)).ratio()
            if score > best_score:
                best, best_score = j, score
        if best is not None:
            used.add(best)
        mapping.append(best)
    return [[r[j] if j is not None and j < len(r) else "" for j in mapping] for r in pred]


def _cell_score(a: str, b: str) -> float:
    sa, sb = squash(a), squash(b)
    if sa == sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    return difflib.SequenceMatcher(None, sa, sb).ratio()


def _looks_numeric(cell: str) -> bool:
    t = squash(cell)
    return bool(t) and all(ch in NUMERIC for ch in t)


def compare(gold: list[list[str]], pred: list[list[str]]) -> dict:
    """按行序列对齐后逐格比。"""
    width = max((len(r) for r in gold), default=0)
    gold_rows = [r + [""] * (width - len(r)) for r in gold]
    pred_rows = [r + [""] * (width - len(r)) for r in (pred or [])]

    exact = total = 0
    sim_sum = 0.0
    num_exact = num_total = 0
    misses: list[dict] = []

    sm = difflib.SequenceMatcher(
        None, [_row_key(r) for r in gold_rows], [_row_key(r) for r in pred_rows]
    )
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "insert":
            continue
        if tag == "delete":
            pairs = [(i, None) for i in range(i1, i2)]
        elif tag == "equal":
            pairs = [(i1 + k, j1 + k) for k in range(i2 - i1)]
        else:
            n = min(i2 - i1, j2 - j1)
            pairs = [(i1 + k, j1 + k) for k in range(n)]
            pairs += [(i1 + k, None) for k in range(n, i2 - i1)]

        for gi, pj in pairs:
            grow = gold_rows[gi]
            prow = pred_rows[pj] if pj is not None else None
            for c in range(width):
                g = grow[c]
                if not g:
                    continue
                p = prow[c] if prow is not None and c < len(prow) else ""
                s = _cell_score(g, p)
                total += 1
                sim_sum += s
                if s == 1.0:
                    exact += 1
                else:
                    misses.append({"row": gi, "col": c, "gold": g[:60], "pred": p[:60]})
                if _looks_numeric(g):
                    num_total += 1
                    if s == 1.0:
                        num_exact += 1

    return {
        "cells": total,
        "exact_rate": round(exact / total, 4) if total else None,
        "cell_sim": round(sim_sum / total, 4) if total else None,
        "numeric_exact": round(num_exact / num_total, 4) if num_total else None,
        "numeric_cells": num_total,
        "misses": misses[:12],
    }


def main() -> None:
    """命令行入口：把预测表格与 gold 逐格比对，打印命中率。"""
    gold_data = json.loads(GOLD.read_text())
    tables = [t for t in gold_data["tables"] if t["matrix"]]
    mineru = json.loads((RUNS / "mineru" / f"{DOC}.json").read_text())
    mu_tables = [b for b in mineru["blocks"] if b["type"] == "table"]

    path = CORPUS_DIR / next(p for p in PAPERS if p.alias == DOC).filename
    doc = pymupdf.open(path)

    rows: list[dict] = []
    for i, t in enumerate(tables):
        hr = t.get("header_rows", 1)
        gold = normalize(t["matrix"], hr)
        pred_pm = tidy(normalize(from_pymupdf(doc, t["page"], t["bbox"]), hr), hr)
        # MinerU 自己就把跨行表头合成一格了，所以它侧不再合并。若跟着 gold 的
        # header_rows 去并，会把第一行数据也并进表头。
        pred_mu = tidy(from_mineru(mu_tables[i]["text"]), 1) if i < len(mu_tables) else []
        pred_pm = align_cols(gold, pred_pm)
        pred_mu = align_cols(gold, pred_mu)
        rows.append(
            {
                "id": t["id"],
                "page": t["page"],
                "shape": [len(gold), max(len(r) for r in gold)],
                "pymupdf": compare(gold, pred_pm),
                "mineru": compare(gold, pred_mu),
            }
        )
    doc.close()

    def agg(engine: str, key: str) -> float | None:
        vals = [r[engine][key] for r in rows if r[engine][key] is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    summary = {
        "doc": DOC,
        "tables": len(rows),
        "pymupdf": {k: agg("pymupdf", k) for k in ("exact_rate", "cell_sim", "numeric_exact")},
        "mineru": {k: agg("mineru", k) for k in ("exact_rate", "cell_sim", "numeric_exact")},
        "detail": rows,
    }
    REPORT.mkdir(exist_ok=True)
    (REPORT / "table-score.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))

    print(f"表格 {len(rows)} 张，二维对齐，逐格比")
    print(
        f"{'表':<14}{'形状':<9}{'PyMuPDF 全对':<14}{'MinerU 全对':<12}{'PyMuPDF 数字':<13}{'MinerU 数字'}"
    )
    for r in rows:
        pm, mu = r["pymupdf"], r["mineru"]
        shape = f"{r['shape'][0]}x{r['shape'][1]}"
        print(
            f"{r['id']:<14}{shape:<9}{pm['exact_rate']!s:<14}{mu['exact_rate']!s:<12}"
            f"{pm['numeric_exact']!s:<13}{mu['numeric_exact']}"
        )
    print()
    for eng in ("pymupdf", "mineru"):
        s = summary[eng]
        print(
            f"{eng:<10} 全对率 {s['exact_rate']}  字符相似 {s['cell_sim']}  数字全对 {s['numeric_exact']}"
        )
    print()
    print("MinerU 出错样本：")
    for m in next((r["mineru"]["misses"] for r in rows if r["mineru"]["misses"]), []):
        print(f"  r{m['row']}c{m['col']} gold={m['gold']!r} pred={m['pred']!r}")


if __name__ == "__main__":
    main()
