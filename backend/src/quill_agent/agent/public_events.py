"""业务流唯一公开投影。先去掉私有增量，再交给观测队列；宿主 trace 另行产生。"""

import re
from collections.abc import AsyncGenerator
from contextlib import aclosing

from pydantic import TypeAdapter, ValidationError

from quill_agent import schemas
from quill_agent.agent import studio_preview, studio_tools
from quill_agent.agent.tools import NOTE_WRITE_FAILURES
from quill_agent.errors import MESSAGES

type Event = dict[str, object]

_TURN = TypeAdapter(schemas.TurnOut)
_ACTIONS = {
    studio_tools.NAME: "预演活动 PDF 的改动",
    "read_annotations": "读取活动文件的标记",
    "list_files": "列出项目文献，确认可用来源",
    "search_project": "检索文献，定位候选证据",
    "read_file": "阅读文献片段，核对原文",
    "run_python": "在隔离沙箱运行 Python，核对计算结果",
    "write_note": "在项目 notes 目录新建笔记，保存研究结果",
}
_FAILURES = {
    **studio_tools.ERRORS,
    "no_annotations": "暂无标记，请先圈选需要讨论的位置",
    "studio_conflict": "原件或标记已变化，请重新载入",
    **NOTE_WRITE_FAILURES,
    "invalid_path": "请使用不含路径的笔记文件名",
    "user_rejected": "用户已拒绝，未执行",
    "timeout": "计算超时，请缩小计算范围",
    "sandbox_busy": "沙箱忙，请稍后重试",
    "sandbox_unavailable": "离线沙箱不可用，请检查容器与本地镜像",
    "execution_failed": "计算失败，请检查代码与数据",
    "invalid_input": "请检查工具输入",
    "tool_error": "执行失败，请检查输入后重试",
}
_PREVIEWS = {"run_python": ("code", "data_json"), "write_note": ("filename", "content")}
_ERRORS = {
    *MESSAGES.values(),
    "研究助手未返回最终结果",
    "模型没有返回内容",
    "连接失败",
    "请求超时",
}
_UNSAFE = "无法安全展示完整审批内容，未执行。请移除凭据或检查输入后重试。"


def _receipt(event: Event) -> studio_preview.Receipt | None:
    try:
        receipt = studio_preview.Receipt.model_validate(event.get("receipt"), strict=True)
    except ValidationError:
        return None
    if not set(receipt.accepted_steps).issubset(range(receipt.total)):
        return None
    return receipt


def _approval(event: Event, call_id: str) -> Event:
    tool, approval = event.get("tool"), event.get("approval_id")
    if (
        not isinstance(tool, str)
        or (tool not in _PREVIEWS and tool != studio_tools.NAME)
        or not isinstance(approval, str)
        or not re.fullmatch(r"apr_[a-f0-9]{32}", approval)
    ):
        return {"type": "error", "message": _UNSAFE}
    base = {"type": event["type"], "tool": tool, "approval_id": approval, "call_id": call_id}
    if event["type"] == "approval_resolved":
        approved = event.get("approved") is True
        if approved and tool == studio_tools.NAME and (receipt := _receipt(event)):
            base["accepted_steps"] = receipt.accepted_steps
        return {**base, "approved": approved}
    if tool == studio_tools.NAME:
        try:
            preview = studio_preview.Preview.model_validate(event.get("preview"))
        except ValidationError:
            return {"type": "error", "message": _UNSAFE}
        return {
            **base,
            "arguments": {},
            "reason": f"请核对 {len(preview.steps)} 项改动，采纳后保存到工作副本",
            "preview": preview.model_dump(mode="json"),
        }
    return _legacy_preview(event, base, tool)


def _legacy_preview(event: Event, base: Event, tool: str) -> Event:
    arguments = event.get("arguments")
    raw = arguments if isinstance(arguments, dict) else {}
    preview = {key: raw[key] for key in _PREVIEWS[tool] if key in raw and raw[key] is not None}
    required = ("code",) if tool == "run_python" else ("filename", "content")
    if not all(key in preview for key in required) or any(
        not isinstance(v, str) or schemas.contains_credential(v) for v in preview.values()
    ):
        return {"type": "error", "message": _UNSAFE}
    if tool == "run_python":
        return {
            **base,
            "arguments": preview,
            "reason": "在隔离沙箱中运行 Python 代码，请核对代码和输入数据",
        }
    return _note_preview(
        {**base, "arguments": preview}, preview["filename"], event.get("unverified_lines")
    )


