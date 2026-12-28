"""Serial, local E5 inference for the registered retrieval evaluation."""

import hashlib
import json
import os
from importlib import import_module
from pathlib import Path
from time import perf_counter
from zipfile import ZipFile

os.environ["TOKENIZERS_PARALLELISM"] = "false"
np = import_module("numpy")
ort = import_module("onnxruntime")

PROTOCOL = Path(__file__).with_name("datasets") / "rag-protocol.v1.json"
CONFIG = json.loads(PROTOCOL.read_bytes())


def digest(path: Path) -> str:
    """File SHA-256 in hexadecimal."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check(path: Path, key: str) -> None:
    """Verify a protocol-pinned asset."""
    if digest(path) != CONFIG[key + "_sha256"]:
        raise ValueError(f"Unexpected {key} hash")


def records(root: Path, name: str) -> dict[str, str]:
    """Read directly from the validated archive."""
    archive = root / "scifact.zip"
    check(archive, "archive")
    with ZipFile(archive) as source:
        rows = map(json.loads, source.read(f"scifact/{name}.jsonl").splitlines())
        return {
            row["_id"]: (row["title"] + " " if name == "corpus" else "") + row["text"]
            for row in rows
        }


class Encoder:
    """Pinned local E5 model with a single CPU session."""

    def __init__(self, model_dir: Path):
        model = model_dir / "model_quantized.onnx"
        tokenizer = model_dir / "tokenizer.json"
        check(model, "model")
        check(tokenizer, "tokenizer")
        self.tokenizer = import_module("tokenizers").Tokenizer.from_file(str(tokenizer))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])

    def encode(self, texts: list[str], prefix: str):
        """Stable length buckets. Quantization can depend on batch composition."""
        ids = [self.tokenizer.encode(prefix + text).ids for text in texts]
        order = sorted(range(len(ids)), key=lambda i: len(ids[i]))
        result = np.empty((len(ids), 384), dtype=np.float32)
        pad = self.tokenizer.token_to_id("<pad>")
        start = perf_counter()
        for i in range(0, len(order), 8):
            batch = order[i : i + 8]
            tokens = np.full((len(batch), len(ids[batch[-1]])), pad, dtype=np.int64)
            mask = np.zeros_like(tokens)
            for j, pos in enumerate(batch):
                tokens[j, : len(ids[pos])] = ids[pos]
                mask[j, : len(ids[pos])] = 1
            hidden = self.session.run(
                None,
                {
                    "input_ids": tokens,
                    "attention_mask": mask,
                    "token_type_ids": np.zeros_like(tokens),
                },
            )[0]
            if not isinstance(hidden, np.ndarray):
                raise TypeError("Unexpected encoder output")
            weights = mask[..., None].astype(np.float32)
            means = (hidden * weights).sum(axis=1) / weights.sum(axis=1)
            result[batch] = means / np.linalg.norm(means, axis=1, keepdims=True)
            if i % 400 == 0:
                print(i, tokens.shape, round(perf_counter() - start, 2), flush=True)
        if not np.isfinite(result).all():
            raise ValueError("Nonfinite E5 vector")
        return result


def cache_corpus(root: Path, out: Path) -> None:
    """Store normalized vectors in ascending document ID order."""
    start = perf_counter()
    docs = records(root, "corpus")
    if len(docs) != CONFIG["corpus"]:
        raise ValueError("Unexpected corpus size")
    vectors = Encoder(root / "e5").encode([docs[k] for k in sorted(docs)], "passage: ")
    path = out / "corpus.npy"
    np.save(path, vectors)
    manifest = {
        "seconds": perf_counter() - start,
        "sha256": digest(path),
        "protocol": digest(PROTOCOL),
    }
    (out / "corpus.json").write_text(json.dumps(manifest))


if __name__ == "__main__":
    import sys

    cache_corpus(Path(sys.argv[1]), Path(sys.argv[2]))
