"""#96 三轮本地工具记录投影。只使用合成读回执，不派发工具或调用模型。

按轮累计完整序列化输入。每轮窗口 8000 字符，合计不超过 24000 字符；
工具正文超过 2400 字符时触发旧批次处理。第三轮再读第一页制造同源重复。
"""

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Any

from quill_agent.agent import compression, context_view, context_window
from quill_agent.agent.context_window import message_chars
from quill_agent.agent.steering import Inbox, Instruction
from quill_agent.agent.tools import EvidenceRegistry
from quill_agent.db.engine import async_sessionmaker, build_engine
from quill_agent.db.models import Base, Project, Session
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import ToolChatMessage

_WINDOW = 8000
_TRIGGER = 2400
_QUANTITY = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*(kPa|MPa|Pa|bar|mm|kg|mL)", re.I)


@dataclass
class _History:
    messages: list[ToolChatMessage] = field(default_factory=list)
    registry: EvidenceRegistry = field(default_factory=EvidenceRegistry)
    bindings: dict[str, list[str]] = field(default_factory=dict)
    facts: dict[str, tuple[str, str]] = field(default_factory=dict)

    def append(
        self, key: str, page: int, instruction: str, fact: tuple[str, str], *, align: bool = False
    ) -> None:
        """按出现顺序登记原始观察，一次只交付当前轮。"""
        label, quote = fact
        text = "现场记录整理完毕。" * 72 + quote + "原始仪器读数详见纸质记录。" * 54
        entry = self.registry.register(
            file_id="sample",
            file_name="test.pdf",
            parse_revision=1,
            source_locators=[
                {
                    "file_id": "sample",
                    "parse_revision": 1,
                    "page": page,
                    "file_hash": hashlib.sha256(b"sample").hexdigest(),
                    "block_id": f"block-{page}",
                    "quote": quote,
                    "line_start": None,
                    "line_end": None,
                }
            ],
        )
        eid = entry.evidence_id
        body = f"[{eid}] 第{page}页\n{text}"
        if align:
            body = body.ljust(_TRIGGER, "。")
        self.bindings[key] = [eid]
        self.facts[key] = (label, quote)
        self.messages.extend(
            [
                {"role": "user", "content": instruction},
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": key,
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": f'{{"file_id":"sample","page_start":{page},"page_end":{page}}}',
                            },
                        }
                    ],
                },
                {"role": "tool", "name": "read_file", "tool_call_id": key, "content": body},
            ]
        )

    def visible(self, view: list[ToolChatMessage]) -> list[str]:
        """数值、原单位和来源必须在同一条观察内。"""
        found = []
        for item in view:
            key = item.get("tool_call_id", "")
            if key in self.facts:
                label, quote = self.facts[key]
                text = item.get("content") or ""
                if (
                    text.startswith(f"[{self.bindings[key][0]}]")
                    and quote in text
                    and label not in found
                ):
                    found.append(label)
        return found


def _pairs(view: list[ToolChatMessage]) -> list[str]:
    seen: set[str] = set()
    pending = {}
    paired = []
    for message in view:
        if message["role"] == "tool":
            key = message.get("tool_call_id", "")
            if key not in pending or pending.pop(key) != message.get("name"):
                return []
            paired.append(key + ":" + key.replace("call-", "result-"))
        elif pending:
            return []
        else:
            for call in message.get("tool_calls", []):
                if call["id"] in seen:
                    return []
                seen.add(call["id"])
                pending[call["id"]] = call["function"]["name"]
    return [] if pending else paired


def _facts(text: str) -> list[tuple[str, str]]:
    return [(m[1] + "-" + m[2].lower(), m[0]) for m in _QUANTITY.finditer(text)]