def _note_preview(base: Event, filename: str, lines: object) -> Event:
    target = filename.strip()
    if not target.lower().endswith(".md"):
        target += ".md"
    reason = f"在项目中新建 notes/{target}，同名文件将保留原样"
    if isinstance(lines, list) and lines and all(type(i) is int and i > 0 for i in lines):
        reason += f"。引文支持情况未核，请复核第 {'、'.join(map(str, lines))} 行"
        return {**base, "reason": reason, "unverified_lines": lines}
    return {**base, "reason": reason}


def _locations(raw: object, ids: list[str]) -> list[Event]:
    """每个短编号只带首个物理落点。原文、文件名与分节标题不参与投影。"""
    if not isinstance(raw, list):
        return []
    locations: list[Event] = []
    for item in raw:
        if not isinstance(item, dict) or item.get("evidence_id") not in ids:
            continue
        file_id = item.get("file_id")
        if not isinstance(file_id, str) or not re.fullmatch(r"[a-f0-9]{12}", file_id):
            continue
        location: Event = {"evidence_id": item["evidence_id"], "file_id": file_id}
        for field in ("parse_revision", "page", "line_start", "line_end"):
            if type(value := item.get(field)) is int and value >= 0:
                location[field] = value
        locations.append(location)
    return locations


def _tool(event: Event, call_id: str) -> Event:
    name = str(event.get("name"))
    if name not in _ACTIONS:
        name = "unknown"
    base = {"type": event["type"], "call_id": call_id, "name": name}
    action = _ACTIONS.get(name, "核验工具请求")
    if event["type"] == "tool_call":
        return {**base, "arguments": {}, "summary": f"进行中：{action}"}
    ok = event.get("ok") is True and name in _ACTIONS
    raw = event.get("evidence_ids")
    ids = (
        schemas.evidence_labels(raw)
        if isinstance(raw, list) and ok and name in {"search_project", "read_file"}
        else []
    )
    summary = f"已完成：{action}"
    error = None
    if not ok:
        code = str(event.get("error"))
        error = code if code in _FAILURES else "tool_error"
        summary = f"{action}。{_FAILURES[error]}"
    elif name == studio_tools.NAME:
        receipt = _receipt(event)
        summary = receipt.summary() if receipt else "已采纳预演，原 PDF 保持不变"
    elif name in {"search_project", "read_file"}:
        summary += f"，共 {len(ids)} 条" + ("（" + "、".join(ids[:4]) + "）" if ids else "")
    elif name == "list_files" and type(count := event.get("file_count")) is int and count >= 0:
        summary += f"，共 {count} 篇"
    duration = event.get("duration_ms")
    return {
        **base,
        "ok": ok,
        "summary": summary,
        "error": error,
        "evidence_ids": ids,
        "locations": _locations(event.get("locations"), ids),
        **({"duration_ms": duration} if type(duration) is int and duration >= 0 else {}),
    }


async def public_events(source: AsyncGenerator[Event]) -> AsyncGenerator[Event]:
    """连接内重编上游 call_id。审批关联号由宿主生成，必须原样返回。"""
    ids: dict[str, str] = {}
    async with aclosing(source):
        async for event in source:
            kind = event.get("type")
            if kind == "text" and isinstance(event.get("delta"), str):
                yield {"type": "text", "delta": event["delta"]}
            elif kind == "done":
                yield {"type": "done", **_TURN.validate_python(event, strict=True)}
            elif kind == "error":
                message = str(event.get("message"))
                yield {
                    "type": "error",
                    "message": message
                    if message in _ERRORS
                    else "回答未完成，请检查模型设置与网络连接后重试",
                }
            elif kind in ("tool_call", "tool_result", "approval_required", "approval_resolved"):
                call_id = ids.setdefault(str(event.get("call_id")), f"call_{len(ids) + 1}")
                projected = (
                    _tool(event, call_id)
                    if kind in ("tool_call", "tool_result")
                    else _approval(event, call_id)
                )
                yield projected
                if projected["type"] == "error":
                    return
