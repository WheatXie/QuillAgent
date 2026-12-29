"""校验问题节点与已锁定证据。默认从 stdin 读 JSON，--verify 只核本机归档。"""

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any

Record = dict[str, Any]
ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = Path(__file__).with_suffix(".json")
DIGEST = "930ad38d1f0e17bf54882007b9ae98fa7a12eecb49ec87c23b620ed728a28628"
TOPICS = {"backend", "retrieval", "runtime", "memory", "contract", "evaluation"}
TEXT = {"problem", "decision", "reason"}
OBSERVED = {"verification", "failure", "retest", "conclusion"}
KEYS = TEXT | OBSERVED | {"id", "date", "topic", "parents", "evidence", "options"}
PROOF_KEYS = {
    "tags",
    "date",
    "version",
    "topics",
    "kind",
    "execution_source",
    "grading_source",
    "intent",
    "refs",
    "result",
}
DENY = re.compile(
    r"前端|视觉布局|页面布局|入口教学|界面设计|\b(?:frontend|css|jsx|react|vue|ui)\b"
    r"|\d\s*(?:%|[/／]\s*\d|题|次|道|个样本)|\[\s*\d+\s*,\s*\d+\s*\)"
    r"|(?<![未不非])(?<!无法)(?<!不能)(?:已准入|通过准入|准入通过|允许上线|获准上线)"
    r"|(?:通过|失败|缺测|命中|检出|漏检|提升|下降|耗时|题次|分母)\s*[:=]?\s*\d"
    r"|(?:原文|题目|答案|回答|prompt|answer|question)\s*:"
    r"|[\\]|://|\.\./|(?:^|[^\w<])/\w|/(?:Users|home|tmp|private|var)/"
    r"|\.env\b|\.pdf\b|sk-[a-z\d_-]{12,}|(?:api[_ -]?key|bearer|原始回答|原始题目)",
    re.I,
)


def _require(valid: object, code: str) -> None:
    if not valid:
        raise ValueError(code)


def _read(path: Path, digest: str, code: str) -> bytes:
    _require(not path.is_symlink() and path.resolve() == path, "path")
    _require(path.is_file(), "missing")
    raw = path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == digest, code)
    return raw


def snapshot() -> Record:
    """离线使用已核对的脱敏投影，节点作者不能传入来源、版本或读数。"""
    records: Record = json.loads(_read(SNAPSHOT, DIGEST, "snapshot"), object_pairs_hook=_unique)
    for key, item in records.items():
        _require(item.keys() == PROOF_KEYS and item["intent"] == "history_only", "fields")
        _require(
            item["version"] and date.fromisoformat(item["date"]) and set(item["topics"]) <= TOPICS,
            "source",
        )
        if item["kind"] == "archive_note":
            (name,) = item["refs"]
            _require(
                re.fullmatch(r"docs/specs/folio-20261229/experiments/[0-9]+-[a-z0-9-]+\.md", name),
                "archive",
            )
            _require(item["result"] is None and key not in PROJECT, "archive")
        else:
            _require(
                key in PROJECT
                and all(
                    re.fullmatch(
                        r"eval/(?:baselines|runs/folio-20261229)/[a-zA-Z0-9_/-]+\.json", ref
                    )
                    for ref in item["refs"]
                ),
                "path",
            )
    return records


def _crop(transfer: Record, crop: Record) -> Record:
    row = transfer["rows"]["H47"]
    page, left, right = row["target"]
    matches = []
    for index in row["top"]["convex"]:
        key, length, shift, *_ = row["windows"][index]
        source, offset = key.rsplit(":", 1)
        start = int(offset)
        if source == page and start <= left and right <= start + length:
            matches.append((key, start, length, shift))
    ((key, start, length, shift),) = matches
    offsets = {
        "prefix": 0,
        "query": shift,
        "semantic": crop["positions"]["H47"][key][0],
        "center": max(0, length - 450) // 2,
    }
    windows = {"full": [start, start + length]}
    for name, delta in offsets.items():
        windows[name] = [start + delta, start + delta + min(length, 450)]
    return {"target": row["target"], "windows": windows}


def _controls(summary: Record, audit: Record, review: Record) -> Record:
    record = review["reports"]["qa-controls-43b64e1"]
    _require(audit["source_run"] == summary["run_id"], "run")
    _require(audit["source_sha256"] == record["input_sha256"], "binding")
    totals = audit["coverage"]["totals"]
    _require(
        totals["negative_controls"]
        == record["unique_trials"]
        == sum(record["by_finding"].values()),
        "controls",
    )
    return {
        "steps": summary["totals"],
        "coverage": totals,
        "by_finding": record["by_finding"],
        "blocked": record["blocked"],
    }