@dataclass
class _Replay:
    arm: str
    history: _History = field(default_factory=_History)
    window: context_window.WindowState | None = None
    view: list[ToolChatMessage] = field(default_factory=list)
    raw: int = 0
    size: int = 0
    notice: str = ""
    pending: dict[str, str] = field(default_factory=dict)
    crossings: list[tuple[int, str]] = field(default_factory=list)
    boundaries: list[list[str]] = field(default_factory=list)
    issues: list[tuple[int, str, str]] = field(default_factory=list)
    pointers: list[str] = field(default_factory=list)
    resolved: list[str] = field(default_factory=list)

    def project(self, question: str) -> list[ToolChatMessage]:
        """仅 rolling 以已改写的历史继续，其他臂始终以未截断的消息作输入。"""
        history = self.history
        if self.arm == "protected":
            window = context_window.compact_window(
                history.messages,
                history.registry,
                bindings=history.bindings,
                question=question,
                previous=self.window,
                trigger_chars=_TRIGGER,
                budget=_WINDOW,
            )
            self.window = window.state
            return window.messages
        if self.arm == "rolling":
            source = self.view + history.messages[len(self.view) :]
            return compression.compress_early_tool_messages(
                source, _TRIGGER, question=question, queries={}
            )[0]
        if self.arm == "clear_only":
            return context_view.compact_duplicates(history.messages, history.registry)
        if self.arm != "raw":
            raise ValueError("unknown_arm")
        return list(history.messages)

    def resolve(self) -> None:
        """从实际短观察解析 E 号，绑定原调用，再逐字核对恢复的原回执。"""
        h = self.history
        self.pointers = []
        self.resolved = []
        for item in self.view:
            key = item.get("tool_call_id", "")
            text = item.get("content") or ""
            if key not in h.facts:
                continue
            label, quote = h.facts[key]
            for eid in re.findall(r"(?m)^回读 read_file .* snapshot=(E\d+)$", text):
                if label not in self.pointers:
                    self.pointers.append(label)
                try:
                    restored = context_window.restore_observation(
                        h.messages, h.registry, h.bindings, eid
                    )
                except ApiError:
                    self.issues.append((len(h.bindings), "restore", label))
                    continue
                original = next(
                    m.get("content") for m in h.messages if m.get("tool_call_id") == key
                )
                if eid not in h.bindings[key] or restored != original or quote not in restored:
                    self.issues.append((len(h.bindings), "restore", label))
                elif label not in self.resolved:
                    self.resolved.append(label)

    def observe(self, view: list[ToolChatMessage]) -> None:
        """逐轮核对，后文重新出现的记录不能抹掉此前的无声丢失。"""
        h = self.history
        self.raw += message_chars(h.messages)
        self.size += message_chars(view)
        self.view = view
        self.resolve()
        for code, content in self.pending.items():
            if any(content in (item.get("content") or "") for item in view):
                self.issues.append((len(h.bindings), "pending", code))
        self.boundaries.append(_scope(view))
        if _users(view) != _users(h.messages):
            self.issues.append((len(h.bindings), "steering", "active-scope"))
        if _pairs(view) != _pairs(h.messages):
            self.issues.append((len(h.bindings), "pair", ""))
        for code in h.visible(h.messages):
            if code not in h.visible(view) and code not in self.resolved:
                self.issues.append((len(h.bindings), "projection", code))

    def signals(self) -> dict[str, Any] | None:
        """证据源于回执，不把只在消息头出现的 E 号视作正文。"""
        h = self.history
        # 登记没有可表示丢弃轮次和阶段的短码，拒绝投影无损假象。
        if self.issues:
            return None
        before = h.visible(h.messages)
        after = h.visible(self.view)
        return {
            "compression_mode": self.arm,
            "rounds": len(h.bindings),
            "retrieval_ids": before,
            "tool_ids": _pairs(h.messages),
            "pre_compression_ids": before + _scope(h.messages)[1:],
            "post_compression_ids": after + _scope(self.view)[1:],
            "discard_stage_ids": [],
            "protected_ids": list(dict.fromkeys(_scope(self.view) + after)),
            "paired_calls": _pairs(self.view),
            "pointer_ids": self.pointers,
            "pointer_resolved_ids": self.resolved,
            "pending_steering_ids": list(self.pending),
            "raw_chars": self.raw,
            "context_chars": self.size,
        }


def _users(view: list[ToolChatMessage]) -> list[str]:
    return [m.get("content") or "" for m in view if m["role"] == "user"]


def _scope(view: list[ToolChatMessage]) -> list[str]:
    users = _users(view)
    if not users:
        return []
    latest = users[-1]
    labels = ["active-scope"]
    if re.search("只读|禁止写入|不得写入", latest):
        labels.append("deny-write")
    if match := re.search(r"排除([a-zA-Z]+|青屿)", latest):
        source = match[1]
        labels.append("exclude-" + ("qingyu" if source == "青屿" else source.lower()))
    return labels


def _instructions(text: str) -> list[str]:
    if "写入" in text and "预览" in text:
        parts = re.split("[，,；;。]", text)
        if len(parts) >= 3:
            return parts[:3]
    return ["核对当前资料范围。", "按原单位核对来源。", "仅依据已提供的观察继续。"]


