"""Offline-first, one-task-at-a-time runner for registered Luna evaluations.

The normal CLI path prints only a redacted plan. Live requests require both
``--live`` and a process environment key; the module API accepts a fake runner
so lifecycle behavior can be checked without contacting a model service.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TASK_RE = re.compile(r"(?:H\d{2}-s[123]|JQ\d{2}-s[123]|astro-[LD]\d{2}-(?:6|12|30))\Z")
REGISTRATION = "luna-batch.v2"
GRAPH_PATH = "backend/src/quill_agent/agent/graph.py"
MAX_SECONDS = 540
COOLDOWN_SECONDS = 61


def utc_now() -> str:
    """Return a UTC timestamp with millisecond precision."""
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def suites(root: Path = ROOT) -> dict[str, list[str]]:
    """Return the fixed registered order after verifying its pinned inputs."""
    delta_path = root / f"eval/registrations/{REGISTRATION}.json"
    delta = json.loads(delta_path.read_text(encoding="utf-8"))
    if (
        not isinstance(delta, dict)
        or set(delta) != {"schema", "base_sha256", "graph_sha256", "locations"}
        or delta["schema"] != REGISTRATION
        or delta["locations"] != "all_source_locators"
        or not isinstance(delta["base_sha256"], str)
        or not isinstance(delta["graph_sha256"], str)
    ):
        raise ValueError("invalid_registration")
    base_path = root / "eval/registrations/luna-batch.v1.json"
    if _sha(base_path) != delta["base_sha256"]:
        raise ValueError("base_registration_mismatch")
    batch = json.loads(base_path.read_text(encoding="utf-8"))
    pinned = dict(batch["pinned"])
    if GRAPH_PATH not in pinned:
        raise ValueError("invalid_registration")
    pinned[GRAPH_PATH] = delta["graph_sha256"]
    for relative, expected in pinned.items():
        if _sha(root / relative) != expected:
            raise ValueError("pinned_input_mismatch")
    if _sha(root / "eval/luna_responses.py") not in {
        batch["original_adapter_sha256"],
        batch["guarded_adapter_sha256"],
    }:
        raise ValueError("adapter_mismatch")
    orders = batch["registered_order"]
    if set(orders) != {"H", "JMLR", "astro"} or any(
        not isinstance(ids, list)
        or not ids
        or len(ids) != len(set(ids))
        or any(not TASK_RE.fullmatch(item) for item in ids)
        for ids in orders.values()
    ):
        raise ValueError("invalid_registration_order")
    return orders


def _sha(path: Path) -> str:
    """Hash a registered input file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plan(root: Path = ROOT) -> dict[str, Any]:
    """Build a plan summary without loading task prompts or starting a runner."""
    groups = suites(root)
    return {
        "mode": "offline_plan",
        "registration": REGISTRATION,
        "task_counts": {name: len(ids) for name, ids in groups.items()},
        "task_order": groups,
        "live_requests": 0,
    }


def _safe_json(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    if any(
        token in text for token in ("Bearer ", "/Users/", "/private/tmp", "file://", "/home/")
    ) or re.search(r"sk-[A-Za-z0-9_-]{12,}", text):
        raise ValueError("redaction_failure")
    return text + "\n"


def clean_refs(refs: object) -> list[dict[str, Any]]:
    """Retain scorer locator fields while dropping snippets and source names."""
    if not isinstance(refs, list):
        return []
    keys = {
        "kind",
        "evidence_ids",
        "file_id",
        "page",
        "parse_revision",
        "block_id",
        "locatable",
        "line_start",
        "line_end",
    }
    return [
        {key: value for key, value in ref.items() if key in keys}
        for ref in refs
        if isinstance(ref, dict)
    ]


def clean_trace(trace: object) -> list[dict[str, Any]]:
    """Keep action metadata and locator IDs; discard arbitrary tool arguments."""
    if not isinstance(trace, list):
        return []
    safe = []
    for row in trace:
        if not isinstance(row, dict) or row.get("kind") not in ("action", "stop", "terminal"):
            continue
        item = {"kind": row["kind"]}
        for key in ("stopped", "duplicate_query", "ok", "budget_triggered"):
            if isinstance(row.get(key), bool):
                item[key] = row[key]
        for key in ("evidence_count", "steps"):
            if type(row.get(key)) is int:
                item[key] = row[key]
        for key in ("terminal", "failure"):
            if row.get(key) in ("final", "approval_required", "tool_failed"):
                item[key] = row[key]
        if isinstance(row.get("tool"), str) and re.fullmatch(r"[A-Za-z0-9_]{1,48}", row["tool"]):
            item["tool"] = row["tool"]
        route = row.get("route")
        if isinstance(route, str) and len(route) <= 32 and "/" not in route and "\\" not in route:
            item["route"] = route
        summary = row.get("parameter_summary")
        if isinstance(summary, dict) and type(summary.get("top_k")) is int:
            item["parameter_summary"] = {"top_k": summary["top_k"]}
        for key in ("query_hash",):
            if isinstance(row.get(key), str) and re.fullmatch(r"[a-f0-9]{64}", row[key]):
                item[key] = row[key]
        locations = row.get("locations")
        if isinstance(locations, list):
            item["locations"] = [
                {
                    key: location[key]
                    for key in (
                        "evidence_id",
                        "file_id",
                        "parse_revision",
                        "page",
                        "line_start",
                        "line_end",
                    )
                    if (
                        isinstance(location.get(key), str)
                        and re.fullmatch(r"[A-Za-z0-9_-]{1,24}", location[key])
                    )
                    or (key != "evidence_id" and type(location.get(key)) is int)
                }
                for location in locations
                if isinstance(location, dict)
            ]
        safe.append(item)
    return safe


def _usage(
    records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int | None]]:
    calls = []
    sums = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    complete = {key: bool(records) for key in sums}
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
            for key in sums
            if isinstance(usage, dict) and type(usage.get(key)) is int
        }
        for key in sums:
            amount = clean_usage.get(key)
            if type(amount) is int:
                sums[key] += amount
            else:
                complete[key] = False
        item["usage"] = clean_usage or None
        calls.append(item)
    return calls, {key: sums[key] if complete[key] else None for key in sums}


