"""会话内的研究记忆。近期保留问答，较早的只找回提问，论文事实仍由本轮工具提供。"""

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas
from quill_agent.agent import governance
from quill_agent.agent.retrieval import extract_terms
from quill_agent.db.models import File, Message, Session

HISTORY_ROUNDS = 40
RECENT_ROUNDS = 2
RECALL_LIMIT = 2
SELECTOR_LIMIT = 12
MIN_BIGRAM_MATCHES = 2
QUESTION_CHARS = 400
ANSWER_CHARS = 700
RECALL_CHARS = 240

# E 编号每轮从 1 重新分配，历史中的 E1 不能被误读成今天这条 E1。
_OLD_REF = re.compile(r"\[[eE]\d+\]|(?<!\w)E\d+(?!\w)")
# 只丢弃明确被更正的前半句。「是不是」与「不仅是」仍参与正常检索。
_CORRECTION = re.compile(r"(?:^|[，,。；;])\s*(?:先不[谈说]|不是)[^。；;，,？?]+[，,；;]")
_MODEL_NUMBER = re.compile(r"(?<![a-zA-Z0-9.])(?:\d+\.\d+|\d{2,})(?:%|％)?(?![a-zA-Z0-9.])")
_PARAMETER_CHANGE = re.compile(
    r"^(?:那|再|还|之前).{0,24}?从\s*\d+(?:\.\d+)?(?:[%％])?\s*(?:再|继续)?(?:降|增|调|改|提|换|升|减|加|缩)(?:为|到|至|成)"
)
_GENERIC = frozenset(
    [
        "这篇",
        "那篇",
        "论文",
        "文献",
        "如何",
        "什么",
        "之前",
        "提到",
        "继续",
        "对比",
        "方法",
        "分析",
        "总结",
        "解释",
        "一下",
        "结果",
        "问题",
        "多少",
        "为什",
        "怎么",
        "具体",
        "刚才",
        "那种",
        "那个",
        "的是",
        "这个",
        "是否",
        "是不",
        "不是",
    ]
)


@dataclass(frozen=True, slots=True)
class PastTurn:
    """通过文件范围和版本检查的一轮历史。"""

    message_id: str
    question: str
    answer: str


@dataclass(frozen=True, slots=True)
class MemoryPlan:
    """进入模型的最小片段和供用户核对的消息索引，按时间从早到晚。"""

    enabled: bool
    brief: str = ""
    recent: tuple[PastTurn, ...] = ()
    recalled: tuple[PastTurn, ...] = ()
    candidates: tuple[PastTurn, ...] = ()
    selection: Literal["model", "fallback"] | None = None
    selection_ms: int = 0
    selection_tokens: int | None = None
    agreement_ids: tuple[str, ...] = ()

    def messages(self) -> list[dict[str, str]]:
        """近期问答保持一来一回，禁止孤立地重放一条答案。"""
        pairs: list[dict[str, str]] = []
        for turn in self.recent:
            pairs.append({"role": "user", "content": turn.question})
            pairs.append({"role": "assistant", "content": turn.answer})
        return pairs

    def receipt(self) -> schemas.ResearchContext:
        """不重复存储偏好、旧问答和工具原文。"""
        receipt: schemas.ResearchContext = {
            "enabled": self.enabled,
            "used_brief": bool(self.brief),
            "recent_ids": [turn.message_id for turn in self.recent],
            "recalled_ids": [turn.message_id for turn in self.recalled],
            "history_chars": len(self.brief)
            + sum(len(item.question) + len(item.answer) for item in self.recent)
            + sum(len(item.question) for item in self.recalled),
            "compressed_count": 0,
            "steps": 0,
            "total_tokens": None,
        }
        if self.agreement_ids:
            receipt["agreement_ids"] = list(self.agreement_ids)
        if self.selection:
            receipt["selection"] = self.selection
            receipt["selection_ms"] = self.selection_ms
            if self.selection_tokens is not None:
                receipt["selection_tokens"] = self.selection_tokens
        return receipt


