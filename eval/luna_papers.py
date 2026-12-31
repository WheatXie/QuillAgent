"""Small local-PDF adapter used by luna_batch for JMLR and astronomy tasks."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FrozenPassages:
    """Cache passage embeddings under the run directory; query vectors stay fresh."""

    def __init__(self, root: Path, assets: Path, cache: Path) -> None:
        """Set up model-independent passage cache and local encoder."""
        from eval.rag_encode import Encoder  # noqa: PLC0415

        self.model = assets / "rag-assets/e5"
        self.encoder = Encoder(self.model)
        self.key = _sha(root / "eval/datasets/rag-protocol.v1.json") + _sha(
            root / "eval/rag_encode.py"
        )
        self.cache = cache / "embeddings"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.hit = self.miss = self.query = 0

    def __call__(self, texts: list[str], prefix: str) -> list[list[float]]:
        """Encode query vectors fresh and cache only passage vectors."""
        import numpy as np  # noqa: PLC0415

        if prefix != "passage: ":
            self.query += len(texts)
            return self.encoder.encode(texts, prefix).tolist()
        key = hashlib.sha256(
            json.dumps([self.key, prefix, texts], ensure_ascii=False).encode()
        ).hexdigest()
        path = self.cache / f"{key}.npy"
        if path.exists():
            vector = np.load(path, allow_pickle=False)
            if (
                vector.dtype != np.float32
                or vector.shape != (len(texts), 384)
                or not np.isfinite(vector).all()
            ):
                raise ValueError("embedding_cache_invalid")
            self.hit += len(texts)
        else:
            vector = self.encoder.encode(texts, prefix)
            tmp = path.with_suffix(".part")
            with tmp.open("xb") as stream:
                np.save(stream, vector, allow_pickle=False)
            tmp.replace(path)
            self.miss += len(texts)
        return vector.tolist()


def _documents(suite: str, root: Path, assets: Path) -> list[dict[str, Any]]:
    import pymupdf  # noqa: PLC0415

    if suite == "jmlr":
        library = assets / "jmlr31"
        data = json.loads((root / "eval/datasets/jmlr-cross.v1.json").read_text())
        specs = data["sources"]
        pairs = [
            (
                library / item["file"],
                item["sha256"],
                item["key"],
                item["pages"],
                item["file"],
            )
            for item in specs
        ]
    else:
        data = json.loads((root / "eval/datasets/agent-search-long.v1.json").read_text())
        library = root / "study/benchmarks/industry-v1/library/astronomy"
        pairs = [
            (
                next(library.glob(item["id"] + " *.pdf")),
                item["pdf_sha256"],
                item["id"],
                item["pages"],
                None,
            )
            for item in data["sources"]
        ]
    docs = []
    for path, expected, ident, pages, name in pairs:
        if _sha(path) != expected:
            raise ValueError("paper_hash_mismatch")
        with pymupdf.open(path) as pdf:
            texts = []
            for page in pdf:
                raw_text = page.get_text("text", sort=True)
                if not isinstance(raw_text, str):
                    raise ValueError("paper_extraction_type_mismatch")
                texts.append(" ".join(raw_text.split()))
        if len(texts) != pages or any(not text for text in texts):
            raise ValueError("paper_extraction_mismatch")
        docs.append({"id": ident, "name": name or path.name, "pages": texts})
    return docs


async def run_paper_trial(  # noqa: PLR0917
    suite: str, task_id: str, root: Path, assets: Path, output: Path, adapter: object
) -> dict[str, Any]:
    """Run one registered JMLR or astronomy question through the shared graph."""
    from eval.trial_graph import run_trial  # noqa: PLC0415

    if suite == "jmlr":
        ident, repeat = task_id.rsplit("-s", 1)
        dataset = json.loads((root / "eval/datasets/jmlr-cross.v1.json").read_text())
        task = next(item for item in dataset["questions"] if item["id"] == ident)
        docs = _documents("jmlr", root, assets)
        cap = 30
    else:
        match = re.fullmatch(r"astro-([LD]\d{2})-(6|12|30)", task_id)
        if not match:
            raise ValueError("invalid_task_id")
        ident, cap = match.group(1), int(match.group(2))
        dataset = json.loads((root / "eval/datasets/agent-search-long.v1.json").read_text())
        task = next(item for item in dataset["questions"] if item["id"] == ident)
        docs = _documents("astro", root, assets)
        repeat = None
    question = task.get("question")
    if not isinstance(question, str):
        raise ValueError("registered_question_invalid")
    begin = time.monotonic()
    embed = FrozenPassages(root, assets, output)
    result = await run_trial(
        docs,
        question,
        adapter,
        assets / "rag-assets/e5",
        work_dir=output,
        max_steps=cap,
        embed_fn=embed,
    )
    result.pop("blind", None)
    from eval.luna_batch import clean_refs  # noqa: PLC0415

    result["refs"] = clean_refs(result.get("refs"))
    result.update(
        task=ident,
        split="fresh_public_paper" if suite == "jmlr" else "seen_development",
        step_cap=cap,
    )
    if repeat is not None:
        result["repeat"] = int(repeat)
    result["meta"] = {
        "pages": sum(len(doc["pages"]) for doc in docs),
        "documents": len(docs),
        "vectors_cached": embed.hit,
        "vectors_encoded": embed.miss,
        "query_vectors": embed.query,
        "wall_ms": round((time.monotonic() - begin) * 1000),
    }
    return result
