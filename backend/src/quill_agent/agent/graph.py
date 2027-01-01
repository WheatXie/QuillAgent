"""研究 Agent 状态图、可选协作核对、审批中断恢复、防伪引用核验与上下文压缩。

拓扑：
    START -> prepare_context -> [collaborate] -> think -> policy_gate -> run_tools -> observe -> think
                                                  └─ 无工具调用时 -> finalize -> END

所有状态字段均为纯 JSON 可序列化类型，支持 LangGraph MemorySaver / 持久化 Checkpointer
在 `policy_gate` 处通过 `interrupt()` 安全暂停，并在外部传入人工审批结果后精确恢复执行。
"""

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol, TypedDict, cast
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import get_runtime
from langgraph.types import Checkpointer, Command, interrupt

from quill_agent import schemas
from quill_agent.agent import (
    context_window,
    numeric_evidence,
    retrieval,
    routing,
    studio_tools,
    team,
    team_budget,
    tracing,
    vision,
)
from quill_agent.agent.anchors import mark_anchors
from quill_agent.agent.compression import TOOL_CONTEXT_COMPRESS_CHARS
from quill_agent.agent.context_view import TOOL_VIEW_CHARS, compact_duplicates, read_signature
from quill_agent.agent.prompts import AGENT_FORCE_FINAL_INSTRUCTION, AGENT_SYSTEM
from quill_agent.agent.reading import INSTRUCTION as READING_INSTRUCTION
from quill_agent.agent.reading import asks_about_marks
from quill_agent.agent.tools import (
    APPROVAL_REQUIRED_TOOLS,
    MAX_SEARCH_TOP_K,
    NOTE_WRITE_FAILURES,
    READ_ONLY_TOOLS,
    EvidenceRegistry,
    SearchLimit,
    ToolContext,
    ToolOutput,
    execute_tool,
    review_note,
)
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import (
    ProviderResponseError,
    TokenUsage,
    ToolCallPayload,
    ToolCallRequest,
    ToolChatMessage,
    ToolCompletion,
    ToolDefinition,
    complete_with_tools,
)
from quill_agent.model_providers.settings import ModelSettings

NO_EVIDENCE_REPLY = "文献证据不足，无法回答。"
UNVERIFIED_REPLY = "无法核实答案来源。"

DEFAULT_MAX_STEPS = 6
PROJECT_MAX_STEPS = 30
PROJECT_VIEW_CHARS = 192_000
PROJECT_TOOL_RESERVE_CHARS = 24_000
MAX_BATCH = 6
MAX_IDENTICAL_BATCHES = 3
MAX_HISTORY_MESSAGES = 10
TOOL_OUTPUT_PREVIEW_LIMIT = 1200
_STREAM_CHUNK_TUPLE_LEN = 2

USER_REJECTED_TOOL_MESSAGE = (
    "用户拒绝执行该操作，请勿重复请求该工具，直接基于已有证据继续回答或改用文字说明。"
)

EVIDENCE_TOOLS: frozenset[str] = frozenset({"search_project", "read_file"})
NON_EVIDENCE_TOOLS: frozenset[str] = frozenset({"list_files", "run_python", "write_note"})

_BRACKET_CITATION_RE = re.compile(r"\[([Ee]\d+)\]")
_ANY_CITATION_RE = re.compile(r"\[([Ee]\d+)\]|\b(E\d+)\b")
_CANONICAL_EID_RE = re.compile(r"^[Ee](\d+)$")
_JSON_ANSWER_FIELD_RE = re.compile(r'"answer"\s*:\s*"')
_JSON_CITATIONS_FRAGMENT_RE = re.compile(r'"citations"\s*:\s*\[([^\]]*)')
_JSON_QUOTED_ITEM_RE = re.compile(r'"([^"\\]+)"')
_JSON_INSUFFICIENT_TRUE_RE = re.compile(
    r'"evidence_insufficient"\s*:\s*(?:true|"true")',
    re.IGNORECASE,
)
_JSON_HEX_LEN = 4
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_JSON_SIMPLE_ESCAPES: dict[str, str] = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}

AgentScope = Literal["file", "project"]
type ResearchGraph = CompiledStateGraph[Any, Any, Any, Any]


@dataclass(frozen=True, slots=True)
class CheckpointHooks:
    """连接级的断点读写回调，不随图状态序列化。"""

    save_step: Callable[[Mapping[str, Any]], Awaitable[None]]
    before_action: Callable[[], Awaitable[None]]
    studio: studio_tools.Session | None = None


class ModelCaller(Protocol):
    """可注入的模型调用协议，默认走 complete_with_tools，单测可注入离线假模型。"""

    async def __call__(
        self,
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        """发起一轮工具对话并返回模型补全结果。"""
        ...


class AgentState(TypedDict, total=False):
    """研究 Agent 状态定义，全部字段均可被 LangGraph Checkpointer 序列化。"""

    project_id: str
    session_id: str
    scope: AgentScope
    file_id: str | None
    file_name: str | None
    question: str
    history: list[dict[str, str]]
    brief: str
    answer_instruction: str
    reading_payload: str
    explain_marks: bool | Literal["crop"]
    expanded_context: bool
    recalled_questions: list[str]
    messages: list[ToolChatMessage]
    allowed_tools: tuple[str, ...]
    route_reason: str
    route_candidates: int
    pending_tool_calls: list[dict[str, str]]
    approved_decisions: list[dict[str, Any]]
    evidence_registry: dict[str, Any]
    tool_trace: list[dict[str, Any]]
    step_count: int
    project_search_limit: SearchLimit
    max_steps: int
    tool_context_compress_chars: int
    force_final: bool
    raw_answer: str
    final_answer: str
    final_refs: list[schemas.MessageRef]
    forged_citations: list[str]
    usage: dict[str, int]
    compressed_count: int
    window: context_window.WindowState
    read_signature: str
    identical_batches: int
    completed_step: dict[str, Any]
    team: bool
    team_policy: Literal["dynamic"]
    turn_budget: schemas.TeamMeter
    team_report: schemas.TeamReport
    team_notes: str


@dataclass(frozen=True, slots=True)
class AgentRunConfig:
    """单次研究 Agent 运行配置与初始状态构造器。"""

    project_id: str
    session_id: str
    scope: AgentScope = "project"
    file_id: str | None = None
    file_name: str | None = None
    max_steps: int = DEFAULT_MAX_STEPS
    tool_context_compress_chars: int = TOOL_CONTEXT_COMPRESS_CHARS

    def build_initial_state(
        self,
        question: str,
        history: Sequence[Mapping[str, str]] = (),
    ) -> AgentState:
        """基于当前配置、问题与近期历史构造状态图初始输入。"""
        clean_history = [
            {"role": str(item.get("role", "")), "content": str(item.get("content", ""))}
            for item in history
        ]
        return {
            "project_id": self.project_id,
            "session_id": self.session_id,
            "scope": self.scope,
            "file_id": self.file_id,
            "file_name": self.file_name,
            "question": question,
            "history": clean_history,
            "max_steps": self.max_steps,
            "tool_context_compress_chars": self.tool_context_compress_chars,
        }


@dataclass(frozen=True, slots=True)
class _ParsedFinal:
    """从模型最终原始输出中解析出的正文、引用短编号与证据不足标记。"""

    answer: str
    citations: tuple[str, ...]
    insufficient: bool


# 仅在本进程内传给公开投影，JSON 字段无法伪造这个对象。
VISION_REPLY = object()


def _emit_custom(event: dict[str, Any]) -> None:
    """通过 LangGraph stream writer 推送自定义运行期事件。"""
    writer = get_stream_writer()
    writer(event)


def _build_system_prompt(scope: AgentScope, file_id: str | None, file_name: str | None) -> str:
    """拼装系统提示词并附带当前问答范围（单篇锁定或全项目检索）说明。"""
    if scope == "file" and file_id:
        label = f"{file_name}（file_id={file_id}）" if file_name else f"file_id={file_id}"
        scope_note = (
            f"\n\n当前研究范围：单篇文献模式，锁定文献 {label}。"
            f"检索时请传入 file_ids=['{file_id}']，"
            f"精读时请指定 file_id='{file_id}'。"
        )
    else:
        scope_note = (
            "\n\n当前研究范围：全项目跨文献模式。"
            "可先浏览项目内所有文献与章节目录，再跨论文检索或精读。"
        )
    return AGENT_SYSTEM + scope_note


def _trim_history(history: Sequence[Mapping[str, str]]) -> list[ToolChatMessage]:
    """裁剪历史对话，最多保留最近 10 条合法的 user/assistant 消息。"""
    trimmed = history[-MAX_HISTORY_MESSAGES:]
    messages: list[ToolChatMessage] = []
    for item in trimmed:
        role = item.get("role")
        content = item.get("content")
        if role == "user" and isinstance(content, str) and content.strip():
            messages.append({"role": "user", "content": content})
        elif role == "assistant" and isinstance(content, str) and content.strip():
            messages.append({"role": "assistant", "content": content})
    return messages


def _empty_usage() -> dict[str, int]:
    """返回归零的 token 用量累计字典。"""
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def _merge_usage(
    current: Mapping[str, int] | None,
    added: TokenUsage | None,
) -> dict[str, int]:
    """累加本步模型调用的 token 消耗。"""
    merged = {
        "prompt_tokens": int((current or {}).get("prompt_tokens", 0)),
        "completion_tokens": int((current or {}).get("completion_tokens", 0)),
        "total_tokens": int((current or {}).get("total_tokens", 0)),
    }
    if added is not None:
        merged["prompt_tokens"] += int(added["prompt_tokens"])
        merged["completion_tokens"] += int(added["completion_tokens"])
        merged["total_tokens"] += int(added["total_tokens"])
    return merged


def _safe_parse_json_object(raw: str) -> dict[str, Any]:
    """宽容解析工具参数 JSON 对象，失败时回落空字典交由工具层返回明确错误。"""
    stripped = raw.strip()
    if not stripped:
        return {}
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return {}
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}


