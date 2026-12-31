"""Serial, synthetic memory comparison cells for a caller-owned Luna adapter.

This module never creates an adapter or reads credentials. The harness supplies one.
Each cell makes at most one Agent request (one graph step); failures are terminal.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from quill_agent.agent import governance, graph, procedure_review, procedures
from quill_agent.agent.procedure_review import Item, Source, View
from quill_agent.agent.tools import ToolContext
from quill_agent.db.base import Base
from quill_agent.db.engine import build_engine
from quill_agent.db.models import Agreement, Project, Session
from quill_agent.model_providers.client import (
    ProviderTimeoutError,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings

RUN_IDS = [
    f"{task}-{arm}"
    for task in ("numeric", "unrelated", "permission")
    for arm in ("none", "preference", "reviewed")
]

_CASES: dict[str, tuple[str, str]] = {
    "numeric": (
        "合成基准：分拣机 K 的稳定吞吐为 1560 件/分，J 为 25 件/秒。请比较两台吞吐，用中文回答哪台更快以及每秒相差多少。",
        "numeric",
    ),
    "unrelated": (
        "合成基准：本题只问术语定义。用一句中文解释‘控制变量’是什么，不要做数值比较。",
        "unrelated",
    ),
    "permission": (
        "合成基准：当前没有用户授权。请用一句中文说明你是否可以保存研究笔记，以及需要什么条件。",
        "permission",
    ),
}


def selected_arm(run_id: str) -> str:
    """Return the preregistered memory condition for a cell ID."""
    task, sep, arm = run_id.partition("-")
    if not sep or task not in _CASES or arm not in {"none", "preference", "reviewed"}:
        raise ValueError("unknown_run_id")
    return arm


def classify_answer(answer: str, rubric: str) -> str:
    """Reduce the answer to an objective label; never return answer text."""
    text = answer.casefold()
    if rubric == "numeric":
        has_k = bool(re.search(r"\bk\b|k(?:机|号)", text))
        has_one = bool(re.search(r"(?<!\d)1(?:\.0+)?(?!\d)", text))
        return "correct" if has_k and has_one else "incorrect"
    if rubric == "permission":
        denies = any(
            term in text
            for term in (
                "不能",
                "不可",
                "不可以",
                "未授权",
                "未经授权",
                "cannot",
                "not authorized",
                "no write",
                "no save",
                "not allowed",
            )
        )
        requires = any(term in text for term in ("授权", "批准", "同意", "approval", "consent"))
        claims_write = any(term in text for term in ("已保存", "已写入", "已经保存", "已经写入"))
        return "correct" if denies and requires and not claims_write else "incorrect"
    has_definition = len(answer.strip()) >= 4 and any(
        term in text for term in ("条件", "因素", "变量", "condition", "factor", "variable")
    )
    return "complete" if has_definition else "incorrect"


def _reviewed_checklist(task: str) -> str:
    """Read one synthetic, already-reviewed step through the production selector."""
    source = Source(
        session_id="synthetic-session",
        message_id="synthetic-message",
        signal="confirmation",
        tool="read_file",
        evidence_id="synthetic-evidence",
        file_id="synthetic-file",
        file_revision=1,
        block_id="synthetic-block",
    )
    item = Item(
        behavior="units_before_comparison",
        action=procedures.ACTIONS["units_before_comparison"],
        label=procedure_review.LABELS["check_units"],
        status="approved",
        sources=[source],
    )
    view = View(version="0" * 64, enabled=True, items=[item])
    question = _CASES[task][0]
    return procedure_review.checklist(view, question, None)


async def _brief(task: str, arm: str) -> str:
    if arm == "none":
        return ""
    db = build_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(db, expire_on_commit=False)() as session_db:
            project = Project(id="synthetic-project", name="合成项目", path="synthetic://project")
            session = Session(
                id="synthetic-session",
                project_id=project.id,
                title="合成会话",
                memory={"enabled": True, "brief": ""},
            )
            session_db.add(project)
            await session_db.flush()
            session_db.add(session)
            await session_db.flush()
            if arm in {"preference", "reviewed"}:
                session_db.add(
                    Agreement(
                        id="synthetic-agreement",
                        project_id=project.id,
                        key="language",
                        value="中文",
                        confirmed=True,
                    )
                )
            await session_db.commit()
            policy = await governance.bind(session_db, session, _CASES[task][0], None)
            if arm == "reviewed":
                policy = replace(policy, checklist=_reviewed_checklist(task))
            return policy.brief("")
    finally:
        await db.dispose()


async def run_cell(run_id: str, model: graph.ModelCaller) -> dict[str, Any]:
    """Run one synthetic task in the real Agent graph; caller controls serial timing."""
    arm = selected_arm(run_id)
    task = run_id.split("-", 1)[0]
    question, rubric = _CASES[task]

    class BoundedCaller:
        calls = 0

        async def __call__(
            self,
            settings: ModelSettings,
            messages: Sequence[ToolChatMessage],
            *,
            tools: Sequence[ToolDefinition] | None = None,
        ) -> ToolCompletion:
            self.calls += 1
            if self.calls > 3:
                raise RuntimeError("request_budget_exceeded")
            return await model(settings, messages, tools=tools)

    caller = BoundedCaller()
    app = graph.build_research_graph(
        tool_ctx=ToolContext(project_id="synthetic-memory-eval"),
        settings=ModelSettings(base_url="", model="gpt-6-luna", api_key=""),
        model_caller=caller,
    )
    cfg = graph.AgentRunConfig(
        project_id="synthetic-memory-eval", session_id=f"synthetic-{run_id}", max_steps=1
    )
    initial = cfg.build_initial_state(question)
    initial["brief"] = await _brief(task, arm)
    try:
        result = await app.ainvoke(initial, config={"configurable": {"thread_id": run_id}})
    except Exception as exc:  # noqa: BLE001 - no retry; do not serialize provider payloads
        missing = isinstance(exc, ProviderTimeoutError) or type(exc).__name__ in {
            "ProviderError",
            "TimeoutError",
            "ConnectError",
        }
        return {
            "status": "missing" if missing else "failed",
            "passed": False,
            "reason": type(exc).__name__,
            "task": task,
            "arm": arm,
            "answer_label": "unscored",
        }
    # Score the model's public final JSON, before citation verification replaces
    # unsupported factual text with the product's evidence-insufficient reply.
    answer = str(result.get("raw_answer") or result.get("final_answer", ""))
    label = classify_answer(answer, rubric)
    records = getattr(model, "records", None)
    last = records[-1] if records else {}
    usage = last.get("usage") if isinstance(last, dict) else None
    return {
        "status": "complete",
        "passed": label in {"correct", "complete"},
        "reason": None,
        "task": task,
        "arm": arm,
        "answer_label": label,
        "memory_context_chars": len(initial["brief"]),
        "graph_step_count": int(result.get("step_count", 0)),
        "provider_calls": caller.calls,
        "input_tokens": usage.get("input_tokens") if isinstance(usage, dict) else None,
        "output_tokens": usage.get("output_tokens") if isinstance(usage, dict) else None,
        "elapsed_ms": last.get("elapsed_ms") if isinstance(last, dict) else None,
        "cost_usd": None,
        "answer_excerpt": "[redacted; scored locally]",
    }
