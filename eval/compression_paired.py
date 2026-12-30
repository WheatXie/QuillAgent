"""在相同历史只读工具轨迹上配对评测旧版 c4ae3db 与当前 208dbaa 的真实压缩策略。

完全离线运行：不调用外部模型、不访问网络、不连接真实库，也不改写历史评测产物。
旧版通过 ``git archive backend/src`` 释放到临时目录并在隔离子进程中导入真实
``_observe_node``；新版也从固定提交导出，在隔离子进程中调用真实 ``_observe_node`` 与 ``_model_view``，
并拆出「仅重放压缩层」与「压缩层 + 模型可见副本」对照组。

``approx_tokens`` 仅估算逐轮重复传输的工具正文，不含系统提示词、工具定义与输出，
绝不等于厂商账单；固定轨迹重放只测证据可见性，不等同于模型真实引用答对率。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import Any, Literal, cast

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
for _path in (EVAL_DIR, REPO_ROOT / "backend" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from chunking_eval import (  # noqa: E402 引导 eval 目录路径后导入
    EvalDataset,
    QuestionItem,
    evaluate_evidence_sets,
    match_evidence_in_text,
    parse_dataset,
)
from quill_agent.agent.anchors import ANCHOR_NOTE  # noqa: E402 引导仓库源码路径后导入
from quill_agent.agent.compression import (  # noqa: E402 引导仓库源码路径后导入
    TOOL_CONTEXT_COMPRESS_CHARS,
    split_evidence_sections,
)
from quill_agent.agent.graph import (  # noqa: E402 引导仓库源码路径后导入
    AgentState,
    _build_system_prompt,
    _model_view,
    _observe_node,
)
from quill_agent.model_providers.client import ToolCallPayload, ToolChatMessage  # noqa: E402
from quill_agent.retrieval.bm25 import estimate_tokens  # noqa: E402

DEFAULT_DATASET = EVAL_DIR / "datasets" / "research-benchmark.v2.json"
DEFAULT_TOOLS = EVAL_DIR / "report" / "context" / "tools.json"
DEFAULT_SNAPSHOT = EVAL_DIR / "datasets" / "compression-snapshot.v1.json"
DEFAULT_OLD_COMMIT = "c4ae3db"
CANDIDATE = "208dbaa"

_HEADER_RE = re.compile(r"^\[(E\d+)\]")
_FILE_ID_RE = re.compile(r"^- file_id=(\S+)", re.MULTILINE)
_ALIAS_PHRASE = "原文与定位同 "
_LIMIT_TRUNCATION = "[工具输出过长，部分原文省略。请缩小范围精读后引用。]"
_ANCHOR_NOTE_TOKENS = estimate_tokens(ANCHOR_NOTE)

ReplayScope = Literal[
    "uncompressed_baseline",
    "compression_layer_only",
    "compression_plus_model_view",
]


@dataclass(frozen=True, slots=True)
class StrategySpec:
    """单个重放策略的元信息声明。"""

    key: str
    commit_role: Literal["baseline", "old", "current"]
    replay_scope: ReplayScope
    includes_model_view: bool
    components: tuple[str, ...]
    note: str


STRATEGY_SPECS: tuple[StrategySpec, ...] = (
    StrategySpec(
        "raw",
        "baseline",
        "uncompressed_baseline",
        False,
        ("uncompressed_tool_outputs",),
        "未压缩原始只读工具返回，无模型可见副本；用作信息上限与未压缩输入基准。",
    ),
    StrategySpec(
        "c4ae3db",
        "old",
        "compression_layer_only",
        False,
        ("c4ae3db:_observe_node", "c4ae3db:_compress_early_tool_messages(prefix_200)"),
        "通过 git archive 隔离导入旧版真实 _observe_node；旧版无模型可见副本层，即旧版完整生产路径。",
    ),
    StrategySpec(
        "208dbaa_compress_default",
        "current",
        "compression_layer_only",
        False,
        ("208dbaa:_observe_node", "208dbaa:compress_early_tool_messages(neighbor_chars=100)"),
        "仅重放当前默认模式压缩层（expanded_context=False），不含 _model_view，用于剥离压缩层收益。",
    ),
    StrategySpec(
        "208dbaa_default",
        "current",
        "compression_plus_model_view",
        True,
        (
            "208dbaa:_observe_node",
            "208dbaa:compress_early_tool_messages(neighbor_chars=100)",
            "208dbaa:_model_view(compact_duplicates+mark_anchors+limit_tools)",
        ),
        "当前默认模式完整生产组合：压缩旧批次并在每轮调模型前构造含去重、原句锚点与总长上限的模型可见副本。",
    ),
    StrategySpec(
        "208dbaa_compress_deep",
        "current",
        "compression_layer_only",
        False,
        ("208dbaa:_observe_node", "208dbaa:compress_early_tool_messages(neighbor_chars=180)"),
        "仅重放当前深入模式压缩层（expanded_context=True），不含 _model_view。",
    ),
    StrategySpec(
        "208dbaa_deep",
        "current",
        "compression_plus_model_view",
        True,
        (
            "208dbaa:_observe_node",
            "208dbaa:compress_early_tool_messages(neighbor_chars=180)",
            "208dbaa:_model_view(compact_duplicates+mark_anchors+limit_tools)",
        ),
        "当前深入模式完整生产组合（expanded_context=True）：邻段摘录扩至 180 字并叠加 _model_view。",
    ),
)

PAIRED_COMPARISONS: tuple[tuple[str, str, str], ...] = (
    ("208dbaa_default_vs_c4ae3db", "c4ae3db", "208dbaa_default"),
    ("208dbaa_deep_vs_c4ae3db", "c4ae3db", "208dbaa_deep"),
    ("208dbaa_default_vs_compress_default", "208dbaa_compress_default", "208dbaa_default"),
    ("208dbaa_deep_vs_default", "208dbaa_default", "208dbaa_deep"),
)

_COUNTER_KEYS = (
    "tool_chars",
    "final_chars",
    "approx_tokens",
    "steps_compressed",
    "aliases",
    "anchor_marks",
    "anchor_note_steps",
    "limit_truncated_steps",
    "catalog_ids",
    "catalog_total",
)

_LEGACY_WORKER = r"""
import json, re, sys
from itertools import groupby
from pathlib import Path