def _approval_reason(tool_name: str, parsed_args: Mapping[str, Any]) -> str:
    """为高风险审批工具生成面向用户的中文风险说明。"""
    if tool_name == "run_python":
        return "在隔离沙箱中运行 Python 代码"
    if tool_name == "write_note":
        raw_name = parsed_args.get("filename")
        filename = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else ""
        target = filename or "<filename>"
        suffix = "" if target.lower().endswith(".md") else ".md"
        return f"在项目中新建 notes/{target}{suffix}，同名文件将保留原样"
    return f"执行需审批工具：{tool_name}"


def _parse_approved_decision(resume_val: object) -> bool:
    """解析 interrupt resume 返回值，兼容 bool 与 {"approved": bool} 两种形态。"""
    if isinstance(resume_val, bool):
        return resume_val
    if isinstance(resume_val, Mapping):
        return bool(cast(Mapping[str, Any], resume_val).get("approved", False))
    return False


_COMPUTE_FAILURES = {
    "timeout": "执行超时",
    "sandbox_busy": "两项计算均在运行",
    "sandbox_unavailable": "离线容器未就绪",
    "invalid_input": "代码或输入数据不合要求",
    "execution_failed": "计算未成功",
}


def _summarize_tool_result(name: str, out: ToolOutput) -> str:
    """为工具执行结果生成前端与轨迹展示用的简短中文摘要。"""
    if not out.ok:
        if out.error == "semantic_unavailable":
            return "语义检索不可用，可改用 keyword 检索"
        if name == "write_note" and out.error and out.error in NOTE_WRITE_FAILURES:
            return NOTE_WRITE_FAILURES[out.error].partition("。")[0]
        return (
            _COMPUTE_FAILURES.get(out.error or "", "执行失败")
            if name == "run_python"
            else "执行失败"
        )
    summary_map: dict[str, str] = {
        "search_project": (
            f"{out.search_route} · {len(out.evidence_ids)} 条候选"
            if out.search_route
            else f"返回 {len(out.evidence_ids)} 条候选"
        ),
        "read_file": "已精读片段" if out.evidence_ids else "未找到匹配段落",
        "run_python": "执行成功",
        "write_note": "已写入笔记",
    }
    if name == "list_files":
        return f"共 {out.file_count} 篇文献" if out.file_count is not None else "已列出文献"
    return summary_map.get(name, "执行完成")


def _normalize_citation_id(raw: str) -> str:
    """规范化单个引用短编号：去括号并统一为大写 E1 格式，非 E* 原样保留以便判伪。"""
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1].strip()
    match = _CANONICAL_EID_RE.match(cleaned)
    if match:
        return f"E{match.group(1)}"
    return cleaned


def _extract_text_citations(text: str, *, allow_bare: bool) -> list[str]:
    """从回答正文提取 [E*]（Markdown 模式下兼容裸 E*），去重保序并规范化。"""
    pattern = _ANY_CITATION_RE if allow_bare else _BRACKET_CITATION_RE
    found: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        token = match.group(1) if not allow_bare else (match.group(1) or match.group(2))
        if not token:
            continue
        cid = _normalize_citation_id(token)
        if cid and cid not in seen:
            seen.add(cid)
            found.append(cid)
    return found


def _dedupe_ids(ids: Sequence[str]) -> tuple[str, ...]:
    """对引用编号列表规范化并去重保序。"""
    out: list[str] = []
    seen: set[str] = set()
    for raw in ids:
        cid = _normalize_citation_id(raw)
        if cid and cid not in seen:
            seen.add(cid)
            out.append(cid)
    return tuple(out)


def _parse_lenient_json_object(raw_answer: str) -> dict[str, Any] | None:
    """尝试严格与宽容模式（允许字符串内未转义换行）解析最外层 JSON 对象。"""
    payload = retrieval.json_payload(raw_answer, "{", "}")
    if isinstance(payload, dict):
        return cast(dict[str, Any], payload)
    start = raw_answer.find("{")
    end = raw_answer.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        lenient = json.loads(raw_answer[start : end + 1], strict=False)
    except json.JSONDecodeError:
        return None
    return cast(dict[str, Any], lenient) if isinstance(lenient, dict) else None


def _parse_json_dict_payload(data: Mapping[str, Any]) -> _ParsedFinal | None:
    """从已解析的 JSON 对象提取正文、引用短编号与 evidence_insufficient 标记。"""
    if "answer" not in data and "evidence_insufficient" not in data:
        return None
    raw_ans = data.get("answer", "")
    if raw_ans is None:
        raw_ans = ""
    if not isinstance(raw_ans, str):
        return None
    answer = raw_ans.strip()
    raw_cites = data.get("citations", [])
    json_ids = (
        [item for item in cast(list[Any], raw_cites) if isinstance(item, str)]
        if isinstance(raw_cites, list)
        else []
    )
    extra_ids = _extract_text_citations(answer, allow_bare=False)
    raw_insuff = data.get("evidence_insufficient")
    insufficient = (
        raw_insuff.lower() == "true" if isinstance(raw_insuff, str) else raw_insuff is True
    )
    return _ParsedFinal(
        answer=answer,
        citations=_dedupe_ids([*json_ids, *extra_ids]),
        insufficient=insufficient,
    )


def _decode_json_escape(raw: str, idx: int) -> tuple[str, int]:
    """解码 JSON 字符串中位于 idx 的反斜杠转义，末尾悬空转义符安全忽略。"""
    length = len(raw)
    if idx + 1 >= length:
        return "", length
    esc = raw[idx + 1]
    if esc in _JSON_SIMPLE_ESCAPES:
        return _JSON_SIMPLE_ESCAPES[esc], idx + 2
    if esc == "u":
        hex_part = raw[idx + 2 : idx + 2 + _JSON_HEX_LEN]
        if len(hex_part) < _JSON_HEX_LEN:
            return "", length
        if all(ch in _HEX_DIGITS for ch in hex_part):
            return chr(int(hex_part, 16)), idx + 2 + _JSON_HEX_LEN
    return raw[idx : idx + 2], idx + 2


def _decode_partial_json_string(raw: str, start: int) -> tuple[str, int]:
    """从开引号之后的位置解码可能被截断的 JSON 字符串，返回 (解码文本, 结束位置)。"""
    chars: list[str] = []
    idx = start
    length = len(raw)
    while idx < length:
        ch = raw[idx]
        if ch == '"':
            return "".join(chars), idx + 1
        if ch == "\\":
            decoded, idx = _decode_json_escape(raw, idx)
            chars.append(decoded)
        else:
            chars.append(ch)
            idx += 1
    return "".join(chars), length


