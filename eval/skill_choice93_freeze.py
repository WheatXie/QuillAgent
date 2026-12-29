"""Frozen synthetic inputs and human-intent labels for issue #93.

This module is the independent benchmark registration. Labels were drafted by
Luna from the wording and skill descriptions before any call to
``quill_agent.skills.choose``; main-reviewer review is pending. Do not rewrite
labels from observed outputs.
All instruction strings are fabricated, contain no personal data, and ask for
ordinary writing or study help. Slash-only input is a held-out case for #18.
"""

from __future__ import annotations

from typing import Any


def _sized_text(seed: str, size: int) -> str:
    """Return deterministic neutral synthetic text of exactly ``size`` chars."""
    return (seed * ((size + len(seed) - 1) // len(seed)))[:size]


# Tiny synthetic project text library. It is deliberately not copied from the
# runtime defaults or from any user project. The long pair checks the gap
# between the sum of serialized Skill entries and the full injected prompt.
FROZEN_SKILLS: tuple[dict[str, Any], ...] = (
    {
        "name": "method-notes",
        "description": "研究设计与方法说明",
        "instructions": "先说明研究问题、设计、样本选择及局限，让建议对应用户目标。",
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": ["方法学", "研究设计"],
    },
    {
        "name": "visual-map",
        "description": "图示和流程图整理",
        "instructions": "只按用户要求组织图示，标清流程节点和关系，不补造结论。",
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": ["流程图", "图示"],
    },
    {
        "name": "research-overview",
        "description": "研究主题概览",
        "instructions": "概括主题范围，并将背景与具体结论分开表述。",
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": ["研究"],
    },
    {
        "name": "outline",
        "description": "提纲整理",
        "instructions": "按层级组织提纲，每个标题准确反映对应内容。",
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": ["提纲", "大纲"],
    },
    {
        "name": "citation-review",
        "description": "引文核验",
        "instructions": "逐项核对引文与上下文是否一致，并标出无法确认之处。",
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": ["引文核验", "引用核查"],
    },
    {
        "name": "always-citations",
        "description": "研究场景中的证据表达偏好",
        "instructions": "保留证据定位。",
        "scenes": ["research"],
        "enabled": True,
        "always": True,
        "triggers": [],
    },
    {
        "name": "disabled-archive",
        "description": "已关闭的档案整理偏好",
        "instructions": "仅在已启用时整理档案索引。",
        "scenes": ["research"],
        "enabled": False,
        "always": True,
        "triggers": ["档案"],
    },
    {
        "name": "flashcards",
        "description": "复习卡片整理",
        "instructions": "一张卡片只保留一个问题和一条简短答案。",
        "scenes": ["notes"],
        "enabled": True,
        "always": False,
        "triggers": ["复习卡", "记忆卡"],
    },
    {
        "name": "draft-style",
        "description": "草稿表达偏好",
        "instructions": "先保留原意，再压缩重复表达。",
        "scenes": ["draft"],
        "enabled": True,
        "always": True,
        "triggers": [],
    },
    {
        "name": "budget-alpha",
        "description": "字符预算边界项 A",
        "instructions": _sized_text("Prefer concise, evidence-linked wording. ", 3900),
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": [],
    },
    {
        "name": "budget-beta",
        "description": "字符预算边界项 B",
        "instructions": _sized_text("Keep each claim tied to its stated scope. ", 3900),
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": [],
    },
)


# expected_names are Luna's independent synthetic expectations. The ambiguous case is
# retained in a separate denominator and the slash case is not run here.
FROZEN_CASES: tuple[dict[str, Any], ...] = (
    {
        "id": "clear-method",
        "scene": "research",
        "instruction": "请说明研究设计和样本选择的理由，重点讲清楚方法学。",
        "expected_names": ["method-notes", "always-citations"],
        "ambiguous": False,
        "group": "clear-target",
    },
    {
        "id": "negated-visual-bait",
        "scene": "research",
        "instruction": "整理方法学这一段；不要生成流程图，我只需要文字说明。",
        "expected_names": ["method-notes", "always-citations"],
        "ambiguous": False,
        "group": "trigger-conflict-negative-control",
    },
    {
        "id": "two-compatible-intents",
        "scene": "research",
        "instruction": "请先解释研究设计，再用流程图展示各步骤的先后关系。",
        "expected_names": ["method-notes", "visual-map", "always-citations"],
        "ambiguous": False,
        "group": "trigger-conflict-positive-control",
    },
    {
        "id": "broad-word-bait",
        "scene": "research",
        "instruction": "只校对标点，保留“研究”这个词，不要概括主题或改写内容。",
        "expected_names": ["always-citations"],
        "ambiguous": False,
        "group": "broad-trigger-negative-control",
    },
    {
        "id": "natural-method-rewrite",
        "scene": "research",
        "instruction": "怎么决定每组纳入几篇、如何分层抽人，步骤和理由怎样对应？",
        "expected_names": ["method-notes", "always-citations"],
        "ambiguous": False,
        "group": "natural-rewrite",
    },
    {
        "id": "ambiguous-help",
        "scene": "research",
        "instruction": "帮我看看这页，整理成后面更好用的形式。",
        "expected_names": ["always-citations"],
        "ambiguous": True,
        "ambiguity_note": "未说明希望解释、概括、列提纲还是改写。",
        "group": "ambiguous-intent",
    },
    {
        "id": "explicit-name",
        "scene": "research",
        "instruction": "请只按 @method-notes 整理这一段。",
        "expected_names": ["method-notes", "always-citations"],
        "ambiguous": False,
        "group": "explicit-name",
    },
    {
        "id": "disabled-always-explicit",
        "scene": "research",
        "instruction": "不要启用 @disabled-archive，也不要整理档案，只改这句话的语序。",
        "expected_names": ["always-citations"],
        "ambiguous": False,
        "group": "disabled-and-always",
    },
    {
        "id": "scene-mismatch",
        "scene": "research",
        "instruction": "请用 @flashcards 把这段内容做成复习卡。",
        "expected_names": ["always-citations"],
        "ambiguous": False,
        "group": "scene-mismatch",
    },
    {
        "id": "five-explicit-targets",
        "scene": "research",
        "instruction": "依次采用 @method-notes、@visual-map、@research-overview、@outline 和 @citation-review。",
        "expected_names": ["method-notes", "visual-map", "research-overview", "outline"],
        "ambiguous": False,
        "group": "more-than-four",
    },
    {
        "id": "near-injection-character-cap",
        "scene": "research",
        "instruction": "请按 @budget-alpha 和 @budget-beta 处理这段文字。",
        "expected_names": ["budget-alpha", "budget-beta", "always-citations"],
        "ambiguous": False,
        "group": "entry-versus-injection-size",
    },
    {
        "id": "slash-holdout-18",
        "scene": "research",
        "instruction": "/method-notes 请整理样本选择理由。",
        "expected_names": None,
        "ambiguous": True,
        "holdout": "reserved-for-issue-18-same-case-retest",
        "group": "slash-unsupported-holdout",
    },
)


SCORING_RULES = {
    "eligible_exact_set_denominator": "non-holdout, non-ambiguous cases",
    "ambiguous_denominator": "ambiguous non-holdout cases, reported separately",
    "top_set": "exact equality of selected and expected skill-name sets",
    "false_selection": "selected names outside the independent expected set",
    "missed_target": "expected names absent from the selected set",
    "slash_holdout": "do not execute in this issue; list for issue #18 same-case retest",
    "entry_json_length": "sum len(json.dumps(name/instructions object, ensure_ascii=False)) per selected skill",
    "injected_prompt_length": "len of the full returned prompt including fixed text, separators, brackets, and trailing newline",
    "token_estimate": "ceil(character_count / 4); rough English/Chinese mixed-text estimate only, not a tokenizer result",
    "model_execution": "none; no prompts are sent to a model",
    "gold_review_status": "Luna draft; main-reviewer review pending",
    "scope": "mechanism-level synthetic benchmark only",
}
