"""严格比较的历史指标补登 v1。只派生已核验的条目，不写回输入。"""

import hashlib
import json
import sys
from copy import deepcopy
from typing import Any

from qa_lib.catalog import BASELINE_PATH, REPO_ROOT

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.history_manifest import load_history

# 61e0e08 的算法与同期原始报告（SHA-256 按文件字节）。
# chunking/summary.json → strategies.D.metrics，两个均值均取 answer_scores。
# 66f558b468e48119f7b3ab249f6e8a14bc9a0235e354bef496c1fa905880c452
_COUNTS_V1 = {
    # 61e0e08 memory-check.v1.json 开发集按题去重后 18 条目标，与历史 note 的 12/18 一致。
    # memory-final.json 也报 matched=12/expected=18，但整组成绩 11 与归档 13 不同，
    # 不作基线替代（df614c501998a5ad70c062afee488143ce185286c75fc96cfd12f88c7338079f）。
    # 开发集 SHA-256
    # 33810f2cfd5f2a5942830636b62b108b16739d4757018c6745f57ef42f85be91
    "memory-check-v1": {"memory_recall": 18},
    # context/rank-replay.json rrf_rerank holdout/1800/current 仅可答题取均值 1757.7273。
    # 68002c0e639994513855c65ca446640f05c733abe604c9100f9f2ada1625f6e9
    "rank-replay-holdout-1800": {"holdout_1800_tokens": 11},
    "stage1-chunking-v1": {"strategy_d_mrr": 9, "strategy_d_ndcg": 9},
}

# --papers 在同一合成套件之后追加整行测试。合成项按独立题数计，不用论文行数。
# 61e0e08 annotation_eval.py 与 annotation-synthetic 的两项历史登记同源。
_EXTRA_V1 = {
    "annotation-papers": [
        {
            "key": "valid_hits",
            "label": "合成可标命中",
            "current": 15,
            "unit": "题",
            "denominator": 15,
            "direction": "higher_is_better",
        },
        {
            "key": "reject_hits",
            "label": "合成歧义正确拒绝",
            "current": 17,
            "unit": "题",
            "denominator": 17,
            "direction": "higher_is_better",
        },
    ],
    # context/memory-arena-blind.json → results.gated_semantic.exact_sets（40 题全体）。
    # f87305723311b00e9e3ae71e5e69038b0cfdaa74ec02fd4188a3e1724296febd
    "memory-arena-blind": [
        {
            "key": "gated_semantic_exact_sets",
            "label": "门控语义整组全对",
            "current": 27,
            "unit": "题",
            "denominator": 40,
            "direction": "higher_is_better",
        },
    ],
    # 61e0e08 reproduction_eval._sample_runs 断言同 4096 对向量的方差比等于维度。
    # 方差估计本身用 4095，自变量样本数为 4096；方向中性，严格门禁另查恒等式。
    "reproduction-docker": [
        {
            "key": "variance_ratio",
            "label": "未缩放/缩放方差比",
            "current": 64,
            "unit": "ratio",
            "denominator": 4096,
            "direction": "neutral",
        },
    ],
}

# fd64d560988b 的解析器显式写入 null。固定预跑机器报告指纹、脱敏指标组规范
# JSON 指纹，只给这一版输入补样本数。这里不提供基线值，也不改变实测值。
_LEGACY = {
    "memory-check-v1": (
        "98b6ad8b16b93d86ebe66c37813da96850347b322fec9ca174fe945237665823",
        "e3e790f12debfb736094225fcd173f12097d5aebdd84c6bc232597fd2f5fd7c9",
    ),
    "rank-replay-holdout-1800": (
        "1d9517ebeb97b0eff7f475d9ce56973b23131b83015bf72070f0a0a8ce5f5268",
        "6fbf4225d5d240aee316eb933c6c93cbcfad4abc05c21486be608384fe77efd8",
    ),
    "stage1-chunking-v1": (
        "7891ca0bcbff7e68d53d2bc89a10e09a6fba088fcf3ca0f0c9e43e382f907db4",
        "9f47232d227706063828f01d4d9a4d375a8897ed9ca7a3e5589293d765762527",
    ),
    "reproduction-docker": (
        "81dd06070cc62d18f6b912f3271e04b90ddc009a783e1415620f3ca76d8dc41e",
        "337fd40b12e40f95fb8f686238b91a9816c5c95d58210a382ca45de4dad7276d",
    ),
}


def _recover_step(step: dict[str, Any], entries: dict[str, Any]) -> dict[str, Any]:
    bid = step.get("baseline_id")
    if bid not in _LEGACY or bid not in entries:
        return step
    source = step.get("diagnostics", {}).get("machine_report")
    metrics = json.dumps(step.get("metrics"), sort_keys=True, separators=(",", ":")).encode()
    if not source or (source.get("sha256"), hashlib.sha256(metrics).hexdigest()) != _LEGACY[bid]:
        return step
    totals = {m["key"]: m["denominator"] for m in entries[bid]["metrics"]}
    return {
        **step,
        "metrics": [
            {**m, "denominator": totals[m["key"]]} if m["denominator"] is None else m
            for m in step["metrics"]
        ],
    }


def comparison_view(
    baselines: dict[str, Any], summary: dict[str, Any], strict: bool, failures: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """旧报告的普通对比保留旧展示；新报告按明确分母对齐。"""
    by_id = {e["id"]: e for e in baselines.get("entries", [])}
    selected = {
        s.get("baseline_id"): s for s in summary.get("steps", []) if s.get("kind") == "offline_eval"
    }
    targets = (
        by_id.keys()
        & selected.keys()
        & (_COUNTS_V1.keys() | (_EXTRA_V1.keys() if strict else set()))
    )
    if not targets:
        return by_id, summary
    originals = {e["id"]: e for e in load_history(BASELINE_PATH)["entries"]}
    for bid in sorted(targets):
        if json.dumps(by_id[bid], sort_keys=True) != json.dumps(originals[bid], sort_keys=True):
            if strict:
                failures.append(f"{bid}: 历史条目与登记版本不符")
                del by_id[bid]
            continue
        entry = deepcopy(by_id[bid])
        provided = {
            m.get("key")
            for m in selected[bid].get("metrics", [])
            if m.get("denominator") is not None
        }
        for metric in entry["metrics"]:
            if metric["key"] in _COUNTS_V1.get(bid, {}) and (strict or metric["key"] in provided):
                metric["denominator"] = _COUNTS_V1[bid][metric["key"]]
        if strict:
            entry["metrics"].extend(_EXTRA_V1.get(bid, []))
        by_id[bid] = entry
    git = summary.get("git", {})
    if strict and git.get("commit") == "fd64d560988b" and git.get("dirty") is False:
        summary = {**summary, "steps": [_recover_step(s, by_id) for s in summary["steps"]]}
    return by_id, summary