def _excerpt(text: str, limit: int) -> str:
    clean = " ".join(_OLD_REF.sub("", text).split())
    if len(clean) <= limit:
        return clean
    # 用户往往在一段材料后面写问题，截短时给结尾留一点位置。
    tail = limit // 3
    return clean[: limit - tail - 1] + "…" + clean[-tail:]


def _terms(text: str) -> set[str]:
    return (set(extract_terms(text)) - _GENERIC) | {
        number.replace("％", "%") for number in _MODEL_NUMBER.findall(text)
    }


def _is_signal(terms: set[str]) -> bool:
    """孤立的中文双字词容易偶合。独立术语或型号可以单独定位一个问题。"""
    return len(terms) >= MIN_BIGRAM_MATCHES or any(t.isascii() for t in terms)


# 只判断是否有必要翻到两轮之前，不指定论文、算法或问法的主题。
_REFERENCE = re.compile(
    r"之前|先前|上次|前面|前[几两一]轮|刚才|最早|开头|最初|当时|原来|回到|回头|问过|说过|提过|提到过|"
    r"沿用|接着|改口|更正|改一下|先不[说谈]|还是同一|照旧|不变的话|"
    r"那[个种次篇条组项套段张些份里块两几]|"
    r"^(?:那|在|对|就|把|关于)?(?:这[个种次套组些两]|它[的们呢还在和]|继续|改成|改为)|"
    r"\b(?:earlier|previous(?:ly)?|last time|we discussed|mentioned|that (?:one|paper|method))\b",
    re.IGNORECASE,
)
# 两个并列术语可独立成为追问，第二个型号不应被中文短语的长度上限截掉。
_FRAGMENT = re.compile(
    r"[a-zA-Z][a-zA-Z0-9_.+/-]*(?:\s+(?:[a-zA-Z0-9_.+/-]+|[\u4e00-\u9fff]{1,8}))?[?？]?"
)


def needs_older_context(question: str) -> bool:
    """明确回指，或只给了一个术语和简短限定。"""
    text = question.strip()
    return bool(
        _REFERENCE.search(text) or _FRAGMENT.fullmatch(text) or _PARAMETER_CHANGE.search(text)
    )


def _recall(older: Sequence[PastTurn], question: str) -> tuple[PastTurn, ...]:
    """稀有共词优先。同分先取新的，重复提问只保留一次。"""
    query = _terms(_CORRECTION.sub(" ", question))
    if not query or not older:
        return ()
    documents = [_terms(item.question) for item in older]
    frequency = Counter(term for terms in documents for term in terms)
    ranked: list[tuple[float, int]] = []
    for pos, terms in enumerate(documents):
        common = terms & query
        if not _is_signal(common) or (
            len(common) == 1 and all(t[0].isdigit() and frequency[t] > 1 for t in common)
        ):
            continue
        score = sum(math.log1p(len(older) / frequency[t]) for t in sorted(common))
        ranked.append((score / math.sqrt(len(terms)), pos))
    # 第二条也要贡献足够的新线索。只重复前一条的论文名，无法帮助恢复话题。
    ranked.sort(key=lambda pair: (-pair[0], pair[1]))
    covered: set[str] = set()
    picked: list[int] = []
    for _, pos in ranked:
        common = documents[pos] & query
        if picked and not _is_signal(common - covered):
            continue
        picked.append(pos)
        covered.update(common)
        if len(picked) == RECALL_LIMIT:
            break
    return tuple(older[i] for i in sorted(picked, reverse=True))


