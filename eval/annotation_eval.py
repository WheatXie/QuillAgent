"""标注定位小样本。只测给定原句能否落到正确字框，合成页不调模型。

backend/.venv/bin/python eval/annotation_eval.py
"""

import argparse
import json
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

import pymupdf

from papers import PAPERS, paper_path
from quill_agent.studio import paper, passages


@dataclass(frozen=True)
class Case:
    """gold 包含目标行与该行的目标子串。空元组表示应拒绝落笔。"""

    name: str
    lines: tuple[str, ...]
    query: str
    gold: tuple[tuple[int, str], ...] = ()
    first: int | None = None
    last: int | None = None
    layout: str = "single"


CASES = (
    Case("simple", ("Search finds 84% of passages.",), "84%", ((1, "84%"),)),
    Case(
        "cross-line",
        ("Search finds 84%", "of passages."),
        "84% of passages",
        ((1, "84%"), (2, "of passages")),
    ),
    Case("cjk", ("实验找回相关段落。",), "相关段落", ((1, "相关段落"),)),
    Case("cjk-lines", ("实验找回相关", "段落并标出证据"), "相关段落", ((1, "相关"), (2, "段落"))),
    Case("cjk-number", ("最高达到84%的准确率",), "84%", ((1, "84%"),)),
    Case("full-width", ("结果为８４％。",), "84%", ((1, "８４％"),)),
    Case("decimal", ("The total is 0.84%.",), "0.84%", ((1, "0.84%"),)),
    Case("grouped", ("N = 1,230 observations",), "1,230", ((1, "1,230"),)),
    Case("signed", ("Change: -18% vs 0%.",), "-18%", ((1, "-18%"),)),
    Case("spaces", ("A higher   recall rate",), "higher recall", ((1, "higher   recall"),)),
    Case("using-line", ("Recall 84%", "Data 84%"), "84%", ((2, "84%"),), first=2),
    Case("column", ("Rate 84%", "Cost 18%"), "18%", ((2, "18%"),), layout="columns"),
    Case("range", ("Title", "Next line"), "", ((1, "Title"), (2, "Next line")), 1, 2),
    Case("precise-number", ("Old 184%. New 84%.",), "84%", ((1, "84%"),)),
    Case("precise-word", ("subgroup: group",), "group", ((1, "group"),)),
    Case("absent", ("Recall 84%",), "99%"),
    Case("two-lines", ("Recall 84%", "Cost 84%"), "84%"),
    Case("same-line", ("Recall 84% and precision 84%",), "84%", first=1),
    Case("wrong-start", ("Title", "Recall 84%"), "84%", first=1),
    Case("wrong-end", ("Recall 84%", "Conclusion"), "84%", first=1, last=2),
    Case("inside-184", ("The value is 184%.",), "84%"),
    Case("decimal-tail", ("The ratio is 0.84%.",), "84%"),
    Case("decimal-head", ("The cost is 84.3%.",), "84"),
    Case("thousands", ("N = 1,230 observations.",), "230"),
    Case("dropped-minus", ("Change: -18% vs 0%.",), "18%"),
    Case("inside-word", ("We test again.",), "gain"),
    Case("unit-code", ("Model A84% for testing",), "84%"),
    Case("digits-apart", ("Sample 8 4% were retained.",), "84%"),
    Case("word-apart", ("A long term effect.",), "longterm"),
    Case("cross-column", ("We compare", "two policies"), "compare two", layout="columns"),
    Case("page-gap", ("Rate is", "84%"), "Rate is 84%", layout="gap"),
    Case("column-range", ("This column", "That column"), "", first=1, last=2, layout="columns"),
)
ROTATIONS = (0, 90, 180, 270)


def make_sample(path: Path) -> None:
    """独立生成真正的 PDF 字形数据。旋转只改元数据，原始坐标不应改变。"""
    with pymupdf.open() as pdf:
        for item in CASES:
            for rotation in ROTATIONS:
                page = pdf.new_page(width=600, height=800)
                for index, text in enumerate(item.lines):
                    x = 45 + index * 310 if item.layout == "columns" else 45
                    y = 85 + index * {"single": 21, "columns": 0, "gap": 570}[item.layout]
                    page.insert_text(
                        (x, y), text, fontname="helv" if text.isascii() else "china-s", fontsize=13
                    )
                page.set_rotation(rotation)
        pdf.save(path)