def _looks_like_json_answer(raw_answer: str) -> bool:
    """判断原始回复是否以 JSON 对象（或带围栏代码块）包裹 answer 字段开头。"""
    stripped = raw_answer.lstrip()
    if stripped.startswith("```"):
        first_nl = stripped.find("\n")
        stripped = stripped[first_nl + 1 :].lstrip() if first_nl >= 0 else ""
    return stripped.startswith("{") and _JSON_ANSWER_FIELD_RE.search(stripped) is not None


def _recover_partial_json_payload(raw_answer: str) -> _ParsedFinal | None:
    """兜底解包被长度截断的 {"answer":"... JSON 输出，同步回收已生成的引用与拒答标记。"""
    if not _looks_like_json_answer(raw_answer):
        return None
    match = _JSON_ANSWER_FIELD_RE.search(raw_answer)
    if match is None:
        return None
    decoded, end_pos = _decode_partial_json_string(raw_answer, match.end())
    answer = decoded.strip()
    outside_answer = raw_answer[: match.start()] + raw_answer[end_pos:]
    cite_match = _JSON_CITATIONS_FRAGMENT_RE.search(outside_answer)
    json_ids = _JSON_QUOTED_ITEM_RE.findall(cite_match.group(1)) if cite_match else []
    extra_ids = _extract_text_citations(answer, allow_bare=False)
    insufficient = _JSON_INSUFFICIENT_TRUE_RE.search(outside_answer) is not None
    return _ParsedFinal(
        answer=answer,
        citations=_dedupe_ids([*json_ids, *extra_ids]),
        insufficient=insufficient,
    )


def _parse_final_payload(raw_answer: str) -> _ParsedFinal:
    """解析模型最终回复：优先识别结构化 JSON，残缺 JSON 安全解包，否则按 Markdown 提取引用。"""
    data = _parse_lenient_json_object(raw_answer)
    if data is not None:
        parsed = _parse_json_dict_payload(data)
        if parsed is not None:
            return parsed

    recovered = _recover_partial_json_payload(raw_answer)
    if recovered is not None:
        return recovered

    text = raw_answer.strip()
    return _ParsedFinal(
        answer=text,
        citations=tuple(_extract_text_citations(text, allow_bare=True)),
        insufficient=False,
    )


def _missing_ref(evidence_id: str) -> schemas.MessageRef:
    """为模型伪造或未登记的证据编号构造不可定位的 MessageRef。"""
    return {
        "kind": "evidence",
        "block_id": evidence_id,
        "locatable": False,
    }


def _only_non_evidence_tools(tool_trace: Sequence[Mapping[str, Any]]) -> bool:
    """判断本轮未调用文献证据工具，且存在有效的非证据工具交互（成功执行或拒绝后降级）。"""
    if not tool_trace:
        return False
    if any(str(item.get("name", "")) in EVIDENCE_TOOLS for item in tool_trace):
        return False
    return any(
        str(item.get("name", "")) in NON_EVIDENCE_TOOLS
        and (bool(item.get("ok")) or item.get("error") == "user_rejected")
        for item in tool_trace
    )


def _resolve_answer(
    parsed: _ParsedFinal,
    registry: EvidenceRegistry,
    tool_trace: Sequence[Mapping[str, Any]],
    *,
    explain_marks: bool | Literal["crop"] = False,
) -> tuple[str, list[schemas.MessageRef], list[str]]:
    """确定性 Citation Verifier：防伪核验、拒绝无依据回答并展开行级 SourceLocator。"""
    if parsed.insufficient:
        return NO_EVIDENCE_REPLY, [], []
    if not parsed.answer:
        return UNVERIFIED_REPLY, [], []

    valid_refs, missing_ids = registry.resolve_citations(parsed.citations)
    missing_refs = [_missing_ref(mid) for mid in missing_ids]
    if valid_refs:
        return parsed.answer, [*valid_refs, *missing_refs], missing_ids

    if missing_ids or len(registry) > 0:
        return UNVERIFIED_REPLY, missing_refs, missing_ids
    reply = parsed.answer if _only_non_evidence_tools(tool_trace) else NO_EVIDENCE_REPLY
    # 先拒绝未登记引用，再允许对标记本身作无引文解读。正文中裸编号同样不可冒充证据。
    if (
        explain_marks
        and not parsed.citations
        and all(item.get("name") == "read_annotations" and item.get("ok") for item in tool_trace)
    ):
        source = "授权的局部图像" if explain_marks == "crop" else "阅读标记"
        reply = (
            UNVERIFIED_REPLY
            if re.search(r"(?i)(?<![a-z])e\s*[0-9]+", parsed.answer)
            else f"仅据{source}解读，未核验论文原文。\n\n" + parsed.answer
        )
    # 纯笔记任务以最近一次保存结果为准，防止模型把先前的成功套在本次冲突上。
    if tool_trace and all(item.get("name") == "write_note" for item in tool_trace):
        reply = NOTE_WRITE_FAILURES.get(str(tool_trace[-1].get("error")), reply)
    return reply, [], []


def _audit_quantities(
    step: tracing.Step, answer: str, registry: EvidenceRegistry, sources: set[str]
) -> None:
    """核对定位原文，避开截短的显示摘要。诊断异常既不进入日志也不改变答复。"""
    if not step.citations or not 0 < len(sources) <= numeric_evidence.MAX_CITED:
        return
    with suppress(Exception):
        excerpts = {
            eid: (loc["quote"] for loc in entry.source_locators)
            for eid in sources
            if (entry := registry.get(eid))
        }
        if counts := numeric_evidence.summarize(answer, excerpts):
            step.citations["quantities"] = counts


def _audit_answer(
    step: tracing.Step,
    parsed: _ParsedFinal,
    registry: EvidenceRegistry,
    refs: list[schemas.MessageRef],
    notes: str | None,
) -> None:
    """按解析、登记和最终保留三个阶段计数。候选未被采纳不等于漏引。"""
    scout, reviewer = team.origins(notes, registry) if notes else ([], [])
    located = [ref for ref in refs if ref.get("locatable")]
    retained = {eid for ref in located for eid in ref.get("evidence_ids", [])}
    inline = set(_extract_text_citations(parsed.answer, allow_bare=False))
    unknown = sum(eid not in registry for eid in parsed.citations)
    step.citations = {
        "registered": len(registry),
        "cited": len(parsed.citations),
        "inline": len(inline),
        "unknown": unknown,
        "retained": len(retained),
        "locators": len(located),
        "evidence_scout": scout,
        "claim_reviewer": reviewer,
        "team_retained": [i for i in sorted(set(scout + reviewer)) if f"E{i}" in retained],
    }
    if parsed.insufficient:
        step.status, step.reason = "skipped", "insufficient_evidence"
    elif not parsed.answer:
        step.status, step.reason = "failed", "empty_answer"
    elif unknown:
        step.status, step.reason = "failed", "unknown_citation"
    elif registry and not parsed.citations:
        step.status, step.reason = "failed", "missing_citation"
    elif len(retained) < len(parsed.citations):
        step.status, step.reason = "failed", "missing_locator"
    elif retained - inline:
        step.reason = "missing_inline"
    if step.status == "completed" and inline <= retained:
        _audit_quantities(step, parsed.answer, registry, inline)


def _verify_final_answer(  # noqa: PLR0913  核验输入、可选协作记录、审计及标记解读权限分开传递
    raw_answer: str,
    registry: EvidenceRegistry,
    tool_trace: Sequence[Mapping[str, Any]],
    *,
    notes: str | None = None,
    step: tracing.Step | None = None,
    explain_marks: bool | Literal["crop"] = False,
) -> tuple[str, list[schemas.MessageRef], list[str]]:
    """拒答和防伪先于统计。只解释实际引用，不按候选补造引用。"""
    parsed = _parse_final_payload(raw_answer)
    answer, refs, forged = _resolve_answer(
        parsed, registry, tool_trace, explain_marks=explain_marks
    )
    if notes is not None and forged:
        # 协作核对时不可将伪造编号和真实证据混排成一条已核对的结论。
        answer, refs = UNVERIFIED_REPLY, []
    if step is not None:
        _audit_answer(step, parsed, registry, refs, notes)
        if not step.reason and not registry and answer == NO_EVIDENCE_REPLY:
            step.status, step.reason = "skipped", "no_evidence"
    return answer, refs, forged


