"""只从本轮用户指令和宿主快照选择工具，不读取消息历史、Skill 或模型输出。"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from quill_agent import skills
from quill_agent.agent import reading, studio_tools
from quill_agent.agent.tools import READ_ONLY_TOOLS, TOOL_DEFINITIONS
from quill_agent.model_providers.client import ToolDefinition

_READ = re.compile(
    r"比较|对比|总结|检索|查找|解释|阅读|列出|分析|概括|核对|只读|compare|summari[sz]e", re.I
)
_ONLY_READ = re.compile(
    r"只读|(?:只|仅)(?:做)?(?:对比|比较|回答|解释|检索|分析|阅读)|撤销|撤回|read[- ]only", re.I
)
_DENY = re.compile(
    r"不(?:要|必|许|能|用|再|写|存|保存|落盘|执行|运行|计算|得|做|允许)|"
    r"别(?:再|写|存|保存|落盘|执行|运行|计算|做)|禁止|取消|无需|"
    r"如何|怎么|是否|为什么|(?:在|到|去)哪|(?:步骤|流程|方法|用法)是|假如|如果|举例|提及|提到|意思|写着|"
    r"(?:批注|标注|原文|文献|文章|论文|材料|选区|工具)(?:里|中|上)?(?:说|要求|建议|叫|让|指示)|"
    r"\b(?:no|not|never|without|don't|how to|explain|if)\b",
    re.I,
)
# 动词须连接明确的笔记对象或单个 Markdown 文件名；不猜测其他文件类型。
_NOTE = re.compile(
    r"(?:(?:撰写|起草|草拟|拟写|拟定|生成|新建|创建|写|保存|存|记录|记|做|(?<![模虚])拟)"
    r"(?:下|为|入|到|成)?|(?:整理|汇总|归纳|编排)(?:成|为))"
    r"(?:一?[份个篇条则段])?(?:[\u4e00-\u9fff]{1,12}的)?(?:研究|项目|阅读|文献|学习|实验|会议)?笔记|"
    r"(?:另存|保存|存|写)(?:为|成|入|到|至)\s*[\w-]+(?:\.[\w-]+)*\.md(?=$|[\s，。；！？,;!?]|[.](?:\s|$))|"
    r"笔记(?:保存|写入|落盘)|\b(?:save|write|create|draft) (?:a |the )?(?:research )?notes?\b",
    re.I,
)
_NOTE_VETO = re.compile(
    r"(?:不要|无需|不用|不必|禁止|取消|别|不需要|不)(?:再|真的|实际|直接|自动|进行)?"
    r"(?:写|存|保存|落盘|创建|新建|生成|导出|调用)|"
    r"(?:只|仅)(?:需|要|需要|限于)?(?:在|给出|给我|回复|输出|展示|显示)?"
    r"(?:当前|本次)?(?:对话|聊天|会话|这里|此处|文本|文字|正文|草稿|展示|显示|预览)|"
    r"笔记(?:的|这[一项个种]{0,2})(?:几种|操作)?(?:方法|步骤|教程|流程|功能|技巧|好处|问题|原因|说明)|"
    r"(?:刚刚|刚才|已经?|之前|曾经|正在)(?:保存|写入|写|创建)笔记|笔记了|"
    r"(?:关于|讨论|介绍|了解|解释|摘录).{0,8}(?:写笔记|另存为)|"
    r"(?:存|写|放)(?:笔记)?(?:入|到|至|为)\s*[^，。；！？,;!?\s]*[/\\]|"
    r"(?:/|\\|\.\.)[^\s，。；！？,;!?]{0,255}\.md\b|"
    r"\b(?:chat only|do not save|don't save|without saving)\b",
    re.I,
)
_COMPUTE = re.compile(
    r"算一下|算一算|复算|重算|(?:帮我|请|并|再|来|^|然后|并且)(?:用\s*python\s*)?计算(?!机|法|量|成本|复杂度)|"
    r"(?:运行|执行)\s*python(?![a-z])|\b(?:calculate|recompute|run python)\b",
    re.I,
)
_QUOTED = re.compile(
    r"""“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|《[^》]*》|"[^"]*"|(?<![a-zA-Z])'[^']*'|`[^`]*`"""
)


@dataclass(frozen=True, slots=True)
class Plan:
    """只记录固定原因码和公开工具，避免把原始判断材料带入诊断。"""

    definitions: tuple[ToolDefinition, ...]
    reason: str
    candidate_count: int

    @property
    def names(self) -> tuple[str, ...]:
        """给审批和分发复核的实际目录。"""
        return tuple(item["function"]["name"] for item in self.definitions)


def catalog(definitions: Sequence[ToolDefinition]) -> str:
    """对照和产品共用的目录渲染。展示定义不等于授权调用。"""
    names = "、".join(item["function"]["name"] for item in definitions)
    return f"\n本次可用工具：{names}。" if names else ""


def _requested(action: re.Pattern[str], text: str) -> bool:
    """明确要求才开放；同一要求被否定时不以早先的命中覆盖它。"""
    requested = False
    for clause in re.split(r"[，。；！？,;!?\n]", text):
        if action.search(clause.strip()):
            if _DENY.search(clause):
                return False
            requested = True
    return requested


def _select(text: str, snapshot: reading.Snapshot | None, studio: bool) -> Plan:
    text = _QUOTED.sub(" ", skills.without_commands(text)).strip()
    denied = bool(_ONLY_READ.search(text))
    allowed = set(READ_ONLY_TOOLS)
    if not denied:
        if _requested(_NOTE, text) and not _NOTE_VETO.search(text):
            allowed.add("write_note")
        if _requested(_COMPUTE, text) and not re.search(r"不执行|不运行|不计算", text):
            allowed.add("run_python")
    extra = studio_tools.definitions(snapshot, text)
    if reading.asks_about_marks(text):
        allowed.add("read_annotations")
    if studio and not denied and not _DENY.search(text) and snapshot and snapshot.payload:
        allowed.add(studio_tools.NAME)
    candidates = TOOL_DEFINITIONS + extra
    selected = tuple(t for t in candidates if t["function"]["name"] in allowed)
    reason = "read_only" if denied or _READ.search(text) else "unknown"
    if len(selected) > len(READ_ONLY_TOOLS):
        reason = "explicit"
    return Plan(selected, reason, len(candidates))


def plan(question: str, *, snapshot: reading.Snapshot | None = None, studio: bool = False) -> Plan:
    """判断异常或意图不明时均只开放基础阅读。"""
    try:
        return _select(question, snapshot, studio)
    except Exception:  # noqa: BLE001 路由失败必须回落只读，不能让异常正文进入诊断
        safe = tuple(t for t in TOOL_DEFINITIONS if t["function"]["name"] in READ_ONLY_TOOLS)
        return Plan(safe, "unknown", len(TOOL_DEFINITIONS))
