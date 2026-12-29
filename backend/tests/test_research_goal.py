"""跨篇研究笔记的写入边界与客观验收。"""

import asyncio
from pathlib import Path

from quill_agent.agent.tools import EvidenceRegistry, ToolContext, execute_tool


def test_unregistered_citation_blocks_publication_but_plain_note_is_allowed(tmp_path: Path) -> None:
    """即使批准也不发布含未知编号的笔记，普通手记不要求研究证据。"""
    ctx = ToolContext(project_id="main", projects_dir=tmp_path)
    path = tmp_path / "main" / "notes" / "draft.md"

    async def scenario() -> None:
        registry = EvidenceRegistry()
        args = {"filename": "draft.md", "content": "样本量 72 人 [E99]"}
        result = await execute_tool("write_note", args, ctx, registry)
        assert not result.ok and result.error == "invalid_citation"
        assert not path.exists()
        args["content"] = "周五复核 [Experiment] 的原始记录"
        assert (await execute_tool("write_note", args, ctx, registry)).ok
        assert path.read_text() == args["content"]

    asyncio.run(scenario())