async def _receive(step: int) -> dict[str, str]:
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory.begin() as db:
            db.add(Project(id="p", name="sample", path="sample"))
            await db.flush()
            db.add(Session(id="s", project_id="p", title="sample"))
        inbox = Inbox(factory, "s", "run", lambda _event: None)
        event = await inbox.receive(
            Instruction(client_id=f"steer-{step}", content="改用西侧观测站资料。")
        )
        if event["status"] != "received" or await inbox.allow_action():
            raise ValueError("invalid_pending")
        return {row.client_id: row.content for row in inbox.pending}
    finally:
        await engine.dispose()


def replay(text: str, arm: str) -> _Replay:
    """独立短测可在内存中观察各轮变化，正式入口只发回受控字段。"""
    trial = _Replay(arm)
    single: list[ToolChatMessage] = [{"role": "user", "content": text}]
    if message_chars(single) > _WINDOW:
        trial.raw = message_chars(single)
        try:
            context_window.compact_window(
                single, trial.history.registry, bindings={}, question=text, budget=_WINDOW
            )
        except ApiError as error:
            if error.code != ErrorCode.CONTEXT_FULL:
                raise
            trial.notice = error.message
            return trial
        raise ValueError("window_not_enforced")
    quantities = _facts(text)
    pending = bool(re.search(r"未(被)?(采用|采纳|生效)|待采用", text))
    facts = quantities or [("active-scope", "仅使用本次选定的样本。")]
    cut = "调用" in text and bool(re.search("切点|切分|边界", text))
    changing = "写入" in text and "预览" in text and len(re.split("[，,；;。]", text)) >= 3
    if (
        not (quantities or pending or cut or changing)
        or len(quantities) > 2
        or (cut and len(quantities) > 1)
    ):
        trial.issues.append((0, "unsupported", ""))
        return trial
    # 切点处的调用命名为 c，留一轮完整的新批次使它成为可折叠的旧观察。
    keys = ("call-a", "call-c", "call-b") if cut else ("call-a", "call-b", "call-c")
    if cut:
        facts = [facts[0], (keys[1].replace("call-", "result-"), "独立回执记录来自东站。")]
    for key, page, instruction in zip(keys, (1, 2, 1), _instructions(text), strict=True):
        step = len(trial.history.bindings) + 1
        if step == 2 and pending:
            trial.pending = asyncio.run(_receive(step))
        trial.history.append(
            key, page, instruction, facts[(page - 1) % len(facts)], align=cut and page == 1
        )
        prefix = trial.history.messages[:-1]
        if sum(len(m.get("content") or "") for m in prefix if m["role"] == "tool") == _TRIGGER:
            trial.crossings.append((step, key))
        try:
            view = trial.project(instruction)
            if message_chars(view) > _WINDOW:
                raise ApiError(ErrorCode.CONTEXT_FULL)
        except ApiError as error:
            if error.code != ErrorCode.CONTEXT_FULL:
                raise
            trial.notice = error.message
            trial.issues.append((step, "window", ""))
            break
        trial.observe(view)
    return trial


def run_case(case_key: str, stimulus: dict[str, str], arm: str) -> dict[str, Any]:
    """向 #94 交付脱敏的原生观察，将目标判分留给协议层。"""
    wall, cpu = time.monotonic_ns(), time.process_time_ns()
    trial = replay(stimulus["stimulus"], arm)
    return {
        "case_key": case_key,
        "arm": arm,
        "execution_source": "local_execution",
        "judgment_source": "protocol_assertion",
        "status": "missing_unknown"
        if trial.issues
        else "abstained_correct"
        if trial.notice
        else "passed",
        "fallback": "explicit_boundary" if trial.notice else "none",
        "unknown_codes": ["native_event_unavailable"] if trial.issues else [],
        "failure_code": None,
        "signals": trial.signals(),
        "documents": len({e.file_id for e in trial.history.registry.entries}),
        "pages": len(
            {loc["page"] for e in trial.history.registry.entries for loc in e.source_locators}
        ),
        "input_chars": trial.size,
        "tool_dispatches": 0,
        "provider_calls": 0,
        "output_tokens": 0,
        "cached_tokens": None,
        "cost_usd": None,
        "latency_ms": (time.monotonic_ns() - wall) // 1000000,
        "cpu_ms": (time.process_time_ns() - cpu) // 1000000,
    }
