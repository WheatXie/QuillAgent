"""主研究轮的增量观察投影。只折叠可回查的工具输出，不修改原始消息与证据表。"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict

from sqlalchemy import select

from quill_agent.agent.compression import (
    COMPRESS_TOOL_MIN_CHARS,
    COMPRESSED_MARKER,
    EXPANDED_NEIGHBOR_CHARS,
    NEIGHBOR_CHARS,
    TOOL_CONTEXT_COMPRESS_CHARS,
    evidence_excerpt,
    focus_terms,
    split_evidence_sections,
)
from quill_agent.agent.context_view import TOOL_VIEW_CHARS
from quill_agent.agent.retrieval import extract_terms
from quill_agent.agent.tools import EvidenceRegistry, ToolContext
from quill_agent.db.models import File
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.markdown_source import is_markdown
from quill_agent.model_providers.client import ToolChatMessage

type Bindings = Mapping[str, Sequence[str]]
_EVIDENCE = {"search_project", "read_file"}
_FOOTER = "\n\n[本文献共 "


class WindowState(TypedDict):
    """跨步骤只传递已经生成的短观察与最新完整批次的起点。"""

    summaries: dict[str, str]
    tail_start: str


@dataclass(frozen=True, slots=True)
class Window:
    """模型请求副本与下一次增量处理的游标。"""

    messages: list[ToolChatMessage]
    state: WindowState
    changed: bool


def message_chars(messages: Sequence[ToolChatMessage]) -> int:
    """计量完整序列化消息的字符，包括工具请求、定位提示和尾部指令。"""
    return len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


def _pairs(messages: Sequence[ToolChatMessage]) -> tuple[dict[str, int], str]:
    """仅接受闭合的批次。一条结果只能回应同批中同名、唯一的请求。"""
    pending: dict[str, str] = {}
    indices: dict[str, int] = {}
    tail = ""
    for i, message in enumerate(messages):
        if message["role"] == "tool":
            key = message.get("tool_call_id", "")
            if not key or key not in pending or pending.pop(key) != message.get("name"):
                raise ApiError(ErrorCode.CONTEXT_LOST)
            if not tail:
                tail = key
            indices[key] = i
            continue
        if pending:
            raise ApiError(ErrorCode.CONTEXT_LOST)
        if calls := message.get("tool_calls"):
            tail = ""
            pending = {call["id"]: call["function"]["name"] for call in calls}
            if len(pending) != len(calls) or pending.keys() & indices.keys():
                raise ApiError(ErrorCode.CONTEXT_LOST)
    if pending:
        raise ApiError(ErrorCode.CONTEXT_LOST)
    return indices, tail


def _pointer(
    registry: EvidenceRegistry, eid: str, only_file_id: str | None, *, legacy: bool = False
) -> str:
    entry = registry.get(eid)
    if not entry or not entry.source_locators or (only_file_id and entry.file_id != only_file_id):
        raise ApiError(ErrorCode.CONTEXT_LOST)
    stamp = entry.source_locators[0]["file_hash"]
    if not entry.file_id or not stamp or entry.parse_revision < 1:
        raise ApiError(ErrorCode.CONTEXT_LOST)
    pages = set()
    for loc in entry.source_locators:
        if (
            loc["file_id"] != entry.file_id
            or loc["file_hash"] != stamp
            or loc["parse_revision"] != entry.parse_revision
            or loc["page"] < 1
            or not loc["block_id"]
        ):
            raise ApiError(ErrorCode.CONTEXT_LOST)
        pages.add(loc["page"])
    page = ",".join(map(str, sorted(pages)))
    target = f"page_start={min(pages)} page_end={max(pages)}"
    if is_markdown(entry.file_name):
        phrase = entry.source_locators[0]["quote"].strip()[:32]
        if not phrase:
            raise ApiError(ErrorCode.CONTEXT_LOST)
        target = f"contains={json.dumps(phrase, ensure_ascii=False)}"
    if legacy:
        old_target = target if is_markdown(entry.file_name) else f"page={page}"
        return (
            f"回读 read_file file_id={entry.file_id} {old_target} "
            f"revision={entry.parse_revision} hash={stamp} snapshot={eid}"
        )
    return (
        f"回读 read_file 入参：file_id={entry.file_id} {target}。"
        f"元数据（非入参）：page={page} revision={entry.parse_revision} hash={stamp} snapshot={eid}"
    )


def restore_observation(
    messages: Sequence[ToolChatMessage],
    registry: EvidenceRegistry,
    bindings: Bindings,
    evidence_id: str,
    *,
    only_file_id: str | None = None,
) -> str:
    """由已核准的本轮或恢复断点中的 E 号找到完整观察，不重放工具。"""
    indices, _ = _pairs(messages)
    keys = [k for k, ids in bindings.items() if evidence_id in ids]
    if len(keys) != 1 or keys[0] not in indices:
        raise ApiError(ErrorCode.CONTEXT_LOST)
    key = keys[0]
    item = messages[indices[key]]
    body = item.get("content") or ""
    if (
        item.get("name") not in _EVIDENCE
        or body.endswith(COMPRESSED_MARKER)
        or re.findall(r"(?m)^\[(E\d+)\]", body) != list(bindings[key])
    ):
        raise ApiError(ErrorCode.CONTEXT_LOST)
    for eid in bindings[key]:
        _pointer(registry, eid, only_file_id)
    return body


_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_SENTENCE_END = re.compile(
    r"(?:[。！？!?]+|(?<!\.)(?<!\b(?:e\.g|i\.e))\.(?!\.|\d|(?<=\be\.)g\.|(?<=\bi\.)e\.))"
    r"[\"'\u201d\u2019)\]\uff09]{0,3}|\r?\n+",
    re.IGNORECASE,
)
_QUALIFIER_PATTERNS = (
    r"仅适用|只适用|不适用|适用范围|不包括|不纳入|排除|除外|仅当|仅限于|只限于|局限于|仅在|仅针对|不成立",
    r"\b(?:appl(?:y|ies)|applicable)\s+only\s+to\b",
    r"\bonly\s+(?:appl(?:y|ies)|applicable)\s+to\b",
    r"\b(?:does|do)\s+not\s+apply\b",
    r"\bnot\s+(?:applicable|valid|included|suitable\s+for|intended\s+for)\b",
    r"\b(?:valid\s+only|only\s+valid)\s+(?:for|when|if|in|under)\b",
    r"\b(?:invalid\s+for|inapplicable|(?:limited|restricted)\s+to)\b",
    r"\b(?:only\s+(?:when|if)|exclud(?:ed|es|ing)|except\s+(?:for|when))\b",
)
_QUALIFIER_RE = re.compile("|".join(_QUALIFIER_PATTERNS), re.IGNORECASE)


def _protected_spans(text: str) -> list[str]:
    """提取数值邻域与范围限定/排除原句，按原文顺序合并重叠区间。"""
    spans = [
        (max(0, m.start() - 28), min(len(text), m.end() + 32)) for m in _NUMBER_RE.finditer(text)
    ]
    pos = 0
    for sep in _SENTENCE_END.finditer(text):
        end = sep.end()
        if _QUALIFIER_RE.search(text, pos, end):
            spans.append((pos, end))
        pos = end
    if pos < len(text) and _QUALIFIER_RE.search(text, pos):
        spans.append((pos, len(text)))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return [text[start:end].strip() for start, end in merged]


@dataclass(frozen=True, slots=True)
class _Projection:
    registry: EvidenceRegistry
    bindings: Bindings
    only_file_id: str | None
    question: str
    expanded: bool
    queries: Mapping[str, str]

    def cached(self, key: str, item: ToolChatMessage, summary: str) -> ToolChatMessage:
        ids = self.bindings.get(key)
        lines = summary.splitlines()
        if (
            not self.question.strip()
            or not ids
            or item.get("name") not in _EVIDENCE
            or not summary.endswith(COMPRESSED_MARKER)
            or not (item.get("content") or "").startswith(f"[{ids[0]}]")
        ):
            raise ApiError(ErrorCode.CONTEXT_LOST)
        for eid in ids:
            current = _pointer(self.registry, eid, self.only_file_id)
            if current not in lines:
                old = _pointer(self.registry, eid, self.only_file_id, legacy=True)
                if old not in lines:
                    raise ApiError(ErrorCode.CONTEXT_LOST)
                lines[lines.index(old)] = current
        return {**item, "content": "\n".join(lines)}

    def refocus(
        self,
        messages: Sequence[ToolChatMessage],
        view: list[ToolChatMessage],
        folded: Mapping[str, int],
        instructions: Sequence[str],
        budget: int,
    ) -> None:
        """仅重选已折叠的请求副本，断点仍复用原问题的摘要和游标。"""
        topics = focus_terms(self.question, instructions)
        if not topics:
            return
        remaining = budget - message_chars(view)
        for key, index in folded.items():
            item = messages[index]
            body = item.get("content") or ""
            if body.endswith(COMPRESSED_MARKER):
                raise ApiError(ErrorCode.CONTEXT_LOST)
            tokens = set(extract_terms(body))
            # 先定位命中原文的最新指令。若只命中原题词，直接沿用缓存。
            focus = next((added & tokens for terms, added in topics if terms & tokens), None)
            if not focus:
                continue
            summary = self.summary(key, body, minimal=False, focus=focus)
            candidate: ToolChatMessage = {**item, "content": summary}
            growth = message_chars([candidate]) - message_chars([view[index]])
            if growth <= remaining and len(summary) < len(body):
                view[index] = candidate
                remaining -= growth

    def summary(self, key: str, body: str, *, minimal: bool, focus: set[str] | None = None) -> str:
        """指针由登记表构造，正文中的仿造证据抬头不能成为依据。"""
        text, separator, footer = body.partition(_FOOTER)
        sections = split_evidence_sections(text)
        ids = list(self.bindings.get(key, ()))
        if (
            not self.question.strip()
            or not sections
            or [header[1 : header.index("]")] for header, _ in sections] != ids
        ):
            raise ApiError(ErrorCode.CONTEXT_LOST)
        query = self.queries.get(key, "")
        rendered = []
        for eid, (header, content) in zip(ids, sections, strict=True):
            pointer = _pointer(self.registry, eid, self.only_file_id)
            rendered.extend((header, pointer))
            limit = EXPANDED_NEIGHBOR_CHARS if self.expanded else NEIGHBOR_CHARS
            excerpt = (
                ""
                if minimal
                else evidence_excerpt(content, self.question + " " + query, limit, focus)
            )
            if excerpt:
                rendered.append(excerpt)
            rendered.extend(
                "…" + span + "…" for span in _protected_spans(content) if span not in excerpt
            )
        if separator:
            rendered.append(separator + footer)
        return "\n".join([*rendered, COMPRESSED_MARKER])


def compact_window(  # noqa: PLR0913 纯函数显式提供预算与本次任务的边界
    messages: Sequence[ToolChatMessage],
    registry: EvidenceRegistry,
    *,
    question: str,
    bindings: Bindings,
    previous: WindowState | None = None,
    trigger_chars: int = TOOL_CONTEXT_COMPRESS_CHARS,
    budget: int = TOOL_VIEW_CHARS,
    only_file_id: str | None = None,
    expanded: bool = False,
    queries: Mapping[str, str] | None = None,
    instructions: Sequence[str] = (),
) -> Window:
    """两次有界处理。先处理早期观察，仍超硬上限才处理尾批，绝不滚动改写已有摘要。"""
    if any("image_png_base64" in message for message in messages):
        raise ApiError(ErrorCode.CONTEXT_LOST)
    indices, tail = _pairs(messages)
    summaries = dict(previous["summaries"]) if previous else {}
    if summaries.keys() - indices.keys() or (
        previous and previous["tail_start"] and previous["tail_start"] not in indices
    ):
        raise ApiError(ErrorCode.CONTEXT_LOST)
    projection = _Projection(registry, bindings, only_file_id, question, expanded, queries or {})
    view = list(messages)
    for key, summary in summaries.items():
        view[indices[key]] = projection.cached(key, view[indices[key]], summary)
    initial = len(summaries)
    if sum(len(messages[i].get("content") or "") for i in indices.values()) > trigger_chars:
        start = indices.get(previous["tail_start"], 0) if previous and summaries else 0
        batch = {key: i for key, i in indices.items() if start <= i < indices.get(tail, 0)}
        _fold(view, batch, summaries, projection, minimal=False)
    if message_chars(view) > budget:
        _fold(view, indices, summaries, projection, minimal=True)
        if message_chars(view) > budget:
            raise ApiError(ErrorCode.CONTEXT_FULL)
    if summaries and instructions:
        projection.refocus(
            messages, view, {key: indices[key] for key in summaries}, instructions, budget
        )
    return Window(view, {"summaries": summaries, "tail_start": tail}, len(summaries) != initial)


def _fold(
    view: list[ToolChatMessage],
    indices: dict[str, int],
    summaries: dict[str, str],
    projection: _Projection,
    *,
    minimal: bool,
) -> None:
    for key, index in indices.items():
        message = view[index]
        body = message.get("content") or ""
        if (
            body.endswith(COMPRESSED_MARKER)
            or key in summaries
            or message.get("name") not in _EVIDENCE
            or len(body) <= COMPRESS_TOOL_MIN_CHARS
        ):
            continue
        summary = projection.summary(key, body, minimal=minimal)
        if len(summary) < len(body):
            summaries[key] = summary
            view[index] = {**message, "content": summary}


async def check_sources(ctx: ToolContext, registry: EvidenceRegistry) -> None:
    """短观察只能回查本项目当前活跃的同一版来源，禁止拿同名文献补位。"""
    ids = {entry.file_id for entry in registry.entries}
    async with ctx.session_factory() as db:
        rows = await db.execute(
            select(File.id, File.content_hash, File.parse_revision).where(
                File.project_id == ctx.project_id, File.deleted_at.is_(None), File.id.in_(ids)
            )
        )
        current = {key: (stamp, revision) for key, stamp, revision in rows}
    for entry in registry.entries:
        if not entry.source_locators or current.get(entry.file_id) != (
            entry.source_locators[0]["file_hash"],
            entry.parse_revision,
        ):
            raise ApiError(ErrorCode.CONTEXT_LOST)
