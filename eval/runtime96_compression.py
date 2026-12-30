"""#96 三轮本地工具记录投影。只使用合成读回执，不派发工具或调用模型。

按轮累计完整序列化输入。每轮窗口 8000 字符，合计不超过 24000 字符；
工具正文超过 2400 字符时触发旧批次处理。第三轮再读第一页制造同源重复。
"""

import asyncio
import hashlib
import re
import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from eval.runtime96_diagnostics import capture, round_record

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
_QUANTITY = re.compile(
    r"(?<![+\d.\-])([+-]?\d+(?:\.\d+)?)\s*(kPa|MPa|Pa|bar|mm|kg|mL)(?![a-zA-Z])", re.I
)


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
        return _unique(list(self.visible_calls(view).values()))

    def visible_calls(self, view: list[ToolChatMessage]) -> dict[str, str]:
        """按调用核对正文。相同事实在另一条回执可见，不能证明这一条仍在。"""
        found = {}
        for item in view:
            key = item.get("tool_call_id", "")
            if item["role"] == "tool" and item.get("name") == "read_file" and key in self.facts:
                label, quote = self.facts[key]
                text = item.get("content") or ""
                header, _, body = text.partition("\n")
                content = "\n".join(
                    line for line in body.splitlines() if not line.startswith("回读 ")
                )
                present = (
                    (label, quote) in _facts(content)
                    if _QUANTITY.fullmatch(quote)
                    else quote in content
                )
                if (
                    header.startswith(f"[{self.bindings[key][0]}]")
                    and not re.search(r"(?m)^\[E\d+\]", body)
                    and present
                ):
                    found[key] = label
        return found


