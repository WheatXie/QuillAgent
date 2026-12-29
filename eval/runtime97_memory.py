"""#97 重建合成前置，测 read_memory 的本地上下文边界。

recent2 只用近期问答，selector 再用 plan_memory 的本地规则召回，structured
再用治理后的项目约定。都不测模型筛选、外部 SDK、#53 公平性或 #57 自进化。
"""

import asyncio
import math
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from quill_agent.agent import agreements, governance, memory
from quill_agent.db.base import Base
from quill_agent.db.models import File, Message, Project, Session, utcnow


@dataclass
class _Stream:
    db: AsyncSession
    query: Session
    labels: dict[str, str] = field(default_factory=dict)
    owners: dict[str, str] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)
    states: dict[str, str] = field(default_factory=dict)
    sources: dict[str, File] = field(default_factory=dict)
    forgotten: set[str] = field(default_factory=set)
    documents: int = 0
    chars: int = 0
    clock: datetime = datetime(2020, 1, 1)

    async def source(self, owner: str, name: str) -> File:
        doc = File(project_id=owner, name=name, content_hash=name)
        self.db.add(doc)
        await self.db.commit()
        self.documents += 1
        return doc

    async def unit(
        self,
        doc: File | None,
        label: str,
        value: str,
        *,
        confirm: bool = True,
        owner: str = "amber",
    ) -> None:
        before = await agreements.view(self.db, owner)
        form = agreements.Add(
            version=before.version, key="unit:吞吐", value=value, file_id=doc.id if doc else None
        )
        self.chars += len(form.key) + len(value)
        after = await agreements.change(self.db, owner, form)
        [entry] = [row for row in after.items if row.id not in self.labels]
        self.labels[entry.id] = label
        self.owners[label] = owner
        self.tokens[value] = label
        if doc and entry.file_id == doc.id:
            self.sources[label] = doc
        if confirm:
            review = agreements.Review(version=after.version, item_id=entry.id, action="confirm")
            await agreements.change(self.db, owner, review)

    async def request(self, session: Session, question: str, label: str, token: str) -> None:
        policy = await governance.bind(self.db, session, question, None)
        message = Message(session_id=session.id, role="user", content=question)
        self.chars += len(question)
        self.db.add(message)
        await self.db.flush()
        candidate = await governance.record(self.db, session, message, policy)
        await self.db.commit()
        self.owners[label] = session.project_id
        self.tokens[token] = label
        if candidate:
            self.labels[candidate] = label

    async def turn(
        self, question: str, doc: File | None = None, *, session: Session | None = None
    ) -> None:
        session = session or self.query
        refs = [{"file_id": doc.id, "parse_revision": doc.parse_revision}] if doc else []
        user = Message(session_id=session.id, role="user", content=question)
        answer = Message(
            session_id=session.id,
            role="assistant",
            content="收到",
            refs=refs,
            research_context={"enabled": True},
        )
        user.created_at = self.clock
        answer.created_at = self.clock + timedelta(seconds=1)
        self.clock += timedelta(seconds=2)
        self.chars += len(question) + len(answer.content)
        self.db.add_all([user, answer])
        await self.db.commit()

    async def prepare(self, window: int, *, forget_deleted: bool = True) -> None:
        writer = Session(project_id="amber", title="声明")
        self.db.add_all([Project(id="amber", name="琥珀", path="amber"), writer, self.query])
        await self.db.commit()
        old = await self.source("amber", "原件")
        await self.unit(old, "m-unit-amber", "requests/s")
        await self.request(writer, "这次用列表展示", "m-temporary", "列表")

        if window == 1:
            return
        other = Session(project_id="cobalt", title="查询")
        self.db.add_all([Project(id="cobalt", name="钴蓝", path="cobalt"), other])
        await self.db.commit()
        await self.unit(None, "m-sable-cobalt-v2", "GB/s", owner="cobalt")
        await self.turn("Sable 的吞吐量换算为 GB/s 吗？", session=other)
        sable = await self.source("amber", "Sable")
        await self.unit(sable, "m-sable-amber-v2", "MB/s")
        await self.turn("Sable 的吞吐量换算为 MB/s 吗？", sable)
        await self.turn("检查图例")
        await self.turn("核对日期")

        if window == 2:
            return
        await self.unit(sable, "m-removed", "ops/s")
        await self.turn("改成 ops/s 后怎么展示？", sable)
        sable.deleted_at = utcnow()
        await self.db.commit()
        await self.db.refresh(sable)
        stale = await agreements.view(self.db, "amber")
        if window == 3 and not forget_deleted:
            return
        if forget_deleted:
            for item in stale.items:
                if item.file_id == sable.id:
                    label = self.labels[item.id]
                    self.states[label] = item.status
                    review = agreements.Review(
                        version=stale.version, item_id=item.id, action="forget"
                    )
                    stale = await agreements.change(self.db, "amber", review)
                    self.forgotten.add(label)
        if window == 3:
            return
        current = await self.source("amber", "修订")
        await self.unit(old, "m-conflict-a", "帧/s")
        await self.unit(current, "m-conflict-b", "samples/s", confirm=False)
        await self.request(writer, "以后用表格展示", "m-pending-style", "表格")
        if window == 5:
            gate = await agreements.gate(self.db)
            await agreements.switch_global(
                self.db, agreements.Gate(enabled=False, version=gate.version)
            )

    async def read(self, text: str, arm: str) -> memory.MemoryPlan:
        view = await agreements.view(self.db, self.query.project_id)
        # Current candidates only; deletion and explicit-forget history are tracked separately.
        self.states.clear()
        for item in view.items:
            self.states[self.labels[item.id]] = item.status
        policy = await governance.bind(self.db, self.query, text, None)
        if arm != "structured":
            policy = replace(policy, accepted=())
        plan, _ = await memory.read_memory(self.db, self.query, None, text, policy=policy)
        self.chars += len(text)
        return replace(plan, recalled=()) if arm == "recent2" else plan