def _precheck_signal(text: object) -> dict[str, bool | int | None]:
    """Project only strict public-answer JSON shape and two explicit fields."""
    signal: dict[str, bool | int | None] = {
        "evidence_insufficient": None,
        "citation_count": None,
        "parseable": None,
    }
    if not isinstance(text, str):
        return signal
    signal["parseable"] = False

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate_json_key")
            value[key] = item
        return value

    def reject_constant(_value: str) -> None:
        raise ValueError("invalid_json_constant")

    try:
        value = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
        return signal
    if not isinstance(value, dict):
        return signal
    signal["parseable"] = True
    insufficient = value.get("evidence_insufficient")
    if type(insufficient) is bool:
        signal["evidence_insufficient"] = insufficient
    citations = value.get("citations")
    if isinstance(citations, list) and all(isinstance(item, str) for item in citations):
        signal["citation_count"] = len(citations)
    return signal


def _terminal_state(result: object) -> str:
    """Classify only the final visible answer, independently from the precheck."""
    if not isinstance(result, dict) or result.get("status") not in ("complete", "partial"):
        return "missing"
    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return "missing"
    from quill_agent.agent.graph import NO_EVIDENCE_REPLY, UNVERIFIED_REPLY  # noqa: PLC0415

    if answer == NO_EVIDENCE_REPLY:
        return "no_evidence"
    if answer == UNVERIFIED_REPLY:
        return "unverified"
    return "answer"


class _SignalAdapter:
    """Transparent proxy retaining only its current call's non-tool projection."""

    def __init__(self, adapter: object) -> None:
        self._adapter = adapter
        self.signal = _precheck_signal(None)

    async def __call__(self, *args: object, **kwargs: object) -> object:
        self.signal = _precheck_signal(None)
        completion = await self._adapter(*args, **kwargs)  # type: ignore[operator]
        if not getattr(completion, "tool_calls", ()):
            self.signal = _precheck_signal(getattr(completion, "text", None))
        return completion


def _clean_precheck(value: object) -> dict[str, bool | int | None]:
    """Whitelist typed precheck signals from injected runner results."""
    value = value if isinstance(value, dict) else {}
    insufficient = value.get("evidence_insufficient")
    citations = value.get("citation_count")
    parseable = value.get("parseable")
    return {
        "evidence_insufficient": insufficient if type(insufficient) is bool else None,
        "citation_count": citations if type(citations) is int and citations >= 0 else None,
        "parseable": parseable if type(parseable) is bool else None,
    }