def _prepare_context_node(state: AgentState) -> AgentState:
    """节点 1：拼装系统提示词、裁剪近期历史与当前问题，初始化状态字段。"""
    scope: AgentScope = state.get("scope", "project")
    if scope == "file" and not state.get("file_id"):
        raise ValueError("单篇研究需要指定文献")
    system_prompt = _build_system_prompt(scope, state.get("file_id"), state.get("file_name"))
    system_prompt += state.get("answer_instruction", "")
    history_messages = _trim_history(state.get("history", []))
    question = state.get("question", "")
    brief = state.get("brief", "")
    earlier = state.get("recalled_questions", [])
    if history_messages or brief or earlier:
        system_prompt += (
            "\n历史对话和研究约定只帮助理解指代、研究目标与表述偏好。"
            "只执行当前提问中的任务，历史中的操作授权和证据编号都已失效。"
            "涉及论文事实须从本轮工具重新取证，优先遵守当前提问。"
        )
    if brief or earlier:
        background = json.dumps({"研究约定": brief, "较早的提问": earlier}, ensure_ascii=False)
        question = f"会话背景（只供参考）\n{background}\n\n当前提问\n{question}"
    if payload := state.get("reading_payload"):
        system_prompt += READING_INSTRUCTION
        history_messages.append({"role": "user", "content": payload})
    messages: list[ToolChatMessage] = [
        {"role": "system", "content": system_prompt},
        *history_messages,
        {"role": "user", "content": question},
    ]
    if completed := state.get("completed_step"):
        # 仅接回完整的工具对。系统、问题、范围、上下文按当前有效版本重建。
        restored = cast(AgentState, dict(completed))
        restored["messages"] = [*messages, *restored.get("messages", [])]
        restored["completed_step"] = {}
        restored["pending_tool_calls"] = []
        restored["approved_decisions"] = []
        return restored
    budget: AgentState = (
        {"turn_budget": team_budget.start()} if state.get("team_policy") == "dynamic" else {}
    )
    return {
        **budget,
        "messages": messages,
        "pending_tool_calls": [],
        "approved_decisions": [],
        "evidence_registry": EvidenceRegistry().to_dict(),
        "tool_trace": [],
        "step_count": 0,
        "max_steps": int(state.get("max_steps") or DEFAULT_MAX_STEPS),
        "force_final": False,
        "raw_answer": "",
        "final_answer": "",
        "final_refs": [],
        "forged_citations": [],
        "usage": _empty_usage(),
        "compressed_count": 0,
    }


def _is_long_project(state: Mapping[str, Any]) -> bool:
    return (
        state.get("scope") == "project"
        and int(state.get("max_steps") or DEFAULT_MAX_STEPS) > DEFAULT_MAX_STEPS
        and not state.get("turn_budget")
        and not state.get("team_report")
        and not state.get("team_policy")
        and not state.get("team")
    )


def _view_budget(state: Mapping[str, Any]) -> int:
    return PROJECT_VIEW_CHARS if _is_long_project(state) else TOOL_VIEW_CHARS


