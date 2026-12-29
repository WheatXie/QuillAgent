"""以投影顺序定位 RAG 数据。保留静态数值精度，区分派生值与缺少逐题数据的结果。"""

import math
import re
from decimal import Decimal
from typing import Any

from scripts.study_archive import Node

Row = dict[str, Any]
# 表顺序与单元格坐标均从零起，包含表头和行标题。
TABLES = (
    ("design", None, 2, 10),
    ("scores", None, 6, 10),
    ("transfer", "H", 6, 8),
    ("transfer", "H", 6, 9),
    ("transfer", "D", 6, 8),
    ("transfer", "D", 6, 9),
    ("crop", "H", 9, 7),
    ("crop", "D", 9, 7),
    ("crop", None, 3, 4),
    ("claims", None, 4, 6),
)


def _nodes(root: Node, tag: str) -> list[Node]:
    return [n for n in root.walk() if n.tag == tag]


def _cell(raw: str) -> str | None:
    return raw if re.fullmatch(r"[0-9]{1,8}(?:[./][0-9]{1,8})?", raw) else None


def _table(table: Node, shape: tuple) -> Row:
    anchor, panel, height, width = shape
    cells = [
        [_cell(n.plain()) for n in row.children if n.tag in {"th", "td"}]
        for row in _nodes(table, "tr")
    ]
    if len(cells) != height or any(len(row) != width for row in cells):
        raise ValueError("table shape")
    return {"anchor": anchor, "panel": panel, "cells": cells}


def _ratio(value: str) -> tuple[int, int]:
    a, b = map(int, value.split("/"))
    if b <= 0 or not 0 <= a <= b:
        raise ValueError("ratio")
    return a, b


def kappa(values: list[str]) -> str:
    """由二元判断的两个阳性边际与一致数复算 Cohen κ。"""
    (a, n), (b, m), (same, total) = map(_ratio, values)
    both_twice = a + b + same - n
    if (
        n != m
        or n != total
        or both_twice % 2
        or not 2 * max(0, a + b - n) <= both_twice <= 2 * min(a, b)
    ):
        raise ValueError("margins")
    expected = a * b + (n - a) * (n - b)
    if expected == n * n:
        raise ValueError("undefined")
    return f"{Decimal(same * n - expected) / Decimal(n * n - expected):.4f}"


def derive(tables: list[Row]) -> Row:
    """复算最优权重、末两行显示差、三组一致性。差值受表内舍入影响。"""
    design, scores = (t["cells"] for t in tables[:2])
    best = max(range(1, len(design[1])), key=lambda c: Decimal(design[1][c]))
    claims = tables[-1]["cells"][1:]
    agreement = [kappa(row[1:4]) for row in claims]
    if agreement != [row[4] for row in claims]:
        raise ValueError("agreement")
    return {
        "bestColumn": best,
        "weight": design[0][best],
        "score": design[1][best],
        "lastMinusPrevious": [
            str(Decimal(x) - Decimal(y))
            for x, y in zip(scores[-1][1:], scores[-2][1:], strict=True)
        ],
        "kappa": agreement,
    }


def _fractions(source: Node) -> list[tuple[int, int]]:
    # 前三根占比条共用计数总和。后四组图均带分子和分母。
    nodes = {n.seq: n for n in source.walk() if n.tag}
    counts = [int(re.findall(r"[0-9]+", nodes[i].plain())[0]) for i in (237, 238, 239)]
    ratios = [(v, sum(counts)) for v in counts]
    for n in _nodes(source, "b"):
        if re.fullmatch(r"[0-9]+\s*/\s*[0-9]+", n.plain()):
            ratios.append(_ratio(n.plain()))
    return ratios


def _meters(source: Node, article: Node) -> list[Row]:
    meters = _nodes(article, "meter")
    if len(meters) != 41:
        raise ValueError("meter count")
    result = []
    intervals = [n for n in _nodes(source, "span") if n.seq in (121, 127)]
    for meter, interval in zip(meters[:2], intervals, strict=True):
        low, high = re.findall(r"-?[0-9]+[.][0-9]+", interval.plain())
        result.append(
            {
                "width": float(meter.attrs["value"]),
                "left": float(meter.attrs["data-left"]),
                "kind": "interval-snapshot",
                "bounds": [low, high],
            }
        )
    for meter, (num, den) in zip(meters[2:], _fractions(source), strict=True):
        width = float(meter.attrs["value"])
        if not math.isclose(width, 100 * num / den, abs_tol=1e-10):
            raise ValueError("meter ratio")
        result.append({"width": width, "numerator": num, "denominator": den, "kind": "ratio"})
    return result


def _panels(article: Node, tables: list[Node], meters: list[Node]) -> list[Row]:
    result = []
    for node in article.walk():
        if "data-panel" in node.attrs:
            ids = {n.seq for n in node.walk()}
            result.append(
                {
                    "split": node.attrs["data-panel"],
                    "tables": [i for i, t in enumerate(tables) if t.seq in ids],
                    "meters": [i for i, m in enumerate(meters) if m.seq in ids],
                }
            )
    if [p["split"] for p in result] != ["H", "D", "H", "D"] or [p["tables"] for p in result] != [
        [2, 3],
        [4, 5],
        [6],
        [7],
    ]:
        raise ValueError("panels")
    return result


def _bind_meters(tables: list[Row], panels: list[Row], meters: list[Row]) -> None:
    # 两个比较对象按列交替。裁切图最后一对回指同一分组的检索结果。
    for panel in panels:
        t = panel["tables"][0]
        if t < 6:
            cells = [(t, r, c) for c in range(1, 5) for r in (3, 5)]
        else:
            cells = [(t, r, 2) for i in range(1, 5) for r in (i, i + 4)]
            cells.extend((2 if t == 6 else 4, r, 3) for r in (3, 5))
        for index, (table, row, col) in zip(panel["meters"], cells, strict=True):
            meter = meters[index]
            if tables[table]["cells"][row][col] != str(meter["numerator"]):
                raise ValueError("chart source")
            meter["cell"] = [table, row, col]


def rag(source: Node, article: Node) -> Row:
    """只提供模块锚点和数值，模块搜索应以已审投影的正文为准。"""
    modules = [n.attrs["id"] for n in _nodes(article, "details") if "data-module" in n.attrs]
    originals = _nodes(source, "table")
    projected = _nodes(article, "table")
    tables = [_table(t, shape) for t, shape in zip(originals, TABLES, strict=True)]
    if len(modules) != 16 or tables != [
        _table(t, shape) for t, shape in zip(projected, TABLES, strict=True)
    ]:
        raise ValueError("rag projection")
    panels = _panels(article, projected, _nodes(article, "meter"))
    meters = _meters(source, article)
    _bind_meters(tables, panels, meters)
    published = next(n for n in _nodes(source, "li") if n.seq == 55)
    derived = derive(tables)
    derived["publishedDelta"] = {
        "column": 7,
        "value": re.findall(r"0[.][0-9]+", published.plain())[-1],
    }
    return {
        "article": "legacy-rag",
        "default": "H",
        "modules": modules,
        "counter": "matches",
        "panels": panels,
        "tables": tables,
        "meters": meters,
        "derived": derived,
        "snapshotOnly": [
            "per-query-scores",
            "significance",
            "intervals",
            "non-numeric-cells-in-article",
        ],
    }
