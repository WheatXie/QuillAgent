"""模型可见的工具结果副本。登记簿、调用协议与重放记录不被精简。"""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from quill_agent.agent.compression import COMPRESSED_MARKER, split_evidence_sections
from quill_agent.agent.tools import READ_ONLY_TOOLS, EvidenceEntry, EvidenceRegistry
from quill_agent.model_providers.client import ToolChatMessage

# 旧的 12k 是触发线。并行工具、长文件清单、异常输出还需要最后一道总量限制。
TOOL_VIEW_CHARS = 48_000
_MIN_DUPLICATE = 70
_FOOTER = "\n\n[本文献共 "
_TRUNCATION = "\n[工具输出过长，部分原文省略。请缩小范围精读后引用。]\n"
_ID = re.compile(r"^\[(E\d+)\]")


@dataclass(frozen=True, slots=True)
class _Section:
    header: str
    body: str
    entry: EvidenceEntry


def _same_span(a: EvidenceEntry, b: EvidenceEntry) -> bool:
    return bool(
        a.source_locators
        and a.file_id == b.file_id
        and a.parse_revision == b.parse_revision
        and a.source_locators == b.source_locators
    )


def _body(text: str) -> tuple[str, str]:
    clean = text.removesuffix(COMPRESSED_MARKER).rstrip()
    body, sep, cursor = clean.partition(_FOOTER)
    tail = sep + cursor
    if clean != text.rstrip() and text.endswith(COMPRESSED_MARKER):
        tail += "\n" + COMPRESSED_MARKER
    return body, tail


def _render(part: _Section, kept: dict[str, list[_Section]], *, allow_link: bool) -> str:
    # 只向已经保留的正文建立单跳指向，两个相同段落中不同定位的句子不能互换。
    available = kept.setdefault(part.entry.file_id, [])
    excerpt = part.body.strip("…").strip()
    if allow_link and len(excerpt) > _MIN_DUPLICATE:
        for other in available:
            if (
                part.entry.evidence_id != other.entry.evidence_id
                and _same_span(part.entry, other.entry)
                and excerpt in other.body
            ):
                return f"{part.header}\n原文与定位同 {other.entry.evidence_id}。"
    available.append(part)
    return f"{part.header}\n{part.body}"


def compact_duplicates(
    messages: Sequence[ToolChatMessage], registry: EvidenceRegistry
) -> list[ToolChatMessage]:
    """从最近结果向前看，只合并旧结果里定位相同且原文仍可见的内容。"""
    result = list(messages)
    latest = True
    kept: dict[str, list[_Section]] = {}
    for i in reversed(range(len(messages))):
        msg = messages[i]
        if msg["role"] != "tool":
            latest = False
            continue
        if msg.get("name") not in ("read_file", "search_project"):
            continue
        content = msg.get("content") or ""
        body, tail = _body(content)
        if not _ID.match(body):
            continue
        rows = []
        for header, text in split_evidence_sections(body):
            entry = registry.get(header[1 : header.index("]")])
            if not entry:
                rows.append(f"{header}\n{text}")
                continue
            rows.append(_render(_Section(header, text, entry), kept, allow_link=not latest))
        shortened = "\n\n".join(rows) + tail
        if not latest and len(shortened) < len(content) and "原文与定位同 " in shortened:
            result[i] = {**msg, "content": shortened}
    return result


def _abbreviate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= len(_TRUNCATION):
        return _TRUNCATION[:limit]
    head = (limit - len(_TRUNCATION)) * 3 // 4
    end = limit - len(_TRUNCATION) - head
    return text[:head] + _TRUNCATION + (text[-end:] if end else "")


def limit_tools(
    messages: Sequence[ToolChatMessage], budget: int = TOOL_VIEW_CHARS
) -> list[ToolChatMessage]:
    """短结果完整保留，余额在长结果间均分。每个 tool_call_id 都保留一条对应消息。"""
    result = list(messages)
    tools = [
        (i, msg.get("content") or "") for i, msg in enumerate(messages) if msg["role"] == "tool"
    ]
    remaining = len(tools)
    for i, content in sorted(tools, key=lambda row: len(row[1])):
        rendered = _abbreviate(content, max(0, budget // remaining))
        if rendered != content:
            result[i] = {**messages[i], "content": rendered}
        remaining -= 1
        budget -= len(rendered)
    return result


def read_signature(messages: Sequence[ToolChatMessage]) -> str:
    """识别连续的相同只读批次，换页、换条件和结果变化都算新进展。"""
    start = len(messages)
    while start and messages[start - 1]["role"] == "tool":
        start -= 1
    if not start or start == len(messages):
        return ""
    calls = messages[start - 1].get("tool_calls") or []
    if len(calls) != len(messages) - start:
        return ""
    signatures = []
    for call, reply in zip(calls, messages[start:], strict=True):
        if call["function"]["name"] not in READ_ONLY_TOOLS:
            return ""
        try:
            args = json.loads(call["function"]["arguments"])
        except (ValueError, RecursionError):
            return ""
        # 新注册的 E 号不同，不代表查到了新原文。
        body = re.sub(r"(?m)^\[E\d+\]", "", reply.get("content") or "")
        signatures.append(json.dumps([call["function"]["name"], args, body], sort_keys=True))
    return hashlib.sha256(json.dumps(sorted(signatures)).encode()).hexdigest()