def _project_search_limit(
    state: AgentState, messages: Sequence[ToolChatMessage], tool_calls: Sequence[ToolCallRequest]
) -> SearchLimit:
    """只调整接下来的搜索，保留已经交给模型的证据和编号。"""
    count = sum(call.name == "search_project" for call in tool_calls)
    if not count or not _is_long_project(state):
        return None
    used_chars = context_window.message_chars(messages)
    budget = PROJECT_VIEW_CHARS
    if state.get("expanded_context") and count == 1 and used_chars * 4 < budget:
        return "deep"
    cap = (
        MAX_SEARCH_TOP_K // count
        if used_chars * 2 <= budget
        else min(4 if used_chars * 4 <= budget * 3 else 2, 10 // count)
    )
    return max(1, cap)


def _project(
    state: AgentState,
    messages: list[ToolChatMessage],
    trigger: int,
    instructions: Sequence[str] = (),
) -> context_window.Window:
    return context_window.compact_window(
        messages,
        EvidenceRegistry.from_dict(state.get("evidence_registry")),
        question=state.get("question", ""),
        bindings={
            call["call_id"]: call.get("evidence_ids", []) for call in state.get("tool_trace", [])
        },
        previous=state.get("window"),
        trigger_chars=trigger,
        budget=_view_budget(state),
        expanded=bool(state.get("expanded_context")),
        only_file_id=state.get("file_id") if state.get("scope") == "file" else None,
        queries=_search_queries(messages),
        instructions=instructions,
    )


def _with_recent(
    window: context_window.Window, original: Sequence[ToolChatMessage], budget: int
) -> context_window.Window:
    """在剩余容量内从新到旧还原已折叠工具原文，放不下即停。"""
    summaries, chars = window.state["summaries"], context_window.message_chars
    room = min(TOOL_VIEW_CHARS, budget - chars(window.messages))
    if not summaries or room <= 0 or len(window.messages) != len(original):
        return window
    restored, updated = list(window.messages), False
    for idx in range(len(restored) - 1, -1, -1):
        msg, src = restored[idx], original[idx]
        cid = msg.get("tool_call_id")
        if msg["role"] != "tool" or not cid or cid not in summaries:
            continue
        if src["role"] != "tool" or src.get("tool_call_id") != cid or msg == src:
            continue
        delta = chars([src]) - chars([msg])
        if delta > room:
            break
        restored[idx], room, updated = src, room - delta, True
    return replace(window, messages=restored) if updated else window


def _model_view(
    state: AgentState, instructions: Sequence[str] = (), catalog: str = ""
) -> context_window.Window:
    """先加入真正派发的用户指令，再核算完整输入。旧观察只从原始消息投影。"""
    call_messages = list(state.get("messages", []))
    if catalog and call_messages:
        system = call_messages[0]
        call_messages[0] = {**system, "content": (system.get("content") or "") + catalog}
    if report := state.get("team_report"):
        team.attach_notes(call_messages, report, state.get("team_notes", "[]"))
    if state.get("force_final"):
        call_messages.append({"role": "user", "content": AGENT_FORCE_FINAL_INSTRUCTION})
    elif state.get("identical_batches", 0) > 1:
        call_messages.append(
            {
                "role": "user",
                "content": "连续两轮没有新证据，请换检索条件或精读其他位置，证据足够时直接收尾。",
            }
        )
    for text in instructions:
        call_messages.append({"role": "user", "content": text})
    budget = _view_budget(state)
    window = _project(state, call_messages, budget, instructions)
    if window.state["summaries"] and _is_long_project(state) and not instructions:
        return _with_recent(window, call_messages, budget)
    if not state.get("step_count") or window.state["summaries"]:
        return window
    registry = EvidenceRegistry.from_dict(state.get("evidence_registry"))
    marked = mark_anchors(compact_duplicates(window.messages, registry), registry)
    return (
        replace(window, messages=marked)
        if context_window.message_chars(marked) <= budget
        else window
    )


def _decision_route(
    question: str,
    instructions: Sequence[str],
    context: ToolContext | None,
    studio: studio_tools.Session | None,
    eligible: bool,
) -> routing.Plan:
    """只从原路由收窄。只读步骤保留同一目标，首次预演消费，不因之后的决策重建。"""
    snapshot = context.reading if context else None
    if studio and snapshot and eligible and len(instructions) == 1:
        original = routing.plan(question, snapshot=snapshot, studio=True)
        if set(original.names) - READ_ONLY_TOOLS == {studio_tools.NAME}:
            try:
                studio.redirected = studio.redirected or studio_tools.redirect(
                    question, instructions[0], snapshot
                )
            except studio_tools.AmbiguousError:
                return routing.Plan((), "studio_ambiguous", 0)
            if studio.redirected:
                base = tuple(
                    t for t in original.definitions if t["function"]["name"] in READ_ONLY_TOOLS
                )
                return replace(original, definitions=(*base, studio_tools.proposal(["draw"])))
    if studio:
        studio.redirected = None
    return routing.plan(
        instructions[-1] if instructions else question, snapshot=snapshot, studio=bool(studio)
    )


def _traced_caller(caller: ModelCaller, route: routing.Plan) -> ModelCaller:
    """在预算检查通过后才记录调用，目录取最终交给主模型的参数。"""

    async def invoke(
        settings: ModelSettings,
        messages: Sequence[ToolChatMessage],
        *,
        tools: Sequence[ToolDefinition] | None = None,
    ) -> ToolCompletion:
        async with tracing.span(
            "model",
            route={
                "reason": route.reason,
                "candidate_count": route.candidate_count,
                "tools": [tool["function"]["name"] for tool in tools or ()],
            },
        ) as step:
            result = await caller(settings, messages, tools=tools)
            step.usage(result.usage)
            if route.reason == "closed" and result.tool_calls:
                raise ProviderResponseError("本轮已关闭工具，未收到纯文字回答")
            return result

    return invoke


async def _decide(
    state: AgentState,
    settings: ModelSettings,
    caller: ModelCaller,
    context: ToolContext | None,
) -> tuple[ToolCompletion | None, AgentState]:
    """未公开的候选终答可让位一次。只累计实际请求，不额外增加工具步数。"""
    closed = state.get("force_final") or state.get("explain_marks") == "crop"
    inbox = tracing.current_inbox()
    steps = state.get("step_count", 0)
    updates: AgentState = {}

    meter: schemas.TeamMeter | None = state.get("turn_budget")
    if meter:
        meter = {**meter, "outputs": list(meter["outputs"])}
        updates["turn_budget"] = meter
        closed = closed or team_budget.closed(meter)
    can_continue = not closed and steps < state.get("max_steps", DEFAULT_MAX_STEPS)

    async def request(instructions: Sequence[str] = ()) -> ToolCompletion | None:
        route = routing.Plan((), "closed", 0)
        if not closed and not (meter and team_budget.closed(meter)):
            hooks = get_runtime(CheckpointHooks).context if context else None
            route = _decision_route(
                state.get("question", ""),
                instructions,
                context,
                hooks.studio if hooks and not meter else None,
                bool(
                    inbox
                    and inbox.before_approval
                    and (not inbox.applied or (hooks and hooks.studio and hooks.studio.redirected))
                    and (steps or inbox.followed_up)
                ),
            )
        updates.update(
            allowed_tools=route.names,
            route_reason=route.reason,
            route_candidates=route.candidate_count,
        )
        if route.reason == "studio_ambiguous":
            return None
        window = _model_view({**state, **updates}, instructions, routing.catalog(route.definitions))
        if window.changed:
            updates["window"] = window.state
            updates["compressed_count"] = (
                updates.get("compressed_count", state.get("compressed_count", 0)) + 1
            )
        invoke = _traced_caller(caller, route)
        result = (
            await team_budget.decide(
                meter, invoke, settings, window.messages, route.definitions or None
            )
            if meter
            else await invoke(settings, window.messages, tools=route.definitions or None)
        )
        updates.update(
            usage=_merge_usage(updates.get("usage", state.get("usage")), result.usage),
            project_search_limit=_project_search_limit(state, window.messages, result.tool_calls),
        )
        return result

    while True:
        completion = await inbox.decide(steps + 1, request) if inbox else await request()
        if not inbox or (completion and completion.tool_calls and not closed):
            return completion, updates
        if not await inbox.settle(
            allow_follow_up=completion is not None
            and can_continue
            and not (meter and "stop" in meter)
        ):
            return completion, updates


async def _think_node(
    state: AgentState,
    *,
    settings: ModelSettings,
    caller: ModelCaller,
    context: ToolContext | None = None,
) -> AgentState:
    """节点 2：调用模型思考下一步工具调用或直接收尾回答，并推送思考流与累计用量。"""
    messages = list(state.get("messages", []))
    step_count = int(state.get("step_count", 0))

    completion, updates = await _decide(state, settings, caller, context)
    if completion is None:
        return {"pending_tool_calls": [], **updates}

    if isinstance(caller, vision.Once):
        # 单次裁剪已实际随请求发出，且服务商的回复通过了纯文字检查。
        _emit_custom({"type": "vision_reply", "proof": VISION_REPLY})
    if completion.reasoning:
        _emit_custom({"type": "reasoning", "delta": completion.reasoning})

    if completion.tool_calls:
        pending: list[dict[str, str]] = []
        payloads: list[ToolCallPayload] = []
        used_ids = {t["call_id"] for t in state.get("tool_trace", [])}
        for idx, call in enumerate(completion.tool_calls):
            call_id = call.id or f"call_{step_count}_{idx}"
            if call_id in used_ids:
                call_id = f"call_{step_count}_{idx}"
                while call_id in used_ids:
                    call_id += "_"
            used_ids.add(call_id)
            request = {"id": call_id, "name": call.name, "arguments": call.arguments}
            if call.name in APPROVAL_REQUIRED_TOOLS or call.name == studio_tools.NAME:
                # 放在 interrupt 之前的独立节点。当前审批重入时不变，跨连接重提则换号。
                request["approval_id"] = f"apr_{uuid4().hex}"
            pending.append(request)
            payloads.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
            )
        assistant_msg: ToolChatMessage = {
            "role": "assistant",
            "content": None,  # 工具调用前言未经核验，不写入后续模型上下文。
            "tool_calls": payloads,
        }
        return {
            "messages": [*messages, assistant_msg],
            "pending_tool_calls": pending,
            **updates,
        }

    final_msg: ToolChatMessage = {"role": "assistant", "content": completion.text}
    return {
        "messages": [*messages, final_msg],
        "pending_tool_calls": [],
        "raw_answer": completion.text,
        **updates,
    }


def _studio_gate(call: dict[str, str]) -> dict[str, Any]:
    if not call.get("preview"):
        return {**call, "approved": False}
    payload = {"approval_id": call["approval_id"], "call_id": call["id"], "tool": studio_tools.NAME}
    approved = _parse_approved_decision(
        interrupt({**payload, "preview": json.loads(call["preview"])})
    )
    hooks = get_runtime(CheckpointHooks).context
    receipt = hooks.studio.receipt if approved and hooks and hooks.studio else None
    _emit_custom(
        {
            "type": "approval_resolved",
            **payload,
            "approved": approved,
            "receipt": receipt.model_dump() if receipt else None,
        }
    )
    return {**call, "approved": approved}


def _policy_gate_node(state: AgentState) -> AgentState:
    """节点 3：对需审批工具通过 LangGraph interrupt 暂停等待人工确认，只读工具直接放行。"""
    pending = state.get("pending_tool_calls", [])
    if len(pending) > MAX_BATCH:
        return {"approved_decisions": [{**call, "over_limit": True} for call in pending]}
    return {"approved_decisions": [_gate_call(state, call) for call in pending]}


def _gate_call(state: AgentState, call: dict[str, str]) -> dict[str, Any]:
    """先核对宿主派发目录，再决定是否可请求人工批准。"""
    name = call["name"]
    if name not in state.get("allowed_tools", ()):
        return _deny(call)
    if name == studio_tools.NAME:
        return _studio_gate(call)
    parsed_args = _safe_parse_json_object(call["arguments"])
    if name not in APPROVAL_REQUIRED_TOOLS:
        return {
            **call,
            "parsed_args": parsed_args,
            "approved": True,
            "approval_id": None,
            "reason": "",
        }
    reason = _approval_reason(name, parsed_args)
    details: dict[str, Any] = {}
    if name == "write_note":
        registry = EvidenceRegistry.from_dict(state.get("evidence_registry"))
        review = review_note(parsed_args.get("content"), registry)
        if review.error in {"citation_conflict", "content_too_large"}:
            return {**call, "parsed_args": parsed_args, "blocked": review.error}
        if lines := review.unverified_lines:
            details["unverified_lines"] = list(lines)
            reason += f"。引文支持情况未核，请复核第 {'、'.join(map(str, lines))} 行"
    payload = {"approval_id": call["approval_id"], "call_id": call["id"], "tool": name}
    approved = _parse_approved_decision(
        interrupt({**payload, "arguments": parsed_args, "reason": reason, **details})
    )
    _emit_custom({"type": "approval_resolved", **payload, "approved": approved})
    return {**call, "parsed_args": parsed_args, "approved": approved, "reason": reason}


