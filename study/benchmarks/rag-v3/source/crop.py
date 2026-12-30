"""Three-location semantic crop diagnostic. Default mode only replays positions."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[4]
EVAL = ROOT / "eval"
PROTOCOL = EVAL / "datasets/rag-crop.v1.json"
CONFIG = json.loads(PROTOCOL.read_bytes())
OUT = EVAL / "baselines"
SYSTEMS = CONFIG["systems"]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def starts(length):
    last = max(0, length - 450)
    return sorted({0, last // 2, last})


def source_rows():
    path = EVAL / "baselines/rag-transfer.json"
    if sha(path) != CONFIG["input_sha256"]:
        raise ValueError("Not the registered snapshot")
    return json.loads(path.read_bytes())["rows"]


def select(questions, keys, texts, model):
    """Only q and retrieved texts enter the scoring pipeline."""
    from rag_encode import Encoder
    from quill_agent.retrieval.bm25 import estimate_tokens

    crops = {}
    for key, text in sorted(texts.items()):
        for i in starts(len(text)):
            crops[key, i] = text[i : i + 450]
    start = perf_counter()
    encoder = Encoder(model)
    loaded = perf_counter()
    qvec = dict(zip(questions, encoder.encode(list(questions.values()), "query: "), strict=True))
    vectors = dict(zip(crops, encoder.encode(list(crops.values()), "passage: "), strict=True))
    positions = {}
    for q, windows in keys.items():
        positions[q] = {}
        for key in windows:
            scores = {i: float(qvec[q] @ vectors[key, i]) for i in starts(len(texts[key]))}
            offset = max(scores, key=scores.get)
            positions[q][key] = [offset, list(scores.values())]
    stop = perf_counter()
    return {
        "protocol": sha(PROTOCOL),
        "windows": len(texts),
        "crops": len(crops),
        "load_seconds": loaded - start,
        "score_seconds": stop - loaded,
        "tokens": {
            key: [estimate_tokens(crops[key, i]) for i in starts(len(text))]
            for key, text in texts.items()
        },
        "positions": positions,
    }


def rebuild(rows, page_path, model, out):
    pin = json.loads((EVAL / "datasets/rag-transfer.v1.json").read_bytes())
    if sha(page_path) != pin["pages_sha256"]:
        raise ValueError("Page drift")
    pages = json.loads(page_path.read_bytes())
    texts = {}
    keys = {}
    for q, row in rows.items():
        keys[q] = []
        for i in sorted({i for s in SYSTEMS for i in row["top"][s]}):
            key, length, *_ = row["windows"][i]
            page, pos = key.rsplit(":", 1)
            text = pages[page][int(pos) : int(pos) + 900]
            if len(text) != length:
                raise ValueError("Wrong window")
            keys[q].append(key)
            texts[key] = text
    snapshot = select({q: r["q"] for q, r in rows.items()}, keys, texts, model)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "rag-crop.json").open("x") as f:
        json.dump(snapshot, f, separators=(",", ":"), allow_nan=False)


def one(row, system, choices, costs):
    page, left, right = row["target"]
    hit = set()
    total = Counter()
    for i in row["top"][system]:
        key, length, lex, _, prefix_cost, lex_cost = row["windows"][i]
        selected, scores = choices[key]
        offsets = starts(length)
        cost = dict(zip(offsets, costs[key], strict=True))
        if selected != offsets[scores.index(max(scores))] or cost[0] != prefix_cost:
            raise ValueError("Selection or budget mismatch")
        doc, base = key.rsplit(":", 1)
        size = min(450, length)
        center = (length - size) // 2
        total["chars"] += size
        for name, start in (
            ("prefix", 0),
            ("lexical", lex),
            ("center", center),
            ("semantic", selected),
            ("tail", length - size),
        ):
            a = int(base) + start
            if doc == page and a <= left and right <= a + size:
                hit.add(name)
            if name != "tail":
                total[name + "_tokens"] += lex_cost if name == "lexical" else cost[start]
    if hit & {"prefix", "center", "tail"}:
        hit.add("upper")
    for name in ("prefix", "lexical", "center", "semantic", "upper"):
        total[name] = int(name in hit)
        total[name + "_won"] = int(name in hit and "prefix" not in hit)
        total[name + "_lost"] = int(name not in hit and "prefix" in hit)
    total["queries"] = 1
    return total


def replay(rows, out):
    snap = json.loads((out / "rag-crop.json").read_bytes())
    if snap["protocol"] != sha(PROTOCOL):
        raise ValueError("Protocol changed")
    result = {k: v for k, v in snap.items() if k not in ("tokens", "positions")}
    result["sha256"] = sha(out / "rag-crop.json")
    for split in ("D", "H"):
        result[split] = {}
        for system in SYSTEMS:
            totals = Counter()
            for q, row in rows.items():
                if q.startswith(split):
                    totals.update(one(row, system, snap["positions"][q], snap["tokens"]))
            result[split][system] = dict(totals)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--rebuild", nargs=2, type=Path, metavar=("PAGES", "MODEL_DIR"))
    args = parser.parse_args()
    source = source_rows()
    if args.rebuild:
        if args.out.resolve() == OUT.resolve():
            parser.error("Use --out with a fresh directory for reconstruction")
        rebuild(source, *args.rebuild, args.out)
    print(json.dumps(replay(source, args.out), indent=2))
