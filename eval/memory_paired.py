"""离线同题配对对比真实历史版本 c4ae3db 与 208dbaa 的本地记忆选取策略。

通过 `git archive <rev> backend/src` 导出到临时目录，并在独立子进程中以
`PYTHONPATH` 指向该目录执行真实 `plan_memory`，同时校验加载文件路径与 SHA-256。
另附「仅最近 5 轮窗口」作为朴素对照（明确区分于旧生产方案 c4ae3db）。
不使用外部模型、网络或数据库，stdout 仅输出合法 JSON。
"""

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent
REPO_ROOT = BASE.parent
DATASETS_DIR = BASE / "datasets"

OLD_REV = "c4ae3db"
NEW_REV = "208dbaa"
NAIVE_POLICY = "naive_last_five"

DEV_SPLITS = ("check", "holdout", "paper", "field")
BLIND_SPLITS = ("blind",)

RECENT = ("列一下论文的章节。", "给第二节换个通俗的标题。")
NAIVE_WINDOW_ROUNDS = 5
MEMORY_RELPATH = "backend/src/quill_agent/agent/memory.py"
RETRIEVAL_RELPATH = "backend/src/quill_agent/agent/retrieval.py"

_WORKER_CODE = """
import hashlib
import inspect
import json
import sys
from pathlib import Path

from quill_agent.agent import memory, retrieval

src_root = Path(sys.argv[1]).resolve()
mem_file = Path(inspect.getfile(memory)).resolve()
ret_file = Path(inspect.getfile(retrieval)).resolve()
if not mem_file.is_relative_to(src_root):
    raise RuntimeError(f"memory 模块来源异常: {mem_file}")
if not ret_file.is_relative_to(src_root):
    raise RuntimeError(f"retrieval 模块来源异常: {ret_file}")

payload = json.loads(sys.stdin.read())
recent_pad = payload["recent"]
cases = payload["cases"]
has_gate = hasattr(memory, "needs_older_context")
predictions = {}
gate_open = {}
for case in cases:
    questions = [*case["older"], *recent_pad]
    turns = [
        memory.PastTurn(str(idx), q, f"第 {idx + 1} 轮的候选答案 [E1]。")
        for idx, q in reversed(list(enumerate(questions)))
    ]
    plan = memory.plan_memory(case["query"], turns, {"enabled": True, "brief": ""})
    predictions[case["id"]] = sorted(int(turn.message_id) for turn in plan.recalled)
    gate_open[case["id"]] = bool(memory.needs_older_context(case["query"])) if has_gate else None

print(
    json.dumps(
        {
            "memory_file": str(mem_file),
            "retrieval_file": str(ret_file),
            "memory_sha256": hashlib.sha256(mem_file.read_bytes()).hexdigest(),
            "retrieval_sha256": hashlib.sha256(ret_file.read_bytes()).hexdigest(),
            "has_gate": has_gate,
            "predictions": predictions,
            "gate_open": gate_open,
        },
        ensure_ascii=False,
    )
)
"""