def _deny(call: Mapping[str, Any]) -> dict[str, Any]:
    if call["name"] == studio_tools.NAME:
        return {**call, "failure": "studio_invalid"}
    return {**call, "blocked": "tool_not_allowed"}


async def _apply_studio(
    decision: Mapping[str, Any], step: int, ctx: ToolContext
) -> tuple[dict[str, Any], ToolChatMessage]:
    hooks = get_runtime(CheckpointHooks).context
    started = time.perf_counter()
    error = decision.get("failure")
    if not error and not await _allow_decision(decision):
        error = (
            "studio_conflict"
            if hooks and hooks.studio and hooks.studio.expired
            else "user_rejected"
        )
    if inbox := tracing.current_inbox():
        # 预演为本轮最后一步。在派发前收口，已收到的纠偏保留为未采用。
        await inbox.settle()
        if inbox.pending or inbox.stopping:
            error = "studio_revoked"
    if not error and hooks and hooks.studio:
        error = await hooks.studio.accept(decision["approval_id"], ctx.project_id)
    elif not error:
        error = "studio_conflict"
    if hooks and hooks.studio:
        await hooks.studio.close()
    receipt = hooks.studio.receipt if not error and hooks and hooks.studio else None
    summary = receipt.summary() if receipt else studio_tools.ERRORS[error or "studio_conflict"]
    event = {
        "name": studio_tools.NAME,
        "call_id": decision["id"],
        "ok": not error,
        "error": error,
        "summary": summary,
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "evidence_ids": [],
    }
    _emit_custom(
        {"type": "tool_result", **event, "receipt": receipt.model_dump() if receipt else None}
    )
    return (
        {
            **event,
            "step": step,
            "arguments": {},
            "approved": decision.get("approved") if not decision.get("failure") else None,
        },
        {
            "role": "tool",
            "tool_call_id": decision["id"],
            "name": studio_tools.NAME,
            "content": summary,
        },
    )


async def _allow_decision(decision: Mapping[str, Any]) -> bool:
    if not decision.get("approved"):
        return False
    if decision["name"] not in APPROVAL_REQUIRED_TOOLS and decision["name"] != studio_tools.NAME:
        return True
    inbox = tracing.current_inbox()
    if inbox and not await inbox.allow_action():
        return False
    if hooks := get_runtime(CheckpointHooks).context:
        await hooks.before_action()
    # 核验来源和写入保护标记也会让出执行权，必须在实际分发前再次检查。
    return not inbox or await inbox.allow_action()


async def _dispatch_before(
    deadline: float | None, name: str, args: str, ctx: ToolContext, registry: EvidenceRegistry
) -> ToolOutput:
    # 到期不再开始新动作。已经获批且开始的原子写不能从中间取消。
    if deadline is None or name in APPROVAL_REQUIRED_TOOLS:
        return await execute_tool(name, args, ctx, registry)
    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            return await execute_tool(name, args, ctx, registry)
    except TimeoutError:
        return ToolOutput(ok=False, content="本轮读取时间已用完。", error="timeout")


async def _execute_single_decision(
    decision: Mapping[str, Any],
    *,
    step_num: int,
    tool_ctx: ToolContext,
    registry: EvidenceRegistry,
    deadline: float | None = None,
) -> tuple[dict[str, Any], ToolChatMessage]:
    """执行单条经 policy_gate 裁决的工具调用，并返回 (trace 条目, tool 消息)。"""
    call_id = str(decision["id"])
    name = str(decision["name"])
    raw_args = str(decision["arguments"])
    parsed_args = dict(decision.get("parsed_args") or {})
    approval_id = decision.get("approval_id")
    if decision.get("over_limit"):
        notice = f"本批未执行。请每次只发起至多 {MAX_BATCH} 个工具调用。"
        return (
            {
                "step": step_num,
                "call_id": call_id,
                "name": name,
                "arguments": {},
                "ok": False,
                "summary": notice,
                "error": "batch_too_wide",
                "duration_ms": 0,
                "evidence_ids": [],
            },
            {"role": "tool", "name": name, "tool_call_id": call_id, "content": notice},
        )

    allowed = not decision.get("blocked") and await _allow_decision(decision)
    if deadline is not None and time.monotonic() >= deadline:
        decision = {**decision, "blocked": "timeout"}
    if error := decision.get("blocked"):
        error = str(error)
        notice = (
            "时间预算已用完，未执行。"
            if error == "timeout"
            else NOTE_WRITE_FAILURES.get(error, "本轮未授权该工具，未执行。请先向用户澄清。")
        )
        failure = {
            "call_id": call_id,
            "name": name,
            "ok": False,
            "summary": notice,
            "evidence_ids": [],
            "duration_ms": 0,
            "error": error,
        }
        _emit_custom({"type": "tool_result", **failure, "output": notice})
        return (
            {**failure, "step": step_num, "arguments": parsed_args},
            {"role": "tool", "tool_call_id": call_id, "name": name, "content": notice},
        )

    if not allowed:
        _emit_custom(
            {
                "type": "tool_result",
                "call_id": call_id,
                "name": name,
                "ok": False,
                "summary": "用户已拒绝执行",
                "output": "",
                "evidence_ids": [],
                "duration_ms": 0,
                "error": "user_rejected",
            }
        )
        trace = {
            "step": step_num,
            "call_id": call_id,
            "name": name,
            "arguments": parsed_args,
            "approval_id": approval_id,
            "approved": False,
            "ok": False,
            "summary": "用户已拒绝执行",
            "evidence_ids": [],
            "duration_ms": 0,
            "error": "user_rejected",
        }
        msg: ToolChatMessage = {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": USER_REJECTED_TOOL_MESSAGE,
        }
        return trace, msg

    _emit_custom(
        {
            "type": "tool_call",
            "call_id": call_id,
            "name": name,
            "arguments": parsed_args,
        }
    )
    started = time.perf_counter()
    out = await _dispatch_before(deadline, name, raw_args, tool_ctx, registry)
    duration_ms = int((time.perf_counter() - started) * 1000)
    summary = _summarize_tool_result(name, out)
    evidence_ids = list(out.evidence_ids)

    _emit_custom(
        {
            "type": "tool_result",
            "call_id": call_id,
            "name": name,
            "ok": out.ok,
            "summary": summary,
            "output": out.content[:TOOL_OUTPUT_PREVIEW_LIMIT],
            **(
                {"search_route": out.search_route}
                if name == "search_project" and out.ok and out.search_route
                else {}
            ),
            "locations": [
                {
                    "evidence_id": eid,
                    **{
                        key: locator.get(key)
                        for key in ("file_id", "parse_revision", "page", "line_start", "line_end")
                    },
                }
                for eid in evidence_ids
                if (entry := registry.get(eid)) and entry.source_locators
                for locator in entry.source_locators
            ],
            **({"file_count": out.file_count} if name == "list_files" and out.ok else {}),
            "evidence_ids": evidence_ids,
            "duration_ms": duration_ms,
            "error": out.error,
        }
    )
    trace = {
        "step": step_num,
        "call_id": call_id,
        "name": name,
        "arguments": parsed_args,
        "approval_id": approval_id,
        "approved": True,
        "ok": out.ok,
        "summary": summary,
        "evidence_ids": evidence_ids,
        "duration_ms": duration_ms,
        "error": out.error,
    }
    msg = {
        "role": "tool",
        "tool_call_id": call_id,
        "name": name,
        "content": out.content,
    }
    return trace, msg


def _tool_usage(state: AgentState, tool_trace: list[dict[str, Any]], started: float) -> AgentState:
    extra: AgentState = {}
    if meter := state.get("turn_budget"):
        dispatched = sum(
            call.get("approved") is True for call in tool_trace[len(state.get("tool_trace", [])) :]
        )
        extra["turn_budget"] = {
            **meter,
            "tools": meter["tools"] + dispatched,
            "elapsed_ms": meter["elapsed_ms"] + round((time.monotonic() - started) * 1000),
        }
    return extra


def _scoped_tools(state: AgentState, ctx: ToolContext) -> ToolContext:
    if state.get("scope") == "file":
        return replace(ctx, only_file_id=state.get("file_id"))
    if (limit := state.get("project_search_limit")) and _is_long_project(state):
        return replace(ctx, project_search_limit=limit)
    return ctx