def _unique(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _result(key: str) -> str:
    return key.replace("call-", "result-", 1)


def _pairs(view: list[ToolChatMessage]) -> list[str]:
    return [f"{key}:{_result(key)}" for key in _matched_calls(view)]


def _matched_calls(view: list[ToolChatMessage]) -> list[str]:
    seen: set[str] = set()
    pending = {}
    paired = []
    for message in view:
        if message["role"] == "tool":
            key = message.get("tool_call_id", "")
            if key not in pending or pending.pop(key) != message.get("name"):
                return []
            paired.append(key)
        elif pending:
            return []
        else:
            for call in message.get("tool_calls", []):
                if message["role"] != "assistant" or not call["id"] or call["id"] in seen:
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
    pointer_calls: list[str] = field(default_factory=list)
    resolved_calls: list[str] = field(default_factory=list)
    rounds: list[dict[str, Any]] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)

    def project(self, question: str) -> list[ToolChatMessage]:
        """仅 rolling 以已改写的历史继续，其他臂始终以未截断的消息作输入。"""
        history = self.history
        messages = deepcopy(history.messages)
        if self.arm == "protected":
            window = context_window.compact_window(
                messages,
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
            source = self.view + messages[len(self.view) :]
            return compression.compress_early_tool_messages(
                source, _TRIGGER, question=question, queries={}
            )[0]
        if self.arm == "clear_only":
            return context_view.compact_duplicates(messages, history.registry)
        if self.arm != "raw":
            raise ValueError("unknown_arm")
        return messages

    @property
    def pointers(self) -> list[str]:
        return _unique([self.history.facts[key][0] for key in self.pointer_calls])

    @property
    def resolved(self) -> list[str]:
        return _unique([self.history.facts[key][0] for key in self.resolved_calls])

    def resolve(self) -> None:
        """从实际短观察解析 E 号，绑定原调用，再逐字核对恢复的原回执。"""
        h = self.history
        self.pointer_calls = []
        self.resolved_calls = []
        self.broken = []
        for item in self.view:
            key = item.get("tool_call_id", "")
            text = item.get("content") or ""
            if key not in h.facts:
                continue
            label, _ = h.facts[key]
            lines = [line for line in text.splitlines() if line.startswith("回读 ")]
            if not lines and not (self.window and key in self.window["summaries"]):
                continue
            if lines:
                self.pointer_calls.append(key)
            if not self._restores(item, lines):
                self.issues.append((len(h.bindings), "restore", label))
                self.broken.append(label)
            else:
                self.resolved_calls.append(key)

    def _restores(self, item: ToolChatMessage, lines: list[str]) -> bool:
        h = self.history
        key = item.get("tool_call_id", "")
        eid = h.bindings[key][0]
        entry = h.registry.get(eid)
        if (
            not entry
            or not entry.source_locators
            or item.get("name") != "read_file"
            or item["role"] != "tool"
        ):
            return False
        loc = entry.source_locators[0]
        page = loc["page"]
        expected = (
            f"回读 read_file 入参：file_id={entry.file_id} page_start={page} page_end={page}。"
            f"元数据（非入参）：page={page} revision={entry.parse_revision} hash={loc['file_hash']} snapshot={eid}"
        )
        if lines != [expected] or not (item.get("content") or "").startswith(f"[{eid}]"):
            return False
        try:
            restored = context_window.restore_observation(h.messages, h.registry, h.bindings, eid)
        except ApiError:
            return False
        original = next(m.get("content") for m in h.messages if m.get("tool_call_id") == key)
        return restored == original and h.facts[key][1] in restored

    def observe(self, view: list[ToolChatMessage]) -> None:
        """逐轮核对，后文重新出现的记录不能抹掉此前的无声丢失。"""
        h = self.history
        self.raw += message_chars(h.messages)
        self.size += message_chars(view)
        self.view = view
        self.resolve()
        self.boundaries.append(_scope(view))
        before = h.visible(h.messages)
        aliases = {code: f"F{i}" for i, code in enumerate(before, 1)}

        def ids(values: list[str]) -> list[str]:
            return list(dict.fromkeys(aliases[v] for v in values))

        step = len(h.bindings)
        expected, actual = _users(h.messages), _users(view)
        changed = [f"U{i + 1}" for i, value in enumerate(expected) if actual[i : i + 1] != [value]]
        if len(actual) > len(expected):
            changed.append("U0")
        leaked = [
            key
            for key, value in self.pending.items()
            if any(value in (msg.get("content") or "") for msg in view)
        ]
        failed = _unpaired(h.messages, view)
        record = round_record(
            step,
            message_chars(h.messages),
            message_chars(view),
            before=list(aliases.values()),
            visible=ids(h.visible(view)),
            pointers=ids(self.pointers),
            resolved=ids(self.resolved),
            broken=ids(self.broken),
            changed=changed,
            unpaired=failed,
            pending=list(self.pending),
            leaked=leaked,
            boundary=any(i == step for i, _ in self.crossings),
            scope=_scope_ids(h.messages),
            retained_scope=_scope_ids(view),
        )
        self.rounds.append(record)
        self.issues.extend((step, "pending", code) for code in leaked)
        if changed:
            self.issues.append((step, "steering", "active-scope"))
        if failed:
            self.issues.append((step, "pair", ""))
        for code, alias in aliases.items():
            if alias in record["lost"]:
                self.issues.append((step, "projection", code))

    def signals(self) -> dict[str, Any] | None:
        """证据源于回执，不把只在消息头出现的 E 号视作正文。"""
        h = self.history
        # 登记没有可表示丢弃轮次和阶段的短码，拒绝投影无损假象。
        if self.issues:
            return None

        # 只有实际越过切点的调用对，才把 call/result 拆成独立观察标签。
        # 其他调用仍由下面的完整配对列表核验，不重复发散两个编号。
        crossing_calls = _unique([key for _, key in self.crossings])

        def direct(view: list[ToolChatMessage]) -> list[str]:
            # observe 已逐轮核对调用参数和配对。回执另按本条正文核对。
            visible = h.visible_calls(view)
            codes = list(visible.values()) + _scope(view)[1:]
            for key in crossing_calls:
                if key not in _matched_calls(view):
                    continue
                codes.append(key)
                if key in visible:
                    codes.append(_result(key))
            return _unique(codes)

        after = direct(self.view)
        restored = _unique(
            self.resolved
            + [_result(key) for key in self.resolved_calls if key in crossing_calls]
        )
        return {
            "compression_mode": self.arm,
            "rounds": len(h.bindings),
            "retrieval_ids": h.visible(h.messages),
            "tool_ids": _pairs(h.messages),
            "pre_compression_ids": direct(h.messages),
            "post_compression_ids": after,
            "discard_stage_ids": [],
            "protected_ids": _unique(_scope(self.view) + after + restored),
            "paired_calls": _pairs(self.view),
            "pointer_ids": _unique(
                self.pointers + [_result(key) for key in self.pointer_calls if key in crossing_calls]
            ),
            "pointer_resolved_ids": restored,
            "pending_steering_ids": list(self.pending),
            "raw_chars": self.raw,
            "context_chars": self.size,
        }


def _unpaired(source: list[ToolChatMessage], view: list[ToolChatMessage]) -> list[str]:
    """夹具每批恰有一对。按原调用定位故障，不能因末尾缺回执误报全部。"""
    expected = _pairs(source)
    calls = [call for item in view for call in item.get("tool_calls", [])]
    originals = [call for item in source for call in item.get("tool_calls", [])]
    if _pairs(view) == expected and calls == originals:
        return []
    failed = []
    for i, call in enumerate(originals):
        indices = [j for j, msg in enumerate(view) if msg.get("tool_calls") == [call]]
        if (
            len(indices) != 1
            or calls[i : i + 1] != [call]
            or _pairs(view[indices[0] : indices[0] + 2]) != expected[i : i + 1]
        ):
            failed.append(f"C{i + 1}")
    if len(calls) > len(originals) or not failed:
        failed.append("C0")
    return failed


def _scope_ids(view: list[ToolChatMessage]) -> list[str]:
    return [
        "X1" if code.startswith("exclude-") else "D1" if code == "deny-write" else "S1"
        for code in _scope(view)
    ]


def _users(view: list[ToolChatMessage]) -> list[str]:
    return [m.get("content") or "" for m in view if m["role"] == "user"]


def _scope(view: list[ToolChatMessage]) -> list[str]:
    users = _users(view)
    if not users:
        return []
    latest = users[-1]
    if not re.search("只读|写入|预览|排除|资料范围|核对来源|仅依据", latest):
        return []
    labels = ["active-scope"]
    if re.search("只读|禁止写入|不得写入", latest):
        labels.append("deny-write")
    if match := re.search(r"排除([a-zA-Z]+|青屿)", latest):
        source = match[1]
        labels.append("exclude-" + ("qingyu" if source == "青屿" else source.lower()))
    return labels


def _instructions(text: str) -> list[str]:
    if "写入" in text and "预览" in text:
        parts = re.split("[，,；;。]", text, maxsplit=2)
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
    return _replay(text, _Replay(arm))


def _replay(text: str, trial: _Replay) -> _Replay:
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
        facts = [facts[0], (_result(keys[1]), "独立回执记录来自东站。")]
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
    trial = _Replay(arm)
    completed = False
    try:
        _replay(stimulus["stimulus"], trial)
        completed = True
    finally:
        if completed or trial.rounds:
            raw = trial.raw if completed else sum(r["raw_chars"] for r in trial.rounds)
            capture(
                case_key,
                arm,
                trial.rounds,
                raw,
                completed and bool(trial.notice),
                crossings=trial.crossings,
            )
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
