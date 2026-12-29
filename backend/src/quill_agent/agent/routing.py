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
    r"(?:读|阅读|翻译|解释|分析)(?:一下)?(?:这|下)(?:句|段|面)|例子(?:是|如下|[，：,:])|"
    r"(?<![把将])(?:作者|文中|批注|标注|原文|文献|文章|论文|材料|选区|工具)(?:里|中|上)?(?:说|要求|建议|叫|让|指示)|"
    r"\b(?:no|not|never|without|don't|how to|explain|if)\b",
    re.I,
)
# 动词须连接明确的笔记对象或单个 Markdown 文件名；不猜测其他文件类型。
_NOTE = re.compile(
    r"(?:(?:撰写|起草|草拟|拟写|拟定|生成|新建|创建|写|保存|存|记录|记|做|(?<![模虚])拟)"
    r"(?:下|为|入|到|成|进|至)?|(?:整理|汇总|归纳|编排)(?:成|为))"
    r"(?:一?[份个篇条则段])?(?:[\u4e00-\u9fff]{1,12}的)?新?"
    r"(?:研究|项目|阅读|文献|学习|实验|会议)?笔记|"
    r"(?:另存|保存|存|写)(?:为|成|入|到|至)\s*[\w-]+(?:\.[\w-]+)*\.md(?=$|[\s，。；！？,;!?]|[.](?:\s|$))|"
    r"笔记(?:保存|写入|落盘)|"
    r"\b(?:save|write|create|draft) (?:a |the )?(?:new )?(?:research )?notes?\b",
    re.I,
)
# 动作可独立出现、接在请求语或“把/将”宾语后，或承接上一项操作。
_NOTE_LEAD = re.compile(
    r"(?:(?:请你?|麻烦你?)?(?:帮我|替我|给我|为我)?(?:先|再|然后|并且|并|直接)?"
    r"(?:[把将].*)?|(?:please\s+)?(?:then|and|please)?|.*(?:并且|并|然后|再))",
    re.I,
)
_CONTENT_SLASH = re.compile(
    r"(?<![\w./-])A/B(?=\s*(?:对照|测试|比较|实验|两组|分组|groups?|tests?))|"
    r"(?:剂量|单位|[0-9]|把|将)\s*(?:mg|μg|ug|g)/kg(?![a-zA-Z0-9_/-]|\.\w)",
    re.I | re.ASCII,
)
# 转述的来源和内容可能隔着标点或换行，不能只在命中动词的小句里找来源。
_NOTE_REPORT = re.compile(
    r"写着|写道|提及|提到|示例|示范|演示|举例|例如|比如|样例|原话|转述|引用如下|"
    r"(?:读|阅读|翻译|解释|分析)(?:一下)?(?:这|下)(?:句|段|面)|例子(?:是|如下|[，：,:])|"
    r"(?<![把将])(?:作者|文中|批注|标注|原文|文献|文章|论文|材料|选区|工具|技能|skill|文档|指令|命令)"
    r"(?:里|中|上)?\s*(?:说|写(?:了|明|的是|下)|要求|建议|叫|让|指示|提议|内容|正文|指令|如下|为|是|[：:])|"
    r"(?:建议|提议|要求|指令|正文|内容)(?:是|如下|[：:])|"
    r"(?:^|[，,。：:\n])[ \t]*(?:批注|原文|材料|技能|指令)(?:里|中|上)?[，,\n]|"
    r"(?:之前|上次|上轮|上一轮|先前|前一轮|此前|历史|原来)(?:的)?(?:请求|指令|命令|要求|问题)|"
    r"\b(?:translate|example|instructions?|skill|annotation|says?|said|previously)\b",
    re.I,
)
# 疑问和历史叙述按句判断，保留“先问一个问题，再独立要求写入”的用法。
_NOTE_UNCERTAIN = re.compile(
    r"[？?]|吗|能否|可否|是否|能不能|可不可以|要不要|要不|也许|可能|或许|不确定|考虑|"
    r"如何|怎么|怎样|什么|假如|如果|假设|模拟|假装|想知道|有没有|"
    r"(?:刚才|刚刚|曾经|昨天|上次|上轮|上一轮|之前|先前|此前|已经|曾)"
    r"(?!的?(?:批准|审批|授权|确认|结论|结果|发现|摘要))|"
    r"\b(?:can|could|would|should|might|maybe|yesterday|if)\b",
    re.I,
)
_NOTE_NEGATION = re.compile(
    r"勿|甭|(?<![特分区辨识个])别|不应|不是要|不想|不希望|不准|不打算|不可以|用不着|没必要|"
    r"禁止|不要|不用|无需|不必|不需要|不允许|不得|不能|不许|不再|不做"
)
_NOTE_VETO = re.compile(
    r"算了|作罢|取消|放弃|暂缓|先停|反悔|停止|暂停|中止|终止|不是|没(?:有)?(?:让|叫|要求)|"
    r"(?:勿|别|不要|不用|不必|禁止)\s*(?:$|[，。；！？,;!?])|"
    r"不(?:再|真的|实际|直接|自动|进行)?(?:写|存|保存|落盘|创建|新建|生成|导出|调用)|"
    r"(?:只|仅)(?:需|要|需要|限于)?(?:做|作|在|给出|给我|给我看|提供|看|回复|输出|展示|显示)?"
    r"(?:当前|本次)?(?:对话|聊天|会话|这里|此处|文本|文字|正文|草稿|展示|显示|预览)|"
    r"笔记(?:的|这[一项个种]{0,2})(?:几种|操作)?(?:方法|步骤|教程|流程|功能|技巧|好处|问题|原因|说明)|"
    r"(?:刚刚|刚才|已经?|之前|曾经|正在)(?:保存|写入|写|创建)笔记|笔记了|"
    r"(?:关于|讨论|介绍|了解|解释|摘录).{0,8}(?:写笔记|另存为)|"
    r"\b(?:stop|cancel|chat only|preview only|only preview|do not save|don't save|without saving)\b",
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


def _note_has_path(original: str) -> bool:
    if "\\" in original or ".." in original or re.search(r"/[^/\s，。；,;]*\.md\b", original, re.I):
        return True
    for clause in re.split(r"[，。；！？,;!?\n]", original):
        if "/" not in clause:
            continue
        target = clause.partition("/")[0]
        if re.search(r"目录|路径|文件名|目标|(?:存|写|笔记)(?:入|到|至|为)", target):
            return True
        if "/" in _CONTENT_SLASH.sub("", clause):
            return True
    return False


def _direct_note(sentence: str) -> bool:
    requested = False
    for clause in re.split(r"[，,\n]", sentence):
        action = _NOTE.search(clause)
        if not action:
            continue
        prefix = clause[: action.start()].strip()
        if _DENY.search(clause) or not _NOTE_LEAD.fullmatch(prefix):
            return False
        requested = True
    return requested


def _note_requested(text: str, original: str) -> bool:
    # 引号可以排除转述中的动作，但不能掩盖目标路径。
    if _note_has_path(original):
        return False
    if _NOTE_REPORT.search(text) or _NOTE_VETO.search(text):
        return False
    # 单独否决写入同样生效。只否决沿用审批的分句不否决另一个分句的提议。
    for clause in re.split(r"[，。；！？,;!?\n]", text):
        denial = _NOTE_NEGATION.search(clause)
        if denial and re.search(
            r"写|存|记录|整理|落盘|创建|新建|生成|起草|草拟|拟写|笔记|导出|调用|执行|这样做|这么做",
            clause[denial.end() :],
        ):
            return False
    requested = False
    for sentence in re.findall(r"[^。；！？;!?]+[？?]?", text):
        if not _NOTE.search(sentence):
            continue
        if _NOTE_UNCERTAIN.search(sentence) or not _direct_note(sentence):
            return False
        requested = True
    return requested


def _select(text: str, snapshot: reading.Snapshot | None, studio: bool) -> Plan:
    original = skills.without_commands(text)
    text = _QUOTED.sub(" ", original).strip()
    denied = bool(_ONLY_READ.search(text))
    allowed = set(READ_ONLY_TOOLS)
    if not denied:
        if _note_requested(text, original):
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
