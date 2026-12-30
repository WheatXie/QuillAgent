"""Rebuild one registered SciFact run from local assets into a new output directory."""

import argparse
import json
import math
import platform
from datetime import UTC, datetime
from importlib import import_module, metadata
from pathlib import Path
from time import perf_counter
from zipfile import ZipFile

from rag_encode import CONFIG, PROTOCOL, Encoder, cache_corpus, digest, records
from rag_rank import DEPTH, Index, convex, rrf
from rag_score import SYSTEMS, choose, metrics


def _gold(root, split, docs):
    with ZipFile(root / "scifact.zip") as source:
        data = source.read(f"scifact/qrels/{split}.tsv")
    gold = {}
    for line in data.decode().splitlines()[1:]:
        q, d, label = line.split("\t")
        if d not in docs or label != "1" or d in gold.setdefault(q, {}):
            raise ValueError("Unexpected judgment")
        gold[q][d] = 1
    if len(gold) != CONFIG[split + "_queries"]:
        raise ValueError("Unexpected query count")
    return dict(sorted(gold.items()))


def _stamp():
    return datetime.now(UTC).isoformat()


def _write(path: Path, data):
    with path.open("x") as stream:
        json.dump(data, stream, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


def _positions(hits, docs, positives):
    ranks = {doc: i for i, (doc, _) in enumerate(hits, 1)}
    if (
        len(ranks) != len(hits)
        or len(hits) > DEPTH
        or any(doc not in docs or not math.isfinite(score) for doc, score in hits)
    ):
        raise ValueError("Invalid predictions")
    return [ranks.get(d, 0) for d in sorted(positives)]


def _audit(path, runs, gold, docs):
    trec = import_module("pytrec_eval")
    evaluator = trec.RelevanceEvaluator(
        gold, {"P.5,10", "map_cut.10", "recall.10,40", "ndcg_cut.10"}
    )
    predictions = {}
    ranks = {}
    with path.open("x") as stream:
        for q, hits in runs.items():
            ranks[q] = _positions(hits, docs, gold[q])
            predictions[q] = {}
            for i, (doc, _) in enumerate(hits, 1):
                predictions[q][doc] = DEPTH + 1 - i
                stream.write(f"{q} Q0 {doc} {i} {DEPTH + 1 - i} {path.stem}\n")
    reference = evaluator.evaluate(predictions)
    if reference.keys() != gold.keys() or predictions.keys() != gold.keys():
        raise ValueError("Missing qid")
    error = max(
        abs(metrics(ranks[q])[k] - v) for q, row in reference.items() for k, v in row.items()
    )
    if error > 1e-12:
        raise ValueError(f"TREC disagreement: {error}")
    return ranks, {"sha256": digest(path), "max_error": error}


def _save_runs(out, routes, gold, docs, weight):
    methods = (
        {f"train-{w}": w for w in CONFIG["bm25_weights"]}
        if weight is None
        else dict.fromkeys(SYSTEMS, weight)
    )
    rows = {q: [] if weight is None else [sorted(gold[q])] for q in gold}
    audits = {}
    for name, w in methods.items():
        if w is None:
            raise ValueError("No selected weight")
        start = perf_counter()
        if name == "bm25":
            runs = {q: left for q, (left, _) in routes.items()}
        elif name == "dense":
            runs = {q: right for q, (_, right) in routes.items()}
        elif name in ("equal_rrf", "rrf"):
            runs = {
                q: rrf(pair[0], pair[1], 0.5 if name == "equal_rrf" else 0.3)
                for q, pair in routes.items()
            }
        else:
            runs = {q: convex(pair[0], pair[1], w) for q, pair in routes.items()}
        elapsed = perf_counter() - start
        ranks, audits[name] = _audit(out / f"{name}.trec", runs, gold, docs)
        audits[name]["rank_seconds"] = elapsed
        for q in gold:
            rows[q].append(ranks[q])
    return rows, audits


class Study:
    """One corpus and model session for train and confirmation."""

    def __init__(self, root: Path, out: Path):
        self.root, self.out = root, out
        self.cache = json.loads((out / "corpus.json").read_bytes())
        vectors = out / "corpus.npy"
        if digest(vectors) != self.cache["sha256"] or digest(PROTOCOL) != self.cache["protocol"]:
            raise ValueError("Stale cache")
        self.docs = records(root, "corpus")
        self.queries = records(root, "queries")
        self.encoder = Encoder(root / "e5")
        start = perf_counter()
        self.index = Index(self.docs, import_module("numpy").load(vectors))
        self.index_time = perf_counter() - start

    def _run(self, split, weight=None):
        start = perf_counter()
        gold = _gold(self.root, split, self.docs)
        queries = [self.queries[q] for q in gold]
        vectors = self.encoder.encode(queries, "query: ")
        encoded = perf_counter()
        routes = {
            q: self.index.retrieve(self.queries[q], v) for q, v in zip(gold, vectors, strict=True)
        }
        searched = perf_counter()
        rows, audits = _save_runs(self.out, routes, gold, self.docs, weight)
        return rows, {
            "runs": audits,
            "encode_seconds": encoded - start,
            "search_seconds": searched - encoded,
            "seconds": perf_counter() - start,
        }

    def run(self) -> None:
        """Exclusive choice file and separate digest precede opening test judgments."""
        begin = _stamp()
        grid, train = self._run("train")
        weight, scores = choose(grid, CONFIG["bm25_weights"])
        choice = self.out / "rag-choice.json"
        _write(
            choice,
            {
                "protocol": digest(PROTOCOL),
                "start": begin,
                "locked": _stamp(),
                "weight": weight,
                "scores": scores,
                "train": train,
                "grid": grid,
            },
        )
        lock = self.out / "choice.sha256"
        _write(lock, digest(choice))
        print("locked", weight, digest(choice), flush=True)
        test_start = _stamp()
        if json.loads(lock.read_bytes()) != digest(choice):
            raise ValueError("Choice changed")
        chosen = json.loads(choice.read_bytes())["weight"]
        rows, test = self._run("test", chosen)
        packages = ("numpy", "onnxruntime", "tokenizers", "pytrec-eval-terrier")
        _write(
            self.out / "rag-scifact.json",
            {
                "choice": digest(choice),
                "weight": chosen,
                "start": test_start,
                "end": _stamp(),
                "python": platform.python_version(),
                "arch": platform.machine(),
                "versions": {p: metadata.version(p) for p in packages},
                "corpus": self.cache,
                "index_seconds": self.index_time,
                "test": test,
                "systems": SYSTEMS,
                "rows": rows,
            },
        )


def main() -> None:
    """Use a fresh directory, optionally containing a precomputed corpus cache."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if (args.out / "rag-choice.json").exists():
        raise FileExistsError("Choose a new output directory for reconstruction")
    if not (args.out / "corpus.json").exists():
        cache_corpus(args.assets, args.out)
    Study(args.assets, args.out).run()


if __name__ == "__main__":
    main()
