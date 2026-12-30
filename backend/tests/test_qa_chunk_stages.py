"""用微型合成快照检查 QA 审计凭据，避免依赖真实语料。"""

import json
import sys
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from test_chunking_eval import _build_mini_snapshot_and_dataset, _load_eval_module

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from qa_lib import attachment_summary, cases_performance, coverage_plan  # noqa: E402
from qa_lib.case_registry import case_index, project_cases, write_cases  # noqa: E402
from qa_lib.cli import main  # noqa: E402
from qa_lib.coverage_v1 import expected_groups  # noqa: E402
from qa_lib.parsers import parse_eval_metrics  # noqa: E402
from qa_lib.runner import SelectionRequest, build_plan, execute_plan  # noqa: E402

type Row = dict[str, Any]


@pytest.fixture
def pipe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Row:
    """同一次四策略 QA 的内存报告。"""
    mod = _load_eval_module()
    runs, dataset = _build_mini_snapshot_and_dataset(tmp_path)
    plan = expected_groups()["chunking"][0]
    data = json.loads(dataset.read_bytes())
    answer, skipped = data["questions"]
    data["questions"] = [
        (answer if i <= plan["eligible"] else skipped) | {"id": f"q{i:02d}-synthetic"}
        for i in range(1, plan["total_trials"] + 1)
    ]
    dataset = tmp_path / "eval/datasets/chunking-pilot.v1.json"
    dataset.parent.mkdir(parents=True)
    dataset.write_text(json.dumps(data))
    hashes = mod.input_fingerprints(dataset, runs)
    monkeypatch.setattr(cases_performance, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cases_performance, "PILOT", hashes["dataset_sha256"])
    monkeypatch.setattr(cases_performance, "PILOT_SNAPSHOTS", hashes["snapshots_sha256"])
    out = tmp_path / "out"
    assert (
        mod.main(
            [
                "--dataset",
                str(dataset),
                "--runs-dir",
                str(runs),
                "--out-dir",
                str(out),
                "--qa-stdout",
            ]
        )
        == 0
    )
    assert not out.exists()
    return json.loads(capsys.readouterr().out)


def test_chunk_stage_signals_follow_real_pipeline(pipe: Row) -> None:
    """逐策略保留实际候选、预算与原榜命中，不复制文本。"""
    assert list(pipe["stage_signals"]) == list("ABCD")
    for key, signals in pipe["stage_signals"].items():
        score = pipe["strategies"][key]
        assert len(signals["chunks"]["parent_slots"]) == score["metrics"]["chunk_count"]
        answer = score["answer_questions"][0]
        assert len(signals["retrieved"][0]["hits"]) == answer["retrieved_count"]
        context = signals["truncated"][0]
        assert sum(item["tokens"] for item in context["items"]) == answer["used_tokens"]
        assert signals["scored"][0]["hit_ranks"][0] == answer["first_hit_rank"]
        assert signals["scored"][-1]["status"] == "skipped"
        assert "Blaris" not in json.dumps(signals)


def test_chunk_stage_attachment(pipe: Row, tmp_path: Path) -> None:
    """只把审计凭据写入受控附件，索引只保留摘要。"""
    detail = project_cases("chunking", json.dumps(pipe).encode())
    assert detail["reason"] is None
    (tmp_path / "artifacts").mkdir()
    index = write_cases(detail, tmp_path, 1)
    assert "stage_audit" not in index and len(index["stage_audit_sha256"]) == 64
    raw = (tmp_path / index["path"]).read_text()
    assert all(token not in raw for token in ("Blaris", "rv32imc", "synthetic", str(tmp_path)))
    audit = json.loads(raw)["stage_audit"]
    assert audit["purpose"] == "audit_only"
    assert audit["not_run"] == dict.fromkeys(("rerank", "answer", "judge"), "not_run")
    for variant in audit["variants"]:
        stages = variant["stages"]
        assert [s["stage"] for s in stages] == ["chunks", "retrieved", "truncated", "scored"]
        assert all(b["previous"] == a["sha256"] for a, b in pairwise(stages))


@pytest.mark.parametrize("field", ["text", "question", "author", "error", "path"])
def test_chunk_stage_no_free_text(pipe: Row, tmp_path: Path, field: str) -> None:
    """拒绝管道和写盘边界的自由文本，连不完整文件都不产生。"""
    detail = project_cases("chunking", json.dumps(pipe).encode())
    pipe["stage_signals"]["D"]["retrieved"][0]["hits"][0][field] = "/private/marker"
    rejected = project_cases("chunking", json.dumps(pipe).encode())
    assert rejected["reason"] == "invalid_report" and not rejected["groups"]
    assert "marker" not in json.dumps(rejected)
    detail["stage_audit"]["variants"][0]["stages"][0]["data"][field] = "/private/marker"
    (tmp_path / "artifacts").mkdir()
    with pytest.raises(ValueError):
        write_cases(detail, tmp_path, 1)
    assert not list((tmp_path / "artifacts").iterdir())


@pytest.mark.parametrize("field", ["rank", "slot", "tokens"])
def test_chunk_stage_rejects_inconsistent_candidates(pipe: Row, field: str) -> None:
    """类型、父子留存和计费都必须与候选一致。"""
    hit = pipe["stage_signals"]["D"]["retrieved"][0]["hits"][0]
    hit[field] = True if field == "rank" else hit[field] + 1
    assert project_cases("chunking", json.dumps(pipe).encode())["reason"] == "invalid_report"


