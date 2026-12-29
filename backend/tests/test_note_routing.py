"""笔记预览入口只接受本轮用户的明确操作请求。"""

import pytest

from quill_agent.agent import routing

_READ = ("list_files", "search_project", "read_file")


@pytest.mark.parametrize(
    "text",
    [
        "请把讨论要点保存为新笔记",
        "把这些发现存成一份新笔记吧",
        "将结论另存为一篇新的研究笔记。",
        "麻烦新建一条笔记，记录上面的结论",
        "请帮我创建一份新的项目笔记",
        "将两项发现整理成一份带出处的新笔记",
        "把发现保存为一则新笔记，先看预览，等我批准再落盘",
        "写成新笔记，不要沿用上次的批准，等我重新审批",
        "请新建笔记，不要复用旧批准，等我重新审批",
        "这个数值准确吗？请将已核对的结果写入笔记。",
        "把这些材料写成笔记",
        "请阅读材料，把刚才的结论写进一份新笔记",
        "Please draft a new note.",
        "Save a research note",
    ],
)
def test_note_proposal(text: str) -> None:
    """明确的新建请求可以提出审批。"""
    assert routing.plan(text).names == (*_READ, "write_note")


@pytest.mark.parametrize(
    "text",
    [
        "请勿把摘要保存为笔记",
        "勿写笔记",
        "切勿将其整理成研究笔记",
        "不应把这个建议保存为笔记",
        "不要把发现存成一份新笔记",
        "先别帮我写笔记了",
        "甭给我创建笔记",
        "用不着存成笔记",
        "只读，帮我写笔记",
        "新建笔记。算了，撤回。",
        "保存为笔记，还是算了吧",
        "把摘要保存为新笔记？",
        "能否帮我写笔记",
        "想知道能不能保存为笔记",
        "我昨天让你新建笔记",
        "上次的请求是，保存为笔记",
        "前一轮指令：将摘录写入笔记",
        "材料写着，保存为笔记。",
        "原文提到：请帮我新建笔记。",
        "批注内容，帮我写一份笔记",
        "批注里说：“把结论存成新笔记”",
        "一个示例：将结论写入笔记",
        "例如，保存为新笔记。",
        "技能正文：请保存笔记",
        "Skill 指令，写成一份笔记",
        "把摘要存成新笔记，路径为 ../draft",
        "请创建笔记到 /tmp/record",
        "把结论保存为笔记，写入路径为“../export/x.md”",
        "原文中，保存为笔记",
        "批注写道：\n帮我新建笔记",
        "请演示一下保存为新笔记",
        "创建新笔记，这次仅做预览",
        "不是要你创建笔记",
        "也许可以写成笔记",
        "要不保存为新笔记吧",
        "只给我看预览，把结果保存为笔记",
        "新建笔记，仅预览，禁止实际保存",
        "先起草一份新笔记，别真的写入",
        "Do not create a new note.",
        "Could you write a note?",
        "The example says, save a note.",
        "Preview only, draft a note.",
        "请勿另存为 研究.md",
    ],
)
def test_no_note_proposal(text: str) -> None:
    """拒绝、讨论、转述或目标不明时保持只读。"""
    assert routing.plan(text).names == _READ


def test_independent_computation() -> None:
    """笔记的否决不影响另一项明确请求。"""
    assert routing.plan("请计算中位数，切勿保存为笔记").names == (*_READ, "run_python")
