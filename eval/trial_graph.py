"""One isolated, offline-capable run through QuillAgent's real research graph."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from contextlib import redirect_stdout
from os import devnull
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker

from quill_agent.agent.graph import (
    NO_EVIDENCE_REPLY,
    PROJECT_MAX_STEPS,
    UNVERIFIED_REPLY,
    AgentRunConfig,
    build_research_graph,
    stream_agent_run,
)
from quill_agent.agent.tools import ToolContext
from quill_agent.blocks import BlocksDoc
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Base, File, Project
from quill_agent.model_providers.reranker import RerankItem
from quill_agent.model_providers.settings import ModelSettings
from quill_agent.retrieval.hybrid import PgHybridRetriever

_ID = re.compile(r"^[A-Za-z0-9]{1,24}$")


def _hash(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_documents(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not documents:
        raise ValueError("documents must contain at least one synthetic document")
    checked: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_names: set[str] = set()
    for item in documents:
        if not isinstance(item, dict):
            raise ValueError("each document must be an object")
        file_id, name, pages = item.get("id"), item.get("name"), item.get("pages")
        if not isinstance(file_id, str) or not _ID.fullmatch(file_id) or file_id in seen:
            raise ValueError("document ids must be unique short alphanumeric strings")
        if (
            not isinstance(name, str)
            or not name.lower().endswith(".pdf")
            or "/" in name
            or "\\" in name
        ):
            raise ValueError("document names must be PDF basenames")
        if name.casefold() in seen_names:
            raise ValueError("document names must be unique")
        if (
            not isinstance(pages, list)
            or not pages
            or any(not isinstance(page, str) or not page.strip() for page in pages)
        ):
            raise ValueError("documents need a nonempty list of text pages")
        seen.add(file_id)
        seen_names.add(name.casefold())
        checked.append({"id": file_id, "name": name, "pages": [page.strip() for page in pages]})
    return checked


def _trace(events: list[dict[str, Any]], max_steps: int) -> list[dict[str, Any]]:
    trace: list[dict[str, Any]] = []
    pending: dict[str, dict[str, Any]] = {}
    seen_queries: set[str] = set()
    for event in events:
        kind = event.get("type")
        if kind == "tool_call":
            name = str(event.get("name", "unknown"))
            args = event.get("arguments") if isinstance(event.get("arguments"), dict) else {}
            if not isinstance(args, dict):
                args = {}
            query_hash = (
                _hash(" ".join(str(args.get("query", "")).split()))
                if name == "search_project"
                else None
            )
            item = {
                "kind": "action",
                "tool": name,
                "route": None,
                "parameter_summary": {
                    "keys": sorted(str(key) for key in args),
                    "top_k": args.get("top_k") if isinstance(args.get("top_k"), int) else None,
                    "query_hash": query_hash,
                },
                "query_hash": query_hash,
                "duplicate_query": bool(query_hash and query_hash in seen_queries),
                "evidence_count": 0,
                "stopped": False,
                "terminal": None,
            }
            if query_hash:
                seen_queries.add(query_hash)
            pending[str(event.get("call_id", len(trace)))] = item
            trace.append(item)
        elif kind == "tool_result":
            call_id = str(event.get("call_id", ""))
            item = pending.get(call_id)
            if item is not None:
                item["route"] = (
                    event.get("search_route") if item["tool"] == "search_project" else None
                )
                item["evidence_count"] = (
                    len(event.get("evidence_ids", []))
                    if isinstance(event.get("evidence_ids"), list)
                    else 0
                )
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
                        if key in location
                    }
                    for location in event.get("locations", [])
                    if isinstance(location, dict)
                ]
                item["ok"] = bool(event.get("ok"))
                if event.get("error"):
                    item["failure"] = "tool_failed"
        elif kind == "approval_required":
            trace.append({"kind": "stop", "stopped": True, "terminal": "approval_required"})
        elif kind == "final":
            trace.append(
                {
                    "kind": "terminal",
                    "stopped": True,
                    "terminal": "final",
                    "steps": int(event.get("steps", 0)),
                    "budget_triggered": int(event.get("steps", 0)) >= max_steps,
                }
            )
    return trace


async def run_trial(
    documents: list[dict],
    question: str,
    model,
    model_dir: Path,
    *,
    work_dir: Path | None = None,
    max_steps: int = PROJECT_MAX_STEPS,
    embed_fn: Callable[[list[str], str], list[list[float]]] | None = None,
) -> dict:
    """Run one isolated project-scope trial; `model` implements the ModelCaller protocol."""
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be nonempty text")
    if (
        isinstance(max_steps, bool)
        or not isinstance(max_steps, int)
        or not 1 <= max_steps <= PROJECT_MAX_STEPS
    ):
        raise ValueError(f"max_steps must be between 1 and {PROJECT_MAX_STEPS}")
    docs = _validate_documents(documents)

    if embed_fn is None:
        # The encoder is local and pinned by its asset manifest; no model request is made here.
        # Keep this optional import inside the branch so fixed-embedding tests need no encoder stack.
        from eval.rag_encode import Encoder  # noqa: PLC0415

        encoder = Encoder(Path(model_dir))

        def encode(texts: list[str], prefix: str) -> list[list[float]]:
            with Path(devnull).open("w", encoding="utf-8") as sink, redirect_stdout(sink):
                return encoder.encode(texts, prefix).tolist()
    else:

        def encode(texts: list[str], prefix: str) -> list[list[float]]:
            return embed_fn(texts, prefix)

    engine = build_engine("sqlite+aiosqlite:///:memory:")
    parent = str(work_dir) if work_dir is not None else None
    events: list[dict[str, Any]] = []
    try:
        with TemporaryDirectory(prefix="quill-trial-", dir=parent) as raw_dir:
            root = Path(raw_dir)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)

            prefix = ["passage: "]

            async def embed(texts):
                return encode(list(texts), prefix[0])

            async def no_rerank(
                _query: str, _docs: Sequence[str], _top_n: int
            ) -> Sequence[RerankItem]:
                return []

            retriever = PgHybridRetriever(
                embed_fn=embed, rerank_fn=no_rerank, embedding_model_id="e5-local-trial"
            )
            project_id = "trialproject"
            async with factory() as session:
                session.add(
                    Project(
                        id=project_id, name="Synthetic Trial", path=str(root), memory_enabled=False
                    )
                )
                await session.flush()
                for doc in docs:
                    file_hash = _hash(doc["pages"])
                    file_row = File(
                        id=doc["id"],
                        name=doc["name"],
                        project_id=project_id,
                        content_hash=file_hash,
                        status="ready",
                        index_status="ready",
                        parse_revision=1,
                    )
                    session.add(file_row)
                    await session.flush()
                    blocks = []
                    for page_no, text in enumerate(doc["pages"], 1):
                        block_id = f"{doc['id']}-p{page_no}"
                        blocks.append(
                            {
                                "id": block_id,
                                "page": page_no,
                                "source_order": page_no - 1,
                                "reading_order": page_no - 1,
                                "type": "text",
                                "level": 0,
                                "bbox": [46.0, 72.0, 560.0, 180.0],
                                "rects": [[46.0, 72.0, 560.0, 180.0]],
                                "lines": [{"bbox": [46.0, 72.0, 560.0, 180.0], "text": text}],
                                "text": text,
                                "markup": text,
                                "markup_format": None,
                                "cells": None,
                                "asset_ref": None,
                                "section_path": [],
                                "content_source": "pymupdf",
                                "geometry_source": "pymupdf",
                                "type_source": "parser",
                                "replaced_block_ids": [],
                                "parse_revision": 1,
                            }
                        )
                    blocks_doc: BlocksDoc = {
                        "file_id": doc["id"],
                        "parse_revision": 1,
                        "engine": "pymupdf",
                        "page_count": len(doc["pages"]),
                        "pages": [
                            {
                                "page": number,
                                "width": 612.0,
                                "height": 792.0,
                                "rotation": 0,
                                "coordinate_space": "page_pt_top_left",
                            }
                            for number in range(1, len(doc["pages"]) + 1)
                        ],
                        "outline": [],
                        "blocks": blocks,
                        "elapsed_ms": 1,
                    }
                    derived = root / doc["id"]
                    derived.mkdir()
                    (derived / "blocks.json").write_text(json.dumps(blocks_doc), encoding="utf-8")
                    await retriever.index_document(
                        session,
                        project_id=project_id,
                        file_id=doc["id"],
                        blocks_doc=blocks_doc,
                        file_hash=file_hash,
                        doc_title=doc["name"],
                    )

            # Keep a route-aware E5 query closure while preserving the retriever's no-rerank path.
            prefix[0] = "query: "
            tool_ctx = ToolContext(
                project_id=project_id,
                session_factory=factory,
                derived_dir=root,
                projects_dir=root,
                retriever_factory=lambda: retriever,
            )
            settings = ModelSettings(
                base_url="http://127.0.0.1:9/v1", api_key="offline-only", model="offline-trial"
            )
            graph = build_research_graph(tool_ctx=tool_ctx, settings=settings, model_caller=model)
            run_id = uuid4().hex
            config = AgentRunConfig(
                project_id=project_id, session_id=run_id, scope="project", max_steps=max_steps
            )
            async for event in stream_agent_run(
                graph,
                thread_id=run_id,
                initial_input=config.build_initial_state(question.strip()),
            ):
                events.append(event)
            finals = [event for event in events if event.get("type") == "final"]
            approval = any(event.get("type") == "approval_required" for event in events)
            trace = _trace(events, max_steps)
            attempted_steps = sum(event.get("type") == "tool_call" for event in events)
            if approval:
                return {
                    "answer": "",
                    "insufficient": None,
                    "refs": [],
                    "steps": attempted_steps,
                    "status": "stopped",
                    "reason": "approval_required",
                    "trace": trace,
                    "blind": {"response_id": _hash(run_id), "answer": "", "evidence_map": {}},
                }
            if not finals:
                failures = [
                    event
                    for event in events
                    if event.get("type") == "tool_result" and not event.get("ok")
                ]
                reason = "tool_failure" if failures else "no_terminal_event"
                return {
                    "answer": "",
                    "insufficient": None,
                    "refs": [],
                    "steps": attempted_steps,
                    "status": "failed",
                    "reason": reason,
                    "trace": trace,
                    "blind": {"response_id": _hash(run_id), "answer": "", "evidence_map": {}},
                }
            final = finals[-1]
            refs = list(final.get("refs", []))
            evidence_map = {
                eid: {
                    key: ref[key]
                    for key in (
                        "file_id",
                        "parse_revision",
                        "block_id",
                        "page",
                        "line_start",
                        "line_end",
                        "locatable",
                    )
                    if key in ref
                }
                for ref in refs
                if ref.get("kind") == "evidence"
                for eid in ref.get("evidence_ids", [])
            }
            answer = str(final.get("answer", ""))
            insufficient = answer in {NO_EVIDENCE_REPLY, UNVERIFIED_REPLY}
            tool_failed = any(
                event.get("type") == "tool_result" and not event.get("ok") for event in events
            )
            return {
                "answer": answer,
                "insufficient": insufficient
                or not bool(answer.strip())
                or bool(final.get("forged_citations")),
                "refs": refs,
                "steps": int(final.get("steps", 0)),
                "status": "partial" if tool_failed else "complete",
                "reason": "tool_failure" if tool_failed else "answer_returned",
                "trace": trace,
                "blind": {
                    "response_id": _hash(run_id),
                    "answer": answer,
                    "evidence_map": evidence_map,
                },
            }
    except Exception as exc:  # noqa: BLE001 - one-shot runner records all graph interruptions safely.
        # Do not retry or expose provider payloads, exception text, or local paths.
        trace = _trace(events, max_steps)
        attempted_steps = sum(event.get("type") == "tool_call" for event in events)
        return {
            "answer": "",
            "insufficient": None,
            "refs": [],
            "steps": attempted_steps,
            "status": "failed",
            "reason": type(exc).__name__,
            "trace": trace,
            "blind": {"response_id": "", "answer": "", "evidence_map": {}},
        }
    finally:
        await engine.dispose()