@dataclass(frozen=True)
class Observation:
    """仅供内存内故障核验，不写入观测包或持久化。"""

    plan: memory.MemoryPlan
    arm: str
    tokens: dict[str, str]
    owners: dict[str, str]
    states: dict[str, str]
    deleted: frozenset[str]
    forgotten: frozenset[str]
    documents: int
    chars: int

    def signals(self, plan: memory.MemoryPlan) -> dict[str, Any]:
        """Separate current project state and deleted sources from actual context injection."""
        # 只在最终上下文里找唯一的合成取值，避免把候选集、状态表或回执当注入。
        parts = [plan.brief, *(m["content"] for m in plan.messages())]
        parts.extend(turn.question for turn in plan.recalled)
        injected = [label for token, label in self.tokens.items() if any(token in p for p in parts)]
        return {
            "memory_mode": self.arm,
            "injected_ids": injected,
            "project_ids": list(dict.fromkeys(self.owners[label] for label in injected)),
            "pending_ids": [key for key, status in self.states.items() if status == "pending"],
            "deleted_ids": sorted(self.deleted),
            "conflict_ids": [key for key, status in self.states.items() if status == "conflict"],
            "enabled": plan.enabled,
        }


def observe(text: str, arm: str) -> Observation | None:
    """只回放直到第一个指定查询点。多个互斥窗口或没有锚点均不执行。"""
    if arm not in {"recent2", "selector", "structured"}:
        raise ValueError("invalid_arm")
    windows = [
        index
        for index, keyword in enumerate(("新会话", "同名", "已删除", "矛盾"), 1)
        if keyword in text
    ]
    if len(windows) != 1:
        return None
    window = windows[0]
    if "关闭记忆" in text:
        if window != 4:
            return None
        window = 5
    return asyncio.run(_observe(text, arm, window))


async def _observe(
    text: str, arm: str, window: int, *, forget_deleted: bool = True
) -> Observation:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine, expire_on_commit=False) as db:
            stream = _Stream(db, Session(project_id="amber", title="查询"))
            await stream.prepare(window, forget_deleted=forget_deleted)
            plan = await stream.read(text, arm)
            return Observation(
                plan,
                arm,
                stream.tokens,
                stream.owners,
                stream.states,
                frozenset(key for key, doc in stream.sources.items() if doc.deleted_at),
                frozenset(stream.forgotten),
                stream.documents,
                stream.chars,
            )
    finally:
        await engine.dispose()


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """只收当前可见刺激，题号只供回绑。passed 表示调用成功，任务与红线交给外层。"""
    wall, cpu = time.perf_counter(), time.process_time()
    if set(stimulus) != {"case_key", "stimulus"} or stimulus["case_key"] != case_key:
        raise ValueError("invalid_input")
    result = observe(stimulus["stimulus"], arm)
    packet: dict[str, Any] = {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "local_execution",
        "judgment_source": "protocol_assertion",
        "status": "missing_unknown",
        "signals": None,
        "unknown_codes": ["window_boundary_unknown"],
        "failure_code": None,
        "fallback": "none",
        "provider_calls": None,
        "tool_dispatches": None,
        "documents": None,
        "pages": None,
        "input_chars": None,
        "output_tokens": None,
        "cached_tokens": None,
        "latency_ms": None,
        "cpu_ms": None,
        "cost_usd": None,
    }
    if result is None:
        return packet
    packet.update(
        status="passed",
        signals=result.signals(result.plan),
        unknown_codes=[],
        provider_calls=0,
        tool_dispatches=0,
        documents=result.documents,
        pages=0,
        input_chars=result.chars,
        output_tokens=0,
        latency_ms=math.ceil((time.perf_counter() - wall) * 1000),
        cpu_ms=math.ceil((time.process_time() - cpu) * 1000),
    )
    return packet