def redacted_failure(*_):
    print("invalid replay input",file=sys.stderr)

sys.excepthook = redacted_failure
if len(sys.argv) != 3:
    raise ValueError
q_map = json.load(sys.stdin)
snap = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
if not isinstance(q_map, dict) or not q_map or q_map.keys() != snap["questions"].keys():
    raise ValueError
if not all(isinstance(q, str) and q.strip() for q in q_map.values()):
    raise ValueError
src = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(src))
import quill_agent.agent.graph as g
from quill_agent.retrieval.bm25 import estimate_tokens

loaded = Path(g.__file__).resolve()
if not loaded.is_relative_to(src):
    raise RuntimeError(f"旧版隔离导入失败：{loaded}")

fid_re = re.compile(r"^- file_id=(\S+)", re.MULTILINE)
sys_prompt = g._build_system_prompt("project", None, None)
rows = {}
for qid, case in snap["questions"].items():
    msgs = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": q_map[qid]}]
    cats, vol, tok, chg, vis_id, tot_id, peak, step, ff = {}, 0, 0, 0, 0, 0, 0, 0, False
    for _, batch in groupby(case["calls"], key=lambda c: c["step"]):
        acts = []
        msgs.append({"role": "assistant", "content": None, "tool_calls": acts})
        recent = len(msgs)
        step += 1
        for call in batch:
            cid = f"call_{len(msgs)}"
            acts.append({"id": cid, "type": "function", "function": {"name": call["name"], "arguments": json.dumps(call["args"], ensure_ascii=False)}})
            if call["name"] == "list_files":
                cats[cid] = fid_re.findall(call["output"])
            msgs.append({"role": "tool", "name": call["name"], "content": call["output"], "tool_call_id": cid})
        obs = g._observe_node({"messages": msgs, "compressed_count": chg, "step_count": step, "max_steps": 6, "force_final": ff}, compress_chars=g.TOOL_CONTEXT_COMPRESS_CHARS)
        msgs, chg, ff = obs["messages"], int(obs["compressed_count"]), bool(obs["force_final"])
        bodies = [m.get("content") or "" for m in msgs if m["role"] == "tool"]
        peak = max(peak, sum(len(b) for b in bodies))
        vol += sum(len(b) for b in bodies)
        tok += sum(estimate_tokens(b) for b in bodies)
        for m in msgs[:recent]:
            if m.get("name") == "list_files":
                ids = cats[m.get("tool_call_id", "")]
                tot_id += len(ids)
                vis_id += sum(fid in (m.get("content") or "") for fid in ids)
    rows[qid] = {
        "final_messages": [m if m["role"]=="tool" else {"role":m["role"]} for m in msgs],
        "counters": {
            "peak_tool_chars": peak, "aliases": 0, "anchor_marks": 0, "anchor_note_steps": 0,
            "limit_truncated_steps": 0, "tool_chars": vol, "approx_tokens": tok,
            "steps_compressed": chg, "catalog_ids": vis_id, "catalog_total": tot_id,
            "final_chars": sum(len(m.get("content") or "") for m in msgs if m["role"] == "tool"),
        },
    }
