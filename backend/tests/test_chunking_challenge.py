"""D 切块历史复算挑战的投影与阶段归因测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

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
        "chunk_signature": [{"unit_id": "parent-old"}],
        "retrieval_signature": [{"rank": 2, "chunk_id": "old-hit"}],
        "context_signature": [{"rank": 2, "tokens": 412}],
        "score_signature": {"satisfied": True, "first_hit_rank": 2},
        "satisfied": True,
        "retrieved_set_satisfied": True,
    }
    current = {
        "chunk_signature": [{"unit_id": "parent-new"}],
        "retrieval_signature": [{"rank": 19, "chunk_id": "new-hit"}],
        "context_signature": [{"rank": 1, "tokens": 453}, {"rank": 2, "tokens": 209}],
        "score_signature": {"satisfied": False, "first_hit_rank": None},
        "satisfied": False,
        "retrieved_set_satisfied": True,
        "retrieved_evidence_ranks": {"ev": 19},
        "retrieved_complete_evidence_sets": [["ev"]],
        "hit_evidence_ids": [],
        "used_tokens": 1369,
        "token_budget": 1500,
        "first_budget_stop": {"rank": 4, "tokens": 223, "remaining_tokens": 131},
    }

    comparison = challenge.interpret_case_change(historical, current)

    assert comparison["first_changed_stage"] == "chunks"
    assert comparison["first_query_change_stage"] == "retrieved"
    assert comparison["first_loss_stage"] == "truncated"
    assert comparison["loss_reason_code"] == "retrieval_evidence_excluded_by_context_budget"


def test_case_projection_marks_missing_retrieval_as_earliest_loss() -> None:
    """若新榜单已不含完整证据集，不能把后续预算截断当成根因。"""
    challenge = _load_challenge_module()
    historical = {
        "chunk_signature": [{"unit_id": "parent-old"}],
        "retrieval_signature": [{"rank": 2, "chunk_id": "old-hit"}],
        "context_signature": [{"rank": 2, "tokens": 412}],
        "score_signature": {"satisfied": True, "first_hit_rank": 2},
        "retrieved_set_satisfied": True,
    }
    current = {
        "chunk_signature": [{"unit_id": "parent-new"}],
        "retrieval_signature": [{"rank": 50, "chunk_id": "noise"}],
        "context_signature": [],
        "score_signature": {"satisfied": False, "first_hit_rank": None},
        "retrieved_set_satisfied": False,
    }

    comparison = challenge.interpret_case_change(historical, current)

    assert comparison["first_changed_stage"] == "chunks"
    assert comparison["first_query_change_stage"] == "retrieved"
    assert comparison["first_loss_stage"] == "retrieved"
    assert comparison["loss_reason_code"] == "retrieval_missing_complete_evidence_set"


def test_case_projection_reports_stable_control_without_loss() -> None:
    """同一题的检索、上下文和评分均相同时应保持为稳定对照。"""
    challenge = _load_challenge_module()
    projection = {
        "chunk_signature": [{"unit_id": "same-parent"}],
        "retrieval_signature": [{"rank": 1, "chunk_id": "control-hit"}],
        "context_signature": [{"rank": 1, "tokens": 177}],
        "score_signature": {"satisfied": True, "first_hit_rank": 1},
        "retrieved_set_satisfied": True,
    }

    comparison = challenge.interpret_case_change(projection, projection)

    assert comparison["first_changed_stage"] is None
    assert comparison["first_query_change_stage"] is None
    assert comparison["first_loss_stage"] is None
    assert comparison["loss_reason_code"] == "no_observed_change"


def test_case_projection_reports_rank_change_without_answer_loss() -> None:
    """候选秩改变但新上下文仍完整命中时不应标成丢分。"""
    challenge = _load_challenge_module()
    historical = {
        "chunk_signature": [{"unit_id": "parent-old"}],
        "retrieval_signature": [{"rank": 2, "chunk_id": "old-hit"}],
        "context_signature": [{"rank": 2, "tokens": 412}],
        "score_signature": {"satisfied": True, "first_hit_rank": 2},
        "satisfied": True,
        "retrieved_set_satisfied": True,
    }
    current = {
        "chunk_signature": [{"unit_id": "parent-new"}],
        "retrieval_signature": [{"rank": 4, "chunk_id": "new-hit"}],
        "context_signature": [{"rank": 4, "tokens": 390}],
        "score_signature": {"satisfied": True, "first_hit_rank": 4},
        "satisfied": True,
        "retrieved_set_satisfied": True,
    }

    comparison = challenge.interpret_case_change(historical, current)

    assert comparison["first_changed_stage"] == "chunks"
    assert comparison["first_query_change_stage"] == "retrieved"
    assert comparison["first_loss_stage"] is None
    assert comparison["lost_answer"] is False
    assert comparison["loss_reason_code"] == "rank_changed_without_answer_loss"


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


def test_run_stage_chunks_parent_target_override_is_local_to_strategy_d(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """阶段接口把 parent_target_chars 只传给 D，且不替换模块级 chunker。"""
    challenge = _load_challenge_module()
    eval_module = challenge.ce
    corpus_doc = eval_module.CorpusDoc("doc", "doc", "doc.json", "hash", 1)
    dataset = eval_module.EvalDataset(1, (corpus_doc,), {}, {}, ())
    reading = SimpleNamespace(file_id="doc", markdown="minimal markdown")
    calls: list[dict[str, object]] = []

    def load_reading(_corpus_doc: object, _runs_dir: Path) -> tuple[object, str]:
        return reading, "Demo"

    def chunker(
        _reading: object,
        *,
        strategy: str,
        doc_title: str,
        **kwargs: object,
    ) -> object:
        calls.append({"strategy": strategy, "doc_title": doc_title, **kwargs})
        return challenge.chunking_module.ChunkSet(strategy=strategy, chunks=[], parents={})

    monkeypatch.setattr(eval_module, "load_reading_doc_from_snapshot", load_reading)
    monkeypatch.setattr(eval_module, "chunk_reading_doc", chunker)

    eval_module.run_stage_chunks(dataset, Path("unused"), "D")
    eval_module.run_stage_chunks(dataset, Path("unused"), "D", parent_target_chars=1800)
    eval_module.run_stage_chunks(dataset, Path("unused"), "B", parent_target_chars=1800)

    assert calls == [
        {"strategy": "D", "doc_title": "Demo"},
        {"strategy": "D", "doc_title": "Demo", "parent_target_chars": 1800},
        {"strategy": "B", "doc_title": "Demo"},
    ]


def _require_local_challenge_inputs(challenge: ModuleType) -> None:
    """Skip the archive replay only when its documented local materials are absent."""
    dataset_path = challenge.ce.DEFAULT_DATASET
    runs_dir = challenge.ce.DEFAULT_RUNS_DIR
    archive_dir = challenge.ce.DEFAULT_OUT_DIR / "D"
    if not dataset_path.is_file() or not all(
        path.is_file()
        for path in (
            archive_dir / "chunks.json",
            archive_dir / "retrieved.json",
            archive_dir / "truncated_context.json",
            archive_dir / "scored.json",
            archive_dir.parent / "summary.json",
        )
    ):
        pytest.skip("公开归档或 hybrid 快照不在本地工作树")
    dataset = challenge.ce.load_dataset(dataset_path)
    try:
        for corpus_doc in dataset.corpus:
            challenge.ce.resolve_snapshot_path(corpus_doc, runs_dir)
    except FileNotFoundError:
        pytest.skip("公开 hybrid 快照不在本地工作树")


def test_historical_1800_replay_has_no_q07_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """历史 1800 对照复算时，逐题 q07 解释应从数据得出无变化。"""
    challenge = _load_challenge_module()
    _require_local_challenge_inputs(challenge)
    monkeypatch.setattr(challenge.chunking_module, "PARENT_TARGET_CHARS", 1800)

    report = challenge.run_challenge(
        dataset_path=challenge.ce.DEFAULT_DATASET,
        runs_dir=challenge.ce.DEFAULT_RUNS_DIR,
        archive_dir=challenge.ce.DEFAULT_OUT_DIR / "D",
        control_parent_target_chars=1800,
    )

    assert report["status"] == "completed"
    assert report["satisfied_status_changed_case_ids"] == []
    assert report["q07_causal_trace"]["interpretation"] == {
        "first_changed_stage": None,
        "first_query_change_stage": None,
        "first_loss_stage": None,
        "lost_answer": False,
        "loss_reason_code": "no_observed_change",
    }


def test_current_1000_replay_has_budget_witness_for_q07_loss() -> None:
    """当前 1000 字默认值的真实离线复算应由预算停止证据支持。"""
    challenge = _load_challenge_module()
    _require_local_challenge_inputs(challenge)

    report = challenge.run_challenge(
        dataset_path=challenge.ce.DEFAULT_DATASET,
        runs_dir=challenge.ce.DEFAULT_RUNS_DIR,
        archive_dir=challenge.ce.DEFAULT_OUT_DIR / "D",
        control_parent_target_chars=1800,
    )

    assert report["status"] == "completed"
    assert report["variants"][0]["parent_target_chars"] == 1000
    assert report["satisfied_status_changed_case_ids"] == ["q07-resnet-table2-top1"]
    assert report["q07_causal_trace"]["interpretation"] == {
        "first_changed_stage": "chunks",
        "first_query_change_stage": "retrieved",
        "first_loss_stage": "truncated",
        "lost_answer": True,
        "loss_reason_code": "retrieval_evidence_excluded_by_context_budget",
    }


def test_invalid_dataset_root_returns_nonzero_without_parsing_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """dataset 先按字节校验；匹配测试指纹但非 object root 时不解析或给分。"""
    challenge = _load_challenge_module()
    dataset_path = tmp_path / "invalid.json"
    raw = b"[]"
    dataset_path.write_bytes(raw)
    monkeypatch.setattr(challenge, "HISTORICAL_DATASET_SHA256", challenge._sha256(raw))
    monkeypatch.setattr(
        challenge.ce,
        "parse_dataset",
        lambda _root: (_ for _ in ()).throw(AssertionError("parse must not be called")),
    )

    exit_code = challenge.main(
        ["--dataset", str(dataset_path), "--archive-dir", str(tmp_path / "archive")]
    )
    output = capsys.readouterr().out

    assert exit_code != 0
    assert '"status": "invalid_dataset"' in output
    assert '"scores": null' in output
    assert "parse must not be called" not in output


def test_json_and_stage_row_validation_rejects_malformed_or_missing_rows() -> None:
    """非 object JSON 根和缺失逐题记录应先被结构校验拦截。"""
    challenge = _load_challenge_module()

    assert challenge._decode_json_object(b"[]") is None
    assert challenge._decode_json_object(b"{") is None
    assert challenge._decode_json_object(b"\xff") is None
    assert challenge._has_ordered_rows(
        {"questions": [{"question_id": "q1"}]}, "questions", "question_id", ["q1"]
    )
    assert not challenge._has_ordered_rows(
        {"questions": []}, "questions", "question_id", ["q1"]
    )


def test_invalid_archive_json_root_returns_no_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """archive 非 object 根应在阶段反序列化和评分前停止。"""
    challenge = _load_challenge_module()
    snapshot_path = tmp_path / "snapshot.json"
    snapshot_path.write_text('{"blocks": []}', encoding="utf-8")
    monkeypatch.setattr(
        challenge.ce, "resolve_snapshot_path", lambda _doc, _runs: snapshot_path
    )
    archive_dir = tmp_path / "archive" / "D"
    archive_dir.mkdir(parents=True)
    (archive_dir / "chunks.json").write_text("[]", encoding="utf-8")
    for name in ("retrieved.json", "truncated_context.json", "scored.json"):
        (archive_dir / name).write_text("{}", encoding="utf-8")
    (archive_dir.parent / "summary.json").write_text("{}", encoding="utf-8")

    report = challenge.run_challenge(
        dataset_path=challenge.ce.DEFAULT_DATASET,
        runs_dir=tmp_path,
        archive_dir=archive_dir,
    )

    assert report["status"] == "invalid_archive"
    assert report["scores"] is None
