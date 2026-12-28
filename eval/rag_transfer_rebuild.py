"""Reconstruct the exploratory PDF evaluation using only local files."""

import argparse
import json
import re
from importlib import import_module
from pathlib import Path
from time import perf_counter

from quill_agent.retrieval.bm25 import estimate_tokens
from rag_encode import Encoder, digest
from rag_rank import Index, convex, rrf
from rag_transfer import CHOICE, PIN, PROTOCOL, SYSTEMS


def _read(root: Path, name: str):
    path = root / f"{name}.json"
    key = "questions" if name == "verified" else name
    if digest(path) != PIN[key + "_sha256"]:
        raise ValueError(f"Unexpected {name} digest")
    return json.loads(path.read_bytes())


def windows(pages: dict[str, str]) -> dict[str, str]:
    """Page-local Unicode slices. Stop on first page-end, even with overlap."""
    docs = {}
    for page, text in pages.items():
        for start in range(0, len(text), 680):
            docs[f"{page}:{start}"] = text[start : start + 900]
            if start + 900 >= len(text):
                break
    return docs


def cache(root: Path, model: Path, out: Path) -> None:
    """Compute document vectors once, in stable string ID order."""
    start = perf_counter()
    docs = windows(_read(root, "pages"))
    encoder = Encoder(model)
    print(len(docs), "windows", flush=True)
    vectors = encoder.encode([docs[k] for k in sorted(docs)], "passage: ")
    file = out / "windows.npy"
    import_module("numpy").save(file, vectors)
    data = {
        "windows": len(docs),
        "sha256": digest(file),
        "protocol": digest(PROTOCOL),
        "seconds": perf_counter() - start,
    }
    (out / "windows.json").write_text(json.dumps(data))


_WORD = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]")


def best_start(query: str, text: str) -> int:
    """Earliest 450-character slice maximizing whole literal query-word occurrences."""
    if len(text) <= 450:
        return 0
    terms = {word.lower() for word in _WORD.findall(query)}
    # A word at [a,b) contributes to all slice starts in [b-450,a].
    last = len(text) - 450
    changes = [0] * (last + 2)
    for match in _WORD.finditer(text):
        if match.group().lower() in terms and len(match.group()) <= 450:
            changes[max(0, match.end() - 450)] += 1
            changes[min(last, match.start()) + 1] -= 1
    count = best = start = 0
    for i in range(last + 1):
        count += changes[i]
        if count > best:
            best, start = count, i
    return start


def _window(query, key, text):
    offset = best_start(query, text)
    return [
        key,
        len(text),
        offset,
        estimate_tokens(text),
        estimate_tokens(text[:450]),
        estimate_tokens(text[offset : offset + 450]),
    ]


def _rank(query, vector, index, docs, weight):
    lexical, dense = index.retrieve(query, vector)
    runs = {
        "bm25": lexical,
        "dense": dense,
        "rrf": rrf(lexical, dense),
        "equal_rrf": rrf(lexical, dense, 0.5),
        "convex": convex(lexical, dense, weight),
    }
    keys = sorted({key for hits in runs.values() for key, _ in hits[:5]})
    return {
        "q": query,
        "windows": [_window(query, key, docs[key]) for key in keys],
        "top": {s: [keys.index(key) for key, _ in runs[s][:5]] for s in SYSTEMS},
    }


def _label(row, anchor, verified, pages, refs):
    quote = verified["quote"]
    page = anchor["page"]
    if anchor["excerpt"].count(quote) != 1:
        raise ValueError("Ambiguous quote")
    start = anchor["start"] + anchor["excerpt"].index(quote)
    end = start + len(quote)
    if pages[page][start:end] != quote:
        raise ValueError("Quote offset mismatch")
    row.update(domain=refs[page.split(":")[0]]["domain"], target=[page, start, end])


def rebuild(root: Path, model: Path, out: Path) -> None:
    """Rank and clip with q only. Attach location labels after predictions are fixed."""
    out.mkdir(parents=True, exist_ok=True)
    result = out / "rag-transfer.json"
    if result.exists():
        raise FileExistsError(result)
    if not (out / "windows.json").exists():
        cache(root, model, out)
    start = perf_counter()
    info = json.loads((out / "windows.json").read_bytes())
    vector_path = out / "windows.npy"
    if digest(vector_path) != info["sha256"] or info["protocol"] != digest(PROTOCOL):
        raise ValueError("Stale embedding cache")
    pages, refs, anchors, verified = (
        _read(root, name) for name in ("pages", "refs", "anchors", "verified")
    )
    docs = windows(pages)
    index = Index(docs, import_module("numpy").load(vector_path))
    weight = json.loads(CHOICE.read_bytes())["weight"]
    queries = {q: verified[q]["q"] for q in sorted(verified)}
    vectors = Encoder(model).encode(list(queries.values()), "query: ")
    rows = {
        q: _rank(queries[q], v, index, docs, weight) for q, v in zip(queries, vectors, strict=True)
    }
    for q, row in rows.items():
        _label(row, anchors[q], verified[q], pages, refs)
    corpus = {"pdfs": len(refs), "pages": len(pages), "windows": len(docs)}
    data = {
        "protocol": digest(PROTOCOL),
        "choice": digest(CHOICE),
        "corpus": corpus,
        "cache": info,
        "index_and_rank_seconds": perf_counter() - start,
        "rows": rows,
    }
    with result.open("x") as stream:
        json.dump(data, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "model", "out"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    rebuild(args.root, args.model, args.out)