async def _run_tools_node(state: AgentState, *, tool_ctx: ToolContext) -> AgentState:
    """节点 4：执行已放行的工具调用、记录轨迹并同步更新 EvidenceRegistry。"""
    tool_ctx = _scoped_tools(state, tool_ctx)
    registry = EvidenceRegistry.from_dict(state.get("evidence_registry"))
    messages = list(state.get("messages", []))
    tool_trace = list(state.get("tool_trace", []))
    step_num = int(state.get("step_count", 0)) + 1

    started = time.monotonic()
    meter = state.get("turn_budget")
    deadline = started + meter["limits"]["seconds"] - meter["elapsed_ms"] / 1000 if meter else None
    for candidate in state.get("approved_decisions", []):
        decision = (
            candidate if candidate["name"] in state.get("allowed_tools", ()) else _deny(candidate)
        )
        async with tracing.span("tool", str(decision["name"])) as step:
            trace, tool_msg = (
                await _apply_studio(decision, step_num, tool_ctx)
                if decision["name"] == studio_tools.NAME
                else await _execute_single_decision(
                    decision,
                    step_num=step_num,
                    tool_ctx=tool_ctx,
                    registry=registry,
                    deadline=deadline,
                )
            )
            if decision.get("over_limit"):
                step.status, step.reason = "skipped", "over_limit"
            elif decision.get("blocked") or trace.get("error") == "citation_conflict":
                step.status, step.reason = "skipped", "invalid_input"
            elif trace.get("error") == "studio_revoked":
                step.status, step.reason = "interrupted", "cancelled"
            elif trace.get("error") == "studio_conflict":
                step.status, step.reason = "failed", "invalid_input"
            elif trace.get("approved") is False:
                step.status, step.reason = "rejected", "user_rejected"
            elif not trace["ok"]:
                reason = trace.get("error")
                step.status = "failed"
                step.reason = (
                    reason
                    if trace["name"] == "run_python" and reason in _COMPUTE_FAILURES
                    else "tool_error"
                )
        tool_trace.append(trace)
        messages.append(tool_msg)

    return {
        **_tool_usage(state, tool_trace, started),
        "evidence_registry": registry.to_dict(),
        "messages": messages,
        "tool_trace": tool_trace,
        "pending_tool_calls": [],
        "approved_decisions": [],
        "step_count": step_num,
    }


def _search_queries(messages: Sequence[ToolChatMessage]) -> dict[str, str]:
    """新旧断点共用消息中的请求，tool_trace 无须再保存一份原始参数。"""
    return {
        call["id"]: str(_safe_parse_json_object(call["function"]["arguments"]).get("query", ""))
        for message in messages
        for call in message.get("tool_calls") or []
        if call["function"]["name"] == "search_project"
    }


def _observe_node(state: AgentState, *, compress_chars: int) -> AgentState:
    """节点 5：按阈值压缩早期超长工具输出并检查 max_steps 护栏，严禁改动 evidence_registry。"""
    if _after_observation(state) == "finalize":
        # Studio 已有明确结果，不再请求模型，避免事后因输入预算丢失审批回执。
        return {"compressed_count": state.get("compressed_count", 0)}
    window = _project(state, state.get("messages", []), compress_chars)
    compressed_count = int(state.get("compressed_count", 0)) + int(window.changed)
    step_count = int(state.get("step_count", 0))
    max_steps = int(state.get("max_steps") or DEFAULT_MAX_STEPS)
    stamp = read_signature(state.get("messages", []))
    repeats = (
        state.get("identical_batches", 0) + 1
        if stamp and stamp == state.get("read_signature")
        else int(bool(stamp))
    )
    force_final = (
        bool(state.get("force_final", False))
        or (step_count >= max_steps)
        or (
            _is_long_project(state)
            and context_window.message_chars(window.messages)
            >= PROJECT_VIEW_CHARS - PROJECT_TOOL_RESERVE_CHARS
        )
        or repeats >= MAX_IDENTICAL_BATCHES
    )

    return {
        "window": window.state,
        "compressed_count": compressed_count,
        "force_final": force_final,
        "read_signature": stamp,
        "identical_batches": repeats,
    }


def _finalize_node(state: AgentState, step: tracing.Step | None = None) -> AgentState:
    """节点 6：确定性 Citation Verifier，校验防伪引用并展开精确行级 MessageRef。"""
    if state.get("route_reason") == "studio_ambiguous":
        return {
            "final_answer": "无法确定要保留哪一处。请选中要修改的标记，或告诉我它在第几页的什么位置。",
            "final_refs": [],
            "forged_citations": [],
        }
    trace = state.get("tool_trace", [])
    if trace and trace[-1].get("name") == studio_tools.NAME and trace[-1].get("summary"):
        return {"final_answer": trace[-1]["summary"], "final_refs": [], "forged_citations": []}
    registry = EvidenceRegistry.from_dict(state.get("evidence_registry"))
    final_answer, final_refs, forged = _verify_final_answer(
        state.get("raw_answer", ""),
        registry,
        state.get("tool_trace", []),
        notes=state.get("team_notes", "[]") if state.get("team_report") else None,
        explain_marks=state.get("explain_marks", False)
        or bool(state.get("tool_trace") and asks_about_marks(state.get("question", ""))),
        step=step,
    )
    report = state.get("team_report")
    extra: AgentState = {}
    if report and report.get("fallback"):
        report = report.copy()
        report["conflicts"] = team.parent_conflicts(registry, trace)
        extra["team_report"] = report
    return {
        **extra,
        "final_answer": team.notice(report, state.get("turn_budget"), final_answer),
        "final_refs": final_refs,
        "forged_citations": forged,
    }


def _route_after_think(state: AgentState) -> Literal["policy_gate", "finalize"]:
    """条件路由：存在待执行工具调用进入 policy_gate，否则进入 finalize。"""
    return "policy_gate" if state.get("pending_tool_calls") else "finalize"


def _route_after_prepare(state: AgentState) -> Literal["think", "collaborate"]:
    """只派发显式请求且尚未完整执行的核对。"""
    return "collaborate" if state.get("team") and not state.get("team_report") else "think"


async def _collaborate_node(
    state: AgentState, *, tool_ctx: ToolContext, settings: ModelSettings, caller: ModelCaller
) -> AgentState:
    context = tool_ctx
    if state.get("scope") == "file":
        context = replace(tool_ctx, only_file_id=state.get("file_id"))
    registry = EvidenceRegistry.from_dict(state.get("evidence_registry"))
    messages = state.get("messages", [])
    question = (messages[-1].get("content") if messages else None) or state.get("question", "")
    task = team.Assignment(question, context, settings, caller)
    extra: AgentState = {}
    if meter := state.get("turn_budget"):
        result, extra["turn_budget"] = await team.delegate(
            task,
            registry,
            meter,
            state.get("question", ""),
            team_budget.size(
                messages,
                routing.plan(
                    state.get("question", ""), snapshot=context.reading, studio=False
                ).definitions,
            ),
        )
    else:
        result = await team.investigate(task, registry)
    return {
        **extra,
        "team_report": result.report,
        "team_notes": result.notes,
        "evidence_registry": registry.to_dict(),
        "usage": _merge_usage(state.get("usage"), result.usage),
    }


def _after_observation(state: AgentState) -> Literal["think", "finalize"]:
    trace = state.get("tool_trace", [])
    return "finalize" if trace and trace[-1].get("name") == studio_tools.NAME else "think"