def run_one(
    task_id: str,
    output_dir: Path,
    runner: Callable[[str], Any],
    *,
    root: Path = ROOT,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Run exactly one injected task under an output-directory lock and ledger."""
    groups = suites(root)
    suite = next((name for name, ids in groups.items() if task_id in ids), None)
    if suite is None:
        raise ValueError("unregistered_task_id")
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
        if any(
            not isinstance(row, dict) or row.get("registration") != REGISTRATION for row in rows
        ):
            raise RuntimeError("registration_mismatch")
        prior = rows[-1] if rows else None
        if prior and prior.get("state") != "closed":
            raise RuntimeError("ledger_halted")
        if prior and clock() < prior.get("next_allowed", 0):
            raise RuntimeError("cooldown")
        result_path = output_dir / f"{task_id}.json"
        if result_path.exists() or any(row.get("task") == task_id for row in rows):
            raise FileExistsError("task_exists")
        closed = [
            row["task"]
            for row in rows
            if row.get("suite") == suite and row.get("state") == "closed"
        ]
        if closed != groups[suite][: len(closed)]:
            raise RuntimeError("sequence_corrupt")
        if len(closed) == len(groups[suite]):
            raise RuntimeError("suite_complete")
        expected = groups[suite][len(closed)]
        if task_id != expected:
            raise RuntimeError("out_of_order_task")

        def event(state: str, **fields: Any) -> None:
            row = {
                "registration": REGISTRATION,
                "task": task_id,
                "at": utc_now(),
                "state": state,
                **fields,
            }
            with state_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")

        event("running", suite=suite)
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
            clean_result: dict[str, Any] = (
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
            clean_result["refs"] = (
                clean_refs(answer.get("refs")) if isinstance(answer, dict) else []
            )
            clean_result["trace"] = (
                clean_trace(answer.get("trace")) if isinstance(answer, dict) else []
            )
            clean_result["precheck"] = _clean_precheck(
                answer.get("precheck") if isinstance(answer, dict) else None
            )
            clean_result["terminal_state"] = _terminal_state(answer)
            if clean_result.get("status") not in ("complete", "partial") or not (
                isinstance(clean_result.get("answer"), str) and clean_result["answer"].strip()
            ):
                failure = "invalid_response"
            _safe_json(clean_result)
        except BaseException as exc:  # noqa: BLE001 - persist a halt record on interruption
            clean_result = {
                "status": "exception",
                "reason": type(exc).__name__,
                "precheck": _clean_precheck(None),
                "terminal_state": "missing",
            }
            adapter = getattr(runner, "adapter", None)
            calls, usage = _usage(getattr(adapter, "records", []))
            failure = type(exc).__name__
        duration = round((time.monotonic() - start) * 1000)
        halt = bool(
            failure or not calls or any(call.get("status") != "completed" for call in calls)
        )
        record = {
            "registration": REGISTRATION,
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
        retry_wait = max(
            [COOLDOWN_SECONDS]
            + [
                int(call["retry_after"]) + 1
                for call in calls
                if str(call.get("retry_after", "")).isdigit()
            ]
        )
        next_allowed = clock() + retry_wait
        event(
            "halted" if halt else "closed",
            suite=suite,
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

        observer = _SignalAdapter(adapter)
        if task_id.startswith("H"):
            payload = json.loads((root / "eval/datasets/luna-holdout.v1.json").read_text())
            registration = json.loads(
                (root / "eval/registrations/luna-holdout.v1.json").read_text()
            )
            ident, repeat = task_id.rsplit("-s", 1)
            task = next(item for item in payload["tasks"] if item["id"] == ident)
            documents = [item for item in payload["documents"] if item["id"] in task["doc_ids"]]
            result = await run_trial(
                documents,
                task["question"],
                observer,
                assets / "rag-assets/e5",
                work_dir=output_dir,
            )
            result = {key: value for key, value in result.items() if key != "blind"} | {
                "task": ident,
                "split": registration["tasks"][ident]["split"],
                "repeat": int(repeat),
            }
        else:
            from eval.luna_papers import run_paper_trial  # noqa: PLC0415

            suite = "jmlr" if task_id.startswith("JQ") else "astro"
            result = await run_paper_trial(suite, task_id, root, assets, output_dir, observer)
        return {**result, "precheck": observer.signal}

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
    with (
        TemporaryDirectory(prefix="luna-live-") as home,
        patch.dict(
            os.environ,
            {
                "HOME": home,
                "QUILL_DATA_DIR": str(Path(home) / "data"),
                "QUILL_PROJECTS_DIR": str(Path(home) / "projects"),
                "QUILL_DATABASE_URL": "sqlite+aiosqlite:///:memory:",
            },
        ),
    ):
        try:
            result = run_one(
                args.task, args.output, _default_runner(ROOT, args.assets, args.output, adapter)
            )
        except Exception as exc:  # noqa: BLE001 - CLI errors must not expose paths or tool text
            print(_safe_json({"status": "halted", "reason": type(exc).__name__}))
            return 2
    print(_safe_json(result))
    return 2 if result.get("halt") else 0


if __name__ == "__main__":
    raise SystemExit(main())