@pytest.fixture
def package(pipe: Row, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """隔离合成计划和指标词表，用真实 QA 执行器封包。"""
    plans = expected_groups()
    for plan in plans["chunking"]:
        plan["dataset_sha256"] = pipe["dataset_sha256"]
    monkeypatch.setattr(coverage_plan, "expected_groups", lambda: plans)
    baseline = tmp_path / "registry.json"
    args = build_plan(SelectionRequest(evals=("chunking",)), repo_root=tmp_path)
    (step,) = args.steps
    assert step.eval_spec
    entry = {"id": step.eval_spec.baseline_id, "metrics": parse_eval_metrics("chunking", pipe)}
    baseline.write_text(json.dumps({"entries": [entry]}))
    monkeypatch.setattr(attachment_summary, "BASELINE_PATH", baseline)
    command = (
        sys.executable,
        str(ROOT / "eval/chunking_eval.py"),
        "--qa-stdout",
        "--dataset",
        str(tmp_path / "eval/datasets/chunking-pilot.v1.json"),
        "--runs-dir",
        str(tmp_path / "hybrid"),
    )
    step = replace(step, missing_prerequisites=(), command=command)
    rc, report = execute_plan(
        replace(args, steps=(step,)), out_root=tmp_path / "qa", repo_root=tmp_path
    )
    assert rc == 0
    return Path(report["summary_json"])


def test_chunk_stage_independent_read(package: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """新包兼容原入口，独立审计要求所有策略、阶段和复算指标。"""
    assert main(["attachments", str(package), "--json"]) == 0
    capsys.readouterr()
    assert main(["attachments", str(package), "--require-chunk-stages", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["chunk_stages"]["purpose"] == "audit_only"
    assert list(result["chunk_stages"]["variants"]) == list("ABCD")


def _mutate(detail: Row, fault: str) -> None:
    audit = detail["stage_audit"]
    stages = audit["variants"][0]["stages"]
    if fault == "digest":
        stages[0]["sha256"] = "0" * 64
    elif fault == "order":
        stages.reverse()
    elif fault == "missing":
        stages.pop()
    elif fault == "binding":
        stages[1]["previous"] = audit["variants"][1]["stages"][0]["sha256"]
    elif fault == "invented":
        audit["not_run"]["answer"] = "passed"
    elif fault == "skip":
        del audit["not_run"]["judge"]
    elif fault == "variant":
        audit["variants"].pop()
    else:
        del detail["stage_audit"]


@pytest.mark.parametrize(
    ("fault", "code"),
    [
        ("digest", "stage_digest"),
        ("order", "stage_order"),
        ("missing", "missing_stage"),
        ("binding", "stage_binding"),
        ("invented", "stage_status"),
        ("skip", "stage_status"),
        ("variant", "stage_binding"),
        ("legacy", "missing_stage"),
    ],
)
def test_chunk_stage_fault_codes(
    package: Path, capsys: pytest.CaptureFixture[str], fault: str, code: str
) -> None:
    """重算外层摘要也不能掩盖错序、漏项、错绑、伪造与旧包缺证。"""
    summary = json.loads(package.read_bytes())
    step = summary["steps"][0]
    path = package.parent / step["case_summary"]["path"]
    detail = json.loads(path.read_bytes())
    _mutate(detail, fault)
    path.write_text(json.dumps(detail))
    step["case_summary"] = case_index(detail, path.read_bytes(), 1)
    package.write_text(json.dumps(summary))
    if fault == "legacy":
        assert main(["attachments", str(package), "--json"]) == 0
        capsys.readouterr()
    assert main(["attachments", str(package), "--require-chunk-stages", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["issues"] == [code]


def test_chunk_stage_repeatable_data_and_unique_run(pipe: Row) -> None:
    """同份信号重复投影时，审计链可比，台账运行绑定不可互换。"""
    raw = json.dumps(pipe).encode()
    a, b = [project_cases("chunking", raw)["stage_audit"]["variants"] for _ in range(2)]
    for left, right in zip(a, b, strict=True):
        assert left["stages"] == right["stages"]
        assert left["binding"] != right["binding"]


def test_chunk_stage_mismatched_totals(package: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """两份指标一起修改也不能绕过独立逐题复算。"""
    summary = json.loads(package.read_bytes())
    step = summary["steps"][0]
    step["metrics"][0]["value"] = 0
    path = package.parent / step["case_summary"]["path"]
    metrics = path.with_name("metrics.json")
    metrics.write_text(json.dumps({"name": step["name"], "metrics": step["metrics"]}))
    package.write_text(json.dumps(summary))
    assert main(["attachments", str(package), "--require-chunk-stages", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["issues"] == ["metric_mismatch"]


def test_chunk_stage_rejects_cross_strategy_task(pipe: Row) -> None:
    """不同变体即使逐题得分相同也不能交换关联。"""
    signals = pipe["stage_signals"]
    signals["A"]["scored"][0]["task"] = signals["B"]["scored"][0]["task"]
    assert project_cases("chunking", json.dumps(pipe).encode())["reason"] == "invalid_report"


def test_chunk_stage_rejects_missing_variant_before_write(pipe: Row, tmp_path: Path) -> None:
    """台账和凭据同时少同一策略时，在生成目录之前拦截。"""
    detail = project_cases("chunking", json.dumps(pipe).encode())
    detail["groups"].pop()
    detail["stage_audit"]["variants"].pop()
    (tmp_path / "artifacts").mkdir()
    with pytest.raises(ValueError):
        write_cases(detail, tmp_path, 1)
    assert not list((tmp_path / "artifacts").iterdir())