def _holdout(report: Record) -> Record:
    _require(report["split"] == "holdout" and report["status"] == "verified", "split")
    fields = (
        "unique_cases",
        "trials",
        "eligible_cases",
        "complete_cases",
        "eligible_spans",
        "complete_spans",
        "unknown_judgment_cases",
        "missing_unknown_cases",
    )
    rows = report["overall_metrics"]["full_corpus"]
    return {
        "registered_unique_cases": report["completion"]["registered_unique_cases"],
        "completed_trials": report["completion"]["completed_trials"],
        "full_corpus": {
            name: {field: row[field] for field in fields} for name, row in rows.items()
        },
    }


PROJECT = {
    "h47-convex": _crop,
    "qa-controls-43b64e1": _controls,
    "long-evidence09-85ed39d": _holdout,
}


def verify(key: str, proof: Record) -> None:
    """只核对锁定来源的字节及白名单投影，无需读取题目或回答。"""
    refs = snapshot()[key]["refs"]
    _require(proof["refs"] == refs, "refs")
    inputs = [_read(ROOT / name, digest, "digest") for name, digest in refs.items()]
    if key not in PROJECT:
        _require(proof["result"] is None, "archive")
        return
    sources = [json.loads(raw) for raw in inputs]
    if key == "qa-controls-43b64e1":
        _require(sources[1]["source_sha256"] == next(iter(refs.values())), "summary")
    _require(PROJECT[key](*sources) == proof["result"], "result")


def _text(value: Any) -> None:
    _require(
        isinstance(value, str)
        and value.strip()
        and not DENY.search(unicodedata.normalize("NFKC", value)),
        "text",
    )


def _status(node: Record, evidence: Record) -> str:
    ref = node["evidence"]
    if ref is None:
        _require(all(node[field] is None for field in OBSERVED), "not_run")
        _require(
            not re.search(
                r"已(?:证实|实测|获益|提升|通过|成功)|显著提升", " ".join(node[k] for k in TEXT)
            ),
            "benefit",
        )
        return "not_run"
    _require(isinstance(ref, str) and ref in evidence, "evidence")
    proof = evidence[ref]
    _require(node["topic"] in proof["topics"] and node["date"] >= proof["date"], "scope")
    for field in OBSERVED:
        if field in {"verification", "conclusion"} or node[field] is not None:
            _text(node[field])
            for other, item in evidence.items():
                if other != ref:
                    _require(not any(tag in node[field] for tag in item["tags"]), "binding")
    return "archived" if proof["kind"] == "archive_note" else "observed"


def _node(node: Record, seen: set[str], previous: str) -> None:
    _require(isinstance(node, dict) and node.keys() == KEYS, "fields")
    key, day, parents = node["id"], node["date"], node["parents"]
    _require(
        isinstance(key, str) and re.fullmatch("[a-z][a-z0-9-]*", key) and key not in seen, "id"
    )
    _require(
        isinstance(day, str) and date.fromisoformat(day).isoformat() == day and day >= previous,
        "date",
    )
    _require(
        isinstance(parents, list)
        and all(isinstance(p, str) and p in seen for p in parents)
        and len(parents) == len(set(parents)),
        "parents",
    )
    _require(isinstance(node["topic"], str) and node["topic"] in TOPICS, "topic")
    options = node["options"]
    _require(isinstance(options, list) and options, "options")
    for value in [*(node[k] for k in TEXT), *options]:
        _text(value)


def build(nodes: list[Record]) -> str:
    """按时间与前驱顺序追加，导出可嵌入 application/json 的文本。"""
    evidence = snapshot()
    _require(isinstance(nodes, list) and nodes, "nodes")
    seen: set[str] = set()
    ordered: list[Record] = []
    for node in nodes:
        _node(node, seen, ordered[-1]["date"] if ordered else "")
        ordered.append({**node, "status": _status(node, evidence)})
        seen.add(node["id"])
    used = {node["evidence"] for node in ordered}
    payload = {
        "schema": 1,
        "nodes": ordered,
        "evidence": {k: v for k, v in evidence.items() if k in used},
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).translate(
        {ord(c): f"\\u{ord(c):04x}" for c in "<>&\u2028\u2029"}
    )


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "duplicate")
    return obj


def main() -> None:
    """只输出受控短码，缺本机报告时返回失败。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true")
    if not parser.parse_args().verify:
        print(build(json.load(sys.stdin, object_pairs_hook=_unique)))
        return
    failed = False
    for key, proof in snapshot().items():
        try:
            verify(key, proof)
            print(key, "ok")
        except ValueError as error:
            print(key, str(error), file=sys.stderr)
            failed = True
    sys.exit(int(failed))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RecursionError):
        sys.exit("invalid_input")