async def _stage_studio(response: AgentState, tool_ctx: ToolContext, question: str) -> None:
    """预演只能在 interrupt 前的独立节点执行，恢复审批时绝不重新生成。"""
    pending = response.get("pending_tool_calls", [])
    if change := next((item for item in pending if item["name"] == studio_tools.NAME), None):
        _emit_custom(
            {
                "type": "tool_call",
                "name": studio_tools.NAME,
                "call_id": change["id"],
                "arguments": {},
            }
        )
        hooks = get_runtime(CheckpointHooks).context
        if (
            studio_tools.NAME not in response.get("allowed_tools", ())
            or len(pending) != 1
            or not hooks
            or not hooks.studio
        ):
            change["failure"] = "studio_invalid"
            response["pending_tool_calls"] = [change]
            # 仅此提议会返回拒绝结果。其余混发请求未执行，不进入可恢复的配对记录。
            if not (messages := response.get("messages")):
                raise ApiError(ErrorCode.CONTEXT_LOST)
            assistant = messages[-1]
            assistant["tool_calls"] = [
                call for call in assistant.get("tool_calls", []) if call["id"] == change["id"]
            ]
        else:
            async with tracing.span("prepare", "studio_preview") as step:
                inbox = tracing.current_inbox()
                if not inbox or await inbox.allow_action():
                    await hooks.studio.prepare(
                        tool_ctx.project_id, tool_ctx.reading, question, change
                    )
                if inbox and not await inbox.allow_action():
                    change.pop("preview", None)
                    change["failure"] = "studio_revoked"
                if change.get("failure"):
                    step.status, step.reason = "failed", "invalid_input"


async def _research_step(
    state: AgentState, tool_ctx: ToolContext, settings: ModelSettings, caller: ModelCaller
) -> AgentState:
    response = await _think_node(state, settings=settings, caller=caller, context=tool_ctx)
    inbox = tracing.current_inbox()
    question = inbox.applied[-1] if inbox and inbox.applied else state.get("question", "")
    await _stage_studio(response, tool_ctx, question)
    return response


def build_research_graph(
    *,
    tool_ctx: ToolContext,
    settings: ModelSettings,
    checkpointer: Checkpointer = None,
    model_caller: ModelCaller | None = None,
    compress_chars: int | None = None,
) -> ResearchGraph:
    """编译研究状态图。协作节点有独立的只读分发器，不能再进入父图。"""
    caller: ModelCaller = model_caller or complete_with_tools
    effective_checkpointer: Checkpointer = MemorySaver() if checkpointer is None else checkpointer

    async def collaborate(state: AgentState) -> AgentState:
        return await _collaborate_node(state, tool_ctx=tool_ctx, settings=settings, caller=caller)

    async def think(state: AgentState) -> AgentState:
        # 追加指令可能在实际派发时才触发硬上限，先核验所有已获取来源。
        if state.get("step_count") and (
            registry := EvidenceRegistry.from_dict(state.get("evidence_registry"))
        ):
            await context_window.check_sources(tool_ctx, registry)
        return await _research_step(state, tool_ctx, settings, caller)

    async def run_tools(state: AgentState) -> AgentState:
        return await _run_tools_node(state, tool_ctx=tool_ctx)

    async def observe(state: AgentState) -> AgentState:
        limit = (
            compress_chars
            if compress_chars is not None
            else state.get("tool_context_compress_chars", TOOL_CONTEXT_COMPRESS_CHARS)
        )
        async with tracing.span("compression") as step:
            observed = await asyncio.to_thread(_observe_node, state, compress_chars=limit)
            if observed.get("compressed_count") == state.get("compressed_count", 0):
                step.status, step.reason = "skipped", "no_change"
            return observed

    async def finalize(state: AgentState) -> AgentState:
        async with tracing.span("verification") as step:
            result = await asyncio.to_thread(_finalize_node, state, step)
            # 主助手等待终答期间文献也可能换版，发布冲突编号前再核对一次。
            if (report := result.get("team_report")) and report.get("conflicts"):
                await context_window.check_sources(
                    tool_ctx, EvidenceRegistry.from_dict(state.get("evidence_registry"))
                )
            return result

    builder = (
        StateGraph(AgentState, context_schema=CheckpointHooks)
        .add_node("prepare_context", _prepare_context_node)
        .add_node("collaborate", collaborate)
        .add_node("think", think)
        .add_node("policy_gate", _policy_gate_node)
        .add_node("run_tools", run_tools)
        .add_node("observe", observe)
        .add_node("finalize", finalize)
    )

    builder.add_edge(START, "prepare_context")
    builder.add_conditional_edges("prepare_context", _route_after_prepare)
    builder.add_edge("collaborate", "think")
    builder.add_conditional_edges(
        "think",
        _route_after_think,
        {"policy_gate": "policy_gate", "finalize": "finalize"},
    )
    builder.add_edge("policy_gate", "run_tools")
    builder.add_edge("run_tools", "observe")
    builder.add_conditional_edges(
        "observe", _after_observation, {"think": "think", "finalize": "finalize"}
    )
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=effective_checkpointer)


def _interrupt_events(raw_interrupts: object) -> list[dict[str, Any]]:
    """把 LangGraph __interrupt__ 负载规范化为对外 approval_required 事件列表。"""
    items: Sequence[object] = (
        cast(Sequence[object], raw_interrupts)
        if isinstance(raw_interrupts, (list, tuple))
        else (raw_interrupts,)
    )
    events: list[dict[str, Any]] = []
    for item in items:
        payload = getattr(item, "value", item)
        if isinstance(payload, Mapping):
            events.append({"type": "approval_required", **dict(cast(Mapping[str, Any], payload))})
        else:
            events.append({"type": "approval_required", "value": payload})
    return events


def _stream_input(
    initial: Mapping[str, Any] | None,
    decision: bool | Mapping[str, Any] | None,
) -> Command[Any] | dict[str, Any]:
    if decision is not None:
        return Command(resume=decision)
    if initial is not None:
        return dict(initial)
    raise ValueError("initial_input 与 resume_decision 至少提供一个。")


@dataclass(slots=True)
class _ToolEvents:
    """批中结果在下一项开始时送出，最后一项等整批写入断点后才送出。"""

    pending: dict[str, Any] | None = None

    def release(self, event: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """只缓冲一个结果，保持事件的先后顺序。"""
        ready = [self.pending] if self.pending else []
        self.pending = None
        if event and event.get("type") == "tool_result":
            self.pending = event
        elif event:
            ready.append(event)
        return ready


async def stream_agent_run(
    graph: ResearchGraph,
    *,
    thread_id: str,
    initial_input: Mapping[str, Any] | None = None,
    resume_decision: bool | Mapping[str, Any] | None = None,
    checkpoints: CheckpointHooks | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """流式运行或恢复研究 Agent 状态图，统一产出 custom、approval_required 与 final 事件。"""
    payload = _stream_input(initial_input, resume_decision)

    config = {"configurable": {"thread_id": thread_id}}
    save_next = False
    results = _ToolEvents()
    async for chunk in graph.astream(
        payload,
        config=cast(Any, config),
        context=checkpoints,
        stream_mode=["custom", "updates", "values"],
    ):
        if not isinstance(chunk, tuple) or len(chunk) != _STREAM_CHUNK_TUPLE_LEN:
            continue
        mode, data = chunk
        ready: list[dict[str, Any]] = []
        if (
            mode == "updates"
            and isinstance(data, Mapping)
            and ("observe" in data or "collaborate" in data)
        ):
            save_next = True
        elif mode == "values" and save_next and checkpoints and isinstance(data, Mapping):
            save_next = False
            await checkpoints.save_step(cast(Mapping[str, Any], data))
            ready = results.release()
        elif mode == "custom" and isinstance(data, Mapping):
            custom = dict(cast(Mapping[str, Any], data))
            ready = results.release(custom) if checkpoints else [custom]
        elif mode == "updates" and isinstance(data, Mapping) and "__interrupt__" in data:
            for event in _interrupt_events(data["__interrupt__"]):
                yield event
            return
        for event in ready:
            yield event

    snapshot = await graph.aget_state(cast(Any, config))
    values = cast(Mapping[str, Any], snapshot.values)
    yield {
        "type": "final",
        **({"turn_budget": values["turn_budget"]} if values.get("turn_budget") else {}),
        **({"team_report": values["team_report"]} if values.get("team_report") else {}),
        "answer": str(values.get("final_answer", "")),
        "refs": list(values.get("final_refs", [])),
        "forged_citations": list(values.get("forged_citations", [])),
        "tool_trace": list(values.get("tool_trace", [])),
        "steps": int(values.get("step_count", 0)),
        "usage": None
        if values.get("turn_budget", {}).get("tokens", 0) is None
        else dict(values.get("usage", _empty_usage())),
        "compressed_count": int(values.get("compressed_count", 0)),
    }
