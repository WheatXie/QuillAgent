"""业务流唯一公开投影。先去掉私有增量，再交给观测队列；宿主 trace 另行产生。"""

import re
from collections.abc import AsyncGenerator
from contextlib import aclosing

from pydantic import TypeAdapter, ValidationError

from quill_agent import schemas
from quill_agent.agent import studio_preview, studio_tools
from quill_agent.agent.graph import VISION_REPLY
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
    "semantic_unavailable": "语义检索暂不可用，可改用关键词检索",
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
    remaining = set(ids)
    for item in raw:
        if not isinstance(item, dict):
            continue
        evidence_id = item.get("evidence_id")
        if not isinstance(evidence_id, str) or evidence_id not in remaining:
            continue
        file_id = item.get("file_id")
        if not isinstance(file_id, str) or not re.fullmatch(r"[a-f0-9]{12}", file_id):
            continue
        remaining.remove(evidence_id)
        location: Event = {"evidence_id": evidence_id, "file_id": file_id}
        for field in ("parse_revision", "page", "line_start", "line_end"):
            if type(value := item.get(field)) is int and value >= 0:
                location[field] = value
        locations.append(location)
    return locations


_SEARCH_ROUTES = frozenset(
    {
        "关键词检索",
        "语义检索",
        "混合检索",
        "公式直达",
        "原文块关键词",
        "公式直达+混合检索",
        "公式直达+关键词检索",
        "公式直达+原文块关键词",
    }
)


def _tool_action(event: Event, name: str) -> str:
    route = event.get("search_route")
    if (
        event["type"] == "tool_result"
        and event.get("ok") is True
        and name == "search_project"
        and type(route) is str
        and route in _SEARCH_ROUTES
    ):
        return route
    return _ACTIONS.get(name, "核验工具请求")


def _tool(event: Event, call_id: str) -> Event:
    name = str(event.get("name"))
    if name not in _ACTIONS:
        name = "unknown"
    base = {"type": event["type"], "call_id": call_id, "name": name}
    action = _tool_action(event, name)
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


_MAX_PAGE = 100_000
_ACTIVITY_FAILURES = {
    "tool_not_allowed": "本轮未授权此工具，未执行",
    "forbidden_file": "文件不在本轮可读范围内",
    "invalid_arguments": "工具参数不符合要求",
    "invalid_cursor": "阅读位置已失效，请重新定位",
    "stale_revision": "文件版本已变化，请重新读取",
    "not_parsed": "文件尚未解析完成",
    "corrupted_blocks": "解析结果无法读取，请重新解析",
    "timeout": "工具请求已超时",
}


def _activity_result(event: Event, projected: Event) -> None:
    if projected["name"] == studio_tools.NAME and projected["ok"] is True:
        receipt = _receipt(event)
        if not receipt or len(set(receipt.accepted_steps)) != len(receipt.accepted_steps):
            projected.update(
                ok=False, error="tool_error", summary="无法确认预演的采纳结果，请核对工作副本"
            )
    elif projected["ok"] is False and (code := str(event.get("error"))) in _ACTIVITY_FAILURES:
        projected.update(error=code, summary=_ACTIVITY_FAILURES[code])


def _pages(arguments: object) -> dict[str, int]:
    if not isinstance(arguments, dict):
        return {}
    pages: dict[str, int] = {}
    for field in ("page_start", "page_end"):
        if field in arguments:
            value = arguments[field]
            if type(value) is not int or not 1 <= value <= _MAX_PAGE:
                return {}
            pages[field] = value
    return pages if pages.get("page_start", 1) <= pages.get("page_end", _MAX_PAGE) else {}


def _finding(event: Event, projected: Event) -> str | None:
    if projected["name"] == "list_files":
        count = event.get("file_count")
        if type(count) is int and count >= 0:
            return f"这次列出了 {count} 篇文献" if count else "本次范围内没有文献"
    if projected["name"] == "search_project":
        ids = projected["evidence_ids"]
        if isinstance(ids, list) and ids == event.get("evidence_ids"):
            return f"这次检索返回 {len(ids)} 条候选" if ids else "这次检索没有返回候选段落"
    return None


class _Activity:
    """只衔接相邻的已核验结果与实际开始的下一项。"""

    current: tuple[object, object] | None = None
    finding: tuple[object, str] | None = None

    crop_seen: bool = False

    def accept_crop(self, event: Event) -> bool:
        if self.crop_seen or event.get("proof") is not VISION_REPLY:
            return False
        self.crop_seen = True
        return True

    def observe(self, event: Event, projected: Event) -> Event | None:
        previous, self.finding = self.finding, None
        key = projected.get("name"), projected.get("call_id")
        active, self.current = self.current, None
        if projected["type"] == "tool_result":
            _activity_result(event, projected)
            if active == key and projected["ok"] is True and (fact := _finding(event, projected)):
                self.finding = key[0], fact
        if projected["type"] != "tool_call":
            return None
        self.current = key
        if key[0] == "read_file":
            projected.update(_pages(event.get("arguments")))
        action = {"search_project": "检索相关段落", "read_file": "核对原文"}.get(str(key[0]))
        if previous and action and previous[0] != key[0]:
            return {
                "type": "progress",
                "call_id": projected["call_id"],
                "message": f"{previous[1]}，接下来{action}。",
            }
        return None


def _terminal(event: Event, activity: bool) -> list[Event]:
    if event["type"] == "error":
        message = str(event.get("message"))
        if message not in _ERRORS:
            message = "回答未完成，请检查模型设置与网络连接后重试"
        return [{"type": "error", "message": message}]
    turn = _TURN.validate_python(event, strict=True)
    done: Event = {"type": "done", **turn}
    # 研究图仅提交一次整段终答，活动流以已提交回执为准。
    if activity:
        return [{"type": "text", "delta": turn["assistant"]["content"]}, done]
    return [done]


async def public_events(
    source: AsyncGenerator[Event], *, activity: bool = False
) -> AsyncGenerator[Event]:
    """连接内重编上游 call_id。审批关联号由宿主生成，必须原样返回。"""
    ids: dict[str, str] = {}
    timeline = _Activity() if activity else None
    async with aclosing(source):
        async for event in source:
            kind = event.get("type")
            if kind == "vision_reply" and timeline and timeline.accept_crop(event):
                yield {"type": "crop_response"}
            elif not activity and kind == "text" and isinstance(event.get("delta"), str):
                yield {"type": "text", "delta": event["delta"]}
            elif kind in ("done", "error"):
                for frame in _terminal(event, activity):
                    yield frame
            elif kind in ("tool_call", "tool_result", "approval_required", "approval_resolved"):
                call_id = ids.setdefault(str(event.get("call_id")), f"call_{len(ids) + 1}")
                projected = (
                    _tool(event, call_id)
                    if kind in ("tool_call", "tool_result")
                    else _approval(event, call_id)
                )
                if timeline and (progress := timeline.observe(event, projected)):
                    yield progress
                yield projected
                if projected["type"] == "error":
                    return
