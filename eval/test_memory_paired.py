"""eval/memory_paired.py 的离线测试：验证真实 git archive 来源、指标口径、纯 JSON 输出与错误门禁。"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import memory_paired as mp


def _assert_policy_invariants(policy: dict[str, Any], denom: dict[str, int]) -> None:
    assert policy["questions"] == denom["questions"]
    assert policy["positive_questions"] == denom["positive_questions"]
    assert policy["negative_questions"] == denom["negative_questions"]
    assert policy["expected_items"] == denom["expected_items"]
    assert policy["tp"] + policy["fp"] == policy["selected_items"]
    assert policy["tp"] + policy["fn"] == policy["expected_items"]

    if policy["selected_items"]:
        assert policy["micro_precision"] == pytest.approx(
            policy["tp"] / policy["selected_items"], abs=1e-6
        )
    else:
        assert policy["micro_precision"] is None

    if policy["expected_items"]:
        assert policy["micro_recall"] == pytest.approx(
            policy["tp"] / policy["expected_items"], abs=1e-6
        )
    else:
        assert policy["micro_recall"] is None

    f1_denom = policy["selected_items"] + policy["expected_items"]
    if f1_denom:
        assert policy["micro_f1"] == pytest.approx(2 * policy["tp"] / f1_denom, abs=1e-6)
    else:
        assert policy["micro_f1"] is None


def test_evaluate_real_revisions_dev_and_blind() -> None:
    """在真实提交 c4ae3db 与 208dbaa 上运行冻结测试集，核对来源与全套指标不变量。"""
    report = mp.evaluate()

    assert report["protocol"]["model_or_network_used"] is False
    assert report["protocol"]["thresholds_tuned"] is False

    old_src = report["sources"][mp.OLD_REV]
    new_src = report["sources"][mp.NEW_REV]
    naive_src = report["sources"][mp.NAIVE_POLICY]
    assert old_src["source_verified"] is True
    assert new_src["source_verified"] is True
    assert old_src["commit"] != new_src["commit"]
    assert old_src["memory_sha256"] != new_src["memory_sha256"]
    assert old_src["has_gate"] is False
    assert new_src["has_gate"] is True
    assert naive_src["role"] == "naive_baseline_not_old_production"

    expected_sizes = {"dev_104": (104, 70, 34, 84), "blind_40": (40, 25, 15, 33)}
    for suite_key, (q_cnt, pos_cnt, neg_cnt, item_cnt) in expected_sizes.items():
        suite = report["datasets"][suite_key]
        denom = suite["denominators"]
        assert (
            denom["questions"],
            denom["positive_questions"],
            denom["negative_questions"],
            denom["expected_items"],
        ) == (q_cnt, pos_cnt, neg_cnt, item_cnt)

        for key in (mp.NAIVE_POLICY, mp.OLD_REV, mp.NEW_REV):
            _assert_policy_invariants(suite["policies"][key], denom)

        paired = suite["paired"]
        assert paired["denominator_questions"] == q_cnt
        assert paired["wins"] + paired["losses"] + paired["ties"] == q_cnt
        assert paired["ties_both_exact"] + paired["ties_both_wrong"] == paired["ties"]
        exact_delta = (
            suite["policies"][mp.NEW_REV]["exact_sets"]
            - suite["policies"][mp.OLD_REV]["exact_sets"]
        )
        assert paired["net_exact_delta"] == paired["wins"] - paired["losses"] == exact_delta

        grouped_ids = [cid for group in suite["reason_groups"].values() for cid in group["ids"]]
        pred_ids = [row["id"] for row in suite["predictions"]]
        assert len(grouped_ids) == len(pred_ids) == q_cnt
        assert set(grouped_ids) == set(pred_ids)

    assert set(report["datasets"]["dev_104"]["by_split"]) == set(mp.DEV_SPLITS)
    assert len(report["datasets"]["blind_40"]["by_kind"]) == 8


def test_cli_stdout_is_pure_json() -> None:
    """直接运行 eval/memory_paired.py 时 stdout 只能是合法 JSON。"""
    proc = subprocess.run(
        [sys.executable, str(mp.BASE / "memory_paired.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert set(data["datasets"]) == {"dev_104", "blind_40"}
    assert data["sources"][mp.OLD_REV]["source_verified"] is True
    assert data["sources"][mp.NEW_REV]["source_verified"] is True


def test_missing_git_raises_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """环境缺少 git 时必须明确报错，不得退回本地模拟。"""
    monkeypatch.setattr(mp.shutil, "which", lambda _cmd: None)
    with pytest.raises(RuntimeError, match="git"):
        mp.run_revision(mp.OLD_REV, [{"id": "q1", "older": ["a"], "query": "b", "expected": []}])


def test_non_git_dir_and_unknown_revision_raise_error(tmp_path: Path) -> None:
    """非 git 目录或无效提交哈希都应明确报错。"""
    sample = [{"id": "q1", "older": ["a"], "query": "b", "expected": []}]
    with pytest.raises(RuntimeError, match="git"):
        mp.run_revision(mp.OLD_REV, sample, repo=tmp_path)
    with pytest.raises(RuntimeError, match="git"):
        mp.run_revision("deadbeef0000", sample)


def test_source_verification_rejects_wrong_path_or_sha(tmp_path: Path) -> None:
    """子进程若未从导出目录加载或校验和不匹配，必须拒绝结果。"""
    src_dir = tmp_path / "backend" / "src"
    src_dir.mkdir(parents=True)
    mem_ok = src_dir / "memory.py"
    ret_ok = src_dir / "retrieval.py"
    mem_ok.write_text("", encoding="utf-8")
    ret_ok.write_text("", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("", encoding="utf-8")

    base_payload = {
        "memory_file": str(mem_ok),
        "retrieval_file": str(ret_ok),
        "memory_sha256": "aaa",
        "retrieval_sha256": "bbb",
        "predictions": {"q1": []},
    }
    mp._verify_worker_payload(
        base_payload,
        src_dir=src_dir,
        expected_mem_sha="aaa",
        expected_ret_sha="bbb",
        expected_ids={"q1"},
    )
    with pytest.raises(RuntimeError, match="导出目录"):
        mp._verify_worker_payload(
            {**base_payload, "memory_file": str(outside)},
            src_dir=src_dir,
            expected_mem_sha="aaa",
            expected_ret_sha="bbb",
            expected_ids={"q1"},
        )
    with pytest.raises(RuntimeError, match="校验和"):
        mp._verify_worker_payload(
            {**base_payload, "memory_sha256": "wrong"},
            src_dir=src_dir,
            expected_mem_sha="aaa",
            expected_ret_sha="bbb",
            expected_ids={"q1"},
        )


def test_reason_classification_and_zero_denominator_metrics() -> None:
    """覆盖胜/平/负原因分支及空选择时的 None 指标保护。"""
    assert mp.classify_reason([], [0], [], False) == ("win", "win:gate_blocked_negative")
    assert mp.classify_reason([], [0], [], True) == ("win", "win:recall_cleared_negative")
    assert mp.classify_reason([1], [0, 1], [1], True) == ("win", "win:pruned_extra_fp")
    assert mp.classify_reason([1], [0], [1], True) == ("win", "win:recall_improved_positive")
    assert mp.classify_reason([1], [1], [], False) == ("loss", "loss:gate_blocked_positive")
    assert mp.classify_reason([0, 1], [0, 1], [1], True) == ("loss", "loss:dropped_tp")
    assert mp.classify_reason([0, 1], [0, 1], [1, 2], True) == ("loss", "loss:ranking_changed")
    assert mp.classify_reason([], [], [0], True) == ("loss", "loss:new_false_alarm")
    assert mp.classify_reason([], [], [], False) == ("tie", "tie:both_exact_negative")
    assert mp.classify_reason([1], [1], [1], True) == ("tie", "tie:both_exact_positive")
    assert mp.classify_reason([1], [0], [], False) == (
        "tie",
        "tie:both_wrong_gate_blocked_positive",
    )

    rows = [{"expected": [0], "p": []}, {"expected": [1], "p": []}]
    summary = mp.summarize_policy(rows, "p", role="test")
    assert summary["micro_precision"] is None
    assert summary["micro_recall"] == 0.0
    assert summary["micro_f1"] == 0.0
    assert summary["negative_false_alarm_rate"] is None


def test_load_split_rejects_invalid_cases(tmp_path: Path) -> None:
    """非法标注位置与重复题号应在加载阶段直接报错。"""
    bad_idx = tmp_path / "memory-bad.v1.json"
    bad_idx.write_text(
        json.dumps([{"id": "q1", "older": ["x"], "query": "y", "expected": [2]}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="越界"):
        mp.load_split("bad", datasets_dir=tmp_path)

    dup = tmp_path / "memory-dup.v1.json"
    dup.write_text(
        json.dumps(
            [
                {"id": "q1", "older": ["x"], "query": "y", "expected": [0]},
                {"id": "q1", "older": ["x"], "query": "z", "expected": []},
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="重复"):
        mp.load_split("dup", datasets_dir=tmp_path)