def assess(page: passages.Page, item: Case, rotation: int) -> tuple[str, dict[str, int]]:
    """坐标按独立标注的原始起止字复核。重复子串样例的目标都在最后一次出现。"""
    equal = tuple(line.text for line in page.lines) == item.lines
    if not equal or not page.lines:
        raise ValueError("invalid_source_lines")
    source = {"source_page": page.number, "rotation": rotation, "lines_equal": int(equal)}
    try:
        found = passages.locate(page, item.query, item.first, item.last)
    except passages.AmbiguousError:
        if item.gold:
            return "missed", {}
        return "rejected", source | {"ambiguous": 1, "has_regions": 0}
    if not item.gold:
        regions = bool(found.regions)
        if not regions:
            raise ValueError("invalid_locator_result")
        return "false_mark", source | {"ambiguous": 0, "has_regions": int(regions)}
    expected = []
    for number, words in item.gold:
        line = page.lines[number - 1]
        start = line.text.rindex(words)
        expected.append(passages.envelope(list(line.glyphs[start : start + len(words)])))
    mark = (
        "correct"
        if found.regions == expected and found.text == "\n".join(text for _, text in item.gold)
        else "wrong_location"
    )
    return mark, {}


def original_lines(
    samples: dict[str, dict[str, str]], fingerprints: dict[str, str]
) -> dict[str, Counter[str]]:
    """逐页抽首行、1/3、2/3 与末行。已知原句与行号，核对是否仍能定位到本行。"""
    results = {}
    for doc in PAPERS:
        counts: Counter[str] = Counter()
        data = paper_path(doc).read_bytes()
        fingerprints[doc.alias] = sha256(data).hexdigest()
        samples[doc.alias] = {}
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            for index in range(len(pdf)):
                raw = pdf[index]
                raw.set_rotation(0)
                w, h = raw.rect.width, raw.rect.height
                rows = passages._by_line(raw, w, h)
                page = passages.Page(index + 1, w, h, rows, ())
                counts["pages"] += 1
                candidates = [r for r in rows if len(r.text.strip()) >= 16]
                n = len(candidates)
                if not n:
                    continue
                counts["with_lines"] += 1
                for j in sorted({0, n // 3, 2 * n // 3, n - 1}):
                    row = candidates[j]
                    quote = row.text.strip()
                    offset = row.text.index(quote)
                    box = passages.envelope(list(row.glyphs[offset : offset + len(quote)]))
                    try:
                        hit = passages.locate(page, quote, row.number)
                    except passages.AmbiguousError:
                        mark = "missed"
                    else:
                        ok = hit.text == quote and hit.regions == [box]
                        mark = "exact" if ok else "wrong"
                    counts[mark] += 1
                    samples[doc.alias][f"{doc.alias}.p{index + 1}.l{row.number}"] = mark
        results[doc.alias] = counts
    return results


def main() -> None:
    """打印每道样例的判断与独立题目数。旋转复测不额外计题。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--papers", action="store_true", help="增加本地八篇公开论文的整行抽查")
    parser.add_argument("--check", action="store_true", help="遇到误标、漏标或旋转不一致返回非零")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "sample.pdf"
        make_sample(path)
        data = paper.Original(path, "")
        by_case = {}
        all_marks = {}
        observations: dict[str, list[dict[str, int]]] = {}
        # extract 会先归零旋转元数据，从同一文件独立读取实际方向。
        with pymupdf.open(path) as pdf:
            for index, item in enumerate(CASES):
                marks = []
                for turn in range(len(ROTATIONS)):
                    number = 1 + index * len(ROTATIONS) + turn
                    page = passages.extract(data, number)
                    result, observed = assess(page, item, pdf[number - 1].rotation)
                    if observed:
                        observations.setdefault(item.name, []).append(observed)
                    marks.append(result)
                all_marks[item.name] = marks
                by_case[item.name] = marks[0] if len(set(marks)) == 1 else "inconsistent"
    samples: dict[str, dict[str, str]] = {}
    fingerprints: dict[str, str] = {}
    real = original_lines(samples, fingerprints) if args.papers else {}
    totals = sum(real.values(), Counter())
    print(
        json.dumps(
            {
                "cases_sha256": sha256(
                    json.dumps([asdict(item) for item in CASES], sort_keys=True).encode()
                ).hexdigest(),
                "marks": all_marks,
                "observations": observations,
                "samples": samples,
                "fingerprints": fingerprints,
                "independent": len(CASES),
                "rotations": ROTATIONS,
                "total_pages": len(CASES) * len(ROTATIONS),
                "counts": Counter(by_case.values()),
                "cases": by_case,
                "papers": real,
                "paper_totals": totals,
            },
            indent=2,
        )
    )
    if args.check and (
        any(v not in {"correct", "rejected"} for v in by_case.values())
        or totals["wrong"]
        or totals["missed"]
        or (args.papers and not totals["exact"])
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
