"""验证精读能读到长页末尾，索引未齐全时能找回可读文献。"""

import asyncio
import re
from pathlib import Path

import pytest
from helpers import block, line
from test_agent_hybrid_qa import _offline_retriever, _seed_two_indexed_papers, _setup_env
from test_sandbox_and_tools import _make_doc, _write_blocks

from quill_agent.agent import service
from quill_agent.agent.tools import EvidenceRegistry, ToolContext, execute_tool
from quill_agent.blocks import BlocksDoc
from quill_agent.db.models import File, new_id


async def _check_reads(ctx: ToolContext, reg: EvidenceRegistry, fid: str) -> dict[str, str]:
    formula = await execute_tool(
        "search_project", {"file_ids": [fid], "query": "eq. (123)", "top_k": 1}, ctx, reg
    )
    assert "x+y" in formula.content and r"\tag{123}" in formula.content
    refs, missing = reg.resolve_citations(formula.evidence_ids)
    assert not missing and [ref["block_id"] for ref in refs] == ["main", "tag"]
    first = await execute_tool("read_file", {"file_id": fid}, ctx, reg)
    cursor_match = re.search(r"next_cursor=([\w-]+)", first.content)
    assert cursor_match and "uniquequartz" not in first.content
    args = {"file_id": fid, "cursor": cursor_match[1]}
    second = await execute_tool("read_file", args, ctx, reg)
    assert "uniquequartz" in second.content and "next_cursor=" not in second.content
    assert (first.content + second.content).count("甲") == 4010
    exact = await execute_tool("read_file", {"file_id": fid, "contains": "QUARTZNEEDLE"}, ctx, reg)
    assert "quartzneedle" in exact.content and "甲" not in exact.content
    wrong_page = await execute_tool("read_file", {**args, "page_end": 1}, ctx, reg)
    assert wrong_page.error == "invalid_cursor"
    return args


def _document(fid: str) -> BlocksDoc:
    text = "甲" * 4010 + " uniquequartz"
    return _make_doc(
        fid,
        [
            block(
                id="long",
                type="text",
                text=text,
                lines=[line(10, 20, text)],
                bbox=[46, 10, 300, 20],
                parse_revision=2,
            ),
            block(
                id="main",
                type="formula",
                text="x+y",
                bbox=[46, 30, 300, 40],
                parse_revision=2,
                reading_order=1,
            ),
            block(
                id="tag",
                type="formula",
                text=r"=z\tag{123}",
                bbox=[46, 50, 300, 60],
                parse_revision=2,
                reading_order=2,
            ),
            block(
                id="tail",
                type="text",
                text="quartzneedle",
                bbox=[46, 70, 300, 80],
                parse_revision=2,
                reading_order=3,
            ),
        ],
    )


async def _check_scope(
    ctx: ToolContext, reg: EvidenceRegistry, fid: str, indexed: str, session_id: str
) -> None:
    target = await service._resolve_project_target(session_id)
    hits, _ = await service._run_hybrid_search(target, "quartzneedle")
    assert any(item.file_id == fid and item.content == "quartzneedle" for item in hits.hits)
    found = await execute_tool("search_project", {"query": "quartzneedle"}, ctx, reg)
    assert "quartzneedle" in found.content
    scoped = await execute_tool(
        "search_project", {"query": "quartzneedle", "file_ids": [indexed]}, ctx, reg
    )
    assert "quartzneedle" not in scoped.content


def test_partial_index_and_continuation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """同库两篇已索引，第三篇只有正文。验证两种模式、单篇范围和换版过期。"""
    env = _setup_env(tmp_path, monkeypatch)
    doc = _document(fid := new_id())
    _write_blocks(env.derived_dir, fid, doc)
    ctx = ToolContext(
        project_id=env.project_id,
        session_factory=env.session_factory,
        derived_dir=env.derived_dir,
        retriever_factory=_offline_retriever,
    )
    reg = EvidenceRegistry()

    async def scenario() -> None:
        indexed, _ = await _seed_two_indexed_papers(env)
        async with env.session_factory() as db:
            db.add(
                File(
                    id=fid,
                    project_id=env.project_id,
                    name="partial.pdf",
                    status="ready",
                    parse_revision=2,
                    index_status="failed",
                )
            )
            await db.commit()
        await _check_scope(ctx, reg, fid, indexed, env.session_id)
        args = await _check_reads(ctx, reg, fid)
        doc["blocks"][1]["text"] = "y+z"
        _write_blocks(env.derived_dir, fid, doc)
        changed = await execute_tool("read_file", args, ctx, reg)
        assert changed.error == "invalid_cursor"
        doc["parse_revision"] = 3
        _write_blocks(env.derived_dir, fid, doc)
        stale = await execute_tool("read_file", {"file_id": fid}, ctx, reg)
        assert stale.error == "stale_revision"
        outdated = await execute_tool("search_project", {"query": "quartzneedle"}, ctx, reg)
        assert "quartzneedle" not in outdated.content

    async def run() -> None:
        try:
            await scenario()
        finally:
            await env.engine.dispose()

    asyncio.run(run())
