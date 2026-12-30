"""八个指标的打分脚本。

指标定义见 docs/decisions.md 第一节。这里只落算法，不改口径。
没有标准答案的指标返回 None 并在报告里写清缺什么，不拿预测自己比自己凑数。

用法：
    python eval/score.py --all               # 两路都算，打对照表
    python eval/score.py --engine mineru
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from itertools import count
from pathlib import Path
from typing import Any, Never

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR.parent))

from eval.papers import PAPERS  # noqa: E402
from eval.schema import Block, RunPayload, read_json, read_run  # noqa: E402

GOLD_DIR = EVAL_DIR / "gold"
RUNS_DIR = EVAL_DIR / "runs"
REPORT_DIR = EVAL_DIR / "report"
KATEX_SCRIPT = EVAL_DIR / "katex_check.cjs"
ENGINES = ("pymupdf", "mineru", "hybrid")

# 页眉页脚落在上下各 8% 的带状区里
EDGE_BAND = 0.08
# 同一串文字至少在这么多页重复，才算页眉页脚
SKIP_IN_TEXT = {"formula", "table"}
FURNITURE_MIN_PAGES = 3
FURNITURE_RATIO = 0.5
# 页码：纯阿拉伯数字或罗马数字，允许两侧有短线
_PAGE_NO = re.compile(r"^[\s\-–—]*(\d{1,4}|[ivxlcdm]{1,8})[\s\-–—]*$", re.IGNORECASE)
# 断行连字符：word-\nword 合成一个词
_HYPHEN_BREAK = re.compile(r"(\w)-\s*\n\s*(\w)")
_WS = re.compile(r"\s+")


def norm_space(text: str) -> str:
    """压空白、去断行连字符。不做大小写与标点处理，那些会掩盖解析错误。"""
    t = _HYPHEN_BREAK.sub(r"\1\2", text or "")
    return _WS.sub(" ", t).strip()


def squash(text: str) -> str:
    """去掉全部空白。

    两路解析对同一段话的断行与空格位置不一样：MinerU 会把引用编号单独
    断成一行，PyMuPDF 把整行连在一起。用原文直接 find 会大量落空，
    去掉空白后比的是同一串字符，跨引擎才可比。
    """
    return _WS.sub("", text or "")


def squash_index(text: str) -> tuple[str, list[int]]:
    """去空白，并记下每个字符在原文里的下标，用来从匹配位置找回原文窗口。"""
    chars: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        if ch.isspace():
            continue
        chars.append(ch)
        index.append(i)
    return "".join(chars), index


def page_texts(payload: RunPayload) -> tuple[dict[int, str], list[str]]:
    """把块按页拼成文本，顺手去掉页眉、页脚、页码。

    返回每页正文与一份被去掉的条目清单。两侧跑同一套清洗，
    所以 gold 里留着页眉页脚不影响公平。

    公式块与表格块不进正文串：一边给 LaTeX、一边给 HTML、一边给原字符，
    拼进同一串比下去只是比谁的表示形式更接近原文，不是比谁读得准。
    这两类块的结构质量由 FS 与 TF1 单独衡量。
    """
    sizes = {int(k): v for k, v in payload["page_sizes"].items()}
    page_count = payload["page_count"]
    threshold = max(FURNITURE_MIN_PAGES, page_count * FURNITURE_RATIO)

    edge = Counter()
    for block in payload["blocks"]:
        size = sizes.get(block["page"])
        if not size:
            continue
        _, y0, _, y1 = block["bbox"]
        height = size[1] or 1.0
        if y1 < height * EDGE_BAND or y0 > height * (1 - EDGE_BAND):
            key = norm_space(block["text"])
            if key:
                edge[key] += 1
    furniture = {text for text, count in edge.items() if count >= threshold}

    dropped: list[str] = []
    pages: dict[int, list[str]] = {}
    for block in payload["blocks"]:
        if block["type"] in SKIP_IN_TEXT:
            continue
        text = norm_space(block["text"])
        if not text:
            continue
        size = sizes.get(block["page"])
        at_edge = False
        if size:
            _, y0, _, y1 = block["bbox"]
            height = size[1] or 1.0
            at_edge = y1 < height * EDGE_BAND or y0 > height * (1 - EDGE_BAND)
        if at_edge and (text in furniture or _PAGE_NO.match(text)):
            dropped.append(text[:40])
            continue
        pages.setdefault(block["page"], []).append(text)

    return {page: " ".join(parts) for page, parts in pages.items()}, dropped


def _grams(text: str, n: int = 3) -> Counter:
    return Counter(text[i : i + n] for i in range(max(0, len(text) - n + 1)))


def gram_dice(a: str, b: str, n: int = 3) -> float:
    """字符 n-gram 的 Dice 系数。

    比编辑距离快得多，且对块切分方式不敏感，适合量"整篇是不是同一段文字"。
    真正的编辑距离留给 CA，用句子级逐字比对。
    """
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    ga, gb = _grams(a, n), _grams(b, n)
    inter = sum(min(count, gb.get(key, 0)) for key, count in ga.items())
    total = sum(ga.values()) + sum(gb.values())
    return 2 * inter / total if total else 0.0


def text_metrics(gold_pages: dict[int, str], pred_pages: dict[int, str]) -> dict[str, float]:
    """TR 全文一致率，按页加权。"""
    num = 0.0
    den = 0.0
    for page, gold in gold_pages.items():
        if not gold:
            continue
        num += gram_dice(gold, pred_pages.get(page, "")) * len(gold)
        den += len(gold)
    return {"TR": num / den if den else 0.0}


def _sentences(text: str, lo: int = 40, hi: int = 200) -> list[str]:
    parts = re.split(r"(?<=[。！？.!?])\s+", text)
    return [p.strip() for p in parts if lo <= len(p.strip()) <= hi]


def char_accuracy(
    gold_pages: dict[int, str], pred_pages: dict[int, str], want: int = 60
) -> dict[str, Any]:
    """CA 字符准确率。

    抽句子，每句先在预测页里按前 20 字定位，再在定位处取 1.5 倍长度的窗口
    做逐字比对。窗口法把比对控制在短字符串上，速度快，也不会因为整页错位
    就把一句正确的话判成零分。
    """
    candidates: list[tuple[int, str]] = []
    for page, text in gold_pages.items():
        for sent in _sentences(text):
            candidates.append((page, sent))
    if not candidates:
        return {"CA": None, "CA_note": "标准答案里没有可比的句子"}

    step = max(1, len(candidates) // want)
    picked = candidates[::step][:want]

    scores: list[float] = []
    missing = 0
    cache: dict[int, tuple[str, list[int]]] = {}
    for page, sent in picked:
        pred = pred_pages.get(page, "")
        anchor = squash(sent)[:20]
        if not anchor:
            continue
        if page not in cache:
            cache[page] = squash_index(pred)
        flat, index = cache[page]
        pos = flat.find(anchor)
        if pos < 0:
            missing += 1
            scores.append(0.0)
            continue
        start = index[pos]
        window = pred[start : start + int(len(sent) * 1.5) + 20]
        sm = SequenceMatcher(None, sent, window, autojunk=False)
        matched = sum(block.size for block in sm.get_matching_blocks())
        scores.append(min(1.0, matched / len(sent)))
    note = f"{len(scores)} 句，其中 {missing} 句在预测里没找到锚点"
    return {"CA": sum(scores) / len(scores) if scores else None, "CA_note": note}


def _bbox_of(item: Mapping[str, Any]) -> list[float] | None:
    """取 gold 条目里的框，形状不对就当没有，别让一张脏数据毁掉整篇打分。"""
    box = item.get("bbox")
    if isinstance(box, list) and len(box) == 4:
        return [float(v) for v in box]
    return None


def _pick(blocks: list[Block], target: list[float]) -> tuple[Block | None, float]:
    """挑与目标框 IoU 最高的块，返回块和那个 IoU。"""
    best: Block | None = None
    best_iou = 0.0
    for block in blocks:
        overlap = _iou(block["bbox"], target)
        if overlap > best_iou:
            best, best_iou = block, overlap
    return best, best_iou


def _figure_covered(blocks: list[Block]) -> set[str]:
    """找出落在图片区域里的文字块。

    PyMuPDF 会把图例、坐标轴刻度一起抽成文字块，同一张图的图例在别处还有副本，
    拿它们算阅读顺序只会把定位搅乱。按块面积被图片覆盖过半来判。
    """
    figures: dict[int, list[list[float]]] = {}
    for block in blocks:
        if block["type"] == "figure":
            figures.setdefault(block["page"], []).append(block["bbox"])
    covered: set[str] = set()
    for block in blocks:
        if block["type"] != "text":
            continue
        x0, y0, x1, y1 = block["bbox"]
        area = max(0.0, x1 - x0) * max(0.0, y1 - y0)
        if area <= 0:
            continue
        for fx0, fy0, fx1, fy1 in figures.get(block["page"], ()):
            w = max(0.0, min(x1, fx1) - max(x0, fx0))
            h = max(0.0, min(y1, fy1) - max(y0, fy0))
            if w * h / area > 0.6:
                covered.add(block["id"])
                break
    return covered


def reading_order(gold: RunPayload, pred: RunPayload, min_len: int = 30) -> dict[str, Any]:
    """RO 阅读顺序。

    取标准答案里相邻两块，看它们在预测里是否还前后一致。定位限定在同页，
    按块下标比，不用全文首次出现的位置：页眉里的"参考文献"和正文里的
    "参考文献"都是这个词，全文查会串到别处去。图内文字两侧都不参与。
    """
    gold_covered = _figure_covered(gold["blocks"])
    pred_covered = _figure_covered(pred["blocks"])
    gold_blocks = [
        b
        for b in gold["blocks"]
        if len(norm_space(b["text"])) >= min_len and b["id"] not in gold_covered
    ]
    # 按字符位置比，不按块下标比。MinerU 一块就是整段，gold 一块是一行，
    # 块与块对不上号，只有文本流里的先后是可比的。
    pred_text = "".join(squash(b["text"]) for b in pred["blocks"] if b["id"] not in pred_covered)

    positions: dict[int, float] = {}
    for i, block in enumerate(gold_blocks):
        key = squash(block["text"])[:30]
        if len(key) < 12:
            continue
        # 只在整篇里唯一出现的串才拿来定位，重复的串定不准，宁可丢掉
        if pred_text.count(key) != 1:
            continue
        positions[i] = pred_text.find(key)

    pairs = 0
    inversions = 0
    for i in range(len(gold_blocks) - 1):
        if i in positions and i + 1 in positions:
            pairs += 1
            if positions[i] > positions[i + 1]:
                inversions += 1
    if not pairs:
        return {"RO": None, "RO_note": "没有可对的相邻块"}
    return {
        "RO": 1 - inversions / pairs,
        "RO_note": f"{pairs} 对相邻块，逆序 {inversions} 对",
    }


def _iou(a: list[float], b: list[float]) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    w = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    h = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = w * h
    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _area(box: list[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _cover(box: list[float], target: list[float]) -> float:
    """目标框有多少面积落在预测框里。块级框包住整段时这个值接近 1。"""
    w = max(0.0, min(box[2], target[2]) - max(box[0], target[0]))
    h = max(0.0, min(box[3], target[3]) - max(box[1], target[1]))
    area = _area(target)
    return (w * h) / area if area > 0 else 0.0


def _locate(pred_blocks: Sequence[Block], page: int, text: str) -> tuple[list[float], str] | None:
    """在预测的同页里找与目标文字对应的框。

    先找完全同文的行框，找不到退回块框。两种粒度要分开记：有的引擎
    （MinerU）不吐行框，拿块框去比 IoU 必然偏低，那是粒度差异不是坐标错。
    """
    key = squash(text)
    if not key:
        return None
    for block in pred_blocks:
        if block["page"] != page:
            continue
        if key not in squash(block["text"]):
            continue
        for line in block["lines"]:
            if squash(line["text"]) == key:
                return line["bbox"], "line"
        return block["bbox"], "block"
    return None


def line_fit(gold_lines: Mapping[str, Any], pred: RunPayload) -> dict[str, Any]:
    """HL 行定位贴合。

    只认人工核对过的样本。gold/lines 里 verified 全为 false 时不计算，
    免得拿"从 PyMuPDF 抽出来的框"去评 PyMuPDF 自己。

    主值是 IoU 中位数；另记覆盖率、面积比与行级命中比例，用来分清
    「框错了」和「框对但太粗」。
    """
    samples = [s for s in gold_lines.get("samples", []) if s.get("verified")]
    if not samples:
        total = len(gold_lines.get("samples", []))
        return {"HL": None, "HL_note": f"{total} 条样本还没有人工核对，跳过"}
    ious: list[float] = []
    covers: list[float] = []
    ratios: list[float] = []
    edge_err: list[float] = []
    levels: list[str] = []
    for sample in samples:
        found = _locate(pred["blocks"], sample["page"], sample["text"])
        if found is None:
            levels.append("miss")
            ious.append(0.0)
            continue
        box, level = found
        levels.append(level)
        ious.append(_iou(box, sample["bbox"]))
        covers.append(_cover(box, sample["bbox"]))
        area = _area(sample["bbox"])
        ratios.append(_area(box) / area if area else 0.0)
        edge_err.append(abs(box[0] - sample["bbox"][0]))
        edge_err.append(abs(box[2] - sample["bbox"][2]))
    ious.sort()
    # 主值把未命中的按 0 计入，衡量的是「能不能落到这一行」；
    # 覆盖与面积比只看命中的那些，衡量的是「落上去有多准」。
    median = ious[len(ious) // 2] if ious else 0.0
    hit_rate = len(covers) / len(samples)
    cover_median = sorted(covers)[len(covers) // 2] if covers else 0.0
    ratio_median = sorted(ratios)[len(ratios) // 2] if ratios else 0.0
    line_share = levels.count("line") / len(levels)
    return {
        "HL": median,
        "HL_hit_rate": hit_rate,
        "HL_cover": cover_median,
        "HL_ratio": ratio_median,
        "HL_line_share": line_share,
        "HL_note": f"{len(samples)} 条已核对，命中 {hit_rate:.0%}，IoU 中位 "
        f"{median:.3f}，命中后覆盖 {cover_median:.2f}、面积比 {ratio_median:.1f}，"
        f"行级框占 {line_share:.0%}，左右边界误差中位 "
        f"{sorted(edge_err)[len(edge_err) // 2]:.1f}pt"
        if edge_err
        else f"{len(samples)} 条已核对，全部没找到对应框",
    }


def norm_tex(source: str) -> str:
    """把 LaTeX 收成可比形式。

    两个解析器写同一件事的方式差很多：MinerU 会输出
    `\\operatorname { l o g }` 与多层 `{ \\mathbf { \\theta } }`，
    人工写的 gold 是 `\\log`、`\\mathbf{\\theta}`。这些差异渲染出来是同一个东西，
    逐字比会把语义正确的公式判低，所以先去壳再比。
    """
    text = source or ""
    # 编号是版面元素，不属于公式本身
    text = re.sub(r"\\tag\s*\{[^{}]*\}", "", text)
    text = re.sub(r"\\(left|right)\s*", "", text)
    text = re.sub(r"\\(boldsymbol|pmb|bm)(?![a-zA-Z])", r"\\mathbf", text)

    def _operatorname(match: re.Match[str]) -> str:
        name = re.sub(r"\s+", "", match.group(1))
        # 单个字母拼起来的写法是识别产物，还原成标准命令
        return f"\\{name}" if name.isalpha() else f"\\operatorname{{{name}}}"

    text = re.sub(r"\\operatorname\s*\{([^{}]*)\}", _operatorname, text)
    text = re.sub(r"\\(begin|end)\s*\{[^{}]*\}", "", text)
    text = re.sub(r"\s+", "", text)
    return text.replace("{", "").replace("}", "")


def tex_tokens(text: str) -> list[str]:
    """切成命令与单字符。`\\mathbf` 这种整体算一个 token。"""
    return re.findall(r"\\[a-zA-Z]+|.", text)


def tex_lcs(a: list[str], b: list[str]) -> int:
    """最长公共子序列长度。公式的符号顺序有意义，重复符号少，LCS 比 3-gram 合适。"""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[-1]))
        prev = cur
    return prev[-1]


def tex_similarity(gold: str, pred: str) -> float:
    """归一化后的 token 级 F1。"""
    a = tex_tokens(norm_tex(gold))
    b = tex_tokens(norm_tex(pred))
    if not a or not b:
        return 0.0
    common = tex_lcs(a, b)
    return 2 * common / (len(a) + len(b))


_VERDICTS = ("ok", "errored", "unsupported")


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate_field")
    return fields


def _decode_batch(raw: str, size: int) -> tuple[str, list[str]]:
    """逐行校验匿名序号、封闭字段和枚举值。一条不全，整批缺测。"""
    if not raw.strip():
        return "empty_response", []
    payload = json.loads(raw, object_pairs_hook=_unique_fields)
    rows = (
        payload["results"] if isinstance(payload, dict) and payload.keys() == {"results"} else None
    )
    if not isinstance(rows, list):
        return "invalid_response", []
    if len(rows) != size:
        return "incomplete", []
    statuses = []
    for i, row in enumerate(rows, 1):
        if (
            not isinstance(row, dict)
            or row.keys() != {"id", "status"}
            or row["id"] != f"F{i}"
            or row["status"] not in _VERDICTS
        ):
            return "invalid_response", []
        statuses.append(row["status"])
    return "scored", statuses


def _katex(formulas: list[str]) -> tuple[str, list[str]]:
    if not formulas:
        return "no_output", []
    try:
        if not KATEX_SCRIPT.is_file():
            raise FileNotFoundError
        result = subprocess.run(
            ["node", KATEX_SCRIPT.name],
            cwd=KATEX_SCRIPT.parent,
            input=json.dumps({"formulas": formulas}),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            timeout=180,
            check=False,
        )
        if result.returncode:
            return ("unavailable" if result.returncode == 3 else "runner_error"), []
        return _decode_batch(result.stdout, len(formulas))
    except subprocess.TimeoutExpired:
        status = "timeout"
    except OSError:
        status = "unavailable"
    except (ValueError, RecursionError):
        status = "invalid_response"
    except Exception:  # noqa: BLE001 子进程异常可能携带输入、参数和本机路径
        status = "runner_error"
    return status, []


def formula_metrics(pred: RunPayload, gold_items: list[dict[str, Any]]) -> dict[str, Any]:
    """LC 按完整编译批次计分，FS 独立按人工标注计分。准入只表示证据完整。"""
    blocks = [b for b in pred["blocks"] if b["type"] == "formula" and b["text"].strip()]
    status, verdicts = _katex([b["text"] for b in blocks])
    counts = {kind: verdicts.count(kind) for kind in _VERDICTS} if verdicts else None
    ready = [i for i in gold_items if isinstance(i.get("gold"), str) and i["gold"].strip()]
    out: dict[str, Any] = {
        "LC": counts["ok"] / len(blocks) if counts else None,
        "LC_status": status,
        "LC_note": (
            f"{len(blocks)} 条公式，编译通过 {counts['ok']}，语法错误 {counts['errored']}，"
            f"KaTeX 不支持 {counts['unsupported']}"
            if counts
            else status
        ),
        "formula_results": [
            {"id": f"F{i}", "status": verdict}
            for i, verdict in enumerate(verdicts or ["missing"] * len(blocks), 1)
        ],
        "formula_counts": counts,
        "formula_admissible": bool(counts and ready and len(ready) == len(gold_items)),
        "FS_status": "scored" if len(ready) == len(gold_items) else "partial_gold",
        "FS_pending": len(gold_items) - len(ready),
    }
    if not ready:
        out["FS"] = None
        out["FS_status"] = "no_gold"
        out["FS_note"] = f"{len(gold_items)} 条公式待人工写 gold"
        return out

    # 按位置配对，不按字符串相似度挑最像的那条。
    # 32 条产出对 10 条 gold，随便挑最像的总能碰上高分，那是自欺。
    scores: list[float] = []
    missed = 0
    for item in ready:
        target = _bbox_of(item)
        if target is not None:
            partner, overlap = _pick(blocks, target)
            if partner is None or overlap < 0.3:
                missed += 1
                scores.append(0.0)
                continue
        else:
            partner = blocks[0] if blocks else None
            if partner is None:
                missed += 1
                scores.append(0.0)
                continue
        scores.append(tex_similarity(item["gold"], partner["text"]))
    out["FS"] = sum(scores) / len(scores)
    out["FS_note"] = f"{len(scores)} 条已写 gold" + (
        f"，{missed} 条在产出里没找到同位置的公式块" if missed else ""
    )
    return out


def _cells_from_html(html: str) -> set[str]:
    """从表格 HTML 里取单元格。

    不能按空白切全文：多词单元格（`Average Correlation`）会被拆成两格，
    算 F1 时既多出假格又丢掉真格，两边都亏。
    """
    plain = re.sub(r"<[^>]+>", " ", html or "")
    cells = {
        squash(re.sub(r"<[^>]+>", "", inner))
        for inner in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", html or "", re.S | re.I)
    }
    if not cells:
        cells = {squash(part) for part in plain.split() if part.strip()}
    return {c for c in cells if c}


def table_metrics(pred: RunPayload) -> dict[str, Any]:
    """TF1 表格还原，读二维对齐的独立报告。

    口径在 eval/table_score.py：表格先归一成带边框的二维矩阵，再逐格比内容。
    旧的一维单元格集合口径会反向惩罚「忠实保留两行表头」，已经作废。

    PyMuPDF 这路不产 table 块，它没有可比的表格结构，返回 None 而不是 0，
    免得把「没有这个能力」和「做得很差」混成一件事。
    """
    engine = str(pred["engine"])
    if engine == "pymupdf":
        return {"TF1": None, "TF1_note": "这一路不产表格块，无结构可比"}
    report = REPORT_DIR / "table-score.json"
    if not report.exists():
        return {"TF1": None, "TF1_note": "先跑 eval/table_score.py 生成表格报告"}
    summary = json.loads(report.read_text())
    source = "mineru" if engine in ("mineru", "hybrid") else engine
    value = (summary.get(source) or {}).get("exact_rate")
    if value is None:
        return {"TF1": None, "TF1_note": "报告里没有这一路的数"}
    tables = summary.get("tables")
    note = f"{tables} 张表二维对齐逐格比" if type(tables) is int else "二维对齐逐格比"
    return {"TF1": float(value), "TF1_note": note}


def perf_metrics(pred: RunPayload) -> dict[str, Any]:
    """PERF 性能。"""
    pages = pred["page_count"] or 1
    return {
        "PERF": round(pred["elapsed_ms"] / 1000, 2),
        "PERF_note": (
            f"端到端 {pred['elapsed_ms'] / 1000:.1f}s，墙钟 {pred['wall_ms'] / 1000:.1f}s，"
            f"页均 {pred['elapsed_ms'] / pages / 1000:.2f}s"
        ),
    }


def score_doc(alias: str, pred_path: Path, engine: str | None = None) -> dict[str, Any]:
    """按篇判分：块级匹配、文字相似度、公式与表格各算一份。"""
    gold_path = GOLD_DIR / f"{alias}.json"
    lines_path = GOLD_DIR / "lines" / f"{alias}.json"
    if not gold_path.exists() or not pred_path.exists():
        return {"doc": alias, "error": "missing_input", "formula_admissible": False}

    gold = read_run(gold_path)
    pred = read_run(pred_path)
    if (
        gold.get("doc") != alias
        or gold.get("engine") != "gold"
        or pred.get("doc") != alias
        or pred.get("engine") not in ENGINES
        or (engine is not None and pred.get("engine") != engine)
    ):
        return {"doc": alias, "error": "invalid_input", "formula_admissible": False}
    gold_pages, _ = page_texts(gold)
    pred_pages, _ = page_texts(pred)

    result: dict[str, Any] = {"doc": alias, "engine": pred["engine"]}
    result.update(text_metrics(gold_pages, pred_pages))
    result.update(char_accuracy(gold_pages, pred_pages))
    result.update(reading_order(gold, pred))
    if lines_path.exists():
        result.update(line_fit(read_json(lines_path), pred))
    else:
        result.update({"HL": None, "HL_note": "没有行样本文件"})

    formulas = _load_items("formulas.json")
    result.update(formula_metrics(pred, [i for i in formulas if i.get("doc") == alias]))
    result.update(table_metrics(pred))
    result.update(perf_metrics(pred))
    return result


def _load_items(name: str) -> list[dict[str, Any]]:
    path = GOLD_DIR / name
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("items", [])


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    """把逐篇结果合成一行的平均分，指标为 None 的条目不计入。"""
    keys = ["TR", "CA", "RO", "HL", "LC", "FS", "TF1", "PERF"]
    out: dict[str, Any] = {}
    for key in keys:
        values = [r[key] for r in results if isinstance(r.get(key), (int, float))]
        out[key] = sum(values) / len(values) if values else None
    return out


class _Parser(argparse.ArgumentParser):
    """避免 argparse 在 stderr 回显参数。"""

    def error(self, message: str) -> Never:  # noqa: ARG002 保持 argparse 签名
        """由 main 统一输出短码。"""
        raise ValueError("invalid_arguments")


def _arguments(argv: list[str] | None) -> tuple[list[str], list[str]]:
    parser = _Parser(prog="score.py", description="八项指标打分")
    parser.add_argument("--engine", action="append", choices=ENGINES, help="可重复")
    parser.add_argument("--all", action="store_true", help="两路都算并打对照表")
    parser.add_argument("--alias", action="append", choices=[p.alias for p in PAPERS])
    args = parser.parse_args(argv)
    engines = args.engine or ["pymupdf", "mineru"]
    aliases = [p.alias for p in PAPERS if not args.alias or p.alias in args.alias]
    return engines, aliases


def _write_report(engine: str, report: dict[str, Any]) -> str:
    """先在内存编码，再独占创建，避免重跑或并发覆盖旧档。"""
    text = json.dumps(report, ensure_ascii=False, indent=1, allow_nan=False)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    for index in count():
        suffix = f"-{index}" if index else ""
        path = REPORT_DIR / f"score-{engine}{suffix}.json"
        try:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(text)
        except FileExistsError:
            continue
        return path.name
    raise RuntimeError("report_error")


def _score_one(alias: str, engine: str) -> dict[str, Any]:
    try:
        return score_doc(alias, RUNS_DIR / engine / f"{alias}.json", engine=engine)
    except Exception:  # noqa: BLE001 CLI 不显示异常中的输入或本机路径
        return {"doc": alias, "error": "invalid_input", "formula_admissible": False}


def main(argv: list[str] | None = None) -> int:
    """命令行入口：保留独立结构分，编译器故障或缺输入不返回成功。"""
    try:
        engines, aliases = _arguments(argv)
    except ValueError:
        print("invalid_arguments", file=sys.stderr)
        return 2

    table: dict[str, dict[str, Any]] = {}
    failed = False
    for engine in engines:
        results = [_score_one(alias, engine) for alias in aliases]
        errors = {r.get("error", r.get("LC_status", "invalid_input")) for r in results} - {
            "scored",
            "no_output",
        }
        mean = summarize(results)
        if errors:
            failed = True
            mean["LC"] = None
            for code in sorted(errors):
                print(code, file=sys.stderr)
        report = {
            "engine": engine,
            "docs": results,
            "mean": mean,
            "formula_admissible": bool(results) and all(r["formula_admissible"] for r in results),
        }
        try:
            name = _write_report(engine, report)
            print(
                name, "formula_admissible" if report["formula_admissible"] else "formula_incomplete"
            )
        except (ValueError, OSError):
            print("report_error", file=sys.stderr)
            return 1
        table[engine] = mean

    header = f"{'指标':<6}" + "".join(f"{engine:>12}" for engine in engines)
    print(header)
    print("-" * len(header))
    for key in ["TR", "CA", "RO", "HL", "LC", "FS", "TF1", "PERF"]:
        cells = []
        for engine in engines:
            value = table[engine].get(key)
            cells.append("n/a" if value is None else f"{value:.3f}")
        print(f"{key:<6}" + "".join(f"{cell:>12}" for cell in cells))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
