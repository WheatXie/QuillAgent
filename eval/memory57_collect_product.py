"""Offline product operations for #57. Only the model and background scheduling are replaced."""

import asyncio
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import config, main
from quill_agent.agent import graph, service
from quill_agent.agent.tools import ToolContext
from quill_agent.db.engine import SessionFactory
from quill_agent.db.models import File, Message
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings


class CollectionError(ValueError):
    """Only fixed diagnostic codes may escape the isolated collector."""


def require(condition: object, code: str) -> None:
    """Fail closed even under python -O."""
    if not condition:
        raise CollectionError(code)


@dataclass(frozen=True)
class Document:
    """Verified on-disk product file and its current parsed blocks."""

    id: str
    revision: int
    digest: str
    blocks: frozenset[str]


async def verify_document(db: AsyncSession, project: str, fid: str) -> Document:
    """Reopen the original and the published block snapshot, checking scope and hash."""
    file = await db.get_one(File, fid, populate_existing=True)
    require(file.project_id == project and not file.deleted_at, "file_scope")
    path = config.PROJECTS_DIR / project / file.name
    digest = sha256(path.read_bytes()).hexdigest()
    require(digest == file.content_hash, "file_hash")
    doc = await main.file_blocks(fid, db)
    blocks = frozenset(b["id"] for b in doc["blocks"] if b["text"].strip())
    require(blocks and doc["parse_revision"] == file.parse_revision, "block_version")
    return Document(fid, file.parse_revision, digest, blocks)


async def publish(
    project: str, index: int, text: str, previous: Document | None = None
) -> Document:
    """Use the Markdown upload/reparse queue synchronously. Skip only vector indexing."""
    with patch.object(main._WORKER, "wake", asyncio.Event()), patch.object(main, "run_index"):
        async with SessionFactory() as db:
            if previous:
                row = await main.reparse_file(previous.id, db)
            else:
                upload = UploadFile(BytesIO(text.encode()), filename=f"study-{index}.md")
                row = await main.upload_file(project, db, upload)
        await main.run_parse(row["id"])
        await asyncio.sleep(0)
    async with SessionFactory() as db:
        document = await verify_document(db, project, row["id"])
    if previous:
        require(document.revision > previous.revision, "reparse_version")
    return document


@dataclass
class _Reader:
    file_id: str
    requested: bool = False

    async def __call__(
        self,
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        del settings
        if not self.requested:
            require(any(t["function"]["name"] == "read_file" for t in tools or ()), "tool_missing")
            self.requested = True
            call = ToolCallRequest("read", "read_file", json.dumps({"file_id": self.file_id}))
            return ToolCompletion("", "", (call,), None)
        result = next(m for m in reversed(messages) if m["role"] == "tool")
        match = re.search(r"\[(E\d+)\]", result.get("content") or "")
        if not match:
            raise CollectionError("no_evidence")
        eid = match[1]
        reply = {
            "answer": f"已读取指定材料的记录 [{eid}]。",
            "citations": [eid],
            "evidence_insufficient": False,
        }
        return ToolCompletion(json.dumps(reply), "", (), None)


async def read(sid: str, document: Document, question: str) -> str:
    """Run the service, graph, real read tool and final answer transaction."""

    def build(tool_ctx: ToolContext, settings: ModelSettings) -> graph.ResearchGraph:
        return graph.build_research_graph(
            tool_ctx=tool_ctx, settings=settings, model_caller=_Reader(document.id)
        )

    local = ModelSettings(base_url="", model="offline", api_key="")
    with (
        patch.object(service, "_load_settings", return_value=local),
        patch.object(service, "_build_agent_graph", build),
    ):
        events = [
            event
            async for event in service.stream_turn(
                sid, question, mode="agent", scope="file", file_id=document.id
            )
        ]
    require(events and events[-1]["type"] == "done", "turn_incomplete")
    results = [e for e in events if e["type"] == "tool_result"]
    require(len(results) == 1 and results[0].get("ok") is True, "unsuccessful_read")
    require(results[0].get("name") == "read_file", "unexpected_tool")
    assistant = events[-1]["assistant"]
    if not isinstance(assistant, dict):
        raise CollectionError("missing_answer")
    mid = str(assistant["id"])
    async with SessionFactory() as db:
        message = await db.get_one(Message, mid)
        receipt = message.procedure_receipt or {}
        context = message.research_context or {}
        require(message.session_id == sid and message.role == "assistant", "answer_scope")
        require(context.get("reads") == 1 and context.get("tool_errors") == 0, "read_count")
        require(
            receipt.get("tool") == "read_file"
            and receipt.get("file_id") == document.id
            and receipt.get("block_id") in document.blocks
            and results[0].get("evidence_ids") == [receipt.get("evidence_id")],
            "receipt_mismatch",
        )
    return mid
