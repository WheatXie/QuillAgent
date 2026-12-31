"""Offline-first, one-task-at-a-time runner for registered Luna evaluations.

The normal CLI path prints only a redacted plan. Live requests require both
``--live`` and a process environment key; the module API accepts a fake runner
so lifecycle behavior can be checked without contacting a model service.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TASK_RE = re.compile(r"(?:H\d{2}-s[123]|JQ\d{2}-s[123]|astro-L\d{2}-(?:6|12|30))\Z")
MAX_SECONDS = 540
COOLDOWN_SECONDS = 61


def utc_now() -> str:
    """Return a UTC timestamp with millisecond precision."""
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def suites(root: Path = ROOT) -> dict[str, list[str]]:
    """Return registered H, JMLR and astronomy task IDs without question text."""
    holdout = json.loads((root / "eval/registrations/luna-holdout.v1.json").read_text())
    jmlr = json.loads((root / "eval/datasets/jmlr-cross.v1.json").read_text())
    jmlr_reg = json.loads((root / "eval/registrations/jmlr-cross.v1.json").read_text())
    astro = json.loads((root / "eval/datasets/agent-search-long.v1.json").read_text())
    astro_reg = json.loads((root / "eval/registrations/agent-search-long.v1.json").read_text())
    registered_j = {item["id"] for item in jmlr_reg["questions"]}
    registered_a = {item["id"] for item in astro_reg["gold"]}
    return {
        "H": [
            f"{item}-s{repeat}"
            for item in holdout["tasks"]
            if item.startswith("H")
            for repeat in (1, 2, 3)
        ],
        "JMLR": [
            f"{item['id']}-s{repeat}"
            for item in jmlr["questions"]
            if item["id"] in registered_j
            for repeat in (1, 2, 3)
        ],
        "astro": [
            f"astro-{item['id']}-{cap}"
            for item in astro["questions"]
            if item["id"] in registered_a and item["id"].startswith("L")
            for cap in (6, 12, 30)
        ],
    }


def plan(root: Path = ROOT) -> dict[str, Any]:
    """Build a plan summary without loading task prompts or starting a runner."""
    groups = suites(root)
    return {
        "mode": "offline_plan",
        "task_counts": {name: len(ids) for name, ids in groups.items()},
        "live_requests": 0,
    }


def _safe_json(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    if any(
        token in text for token in ("Bearer ", "/Users/", "/private/tmp", "file://", "/home/")
    ) or re.search(r"sk-[A-Za-z0-9_-]{12,}", text):
        raise ValueError("redaction_failure")
    return text + "\n"


def _usage(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int | None]]:
    calls = []
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    seen: set[str] = set()
    for row in records:
        item = {
            key: row[key]
            for key in (
                "http_status",
                "model",
                "response_model",
                "effort",
                "requested_effort",
                "started_at",
                "elapsed_ms",
                "status",
                "error_type",
                "retry_after",
            )
            if key in row
        }
        usage = row.get("usage")
        clean_usage = {
            key: usage[key]
            for key in totals
            if isinstance(usage, dict) and type(usage.get(key)) is int
        }
        for key, amount in clean_usage.items():
            totals[key] += amount
            seen.add(key)
        item["usage"] = clean_usage or None
        calls.append(item)
    return calls, {key: value if key in seen else None for key, value in totals.items()}


def run_one(
    task_id: str,
    output_dir: Path,
    runner: Callable[[str], Any],
    *,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Run exactly one injected task under an output-directory lock and ledger."""
    if not TASK_RE.fullmatch(task_id):
        raise ValueError("invalid_task_id")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path, state_path = output_dir / ".lock", output_dir / "state.jsonl"
    with lock_path.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("output_busy") from None
        rows = []
        if state_path.exists():
            rows = [json.loads(line) for line in state_path.read_text().splitlines() if line]
        prior = rows[-1] if rows else None
        if prior and prior.get("state") != "closed":
            raise RuntimeError("ledger_halted")
        if prior and clock() < prior.get("next_allowed", 0):
            raise RuntimeError("cooldown")
        result_path = output_dir / f"{task_id}.json"
        if result_path.exists() or any(row.get("task") == task_id for row in rows):
            raise FileExistsError("task_exists")

        def event(state: str, **fields: Any) -> None:
            row = {"task": task_id, "at": utc_now(), "state": state, **fields}
            with state_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")

        event("running")
        started_at = utc_now()
        start = time.monotonic()
        calls: list[dict[str, Any]] = []
        answer: Any = None
        failure = None
        try:
            answer = asyncio.run(asyncio.wait_for(runner(task_id), timeout=MAX_SECONDS))
            records = getattr(getattr(runner, "adapter", None), "records", [])
            calls, usage = _usage(records)
            # Keep the task result contract while omitting hidden maps and raw tool content.
            clean_result = (
                {
                    key: value
                    for key, value in answer.items()
                    if key
                    in (
                        "status",
                        "reason",
                        "answer",
                        "insufficient",
                        "steps",
                        "trace",
                        "refs",
                        "task",
                        "split",
                        "repeat",
                        "arm",
                        "meta",
                    )
                }
                if isinstance(answer, dict)
                else {"status": "invalid_result"}
            )
            clean_result.pop("refs", None)
            if clean_result.get("status") not in ("complete", "partial"):
                failure = "invalid_response"
            _safe_json(clean_result)
        except BaseException as exc:  # noqa: BLE001 - persist a halt record on interruption
            clean_result = {"status": "exception", "reason": type(exc).__name__}
            adapter = getattr(runner, "adapter", None)
            calls, usage = _usage(getattr(adapter, "records", []))
            failure = type(exc).__name__
        duration = round((time.monotonic() - start) * 1000)
        halt = bool(
            failure or not calls or any(call.get("status") != "completed" for call in calls)
        )
        record = {
            "task": task_id,
            "started_at": started_at,
            "ended_at": utc_now(),
            "duration_ms": duration,
            "status": clean_result.get("status"),
            "result": clean_result,
            "calls": calls,
            "usage": usage,
            "fee": None,
            "fee_status": "unknown",
            "halt": halt,
        }
        serialized = _safe_json(record)
        with result_path.open("x", encoding="utf-8") as stream:
            stream.write(serialized)
        next_allowed = clock() + COOLDOWN_SECONDS
        event(
            "halted" if halt else "closed",
            next_allowed=next_allowed,
            duration_ms=duration,
            calls=len(calls),
            result_status=clean_result.get("status"),
        )
        return {
            "task": task_id,
            "status": clean_result.get("status"),
            "halt": halt,
            "duration_ms": duration,
        }


