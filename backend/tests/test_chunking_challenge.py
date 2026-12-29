"""D 切块历史复算挑战的投影与阶段归因测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CHALLENGE_SCRIPT = REPO_ROOT / "eval" / "chunking_challenge.py"


def _load_challenge_module() -> ModuleType:
    """按路径加载诊断入口，避免 eval 目录需要成为 Python 包。"""
    module_name = "quill_chunking_challenge_under_test"
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(module_name, CHALLENGE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_case_projection_separates_rank_change_from_budget_loss() -> None:
    """检索排序先变化、证据仍可召回但预算窗未纳入时，应分别报告两个阶段。"""
    challenge = _load_challenge_module()
    historical = {
        "retrieval_signature": [{"rank": 2, "chunk_id": "old-hit"}],
        "context_signature": [{"rank": 2, "tokens": 412}],
        "score_signature": {"satisfied": True, "first_hit_rank": 2},
        "retrieved_set_satisfied": True,
    }
    current = {
        "retrieval_signature": [{"rank": 19, "chunk_id": "new-hit"}],
        "context_signature": [{"rank": 1, "tokens": 453}, {"rank": 2, "tokens": 209}],
        "score_signature": {"satisfied": False, "first_hit_rank": None},
        "retrieved_set_satisfied": True,
    }

    comparison = challenge.compare_case_projection(historical, current)

    assert comparison["first_query_change_stage"] == "retrieved"
    assert comparison["first_loss_stage"] == "truncated"


def test_case_projection_marks_missing_retrieval_as_earliest_loss() -> None:
    """若新榜单已不含完整证据集，不能把后续预算截断当成根因。"""
    challenge = _load_challenge_module()
    historical = {
        "retrieval_signature": [{"rank": 2, "chunk_id": "old-hit"}],
        "context_signature": [{"rank": 2, "tokens": 412}],
        "score_signature": {"satisfied": True, "first_hit_rank": 2},
        "retrieved_set_satisfied": True,
    }
    current = {
        "retrieval_signature": [{"rank": 50, "chunk_id": "noise"}],
        "context_signature": [],
        "score_signature": {"satisfied": False, "first_hit_rank": None},
        "retrieved_set_satisfied": False,
    }

    comparison = challenge.compare_case_projection(historical, current)

    assert comparison["first_query_change_stage"] == "retrieved"
    assert comparison["first_loss_stage"] == "retrieved"


def test_case_projection_reports_stable_control_without_loss() -> None:
    """同一题的检索、上下文和评分均相同时应保持为稳定对照。"""
    challenge = _load_challenge_module()
    projection = {
        "retrieval_signature": [{"rank": 1, "chunk_id": "control-hit"}],
        "context_signature": [{"rank": 1, "tokens": 177}],
        "score_signature": {"satisfied": True, "first_hit_rank": 1},
        "retrieved_set_satisfied": True,
    }

    comparison = challenge.compare_case_projection(projection, projection)

    assert comparison["first_query_change_stage"] is None
    assert comparison["first_loss_stage"] is None


def test_challenge_marks_missing_archive_inputs_without_scoring(tmp_path: Path) -> None:
    """缺少归档与语料时应 fail closed，且不生成推测分数。"""
    challenge = _load_challenge_module()

    report = challenge.run_challenge(
        dataset_path=tmp_path / "missing-dataset.json",
        runs_dir=tmp_path / "missing-runs",
        archive_dir=tmp_path / "missing-archive",
    )

    assert report["status"] == "missing_material"
    assert report["scores"] is None
    assert "dataset" in report["missing"]


def test_stage_fingerprints_keep_source_text_in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """指纹挑战必须只 hash 序列化 bytes，不得经 Path 写入原文中间文件。"""
    challenge = _load_challenge_module()
    eval_module = challenge.ce
    marker = "SYNTHETIC_SOURCE_SENTINEL"
    dataset = eval_module.EvalDataset(1, (), {}, {}, ())
    chunks = eval_module.ChunksArtifact(
        strategy="D",
        documents={"doc": eval_module.DocumentRecord("doc", "doc", "doc", "title", marker)},
        chunks=[],
        parents_by_doc={"doc": {}},
        stats={"chunk_count": 0, "parent_count": 0, "avg_chunk_chars": 0.0, "p95_chunk_chars": 0.0},
    )
    retrieved = eval_module.RetrievedArtifact(strategy="D", top_n=50, questions=[])
    truncated = eval_module.TruncatedArtifact(strategy="D", token_budget=1500, questions=[])
    scored = eval_module.score_strategy(dataset, chunks, retrieved, truncated)

    def reject_write(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("challenge must not write serialized stage content")

    monkeypatch.setattr(Path, "write_bytes", reject_write)
    monkeypatch.setattr(Path, "write_text", reject_write)
    fingerprints = challenge.stage_fingerprints((chunks, retrieved, truncated, scored))

    assert set(fingerprints) == {"chunks", "retrieved", "truncated", "scored_quality"}
    assert marker not in repr(fingerprints)