def _run_git(args: Sequence[str], *, repo: Path) -> bytes:
    git_bin = shutil.which("git")
    if git_bin is None:
        raise RuntimeError("未找到 git 可执行文件，无法通过 git archive 导出历史版本策略")
    proc = subprocess.run(
        [git_bin, "-C", str(repo), *args],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip() or "未知错误"
        raise RuntimeError(f"git {' '.join(args)} 失败: {detail}")
    return proc.stdout


def _verify_worker_payload(
    payload: dict[str, Any],
    *,
    src_dir: Path,
    expected_mem_sha: str,
    expected_ret_sha: str,
    expected_ids: set[str],
) -> None:
    mem_file = Path(payload["memory_file"]).resolve()
    ret_file = Path(payload["retrieval_file"]).resolve()
    resolved_src = src_dir.resolve()
    if not mem_file.is_relative_to(resolved_src) or not ret_file.is_relative_to(resolved_src):
        raise RuntimeError(f"子进程未从导出目录加载代码: {mem_file}, {ret_file}")
    if payload["memory_sha256"] != expected_mem_sha:
        raise RuntimeError("memory.py 校验和与目标 git 提交不一致")
    if payload["retrieval_sha256"] != expected_ret_sha:
        raise RuntimeError("retrieval.py 校验和与目标 git 提交不一致")
    if set(payload["predictions"]) != expected_ids:
        raise RuntimeError("子进程返回的题号集合与输入不一致")


def run_revision(
    rev: str,
    cases: Sequence[dict[str, Any]],
    *,
    repo: Path = REPO_ROOT,
) -> dict[str, Any]:
    """用 git archive 导出指定提交的 backend/src，并在隔离 PYTHONPATH 子进程运行真实策略。"""
    commit = _run_git(["rev-parse", "--verify", f"{rev}^{{commit}}"], repo=repo).decode().strip()
    mem_blob = _run_git(["show", f"{commit}:{MEMORY_RELPATH}"], repo=repo)
    ret_blob = _run_git(["show", f"{commit}:{RETRIEVAL_RELPATH}"], repo=repo)
    expected_mem_sha = hashlib.sha256(mem_blob).hexdigest()
    expected_ret_sha = hashlib.sha256(ret_blob).hexdigest()
    archive_bytes = _run_git(["archive", "--format=tar", commit, "backend/src"], repo=repo)

    with tempfile.TemporaryDirectory(prefix="memory-paired-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes)) as archive:
            archive.extractall(tmp, filter="data")
        src_dir = (Path(tmp) / "backend" / "src").resolve()
        env = {key: val for key, val in os.environ.items() if key != "PYTHONPATH"}
        env["PYTHONPATH"] = str(src_dir)
        env["PYTHONNOUSERSITE"] = "1"
        env["QUILL_QA_NO_DOTENV"] = "1"
        worker_input = json.dumps(
            {"recent": list(RECENT), "cases": list(cases)}, ensure_ascii=False
        )
        proc = subprocess.run(
            [sys.executable, "-c", _WORKER_CODE, str(src_dir)],
            input=worker_input,
            text=True,
            capture_output=True,
            cwd=tmp,
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"运行提交 {rev} 子进程失败: {proc.stderr.strip()}")
        payload = json.loads(proc.stdout)
        _verify_worker_payload(
            payload,
            src_dir=src_dir,
            expected_mem_sha=expected_mem_sha,
            expected_ret_sha=expected_ret_sha,
            expected_ids={case["id"] for case in cases},
        )

    return {
        "ref": rev,
        "commit": commit,
        "memory_path": MEMORY_RELPATH,
        "memory_sha256": expected_mem_sha,
        "retrieval_sha256": expected_ret_sha,
        "has_gate": bool(payload["has_gate"]),
        "source_verified": True,
        "predictions": payload["predictions"],
        "gate_open": payload["gate_open"],
    }


def load_split(
    split: str, *, datasets_dir: Path = DATASETS_DIR
) -> tuple[list[dict[str, Any]], str]:
    """读取并校验单个冻结评测集，返回题目列表与原始文件 SHA-256。"""
    path = datasets_dir / f"memory-{split}.v1.json"
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    cases = json.loads(raw)
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{path.name} 需要非空题目列表")
    seen: set[str] = set()
    for case in cases:
        cid = case["id"]
        if cid in seen:
            raise ValueError(f"{path.name} 存在重复题号: {cid}")
        seen.add(cid)
        older = case["older"]
        expected = case["expected"]
        if len(set(expected)) != len(expected) or not set(expected).issubset(range(len(older))):
            raise ValueError(f"{path.name} 题目 {cid} 含越界或重复标注位置")
    return cases, digest


def naive_last_five(older_len: int) -> list[int]:
    """朴素对照：仅保留最近 5 轮（含 2 轮近期对话，故取 older 末尾至多 3 条）。"""
    older_slots = max(0, NAIVE_WINDOW_ROUNDS - len(RECENT))
    return list(range(max(0, older_len - older_slots), older_len))


def classify_reason(
    expected: Sequence[int],
    old_pred: Sequence[int],
    new_pred: Sequence[int],
    gate_open: bool | None,
) -> tuple[str, str]:
    """按整组全对结果与回指门控状态，把每题归入互斥且完备的原因分组。"""
    exp, old, new = set(expected), set(old_pred), set(new_pred)
    old_ok, new_ok = old == exp, new == exp
    gated = gate_open is False

    if new_ok and not old_ok:
        outcome = "win"
        if not exp:
            reason = "win:gate_blocked_negative" if gated else "win:recall_cleared_negative"
        else:
            reason = "win:pruned_extra_fp" if new < old else "win:recall_improved_positive"
    elif old_ok and not new_ok:
        outcome = "loss"
        if not exp:
            reason = "loss:new_false_alarm"
        elif gated:
            reason = "loss:gate_blocked_positive"
        else:
            reason = "loss:dropped_tp" if new < old else "loss:ranking_changed"
    else:
        outcome = "tie"
        if old_ok and new_ok:
            reason = "tie:both_exact_negative" if not exp else "tie:both_exact_positive"
        elif not exp:
            reason = "tie:both_wrong_negative"
        elif gated:
            reason = "tie:both_wrong_gate_blocked_positive"
        else:
            reason = "tie:both_wrong_same_pred" if old == new else "tie:both_wrong_diff_pred"
    return outcome, reason


def summarize_policy(rows: Sequence[dict[str, Any]], policy: str, *, role: str) -> dict[str, Any]:
    """计算单个策略的整组全对、微平均 P/R/F1、负例误激活及各明确分母。"""
    tp = fp = fn = exact = complete_pos = pos_q = neg_q = neg_fa = 0
    for row in rows:
        actual, expected = set(row[policy]), set(row["expected"])
        tp += len(actual & expected)
        fp += len(actual - expected)
        fn += len(expected - actual)
        exact += int(actual == expected)
        if expected:
            pos_q += 1
            complete_pos += int(expected <= actual)
        else:
            neg_q += 1
            neg_fa += int(bool(actual))
    questions = len(rows)
    selected = tp + fp
    expected_items = tp + fn
    f1_denom = selected + expected_items
    return {
        "role": role,
        "exact_sets": exact,
        "questions": questions,
        "exact_rate": round(exact / questions, 6) if questions else None,
        "complete_positive": complete_pos,
        "positive_questions": pos_q,
        "complete_positive_rate": round(complete_pos / pos_q, 6) if pos_q else None,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "selected_items": selected,
        "expected_items": expected_items,
        "micro_precision": round(tp / selected, 6) if selected else None,
        "micro_recall": round(tp / expected_items, 6) if expected_items else None,
        "micro_f1": round(2 * tp / f1_denom, 6) if f1_denom else None,
        "negative_false_alarms": neg_fa,
        "negative_questions": neg_q,
        "negative_false_alarm_rate": round(neg_fa / neg_q, 6) if neg_q else None,
    }


def paired_comparison(
    rows: Sequence[dict[str, Any]], baseline: str, candidate: str
) -> dict[str, Any]:
    """按题配对统计候选策略相对基线策略在整组全对上的胜/平/负。"""
    wins = losses = both_exact = both_wrong = 0
    for row in rows:
        exp = set(row["expected"])
        base_ok = set(row[baseline]) == exp
        cand_ok = set(row[candidate]) == exp
        if cand_ok and not base_ok:
            wins += 1
        elif base_ok and not cand_ok:
            losses += 1
        elif cand_ok:
            both_exact += 1
        else:
            both_wrong += 1
    ties = both_exact + both_wrong
    return {
        "baseline": baseline,
        "candidate": candidate,
        "denominator_questions": len(rows),
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "ties_both_exact": both_exact,
        "ties_both_wrong": both_wrong,
        "net_exact_delta": wins - losses,
    }


def _denominators(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    pos_q = sum(1 for row in rows if row["expected"])
    return {
        "questions": len(rows),
        "positive_questions": pos_q,
        "negative_questions": len(rows) - pos_q,
        "expected_items": sum(len(row["expected"]) for row in rows),
    }


def _group_reasons(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    buckets: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        buckets[row["reason"]].append(row["id"])
    ordered = sorted(buckets.items(), key=lambda item: (-len(item[1]), item[0]))
    return {
        reason: {
            "count": len(ids),
            "denominator_questions": len(rows),
            "ids": ids,
        }
        for reason, ids in ordered
    }


def _slice_summary(rows: Sequence[dict[str, Any]], old_rev: str, new_rev: str) -> dict[str, Any]:
    return {
        "denominators": _denominators(rows),
        "policies": {
            NAIVE_POLICY: summarize_policy(
                rows, NAIVE_POLICY, role="naive_baseline_not_old_production"
            ),
            old_rev: summarize_policy(rows, old_rev, role="old_production_local"),
            new_rev: summarize_policy(rows, new_rev, role="current_production_local"),
        },
        "paired": paired_comparison(rows, old_rev, new_rev),
    }


def _build_suite(
    splits: Sequence[str],
    cases_by_split: dict[str, list[dict[str, Any]]],
    sha_by_split: dict[str, str],
    old_run: dict[str, Any],
    new_run: dict[str, Any],
    *,
    old_rev: str,
    new_rev: str,
    include_by_kind: bool = False,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for split in splits:
        for case in cases_by_split[split]:
            cid = case["id"]
            expected = sorted(case["expected"])
            old_pred = old_run["predictions"][cid]
            new_pred = new_run["predictions"][cid]
            gate = new_run["gate_open"][cid]
            outcome, reason = classify_reason(expected, old_pred, new_pred, gate)
            rows.append(
                {
                    "id": cid,
                    "split": split,
                    "kind": case.get("kind"),
                    "expected": expected,
                    NAIVE_POLICY: naive_last_five(len(case["older"])),
                    old_rev: old_pred,
                    new_rev: new_pred,
                    "gate_open_candidate": gate,
                    "outcome": outcome,
                    "reason": reason,
                }
            )
    suite: dict[str, Any] = {
        "splits": list(splits),
        "split_sha256": {split: sha_by_split[split] for split in splits},
        **_slice_summary(rows, old_rev, new_rev),
        "reason_groups": _group_reasons(rows),
    }
    if len(splits) > 1:
        suite["by_split"] = {
            split: _slice_summary([r for r in rows if r["split"] == split], old_rev, new_rev)
            for split in splits
        }
    if include_by_kind:
        kinds = sorted({r["kind"] for r in rows if r["kind"] is not None})
        suite["by_kind"] = {
            kind: _slice_summary([r for r in rows if r["kind"] == kind], old_rev, new_rev)
            for kind in kinds
        }
    suite["predictions"] = rows
    return suite


def evaluate(
    *,
    old_rev: str = OLD_REV,
    new_rev: str = NEW_REV,
    repo: Path = REPO_ROOT,
    datasets_dir: Path = DATASETS_DIR,
) -> dict[str, Any]:
    """在冻结的 dev104 与 blind40 上分别执行真实历史版本与当前版本的同题配对评测。"""
    all_splits = (*DEV_SPLITS, *BLIND_SPLITS)
    cases_by_split: dict[str, list[dict[str, Any]]] = {}
    sha_by_split: dict[str, str] = {}
    flat_cases: list[dict[str, Any]] = []
    for split in all_splits:
        cases, digest = load_split(split, datasets_dir=datasets_dir)
        cases_by_split[split] = cases
        sha_by_split[split] = digest
        flat_cases.extend(cases)
    if len({c["id"] for c in flat_cases}) != len(flat_cases):
        raise ValueError("跨数据切片存在重复题号")

    old_run = run_revision(old_rev, flat_cases, repo=repo)
    new_run = run_revision(new_rev, flat_cases, repo=repo)

    def _source_meta(run: dict[str, Any], role: str, label: str) -> dict[str, Any]:
        return {
            "ref": run["ref"],
            "commit": run["commit"],
            "role": role,
            "label": label,
            "memory_path": run["memory_path"],
            "memory_sha256": run["memory_sha256"],
            "retrieval_sha256": run["retrieval_sha256"],
            "has_gate": run["has_gate"],
            "source_verified": run["source_verified"],
        }

    return {
        "protocol": {
            "description": (
                f"离线同题配对对比真实提交 {old_rev} 与 {new_rev} 的本地记忆选取策略，"
                "另附仅最近5轮窗口作为朴素对照（非旧生产方案）。"
            ),
            "recent_padding_rounds": len(RECENT),
            "naive_window_rounds": NAIVE_WINDOW_ROUNDS,
            "naive_older_slots": max(0, NAIVE_WINDOW_ROUNDS - len(RECENT)),
            "model_or_network_used": False,
            "thresholds_tuned": False,
        },
        "sources": {
            old_rev: _source_meta(old_run, "old_production_local", f"旧生产本地策略 ({old_rev})"),
            new_rev: _source_meta(
                new_run, "current_production_local", f"当前生产本地策略 ({new_rev})"
            ),
            NAIVE_POLICY: {
                "role": "naive_baseline_not_old_production",
                "label": "朴素对照：仅最近5轮窗口（含2轮近期对话+至多3条旧提问，非旧生产方案）",
            },
        },
        "datasets": {
            "dev_104": _build_suite(
                DEV_SPLITS,
                cases_by_split,
                sha_by_split,
                old_run,
                new_run,
                old_rev=old_rev,
                new_rev=new_rev,
            ),
            "blind_40": _build_suite(
                BLIND_SPLITS,
                cases_by_split,
                sha_by_split,
                old_run,
                new_run,
                old_rev=old_rev,
                new_rev=new_rev,
                include_by_kind=True,
            ),
        },
    }


def main(argv: Sequence[str] | None = None) -> None:
    """命令行入口：仅向 stdout 输出完整评测 JSON。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-rev", default=OLD_REV)
    parser.add_argument("--new-rev", default=NEW_REV)
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--datasets-dir", type=Path, default=DATASETS_DIR)
    args = parser.parse_args(argv)
    report = evaluate(
        old_rev=args.old_rev,
        new_rev=args.new_rev,
        repo=args.repo,
        datasets_dir=args.datasets_dir,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
