"""用真实登记命令在独立合成目录核对 QA 管道与单跑报告。"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import block

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib.catalog import EVAL_BY_ID  # noqa: E402
from qa_lib.projection import project_metrics  # noqa: E402

# 在写入发生时检查，即便随后删除文件也会失败。临时 SQLite 仍可用。
AUDIT = """
import os, sys

def guard(event, args):
    if event == "open":
        path, mode, flags = args
        if isinstance(path, str) and path.endswith((".json", ".md")):
            if "--qa-stdout" in sys.argv and flags & (os.O_WRONLY | os.O_RDWR):
                raise AssertionError("QA attempted to write a report")

sys.addaudithook(guard)
"""


def _fixture(path: Path, data: object) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _memory(data: Path) -> None:
    local = {}
    scores = data / "memory-scores"
    for split in ("check", "paper", "field", "holdout", "blind"):
        cases = [{"id": split, "query": "synthetic", "older": ["synthetic"], "expected": [0]}]
        sha = _fixture(data / f"memory-{split}.v1.json", cases)
        local[split] = {"sha256": sha, "predictions": {split: [0]}}
        _fixture(scores / f"semantic-{split}-scores.json", {"sha256": sha, "scores": {split: [1]}})
    _fixture(scores / "local-99b4a65.json", local)
    # 合成冻结记录，模拟有调用缺测时回退本地，绝不访问模型。
    _fixture(
        scores / "choice-blind.json",
        {
            "sha256": local["blind"]["sha256"],
            "prompt_sha256": "4246cdcf66fa366ff6881a3f8932381ac0594d6e6d07abeafb6fa2c619df1c12",
            "batch": 1,
            "runs": [{"offset": 0, "error": True}],
            "predictions": {},
        },
    )


def _corpus(folder: Path) -> None:
    data = folder / "datasets"
    reports = folder / "report/context"
    quote = "synthetic source text"
    question = {
        "id": "q",
        "project_id": "p",
        "question": quote,
        "split": "holdout",
        "expected": {"evidence_sets": [["e"]]},
    }
    dataset = {
        "corpus": [{"id": "doc"}],
        "projects": [{"id": "p", "document_ids": ["doc"]}],
        "questions": [question],
        "evidence": [{"id": "e", "document_id": "doc", "pdf_page": 1, "quote": quote}],
    }
    _fixture(data / "chunking-pilot.v1.json", dataset)
    sha = _fixture(data / "research-benchmark.v2.json", dataset)
    _fixture(
        folder / "runs/hybrid/doc.json", {"page_count": 1, "blocks": [block(id="b", text=quote)]}
    )
    _fixture(
        reports / "tools.json", {"questions": {"q": {"registry": {"entries": []}, "calls": []}}}
    )
    modes = ("bm25", "vector", "rrf", "rrf_rerank")
    _fixture(
        reports / "rank-candidates.json",
        {"data_sha": sha, "missing_rerank": [], "ranks": {"q": {mode: [] for mode in modes}}},
    )
    sha = _fixture(data / "revision.v1.json", [{"id": "b", "after": quote, "query": quote}])
    _fixture(
        data / "revision-scores.v1.json",
        {"sha256": sha, "scores": {"after": [[1]], "before": [[0]]}},
    )


@pytest.mark.parametrize(
    ("suite", "filename", "count"),
    [
        ("chunking", "summary.json", 3),
        ("compression", "compression.json", 4),
        ("passages", "passages.json", 2),
        ("rank-replay", "rank-replay.json", 3),
        ("edit-bench", "edits.json", 3),
        ("search-bench", "search-after.json", 3),
        ("memory-arena", "memory-arena-dev.json", 3),
        ("memory-arena-blind", "memory-arena-blind.json", 4),
    ],
)
def test_qa_pipe_matches_standalone_without_report_files(
    tmp_path: Path, suite: str, filename: str, count: int
) -> None:
    """合成输入下，QA 禁写报告且保留单跑指标及分母，耗时仅对照口径。"""
    spec = EVAL_BY_ID[suite]
    folder = tmp_path / "eval"
    folder.mkdir()
    for name in {Path(spec.script).name, "memory_semantic.py", "agent_eval.py", "chunking_eval.py"}:
        shutil.copyfile(ROOT / "eval" / name, folder / name)
    if suite.startswith("memory-"):
        _memory(folder / "datasets")
    else:
        _corpus(folder)
    (folder / "sitecustomize.py").write_text(AUDIT)
    out = tmp_path / "scratch"
    env = {
        "PYTHONPATH": f"{folder}:{ROOT / 'backend/src'}:{ROOT / 'eval'}",
        "PYTHON_DOTENV_DISABLED": "1",
        "QUILL_EVAL_OUT_DIR": str(out),
        "TMPDIR": str(tmp_path),
        "HOME": str(tmp_path),
    }

    def run(args: tuple[str, ...]) -> bytes:
        proc = subprocess.run(
            [sys.executable, "-B", spec.script, *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    assert spec.output_kind == "stdout_json" and "--qa-stdout" in spec.args
    pipe = run(spec.args)
    assert not out.exists()
    assert not (folder / "report/chunking").exists()
    standalone = tuple(a for a in spec.args if a != "--qa-stdout")
    if suite == "chunking":
        standalone += ("--out-dir", str(out))
    run(standalone)
    old = (out / filename).read_bytes()
    _compare_report(suite, folder, pipe, old)
    if suite == "memory-arena-blind":
        assert json.loads(pipe)["llm_returned"] == 0
        assert json.loads(pipe)["rows"][0]["llm_error"] is True
    _compare_metrics(suite, pipe, old, count)


def _compare_report(suite: str, folder: Path, pipe: bytes, old: bytes) -> None:
    if suite not in {"search-bench", "edit-bench", "chunking"}:
        payload = json.loads(pipe)
        if suite == "compression":
            assert payload.pop("inputs") == {
                "dataset_sha256": hashlib.sha256(
                    (folder / "datasets/research-benchmark.v2.json").read_bytes()
                ).hexdigest(),
                "tools_sha256": hashlib.sha256(
                    (folder / "report/context/tools.json").read_bytes()
                ).hexdigest(),
            }
        assert payload == json.loads(old)


def _compare_metrics(suite: str, pipe: bytes, old: bytes, count: int) -> None:
    spec = EVAL_BY_ID[suite]
    metrics = project_metrics(spec, pipe)
    prior = project_metrics(spec, old)
    assert len(metrics) == count == len(prior)
    for a, b in zip(metrics, prior, strict=True):
        if a["unit"] == "ms":
            assert a.pop("value") >= 0 and b.pop("value") >= 0
        assert a == b
