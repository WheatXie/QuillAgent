"""按工具用途缩短旧结果。只替换发给模型的正文，不更改工具协议和原始证据。"""

import re
from collections.abc import Mapping, Sequence

from quill_agent.agent.retrieval import extract_terms
from quill_agent.model_providers.client import ToolChatMessage

TOOL_CONTEXT_COMPRESS_CHARS = 12000
COMPRESS_TOOL_MIN_CHARS = 400
EXCERPT_CHARS = 200
LEAD_CHARS = 1000
NEIGHBOR_CHARS = 100
EXPANDED_NEIGHBOR_CHARS = 180
COMPRESSED_MARKER = "[早期工具输出已摘要压缩，证据编号与定位仍完整保留]"
_HEADER = re.compile(r"^\[E\d+\]")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*(?:%|×)?")
_MAX_NUMBER_BONUS = 4


def split_evidence_sections(content: str) -> list[tuple[str, str]]:
    """按工具的证据抬头分段，每个编号对应自己的原文。"""
    sections: list[tuple[str, list[str]]] = []
    for line in content.splitlines():
        if _HEADER.match(line):
            sections.append((line.strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return [(header, " ".join(" ".join(body).split())) for header, body in sections]


def _terms(text: str) -> set[str]:
    return set(extract_terms(text)) | set(_NUMBER.findall(text))


def focus_terms(question: str, instructions: Sequence[str]) -> list[tuple[set[str], set[str]]]:
    """倒序保留每条指令的匹配词与新增词。重申原题时，之前的改口不再生效。"""
    original = set(extract_terms(question))
    topics = []
    for text in reversed(instructions):
        topic = re.sub(
            r"^\s*(?:请)?(?:继续|接着|往下|continue\b|proceed\b)吧?", "", text, flags=re.I
        )
        terms = set(extract_terms(topic))
        if not terms:
            continue
        if terms <= original:
            break
        topics.append((terms, terms - original))
    return topics


def _excerpt(body: str, terms: set[str], limit: int, focus: set[str] | None = None) -> str:
    """选连续的原文窗口，优先覆盖提问和工具查询词，同分优先保留实验数值。"""
    if len(body) <= limit:
        return body
    stride = max(1, limit // 4)
    last = len(body) - limit

    def score(start: int) -> tuple[int, int, int, int]:
        span = body[start : start + limit]
        tokens = _terms(span)
        hits = len(focus & tokens) if focus else 0
        middle = len(focus & _terms(span[stride:-stride])) if focus and hits else 0
        return hits, middle, len(terms & tokens), min(_MAX_NUMBER_BONUS, len(_NUMBER.findall(span)))

    start = max((*range(0, last, stride), last), key=score)
    end = start + limit
    return ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")


def _summary(name: str, text: str, terms: set[str], lead_chars: int, neighbor_chars: int) -> str:
    if name == "list_files":
        # 下一步需要用原始 ID 精读，优先省去目录树和解析状态。
        rows = [
            line.split(" | 解析=", 1)[0]
            for line in text.splitlines()
            if line.startswith("- file_id=")
        ]
        if rows:
            return "\n".join(rows)
    if name in ("search_project", "read_file"):
        # 续读位置是工具元数据，不参与摘录评分，压缩后仍可接着读。
        footer = ""
        if name == "read_file" and "\n\n[本文献共 " in text:
            text, _, tail = text.rpartition("\n\n[本文献共 ")
            if "next_cursor=" in tail:
                footer = "\n\n[本文献共 " + tail
        sections = split_evidence_sections(text)
        if sections:
            return (
                "\n\n".join(
                    f"{header}\n{_excerpt(body, terms, neighbor_chars if i else lead_chars)}"
                    if body
                    else header
                    for i, (header, body) in enumerate(sections)
                )
                + footer
            )
    # 计算结果与报错通常在末尾，首尾都留一段。
    half = EXCERPT_CHARS // 2
    return f"{text[:half]}\n…\n{text[-half:]}"


def compress_early_tool_messages(
    messages: Sequence[ToolChatMessage],
    compress_chars: int,
    *,
    question: str,
    queries: Mapping[str, str],
    neighbor_chars: int = NEIGHBOR_CHARS,
) -> tuple[list[ToolChatMessage], bool]:
    """超过触发线时压缩旧批次。最新一批仍完整，较短的结果不反向膨胀。"""
    updated = list(messages)
    total = sum(len(m.get("content") or "") for m in messages if m["role"] == "tool")
    if total <= compress_chars:
        return updated, False
    latest = len(messages)
    while latest and messages[latest - 1]["role"] == "tool":
        latest -= 1
    terms = _terms(question)
    changed = False
    for i, msg in enumerate(messages[:latest]):
        body = msg.get("content") or ""
        if (
            msg["role"] != "tool"
            or len(body) <= COMPRESS_TOOL_MIN_CHARS
            or body.endswith(COMPRESSED_MARKER)
        ):
            continue
        query = queries.get(msg.get("tool_call_id", ""), "")
        lead_chars = min(LEAD_CHARS, max(EXCERPT_CHARS, compress_chars // 2))
        excerpt = _summary(
            msg.get("name", ""), body, terms | _terms(query), lead_chars, neighbor_chars
        )
        rendered = f"{excerpt}\n{COMPRESSED_MARKER}"
        if len(rendered) < len(body):
            updated[i] = {**msg, "content": rendered}
            changed = True
    return updated, changed


def evidence_excerpt(body: str, question: str, limit: int, focus: set[str] | None = None) -> str:
    """依据当前问题与这次检索目标选择连续原文窗口。"""
    return _excerpt(body, _terms(question), limit, focus)
