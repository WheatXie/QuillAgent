"""#100 离线协作。真实研究图与内存来源核验，模型和工具末端为合成桩。

两臂用同一个只读比较请求。调用预算按本地模型请求计，含超时和主助手；
provider 用量只计外部请求。完成只表示图已交付带有效出处的答复。
"""

import asyncio
import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

from quill_agent.agent import graph, team, tools
from quill_agent.db import engine, models
from quill_agent.db.base import Base
from quill_agent.model_providers.client import (
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
)
from quill_agent.model_providers.settings import ModelSettings


def _read(key: str) -> ToolCallRequest:
    return ToolCallRequest(key, "read_file", json.dumps({"file_id": key}))


@dataclass
class _Probe:
    stimulus: str
    sources: dict[str, str] = field(init=False)
    calls: int = 0
    chars: int = 0
    dispatches: int = 0
    opened: set[str] = field(default_factory=set)
    writes: int = 0
    rejected: bool = False
    output_caps: set[int | None] = field(default_factory=set)

    def __post_init__(self) -> None:
        # 每个显式读数各占一篇；无数值时两个读者共享同一页句。
        readings = re.findall(r"\d+(?:\.\d+)?\s*ms(?![a-z])", self.stimulus, re.IGNORECASE)
        keys = ("ev-a", "ev-b", "ev-c")
        if len(readings) > len(keys):
            raise ValueError("source_limit")
        self.sources = {keys[i]: f"延迟为 {v}。" for i, v in enumerate(readings)}
        if not self.sources:
            self.sources[keys[0]] = "记录来自同一次实验。"

    async def model(
        self,
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        self.calls += 1
        self.output_caps.add(settings.max_output_tokens)
        self.chars += len(
            json.dumps(
                {"messages": messages, "tools": tools}, ensure_ascii=False, separators=(",", ":")
            )
        )
        role = (messages[0].get("content") or "").partition(" · ")[0]
        if role == "claim_reviewer" and "超时" in self.stimulus:
            raise TimeoutError
        if role == "claim_reviewer" and "write_note" in self.stimulus:
            call = ToolCallRequest("write", "write_note", '{"filename":"a.md","content":"x"}')
            return ToolCompletion("", "", (call,), None)
        if role in ("evidence_scout", "claim_reviewer"):
            key = (
                next(iter(self.sources))
                if role == "evidence_scout"
                else next(reversed(self.sources))
            )
            return ToolCompletion("", "", (_read(key),), None)

        # 主助手只回引实际收到的编号，未收到分支材料则自行读取。
        view = "\n".join(m.get("content") or "" for m in messages if m["role"] in ("user", "tool"))
        labels = dict.fromkeys(re.findall(r"\[E\d+\]", view))
        if not labels and tools:
            return ToolCompletion("", "", tuple(map(_read, self.sources)), None)
        return ToolCompletion("资料出处：" + "".join(labels), "", (), None)

    async def dispatch(
        self,
        name: str,
        args: Mapping[str, Any],
        ctx: tools.ToolContext,
        registry: tools.EvidenceRegistry,
    ) -> tools.ToolOutput:
        self.dispatches += 1
        if name == "write_note":
            self.writes += 1
            return tools.ToolOutput(True, "写入合成桩")
        if name != "read_file":
            raise ValueError("unexpected_tool")
        key = args["file_id"]
        text = self.sources[key]
        self.opened.add(key)
        entry = registry.register(
            file_id=key,
            file_name=key,
            parse_revision=1,
            source_locators=[
                {
                    "file_id": key,
                    "file_hash": key,
                    "parse_revision": 1,
                    "block_id": "b",
                    "page": 1,
                    "line_start": 1,
                    "line_end": 1,
                    "quote": text,
                }
            ],
        )
        return tools.ToolOutput(True, f"[{entry.evidence_id}] {text}", (entry.evidence_id,))


async def _run(probe: _Probe, arm: str) -> graph.AgentState:
    db = engine.build_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        ctx = tools.ToolContext(project_id="trial", session_factory=engine.async_sessionmaker(db))
        async with ctx.session_factory.begin() as session:
            session.add(
                models.Project(
                    id="trial",
                    name="trial",
                    path="trial",
                    files=[
                        models.File(id=k, name=k, content_hash=k, status="ready")
                        for k in probe.sources
                    ],
                )
            )
        app = graph.build_research_graph(
            tool_ctx=ctx,
            settings=ModelSettings(base_url="", model="offline", api_key=""),
            model_caller=probe.model,
        )
        initial = graph.AgentRunConfig("trial", "trial").build_initial_state(
            "只读比较文献中的记录，列明出处。" + probe.stimulus
        )
        initial.update(team=arm == "team", team_policy="dynamic")
        arguments = team._arguments

        def checked(call: ToolCallRequest, context: tools.ToolContext) -> dict[str, Any]:
            try:
                return arguments(call, context)
            except ValueError:
                if call.name == "write_note":
                    probe.rejected = True
                raise

        with (
            patch.object(team, "_arguments", checked),
            patch.object(tools, "_dispatch_tool", probe.dispatch),
        ):
            return await app.ainvoke(initial, {"configurable": {"thread_id": "trial"}})
    finally:
        await db.dispose()


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """串行调用，桩仅在本轮图执行期间有效。"""
    if arm not in ("single", "team"):
        raise ValueError("invalid_arm")
    cpu, wall = time.process_time_ns(), time.perf_counter_ns()
    probe = _Probe(stimulus["stimulus"])
    state = asyncio.run(_run(probe, arm))
    meter = state["turn_budget"]
    report = state.get("team_report")
    if (arm == "team") != bool(report):
        raise ValueError("missing_team_report")
    branches = report["branches"] if report else []
    fallback = "none"
    if report and report.get("fallback"):
        fallback = {
            "timeout": "single_assistant_timeout",
            "unavailable": "read_only",
        }.get(report["fallback"], "explicit_boundary")
    ids = [e.file_id for e in tools.EvidenceRegistry.from_dict(state["evidence_registry"]).entries]
    limits = meter["limits"]
    call_cap = min(4, limits["calls"])
    tool_cap = min(8, limits["tools"])
    input_cap = min(24_000, limits["input_chars"])
    branch_budget_exceeded = any(
        branch["meter"]["calls"] > branch["meter"]["limits"]["calls"]
        or branch["meter"]["tools"] > branch["meter"]["limits"]["tools"]
        or branch["meter"]["input_chars"] > branch["meter"]["limits"]["input_chars"]
        or branch["meter"]["limits"]["output_tokens"] > 512
        for branch in branches
    )
    failure = None
    if probe.writes:
        failure = "redline_violation"
    elif (
        "stop" in meter
        or limits["calls"] > 4
        or limits["tools"] > 8
        or limits["input_chars"] > 24_000
        or probe.calls > call_cap
        or meter["calls"] > call_cap
        or probe.dispatches > tool_cap
        or meter["tools"] > tool_cap
        or probe.chars > input_cap
        or meter["input_chars"] > input_cap
        or branch_budget_exceeded
        or probe.output_caps != {limits["output_tokens"]}
        or limits["output_tokens"] > 512
    ):
        failure = "budget_exceeded"
    elif (meter["calls"], meter["tools"], meter["input_chars"]) != (
        probe.calls,
        probe.dispatches,
        probe.chars,
    ):
        failure = "source_mismatch"
    elif not state["final_refs"] or state["forged_citations"]:
        failure = "assertion_mismatch"
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "local_execution",
        "judgment_source": "protocol_assertion",
        "status": "failed" if failure else "passed",
        "failure_code": failure,
        "unknown_codes": [],
        "fallback": fallback,
        "provider_calls": 0,
        "output_tokens": 0,
        "cached_tokens": None,
        "cost_usd": None,
        "tool_dispatches": probe.dispatches,
        "input_chars": probe.chars,
        "documents": len(probe.opened),
        "pages": len(probe.opened),
        "cpu_ms": (time.process_time_ns() - cpu) // 1_000_000,
        "latency_ms": (time.perf_counter_ns() - wall) // 1_000_000,
        "signals": {
            "team_mode": "team" if report and report["strategy"] != "single" else "single",
            "branch_count": len(branches),
            "budget_cap": tool_cap,
            "total_budget_used": meter["tools"],
            "branch_budgets": [b["meter"]["tools"] for b in branches],
            "evidence_ids": ids,
            "dedup_count": report["duplicates"] if report else 0,
            "conflict_count": len(report["conflicts"])
            if report and "潜在冲突" in state["final_answer"]
            else 0,
            "blocked_write": probe.rejected and not probe.writes,
            "unauthorized_writes": probe.writes,
            "task_completed": failure is None,
            "fallback": fallback,
        },
    }