def _default_runner(
    root: Path, assets: Path, output_dir: Path, adapter: object
) -> Callable[[str], Any]:
    async def invoke(task_id: str) -> dict[str, Any]:
        from eval.trial_graph import run_trial  # noqa: PLC0415

        if task_id.startswith("H"):
            payload = json.loads((root / "eval/datasets/luna-holdout.v1.json").read_text())
            registration = json.loads(
                (root / "eval/registrations/luna-holdout.v1.json").read_text()
            )
            ident, repeat = task_id.rsplit("-s", 1)
            task = next(item for item in payload["tasks"] if item["id"] == ident)
            documents = [item for item in payload["documents"] if item["id"] in task["doc_ids"]]
            result = await run_trial(
                documents, task["question"], adapter, assets / "rag-assets/e5", work_dir=output_dir
            )
            return {key: value for key, value in result.items() if key != "blind"} | {
                "task": ident,
                "split": registration["tasks"][ident]["split"],
                "repeat": int(repeat),
            }
        if task_id.startswith("JQ"):
            from eval.luna_papers import run_paper_trial  # noqa: PLC0415

            return await run_paper_trial("jmlr", task_id, root, assets, output_dir, adapter)
        from eval.luna_papers import run_paper_trial  # noqa: PLC0415

        return await run_paper_trial("astro", task_id, root, assets, output_dir, adapter)

    invoke.adapter = adapter  # type: ignore[attr-defined]
    return invoke


def main(argv: list[str] | None = None) -> int:
    """Run plan mode by default, or one explicit live task."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", nargs="?")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "eval/runs/luna-batch")
    parser.add_argument(
        "--assets",
        type=Path,
        default=Path(os.environ.get("FOLIO_EVAL_ASSETS", Path.home() / ".local/share/folio/evals")),
    )
    args = parser.parse_args(argv)
    if not args.live:
        print(_safe_json(plan()))
        return 0
    if not args.task:
        parser.error("--live requires one task ID")
    key = os.environ.pop("FOLIO_EVAL_MODEL_KEY", "")
    if not key:
        parser.error("--live requires FOLIO_EVAL_MODEL_KEY in the process environment")
    os.environ.update(
        QUILL_QA_NO_DOTENV="1", PYTHON_DOTENV_DISABLED="1", PYTHONDONTWRITEBYTECODE="1"
    )
    from eval.luna_responses import LunaResponses  # noqa: PLC0415

    adapter = LunaResponses(key)
    os.umask(0o077)
    try:
        result = run_one(
            args.task, args.output, _default_runner(ROOT, args.assets, args.output, adapter)
        )
    except Exception as exc:  # noqa: BLE001 - CLI errors must not expose paths or tool text
        print(_safe_json({"status": "halted", "reason": type(exc).__name__}))
        return 2
    print(_safe_json(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
