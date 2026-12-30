"""离线复算首轮匿名盲评。只接受已核验的公开快照，不读取主持人批次。"""

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import blind_review as review

DIRECTORY = Path(__file__).parent / "baselines" / "review-order.v1"
PUBLIC_SHA256 = "c279249f4f9286bebe05220a007d7e79fc06bfd3126ccfd9c9223286aad5f30b"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _checked_votes(record):
    cases = review._cases()
    items = {key: review._item(*case) for key, case in cases.items()}
    index = {
        _digest(json.dumps(item, ensure_ascii=False, sort_keys=True)): key
        for key, item in items.items()
    }
    votes = {}
    for role, run in record["samples"].items():
        keys = [index[sha] for sha in run["order"]]
        if sorted(keys) != sorted(cases):
            raise ValueError
        packet = {"rubric": review.RUBRIC, "items": [items[key] for key in keys]}
        if _digest(record["instruction"] + "\n" + _compact(packet)) != record["hashes"][role]:
            raise ValueError
        if _digest(_compact(run["marks"]) + "\n") != run["output_sha256"]:
            raise ValueError
        votes[role] = dict(zip(keys, run["marks"], strict=True))
        for key, marks in votes[role].items():
            if (
                marks.keys() != items[key]["marks"].keys()
                or not set(marks.values()) <= review.LABELS
            ):
                raise ValueError
    if list(votes["model"]) != list(reversed(votes["reverse"])):
        raise ValueError
    return votes


def _order_stats(left, right):
    first, second = review._axes(left), review._axes(right)
    stats = review._compare(left, right) or {}
    for axis, pair in stats.items():
        a, b = first[axis], second[axis]
        unknown = [key for key in a if "unknown" in (a[key], b[key])]
        eligible = [key for key in a if key not in unknown]
        outcomes = [f"{review._verdict(a[key])}_{review._verdict(b[key])}" for key in eligible]
        exact = sum(a[key] == b[key] for key in eligible)
        pair.update(
            unknown=unknown,
            exact_agreed=exact,
            exact_agreement=exact / len(eligible) if eligible else None,
            exact_including_unknown=sum(a[key] == b[key] for key in a),
            confusion={
                name: outcomes.count(name)
                for name in ("pass_pass", "pass_fail", "fail_pass", "fail_fail")
            },
            changes={key: [a[key], b[key]] for key in a if a[key] != b[key]},
        )
    return stats


def replay(directory: Path):
    """验证协议、逐题次序、收发摘要与间隔，复算冻结判分。"""
    raw = (directory / "08-order-public.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != PUBLIC_SHA256:
        raise ValueError
    record = json.loads(raw)
    protocol = (directory / "08-order-protocol.json").read_bytes()
    if hashlib.sha256(protocol).hexdigest() != record["protocol_sha256"]:
        raise ValueError
    if any(record[key] != value for key, value in json.loads(protocol).items()):
        raise ValueError
    votes = _checked_votes(record)
    runs = record["samples"]
    first, second = runs["model"], runs["reverse"]
    gap = datetime.fromisoformat(second["start"]) - datetime.fromisoformat(first["finish"])
    if gap.total_seconds() < 60:
        raise ValueError
    return {
        "schema": "review-order.v1",
        "intent": "frozen_replay",
        "execution_source": "live_model",
        "answer_source": record["answer_source"],
        "grading_source": record["grading_source"],
        "public_sha256": PUBLIC_SHA256,
        "protocol_sha256": record["protocol_sha256"],
        "judge": record["judge"],
        "resolved_snapshot": record["resolved_snapshot"],
        "usage": record["usage"],
        "cost": record["cost"],
        "missing_trials": 0,
        "verified_runs": {
            role: {
                "start": run["start"],
                "finish": run["finish"],
                "input_sha256": record["hashes"][role],
                "output_sha256": run["output_sha256"],
            }
            for role, run in runs.items()
        },
        "reference_scope": "synthetic_whole_answer_only",
        "command_template": "agy --mode plan --model gemini-helium-high --print-timeout 300s -p '<anonymous prompt>'",
        "replay_command": "backend/.venv/bin/python -B eval/review_order.py",
        "gap_seconds": gap.total_seconds(),
        "unique_cases": len(votes["model"]),
        "trials": sum(map(len, votes.values())),
        "cells": {role: sum(map(len, rows.values())) for role, rows in votes.items()},
        "summary": {role: review._summary(rows) for role, rows in votes.items()},
        "order": _order_stats(votes["model"], votes["reverse"]),
        "synthetic_whole_answer": review._synthetic(review._references(), votes),
        "citation_reference": None,
        "needs_human_review": sorted(votes["model"]),
        "human_model": None,
        "human_human": None,
    }


if __name__ == "__main__":
    try:
        if len(sys.argv) > 2:
            raise ValueError
        result = replay(Path(sys.argv[1]) if len(sys.argv) == 2 else DIRECTORY)
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("盲评归档校验失败")
    print(json.dumps(result, ensure_ascii=False, indent=2))
