"""给上下文相同、点击定位不同的检索条目标明原句范围。"""

from collections import defaultdict
from collections.abc import Sequence

from quill_agent.agent.compression import COMPRESSED_MARKER, split_evidence_sections
from quill_agent.agent.tools import EvidenceEntry, EvidenceRegistry
from quill_agent.model_providers.client import ToolChatMessage

ANCHOR_NOTE = (
    "\n部分检索结果的前后文相同，⟦ ⟧ 标出了点击该编号实际能定位的原句。"
    "引用时请选标出对应事实的编号，必要时分别引用。"
)


def _marked_text(body: str, entry: EvidenceEntry) -> str:
    spans = []
    for locator in entry.source_locators:
        quote = " ".join(locator["quote"].split())
        start = body.find(quote)
        if not quote or start == -1 or start != body.rfind(quote):
            continue
        spans.append((start, start + len(quote)))
    ranges: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if ranges and not body[ranges[-1][1] : start].strip():
            ranges[-1] = (ranges[-1][0], max(end, ranges[-1][1]))
        else:
            ranges.append((start, end))
    for start, end in reversed(ranges):
        body = f"{body[:start]}⟦{body[start:end]}⟧{body[end:]}"
    return body


type _Groups = dict[tuple[str, int, str], list[tuple[int, str, EvidenceEntry]]]


def _visible_groups(messages: Sequence[ToolChatMessage], registry: EvidenceRegistry) -> _Groups:
    groups: _Groups = defaultdict(list)
    for i, message in enumerate(messages):
        if message.get("name") != "search_project" or message["role"] != "tool":
            continue
        content = (message.get("content") or "").removesuffix(COMPRESSED_MARKER)
        for header, body in split_evidence_sections(content):
            entry = registry.get(header[1 : header.index("]")])
            if entry and body and f"{header}\n{body}" in content and "⟦" not in body:
                groups[(entry.file_id, entry.parse_revision, body)].append((i, header, entry))
    return groups


def mark_anchors(
    messages: Sequence[ToolChatMessage], registry: EvidenceRegistry
) -> list[ToolChatMessage]:
    """在模型输入副本中标注完整且唯一可见的引文。历史和证据定位均保持原样。"""
    updated = list(messages)
    changed = False
    for (_, _, body), rows in _visible_groups(messages, registry).items():
        if len(rows) == 1:
            continue
        marked = [_marked_text(body, entry) for _, _, entry in rows]
        if body in marked or len(set(marked)) == 1:
            continue
        for (i, header, _), text in zip(rows, marked, strict=True):
            old = updated[i].get("content") or ""
            new = old.replace(f"{header}\n{body}", f"{header}\n{text}", 1)
            if old != new:
                updated[i] = {**updated[i], "content": new}
                changed = True
    if changed and updated[0]["role"] == "system":
        updated[0] = {**updated[0], "content": (updated[0].get("content") or "") + ANCHOR_NOTE}
    return updated