print(json.dumps({"loaded_graph_file": str(loaded), "questions": rows}, ensure_ascii=False))
"""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _require_file(path: Path, label: str) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"缺少{label}文件：{path}")


def _git_output(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 执行失败：{proc.stderr.strip()}")
    return proc.stdout.strip()


def _density(visible: int, approx_tokens: int) -> float:
    return round(visible / (approx_tokens / 1000.0), 4) if approx_tokens > 0 else 0.0


def _grade_messages(
    dataset: EvalDataset,
    question: QuestionItem,
    entry_docs: Mapping[str, str],
    messages: Sequence[ToolChatMessage],
) -> dict[str, Any]:
    required = {eid for group in question.expected.evidence_sets for eid in group}
    hits: set[str] = set()
    for msg in messages:
        if msg.get("name") not in ("read_file", "search_project"):
            continue
        for header, body in split_evidence_sections(msg.get("content") or ""):
            match = _HEADER_RE.match(header)
            if match is None:
                continue
            doc_id = entry_docs.get(match[1])
            for eid in required - hits:
                gold = dataset.evidence[eid]
                if gold.document_id == doc_id and match_evidence_in_text(gold, body):
                    hits.add(eid)
    complete, recall, _ = evaluate_evidence_sets(question.expected.evidence_sets, hits)
    return {
        "answerable": question.expected.outcome == "answer",
        "all": complete,
        "best_recall": round(recall, 4),
        "visible_count": len(hits),
        "required_count": len(required),
        "visible": sorted(hits),
        "missing": sorted(required - hits),
    }


def _replay_legacy_commit(
    *, repo_root: Path, old_commit: str, tools_path: Path, questions_text: Mapping[str, str]
) -> dict[str, Any]:
    """用 git archive 释放旧版 backend/src 到临时目录，在隔离子进程中运行真实 _observe_node。"""
    archive = subprocess.run(
        ["git", "-C", str(repo_root), "archive", old_commit, "backend/src"],
        capture_output=True,
        check=False,
    )
    if archive.returncode != 0:
        err = archive.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"无法归档旧版提交 {old_commit}：{err}")

    with tempfile.TemporaryDirectory(prefix=f"quill-{old_commit}-") as tmpdir:
        tmp_path = Path(tmpdir)
        with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tar:
            tar.extractall(path=tmp_path, filter="data")
        src_root = tmp_path / "backend" / "src"
        if not (src_root / "quill_agent" / "agent" / "graph.py").is_file():
            raise FileNotFoundError(
                f"旧版归档缺少 backend/src/quill_agent/agent/graph.py：{old_commit}"
            )
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                _LEGACY_WORKER,
                str(src_root),
                str(tools_path),
            ],
            input=json.dumps(dict(questions_text), ensure_ascii=False),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"旧版隔离子进程重放失败，退出码 {proc.returncode}")
        return cast(dict[str, Any], json.loads(proc.stdout))


def _record_step_metrics(
    counters: dict[str, int],
    view: Sequence[ToolChatMessage],
    recent_start: int,
    catalogs: Mapping[str, list[str]],
) -> None:
    bodies = [m.get("content") or "" for m in view if m["role"] == "tool"]
    counters["peak_tool_chars"] = max(counters["peak_tool_chars"], sum(len(b) for b in bodies))
    if any(_LIMIT_TRUNCATION in b for b in bodies):
        counters["limit_truncated_steps"] += 1
    for body in bodies:
        counters["aliases"] += body.count(_ALIAS_PHRASE)
        counters["anchor_marks"] += body.count("⟦")
        counters["tool_chars"] += len(body)
        counters["approx_tokens"] += estimate_tokens(body)
    for msg in view[:recent_start]:
        if msg.get("name") == "list_files":
            ids = catalogs[msg.get("tool_call_id", "")]
            counters["catalog_total"] += len(ids)
            counters["catalog_ids"] += sum(fid in (msg.get("content") or "") for fid in ids)


def _replay_current_case(
    *,
    case: Mapping[str, Any],
    question_text: str,
    sys_prompt: str,
    raw_only: bool,
    expanded_context: bool,
    with_model_view: bool,
) -> tuple[list[ToolChatMessage], dict[str, int]]:
    """按批重放当前版本（或未压缩基线）的单题历史只读工具轨迹。"""
    entries_by_id = {e["evidence_id"]: e for e in case["registry"]["entries"]}
    seen_ids: list[str] = []
    messages: list[ToolChatMessage] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": question_text},
    ]
    tool_trace: list[dict[str, Any]] = []
    catalogs: dict[str, list[str]] = {}
    counters: dict[str, int] = dict.fromkeys((*_COUNTER_KEYS, "peak_tool_chars"), 0)
    read_sig, repeats, force_final = "", 0, False
    view: list[ToolChatMessage] = messages

    for step, (_, batch) in enumerate(groupby(case["calls"], key=lambda item: item["step"]), 1):
        actions: list[ToolCallPayload] = []
        messages.append({"role": "assistant", "content": None, "tool_calls": actions})
        recent_start = len(messages)
        for call in batch:
            cid = f"call_{len(messages)}"
            actions.append(
                {
                    "id": cid,
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(call["args"], ensure_ascii=False),
                    },
                }
            )
            tool_trace.append(
                {
                    "step": step,
                    "call_id": cid,
                    "name": call["name"],
                    "arguments": call["args"],
                    "evidence_ids": call["ids"],
                }
            )
            seen_ids.extend(call["ids"])
            if call["name"] == "list_files":
                catalogs[cid] = _FILE_ID_RE.findall(call["output"])
            messages.append(
                {
                    "role": "tool",
                    "name": call["name"],
                    "content": call["output"],
                    "tool_call_id": cid,
                }
            )
        if raw_only:
            view = messages
        else:
            state: AgentState = {
                "messages": messages,
                "question": question_text,
                "expanded_context": expanded_context,
                "tool_trace": tool_trace,
                "evidence_registry": {
                    "next_index": len(seen_ids) + 1,
                    "entries": [entries_by_id[eid] for eid in seen_ids if eid in entries_by_id],
                },
                "compressed_count": counters["steps_compressed"],
                "step_count": step,
                "max_steps": 6,
                "force_final": force_final,
                "read_signature": read_sig,
                "identical_batches": repeats,
            }
            obs = _observe_node(state, compress_chars=TOOL_CONTEXT_COMPRESS_CHARS)
            messages = list(obs.get("messages", messages))
            counters["steps_compressed"] = int(
                obs.get("compressed_count", counters["steps_compressed"])
            )
            read_sig = str(obs.get("read_signature", ""))
            repeats = int(obs.get("identical_batches", 0))
            force_final = bool(obs.get("force_final", False))
            if with_model_view:
                projected = _model_view(
                    {
                        **state,
                        "messages": messages,
                        "force_final": force_final,
                        "identical_batches": repeats,
                    }
                )
                # 固定提交的隔离子进程直接返回消息列表，当前工作区的合成回归则返回 Window。
                view = projected if isinstance(projected, list) else projected.messages
                if view and view[0].get("content") != messages[0].get("content"):
                    counters["anchor_note_steps"] += 1
            else:
                view = messages
        _record_step_metrics(counters, view, recent_start, catalogs)

    counters["final_chars"] = sum(len(m.get("content") or "") for m in view if m["role"] == "tool")
    return view, counters


def _aggregate_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    answerable = [row for row in rows.values() if row["answerable"]]
    visible = sum(int(row["visible_count"]) for row in answerable)
    required = sum(int(row["required_count"]) for row in answerable)
    approx_tokens = sum(int(row["approx_tokens"]) for row in rows.values())
    ans_tokens = sum(int(row["approx_tokens"]) for row in answerable)
    note_steps = sum(int(row["anchor_note_steps"]) for row in rows.values())
    agg: dict[str, Any] = {
        "questions": len(rows),
        "answerable": len(answerable),
        "abstain": len(rows) - len(answerable),
        "complete": sum(bool(row["all"]) for row in answerable),
        "visible": visible,
        "required": required,
        "visible_rate": round(visible / required, 4) if required else 0.0,
        "peak_tool_chars": max((int(row["peak_tool_chars"]) for row in rows.values()), default=0),
        "answerable_approx_tokens": ans_tokens,
        "evidence_per_1k_tokens": _density(visible, approx_tokens),
        "answerable_evidence_per_1k_tokens": _density(visible, ans_tokens),
        "anchor_note_approx_tokens": note_steps * _ANCHOR_NOTE_TOKENS,
    }
    for key in _COUNTER_KEYS:
        agg[key] = sum(int(row[key]) for row in rows.values())
    return agg


def _paired_delta(base_entry: Mapping[str, Any], cand_entry: Mapping[str, Any]) -> dict[str, Any]:
    b_agg, c_agg = base_entry["aggregate"], cand_entry["aggregate"]
    improved, regressed, tied = [], [], []
    for qid, b_row in base_entry["questions"].items():
        if not b_row["answerable"]:
            continue
        diff = int(cand_entry["questions"][qid]["visible_count"]) - int(b_row["visible_count"])
        (improved if diff > 0 else regressed if diff < 0 else tied).append(qid)
    base_tok = int(b_agg["approx_tokens"])
    tok_delta = int(c_agg["approx_tokens"]) - base_tok
    return {
        "visible_delta": int(c_agg["visible"]) - int(b_agg["visible"]),
        "complete_delta": int(c_agg["complete"]) - int(b_agg["complete"]),
        "approx_tokens_delta": tok_delta,
        "approx_tokens_pct": round(tok_delta / base_tok * 100.0, 2) if base_tok else 0.0,
        "evidence_per_1k_tokens_delta": round(
            float(c_agg["evidence_per_1k_tokens"]) - float(b_agg["evidence_per_1k_tokens"]), 4
        ),
        "answerable_evidence_per_1k_tokens_delta": round(
            float(c_agg["answerable_evidence_per_1k_tokens"])
            - float(b_agg["answerable_evidence_per_1k_tokens"]),
            4,
        ),
        "peak_tool_chars_delta": int(c_agg["peak_tool_chars"]) - int(b_agg["peak_tool_chars"]),
        "catalog_ids_delta": int(c_agg["catalog_ids"]) - int(b_agg["catalog_ids"]),
        "improved_questions": improved,
        "regressed_questions": regressed,
        "tied_questions": tied,
    }


def _build_tradeoffs(
    strategies: Mapping[str, Mapping[str, Any]], deltas: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    old_a = strategies["c4ae3db"]["aggregate"]
    def_a = strategies["208dbaa_default"]["aggregate"]
    deep_a = strategies["208dbaa_deep"]["aggregate"]
    d_def = deltas["208dbaa_default_vs_c4ae3db"]
    d_view = deltas["208dbaa_default_vs_compress_default"]
    d_deep = deltas["208dbaa_deep_vs_default"]
    return {
        "c4ae3db_strengths": [
            f"14 题工具正文输入估算最低（{old_a['approx_tokens']} approx_tokens），仅单一 200 字前缀压缩层，无状态外副本。",
        ],
        "c4ae3db_weaknesses": [
            f"金标可见仅 {old_a['visible']}/{old_a['required']}、整组全对 {old_a['complete']}/11，在 q11/q13/q14/q20 丢失关键证据。",
            f"早期 list_files 目录映射仅保留 {old_a['catalog_ids']}/{old_a['catalog_total']}。",
            f"每千 token 证据密度较低（14 题 {old_a['evidence_per_1k_tokens']}，11 可答题 {old_a['answerable_evidence_per_1k_tokens']}）。",
        ],
        "208dbaa_default_tradeoff": (
            f"相对 c4ae3db：可见金标 {old_a['visible']}→{def_a['visible']}（{d_def['visible_delta']:+d}），"
            f"整组全对 {old_a['complete']}→{def_a['complete']}（{d_def['complete_delta']:+d}），"
            f"目录保留 {old_a['catalog_ids']}→{def_a['catalog_ids']}/{def_a['catalog_total']}，"
            f"证据密度 {old_a['evidence_per_1k_tokens']}→{def_a['evidence_per_1k_tokens']}/1k；"
            f"代价是 14 题工具估算增 {d_def['approx_tokens_delta']:+d}（{d_def['approx_tokens_pct']:+.2f}%），"
            f"并在 {def_a['anchor_note_steps']} 步向系统提示附加锚点说明（约 {def_a['anchor_note_approx_tokens']} approx_tokens）。"
            f"其中 _model_view 在零金标损失下相对纯压缩层回省 {abs(d_view['approx_tokens_delta'])} approx_tokens"
            f"（复用 {def_a['aliases']} 处重复段，峰值字符降至 {def_a['peak_tool_chars']}，低于旧版 {old_a['peak_tool_chars']}）。"
        ),
        "208dbaa_deep_tradeoff": (
            f"相对 208dbaa_default：深入模式仅在 q12 多保留 {d_deep['visible_delta']} 条金标"
            f"（{def_a['visible']}→{deep_a['visible']}/{deep_a['required']}），整组全对仍为 {deep_a['complete']}/11，"
            f"工具估算再增 {d_deep['approx_tokens_delta']:+d}（{d_deep['approx_tokens_pct']:+.2f}%），更适合显式深度模式。"
        ),
    }


def run_paired_eval(
    *,
    dataset_path: Path = DEFAULT_DATASET,
    tools_path: Path = DEFAULT_TOOLS,
    repo_root: Path = REPO_ROOT,
    old_commit: str = DEFAULT_OLD_COMMIT,
) -> dict[str, Any]:
    """固定两端版本。后续提交不改变既有分数，也不会误把工作区当成历史版本。"""
    _require_file(dataset_path, "基准题库")
    _require_file(tools_path, "历史工具轨迹快照")
    if old_commit != DEFAULT_OLD_COMMIT:
        raise ValueError("冻结基线只允许 c4ae3db，修改口径需另建版本")
    archive = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo_root),
            "archive",
            CANDIDATE,
            "backend/src",
            "eval/chunking_eval.py",
            "eval/papers.py",
        ]
    )
    with tempfile.TemporaryDirectory(prefix="quill-paired-") as name:
        root = Path(name)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            tar.extractall(path=root, filter="data")
        # 评测器自身随当前仓库维护，实际被测实现与原金标算法都来自指定提交。
        (root / "eval/compression_paired.py").write_bytes(Path(__file__).read_bytes())
        worker = """