def plan_memory(
    question: str, turns: Sequence[PastTurn], settings: schemas.MemoryOut
) -> MemoryPlan:
    """输入按新到旧。最多两轮近期问答、两条旧问题和一段用户约定。"""
    if not settings["enabled"]:
        return MemoryPlan(enabled=False)
    recent = tuple(
        PastTurn(
            t.message_id, _excerpt(t.question, QUESTION_CHARS), _excerpt(t.answer, ANSWER_CHARS)
        )
        for t in reversed(turns[:RECENT_ROUNDS])
    )
    relevant = needs_older_context(question)
    model = settings.get("strategy") == "model"
    if not relevant and not model:
        return MemoryPlan(True, settings["brief"].strip(), recent)
    older = [
        PastTurn(t.message_id, _excerpt(t.question, RECALL_CHARS), "")
        for t in turns[RECENT_ROUNDS:HISTORY_ROUNDS]
    ]
    local = _recall(older, question) if relevant else ()
    # 保留本地找到的远距离线索，剩余位置留给较新的问题。只输出有内容的提问。
    candidates: tuple[PastTurn, ...] = ()
    if model:
        chosen = {item.message_id for item in local}
        for item in older:
            if len(chosen) == SELECTOR_LIMIT:
                break
            if item.question:
                chosen.add(item.message_id)
        candidates = tuple(t for t in reversed(older) if t.message_id in chosen)
    return MemoryPlan(True, settings["brief"].strip(), recent, local, candidates)


def _selected_revision(answer: Message) -> int | None:
    """旧单篇记录只在有版本引用时参与接续，无法核实的原对话仍可查看。"""
    if answer.research_context and "file_revision" in answer.research_context:
        return answer.research_context["file_revision"]
    return next(
        (ref["parse_revision"] for ref in answer.refs if ref.get("parse_revision") is not None),
        None,
    )


def _in_scope(
    user: Message,
    answer: Message,
    file_id: str | None,
    revisions: Mapping[str, int],
    reading_stamp: str | None,
) -> bool:
    previous = next((ref.get("file_id") for ref in user.refs if ref.get("kind") == "file"), None)
    context = answer.research_context
    if (
        previous != file_id
        or (context and context.get("reading_stamp") not in (None, reading_stamp))
        or (context and not context["enabled"])
        or (
            file_id
            and (file_id not in revisions or _selected_revision(answer) != revisions[file_id])
        )
    ):
        return False
    # 旧版普通聊天和无引文的项目问答都是空 refs，无法确认范围时跳过。
    if not previous and not context and not answer.refs:
        return False
    for ref in answer.refs:
        source = ref.get("file_id")
        if not source or source not in revisions or (file_id and source != file_id):
            return False
        if ref.get("parse_revision") is not None and ref["parse_revision"] != revisions[source]:
            return False
    return True


async def read_memory(  # noqa: PLR0913  旧接口保留独立阅读戳，研究轮复用已冻结的项目授权
    db: AsyncSession,
    session: Session,
    file_id: str | None,
    question: str,
    *,
    reading_stamp: str | None = None,
    policy: governance.Policy | None = None,
) -> tuple[MemoryPlan, bool]:
    """只从该会话已提交的历史读取，软删、换版、其他文献的旧结论不带入。"""
    policy = policy or await governance.bind(db, session, question, file_id)
    settings = schemas.memory_out(session)
    query = (
        select(Message)
        .where(Message.session_id == session.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(HISTORY_ROUNDS * 2)
    )
    if not policy.enabled:
        first = await db.scalar(query.with_only_columns(Message.id).limit(1)) is None
        return MemoryPlan(False), first
    rows = (await db.scalars(query)).all()
    versions = select(File.id, File.parse_revision).where(
        File.project_id == session.project_id, File.deleted_at.is_(None)
    )
    if file_id is not None:
        versions = versions.where(File.id == file_id)
    revisions = dict((await db.execute(versions)).all())
    turns = [
        PastTurn(user.id, user.content, answer.content)
        for answer, user in pairwise(rows)
        if answer.role == "assistant"
        and user.role == "user"
        and not answer.memory_excluded
        and not governance.declaration(user.content)
        and set((answer.research_context or {}).get("agreement_ids", [])).issubset(policy.ids)
        and _in_scope(user, answer, file_id, revisions, reading_stamp)
    ]
    plan = plan_memory(question, turns, settings)
    return replace(plan, brief=policy.brief(plan.brief), agreement_ids=policy.ids), not rows
