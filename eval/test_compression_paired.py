"""旧版 c4ae3db 与当前 208dbaa 压缩配对评测的离线单测与口径校验。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from compression_paired import (  # noqa: E402 引导 eval 目录路径后导入
    _LEGACY_WORKER,
    DEFAULT_DATASET,
    DEFAULT_OLD_COMMIT,
    DEFAULT_SNAPSHOT,
    DEFAULT_TOOLS,
    REPO_ROOT,
    STRATEGY_SPECS,
    _replay_current_case,
    _replay_legacy_commit,
    build_snapshot_record,
    run_paired_eval,
    verify_snapshot,
)


def _synthetic_tools_payload(path: Path) -> Path:
    """构造最小合成轨迹：验证旧版前缀截断目录与当前版本保留映射及去重差异。"""
    outline = "；".join(f"{j}.0 很长的章节标题占位说明" for j in range(1, 10))
    catalog = "\n".join(
        f"- file_id=f{i} | 文件名=paper_{i}.pdf | 解析=ready | 索引=ready | 页数=20 页\n"
        f"  章节大纲: {outline}"
        for i in range(6)
    )
    repeated_quote = "The key metric reaches 42.5% under standard SGD training protocol."
    long_chunk = ("Background context filler sentence. " * 220) + repeated_quote
    latest_chunk = "Latest unrelated search result. " * 320
    loc = {
        "file_id": "f1",
        "parse_revision": 1,
        "file_hash": "h1",
        "page": 3,
        "block_id": "b1",
        "line_start": 10,
        "line_end": 12,
        "quote": repeated_quote,
    }
    payload = {
        "files": {"f1": "doc_1"},
        "questions": {
            "q-synth": {
                "steps": 3,
                "registry": {
                    "next_index": 4,
                    "entries": [
                        {
                            "evidence_id": "E1",
                            "file_id": "f1",
                            "file_name": "paper_1.pdf",
                            "parse_revision": 1,
                            "source_locators": [loc],
                        },
                        {
                            "evidence_id": "E2",
                            "file_id": "f1",
                            "file_name": "paper_1.pdf",
                            "parse_revision": 1,
                            "source_locators": [loc],
                        },
                        {
                            "evidence_id": "E3",
                            "file_id": "f1",
                            "file_name": "paper_1.pdf",
                            "parse_revision": 1,
                            "source_locators": [{**loc, "page": 4, "quote": "Latest"}],
                        },
                    ],
                },
                "calls": [
                    {"step": 1, "name": "list_files", "args": {}, "output": catalog, "ids": []},
                    {
                        "step": 2,
                        "name": "search_project",
                        "args": {"query": "key metric 42.5% SGD"},
                        "output": f"[E1] paper_1.pdf｜第 3 页\n{long_chunk}",
                        "ids": ["E1"],
                    },
                    {
                        "step": 3,
                        "name": "search_project",
                        "args": {"query": "key metric 42.5% SGD"},
                        "output": f"[E2] paper_1.pdf｜第 3 页\n{long_chunk}",
                        "ids": ["E2"],
                    },
                    {
                        "step": 3,
                        "name": "read_file",
                        "args": {"file_id": "f1", "page": 4},
                        "output": f"[E3] paper_1.pdf｜第 4 页\n{latest_chunk}",
                        "ids": ["E3"],
                    },
                ],
            }
        },
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_missing_files_and_bad_commit_report_explicitly(tmp_path: Path) -> None:
    """缺少题库、工具轨迹或非法旧提交时应直接报错，绝不静默回退。"""
    missing = tmp_path / "does-not-exist.json"
    with pytest.raises(FileNotFoundError, match="历史工具轨迹快照"):
        run_paired_eval(dataset_path=DEFAULT_DATASET, tools_path=missing)

    with pytest.raises(FileNotFoundError, match="基准题库"):
        run_paired_eval(dataset_path=missing, tools_path=DEFAULT_TOOLS)

    synth = _synthetic_tools_payload(tmp_path / "tools.json")
    with pytest.raises(RuntimeError, match="无法归档旧版提交"):
        _replay_legacy_commit(
            repo_root=REPO_ROOT,
            old_commit="0000000deadbeef",
            tools_path=synth,
            questions_text={"q-synth": "What is the key metric?"},
        )


def test_legacy_isolated_import_differs_from_current_and_model_view(tmp_path: Path) -> None:
    """旧版通过临时归档隔离导入，并可区分纯压缩层与 _model_view 去重效果。"""
    synth_path = _synthetic_tools_payload(tmp_path / "synth-tools.json")
    question = "What is the key metric 42.5% under SGD?"
    legacy = _replay_legacy_commit(
        repo_root=REPO_ROOT,
        old_commit=DEFAULT_OLD_COMMIT,
        tools_path=synth_path,
        questions_text={"q-synth": question},
    )
    loaded = Path(legacy["loaded_graph_file"]).resolve()
    assert not loaded.is_relative_to(REPO_ROOT.resolve())
    legacy_row = legacy["questions"]["q-synth"]
    assert legacy_row["counters"]["steps_compressed"] >= 1
    assert legacy_row["counters"]["catalog_ids"] < legacy_row["counters"]["catalog_total"]
    legacy_text = "\n".join(m.get("content") or "" for m in legacy_row["final_messages"])
    assert "42.5%" in legacy_text  # 最新批次 E2 仍在，但早期 E1 已被 200 字前缀截断
    assert "42.5%" not in (legacy_row["final_messages"][5].get("content") or "")

    case = json.loads(synth_path.read_text(encoding="utf-8"))["questions"]["q-synth"]
    _, comp_only = _replay_current_case(
        case=case,
        question_text=question,
        sys_prompt="sys",
        raw_only=False,
        expanded_context=False,
        with_model_view=False,
    )
    _, with_view = _replay_current_case(
        case=case,
        question_text=question,
        sys_prompt="sys",
        raw_only=False,
        expanded_context=False,
        with_model_view=True,
    )
    assert comp_only["catalog_ids"] == comp_only["catalog_total"] > 0
    assert comp_only["aliases"] == 0
    assert with_view["aliases"] >= 1
    assert with_view["approx_tokens"] < comp_only["approx_tokens"]


def test_verify_snapshot_passes_and_rejects_tampering() -> None:
    """冻结数字复算记录应自洽通过，篡改类型、指纹、逐题数或差值时拒绝通过。"""
    snapshot = json.loads(DEFAULT_SNAPSHOT.read_text(encoding="utf-8"))
    checked = verify_snapshot(snapshot, dataset_path=DEFAULT_DATASET)
    assert checked["verified"] is True
    assert checked["kind"] == "frozen_recomputation_check"
    assert checked["strategies"]["c4ae3db"]["visible"] == 19
    assert checked["strategies"]["208dbaa_default"]["visible"] == 26
    assert checked["strategies"]["208dbaa_deep"]["visible"] == 27

    wrong_kind = deepcopy(snapshot)
    wrong_kind["kind"] = "offline_paired_replay"
    with pytest.raises(ValueError, match="快照类型不匹配"):
        verify_snapshot(wrong_kind, dataset_path=DEFAULT_DATASET)

    wrong_hash = deepcopy(snapshot)
    wrong_hash["source_meta"]["dataset_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="题库校验值不一致"):
        verify_snapshot(wrong_hash, dataset_path=DEFAULT_DATASET)

    tampered_row = deepcopy(snapshot)
    first_qid = next(iter(tampered_row["strategies"]["c4ae3db"]["questions"]))
    tampered_row["strategies"]["c4ae3db"]["questions"][first_qid]["approx_tokens"] += 1
    with pytest.raises(ValueError, match="聚合指标与逐题数字不一致"):
        verify_snapshot(tampered_row, dataset_path=DEFAULT_DATASET)

    tampered_delta = deepcopy(snapshot)
    tampered_delta["paired_deltas"]["208dbaa_default_vs_c4ae3db"]["visible_delta"] += 1
    with pytest.raises(ValueError, match="配对差值与逐题数字不一致"):
        verify_snapshot(tampered_delta, dataset_path=DEFAULT_DATASET)

    missing_strategy = deepcopy(snapshot)
    del missing_strategy["strategies"]["raw"]
    with pytest.raises(ValueError, match="策略集合不完整"):
        verify_snapshot(missing_strategy, dataset_path=DEFAULT_DATASET)


def test_cli_verify_snapshot_outputs_pure_json() -> None:
    """命令行 --verify-snapshot 只输出合法 JSON，不混入杂项日志。"""
    proc = subprocess.run(
        [sys.executable, str(EVAL_DIR / "compression_paired.py"), "--verify-snapshot"],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(proc.stdout)
    assert parsed["verified"] is True
    assert proc.stderr == ""


@pytest.mark.skipif(
    not DEFAULT_TOOLS.is_file(),
    reason="缺少本机未入库的 eval/report/context/tools.json",
)
def test_full_paired_replay_matches_snapshot_and_cli_contract() -> None:
    """完整配对重放应与冻结记录数字一致，并满足元数据、作用域声明与纯 JSON 输出约束。"""
    proc = subprocess.run(
        [sys.executable, str(EVAL_DIR / "compression_paired.py")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stderr == ""
    report: dict[str, Any] = json.loads(proc.stdout)

    for item in json.loads(DEFAULT_DATASET.read_bytes())["questions"]:
        assert item["question"] not in proc.stdout
        assert json.dumps(item["question"]) not in proc.stdout
    meta = report["meta"]
    assert meta["kind"] == "offline_paired_replay"
    assert meta["legacy_isolated_import"] is True
    assert meta["question_count"] == 14
    assert meta["answerable_count"] == 11
    assert meta["tool_call_count"] == 111
    assert "账单" in meta["estimation_disclaimer"]

    strategies = report["strategies"]
    assert list(strategies) == [spec.key for spec in STRATEGY_SPECS]
    assert strategies["c4ae3db"]["replay_scope"] == "compression_layer_only"
    assert strategies["c4ae3db"]["includes_model_view"] is False
    assert strategies["208dbaa_compress_default"]["replay_scope"] == "compression_layer_only"
    assert strategies["208dbaa_compress_default"]["includes_model_view"] is False
    assert strategies["208dbaa_default"]["replay_scope"] == "compression_plus_model_view"
    assert strategies["208dbaa_default"]["includes_model_view"] is True
    assert strategies["208dbaa_deep"]["replay_scope"] == "compression_plus_model_view"
    assert strategies["208dbaa_deep"]["includes_model_view"] is True

    # 核心实测基线断言（不放宽标准）
    assert strategies["raw"]["aggregate"]["visible"] == 28
    assert strategies["raw"]["aggregate"]["complete"] == 9
    assert strategies["c4ae3db"]["aggregate"]["visible"] == 19
    assert strategies["c4ae3db"]["aggregate"]["complete"] == 6
    assert strategies["c4ae3db"]["aggregate"]["approx_tokens"] == 217130
    assert strategies["c4ae3db"]["aggregate"]["catalog_ids"] == 71
    assert strategies["208dbaa_default"]["aggregate"]["visible"] == 26
    assert strategies["208dbaa_default"]["aggregate"]["complete"] == 9
    assert strategies["208dbaa_default"]["aggregate"]["approx_tokens"] == 234506
    assert strategies["208dbaa_default"]["aggregate"]["aliases"] == 171
    assert strategies["208dbaa_default"]["aggregate"]["anchor_marks"] == 57
    assert strategies["208dbaa_default"]["aggregate"]["catalog_ids"] == 456
    assert strategies["208dbaa_deep"]["aggregate"]["visible"] == 27
    assert strategies["208dbaa_deep"]["aggregate"]["complete"] == 9
    assert strategies["208dbaa_deep"]["aggregate"]["approx_tokens"] == 243570

    # 与冻结数字记录一致
    frozen = json.loads(DEFAULT_SNAPSHOT.read_text(encoding="utf-8"))
    rebuilt = build_snapshot_record(report)
    assert rebuilt == frozen


@pytest.mark.parametrize("payload", [b"", b"{}", b"not-json", None])
def test_legacy_input_errors_are_redacted(payload: bytes | None, tmp_path: Path) -> None:
    """空输入、缺题、解析失败或缺少参数应恒定报错，不展示题号或题文。"""
    tools = tmp_path / "tools.json"
    tools.write_text('{"questions":{"sk-sentinel":{"calls":[]}}}')
    args = [] if payload is None else [str(REPO_ROOT / "backend/src"), str(tools)]
    proc = subprocess.run(
        [sys.executable, "-B", "-c", _LEGACY_WORKER, *args],
        input=payload or b"",
        capture_output=True,
        check=False,
    )
    assert proc.returncode != 0 and not proc.stdout
    assert proc.stderr == b"invalid replay input\n"


def test_legacy_child_uses_pipe_and_drops_query(tmp_path: Path) -> None:
    """检查子进程的命令行和返回消息，不把查询传回父进程。"""
    synth_path = _synthetic_tools_payload(tmp_path / "tools.json")
    code = """
import sys
from compression_paired import DEFAULT_OLD_COMMIT,REPO_ROOT,_replay_legacy_commit
from pathlib import Path
marker="sk-"+"sentinel-query"
def audit(event,args):
    if event=="subprocess.Popen" and marker in str(args[1]):
        raise RuntimeError("query in argv")
sys.addaudithook(audit)
result=_replay_legacy_commit(repo_root=REPO_ROOT,old_commit=DEFAULT_OLD_COMMIT,tools_path=Path(sys.argv[1]),questions_text={"q-synth":marker})
assert marker not in str(result)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, str(synth_path)],
        cwd=EVAL_DIR,
        env={
            "PATH": os.defpath,
            "PYTHONPATH": str(REPO_ROOT / "backend/src"),
            "PYTHON_DOTENV_DISABLED": "1",
        },
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert not result.stdout and not result.stderr