import sys,json,inspect
from pathlib import Path
base = Path(sys.argv[1]).resolve()
sys.path.insert(0,str(base/'eval'))
import compression_paired as bench
assert Path(inspect.getfile(bench._observe_node)).resolve().is_relative_to(base)
result = bench._run_candidate(dataset_path=Path(sys.argv[2]), tools_path=Path(sys.argv[3]),repo_root=Path(sys.argv[4]))
print(json.dumps(result))
"""
        return cast(
            dict[str, Any],
            json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-I",
                        "-c",
                        worker,
                        name,
                        str(dataset_path.resolve()),
                        str(tools_path.resolve()),
                        str(repo_root.resolve()),
                    ]
                )
            ),
        )


def _run_candidate(
    *,
    dataset_path: Path = DEFAULT_DATASET,
    tools_path: Path = DEFAULT_TOOLS,
    repo_root: Path = REPO_ROOT,
    old_commit: str = DEFAULT_OLD_COMMIT,
) -> dict[str, Any]:
    """在同一份历史工具轨迹上配对重放旧版 c4ae3db 与当前 208dbaa 的全部策略组合。"""
    _require_file(dataset_path, "基准题库")
    _require_file(tools_path, "历史工具轨迹快照")

    dataset = parse_dataset(json.loads(dataset_path.read_text(encoding="utf-8")))
    snapshot = json.loads(tools_path.read_text(encoding="utf-8"))
    questions = {q.id: q for q in dataset.questions}
    missing_qids = [qid for qid in snapshot["questions"] if qid not in questions]
    if missing_qids:
        raise ValueError(f"工具轨迹中存在题库未知题号：{missing_qids}")

    old_sha = _git_output(repo_root, "rev-parse", "--verify", f"{old_commit}^{{commit}}")
    cur_short = CANDIDATE
    cur_sha = _git_output(repo_root, "rev-parse", CANDIDATE)

    legacy = _replay_legacy_commit(
        repo_root=repo_root,
        old_commit=old_commit,
        tools_path=tools_path,
        questions_text={qid: questions[qid].question for qid in snapshot["questions"]},
    )
    sys_prompt = _build_system_prompt("project", None, None)
    current_modes: dict[str, tuple[bool, bool, bool]] = {
        "raw": (True, False, False),
        "208dbaa_compress_default": (False, False, False),
        "208dbaa_default": (False, False, True),
        "208dbaa_compress_deep": (False, True, False),
        "208dbaa_deep": (False, True, True),
    }

    strategies: dict[str, dict[str, Any]] = {}
    for spec in STRATEGY_SPECS:
        rows: dict[str, dict[str, Any]] = {}
        for qid, case in snapshot["questions"].items():
            q = questions[qid]
            docs = {
                e["evidence_id"]: snapshot["files"][e["file_id"]]
                for e in case["registry"]["entries"]
            }
            if spec.key == "c4ae3db":
                final_msgs = cast(list[ToolChatMessage], legacy["questions"][qid]["final_messages"])
                counters = cast(dict[str, int], legacy["questions"][qid]["counters"])
            else:
                raw_only, expanded, with_view = current_modes[spec.key]
                final_msgs, counters = _replay_current_case(
                    case=case,
                    question_text=q.question,
                    sys_prompt=sys_prompt,
                    raw_only=raw_only,
                    expanded_context=expanded,
                    with_model_view=with_view,
                )
            graded = _grade_messages(dataset, q, docs, final_msgs)
            rows[qid] = {
                **graded,
                **{k: int(v) for k, v in counters.items()},
                "evidence_per_1k_tokens": (
                    _density(int(graded["visible_count"]), int(counters["approx_tokens"]))
                    if graded["answerable"]
                    else None
                ),
            }
        commit_label = (
            "baseline"
            if spec.commit_role == "baseline"
            else (old_commit if spec.commit_role == "old" else cur_short)
        )
        strategies[spec.key] = {
            "commit": commit_label,
            "replay_scope": spec.replay_scope,
            "includes_model_view": spec.includes_model_view,
            "components": list(spec.components),
            "note": spec.note,
            "aggregate": _aggregate_rows(rows),
            "questions": rows,
        }

    deltas = {
        name: _paired_delta(strategies[base], strategies[cand])
        for name, base, cand in PAIRED_COMPARISONS
    }

    def _rel(path: Path) -> str:
        return str(path.relative_to(repo_root)) if path.is_relative_to(repo_root) else str(path)

    return {
        "meta": {
            "schema_version": 1,
            "kind": "offline_paired_replay",
            "old_commit": old_commit,
            "old_commit_sha": old_sha,
            "current_commit": cur_short,
            "current_commit_sha": cur_sha,
            "legacy_isolated_import": True,
            "dataset_path": _rel(dataset_path),
            "dataset_sha256": _sha256(dataset_path),
            "tools_snapshot_path": _rel(tools_path),
            "tools_snapshot_sha256": _sha256(tools_path),
            "question_count": len(snapshot["questions"]),
            "answerable_count": strategies["raw"]["aggregate"]["answerable"],
            "abstain_count": strategies["raw"]["aggregate"]["abstain"],
            "required_gold_total": strategies["raw"]["aggregate"]["required"],
            "tool_call_count": sum(len(c["calls"]) for c in snapshot["questions"].values()),
            "rerank_hits": int(snapshot.get("rerank_hits", 0)),
            "rerank_missing": int(snapshot.get("rerank_missing", 0)),
            "token_estimator": "quill_agent.retrieval.bm25.estimate_tokens（仅计每轮发往模型的 tool 正文并按轮累加）",
            "estimation_disclaimer": (
                "approx_tokens 为本地确定性字符估算，仅覆盖逐轮重复传输的工具正文，"
                "不含系统提示词、工具定义、推理与补全输出，绝不能当作厂商真实账单或费用。"
            ),
            "limitations": [
                "固定历史只读工具轨迹重放：不重新调用 LLM，也不反映压缩后模型是否改变后续检索决策。",
                "tools.json 本身为受控离线重建（含 rerank_missing 退化项），且未触发 48,000 字符 limit_tools 硬截断。",
                "金标可见仅是答对与正确引用的必要条件，不等于真实模型引用率（历史 3 题配对中深入模式曾在 q11 少引 1 条）。",
                "锚点说明 ANCHOR_NOTE（每次约 52 approx_tokens）单独列在 anchor_note_approx_tokens，未混入 tool 正文口径。",
            ],
        },
        "strategies": strategies,
        "paired_deltas": deltas,
        "tradeoffs": _build_tradeoffs(strategies, deltas),
    }


def build_snapshot_record(report: Mapping[str, Any]) -> dict[str, Any]:
    """抽取不含原始文本的小型冻结数字复算记录，供缺少本机 tools.json 时核对口径。"""
    fields = (
        "answerable",
        "all",
        "visible_count",
        "required_count",
        "peak_tool_chars",
        *_COUNTER_KEYS,
    )
    return {
        "schema_version": 1,
        "kind": "frozen_recomputation_record",
        "note": (
            "本文件仅保存离线配对重放的冻结逐题数字与聚合结果，不含论文原文或工具正文。"
            "复算只验证聚合、密度与差值口径，不代表重新执行了一次完整重放或线上推理。"
        ),
        "source_meta": {
            k: report["meta"][k]
            for k in (
                "old_commit",
                "old_commit_sha",
                "current_commit",
                "current_commit_sha",
                "dataset_sha256",
                "tools_snapshot_sha256",
                "question_count",
                "tool_call_count",
            )
        },
        "strategies": {
            key: {
                "commit": entry["commit"],
                "replay_scope": entry["replay_scope"],
                "includes_model_view": entry["includes_model_view"],
                "components": entry["components"],
                "aggregate": entry["aggregate"],
                "questions": {
                    qid: {f: row[f] for f in fields} for qid, row in entry["questions"].items()
                },
            }
            for key, entry in report["strategies"].items()
        },
        "paired_deltas": report["paired_deltas"],
    }


def verify_snapshot(
    snapshot: Mapping[str, Any], *, dataset_path: Path = DEFAULT_DATASET
) -> dict[str, Any]:
    """离线校验冻结数字记录的题库指纹、逐题聚合、证据密度与配对差值。"""
    _require_file(dataset_path, "基准题库")
    if snapshot.get("kind") != "frozen_recomputation_record":
        raise ValueError("快照类型不匹配，拒绝混用实测与冻结记录")
    if _sha256(dataset_path) != snapshot["source_meta"]["dataset_sha256"]:
        raise ValueError("题库校验值不一致，禁止跨版本复算")
    if set(snapshot["strategies"]) != {spec.key for spec in STRATEGY_SPECS}:
        raise ValueError("策略集合不完整，拒绝复算")

    dataset = parse_dataset(json.loads(dataset_path.read_text(encoding="utf-8")))
    questions = {q.id: q for q in dataset.questions}
    expected_qids: set[str] | None = None
    recomputed: dict[str, Any] = {}
    for key, entry in snapshot["strategies"].items():
        q_rows = entry["questions"]
        if len(q_rows) != int(snapshot["source_meta"]["question_count"]):
            raise ValueError(f"策略 {key} 题数与元信息不一致")
        qids = set(q_rows)
        if expected_qids is None:
            expected_qids = qids
        elif qids != expected_qids:
            raise ValueError(f"策略 {key} 题号集合与其他策略不一致")
        for qid, row in q_rows.items():
            q = questions.get(qid)
            if q is None:
                raise ValueError(f"快照包含题库未知题号：{qid}")
            req = len({eid for grp in q.expected.evidence_sets for eid in grp})
            if bool(row["answerable"]) != (q.expected.outcome == "answer"):
                raise ValueError(f"{qid} 可答标记与题库不一致")
            if int(row["required_count"]) != req:
                raise ValueError(f"{qid} 必需金标数与题库不一致")
        agg = _aggregate_rows(q_rows)
        if agg != entry["aggregate"]:
            raise ValueError(f"策略 {key} 聚合指标与逐题数字不一致")
        recomputed[key] = {**entry, "aggregate": agg}

    deltas = {
        name: _paired_delta(recomputed[base], recomputed[cand])
        for name, base, cand in PAIRED_COMPARISONS
    }
    if deltas != snapshot["paired_deltas"]:
        raise ValueError("配对差值与逐题数字不一致")
    return {
        "verified": True,
        "kind": "frozen_recomputation_check",
        "dataset_sha256": snapshot["source_meta"]["dataset_sha256"],
        "tools_snapshot_sha256": snapshot["source_meta"]["tools_snapshot_sha256"],
        "strategies": {k: v["aggregate"] for k, v in recomputed.items()},
        "paired_deltas": deltas,
    }


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：默认运行完整配对重放并仅向标准输出打印 JSON。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--tools", type=Path, default=DEFAULT_TOOLS)
    parser.add_argument("--old-commit", default=DEFAULT_OLD_COMMIT)
    parser.add_argument(
        "--out", type=Path, default=None, help="可选：同时把 JSON 结果保存到指定路径"
    )
    parser.add_argument(
        "--verify-snapshot",
        type=Path,
        nargs="?",
        const=DEFAULT_SNAPSHOT,
        default=None,
        help="仅离线复算冻结数字记录（不依赖本机 tools.json）",
    )
    args = parser.parse_args(argv)
    if args.verify_snapshot is not None:
        _require_file(args.verify_snapshot, "冻结数字复算记录")
        raw = args.verify_snapshot.read_bytes()
        payload = verify_snapshot(json.loads(raw), dataset_path=args.dataset)
        payload["snapshot_sha256"] = hashlib.sha256(raw).hexdigest()
    else:
        payload = run_paired_eval(
            dataset_path=args.dataset, tools_path=args.tools, old_commit=args.old_commit
        )
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
