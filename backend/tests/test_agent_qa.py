"""单篇问答的测试：改写触发、引用校验与流式收尾顺序。"""

import asyncio
import json
from datetime import timedelta
from typing import Any, cast

import pytest
from helpers import block

from quill_agent import schemas
from quill_agent.agent import retrieval, service
from quill_agent.agent.service import AnswerPayload, TurnResult
from quill_agent.blocks import Block, BlocksDoc
from quill_agent.db.models import Message, Session, utcnow
from quill_agent.model_providers.client import Completion, ProviderError, TokenUsage
from quill_agent.model_providers.settings import ModelSettings

SETTINGS = ModelSettings(base_url="http://upstream.test/v1", model="m", api_key="k")

USAGE: TokenUsage = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}


def _doc(blocks: list[Block]) -> BlocksDoc:
    """一份最小解析快照。"""
    return {
        "file_id": "f1",
        "parse_revision": 7,
        "engine": "pymupdf",  # type: ignore[typeddict-item]
        "page_count": 1,
        "pages": [],
        "outline": [],
        "blocks": blocks,
        "elapsed_ms": 0,
    }


def _candidate() -> retrieval.Candidate:
    """一个真实候选块。"""
    return retrieval.Candidate(
        block=block(id="blk_real", page=5, text="we employ h = 8 parallel attention heads"),
        score=8.0,
        matched=("attention", "heads"),
    )


def _payload(
    answer: str, citations: tuple[str, ...], *, insufficient: bool = False
) -> AnswerPayload:
    """造一份模型结构化答案。"""
    return AnswerPayload(answer=answer, citations=citations, insufficient=insufficient)


def _turn_result(content: str, reply: str) -> TurnResult:
    """造一轮落库结果，不碰数据库。"""
    now = utcnow()
    session = Session(id="s1", project_id="p1", title="t", created_at=now, updated_at=now)
    user = Message(id="m1", session_id="s1", role="user", content=content, refs=[], created_at=now)
    assistant = Message(
        id="m2",
        session_id="s1",
        role="assistant",
        content=reply,
        refs=[],
        created_at=now + timedelta(microseconds=1),
    )
    return TurnResult(session=session, user=user, assistant=assistant)


def test_valid_answer_keeps_only_real_citations() -> None:
    """真编号变成可核对证据，伪造编号只留编号并标不可定位。"""
    text, refs = service._validated_reply(
        _payload("8 个。", ("blk_real", "blk_fake")),
        (_candidate(),),
        file_id="f1",
        parse_revision=7,
    )

    assert text == "8 个。"
    assert refs[0] == {
        "kind": "evidence",
        "file_id": "f1",
        "parse_revision": 7,
        "block_id": "blk_real",
        "page": 5,
        "snippet": "we employ h = 8 parallel attention heads",
        "locatable": True,
    }
    assert refs[1] == {
        "kind": "evidence",
        "file_id": "f1",
        "parse_revision": 7,
        "block_id": "blk_fake",
        "locatable": False,
    }


def test_all_fake_citations_discard_the_answer() -> None:
    """编号全是编的，答案不能作为可引用结论，但伪造编号仍要留痕。"""
    text, refs = service._validated_reply(
        _payload("论文说用了 16 个。", ("blk_fake",)),
        (_candidate(),),
        file_id="f1",
        parse_revision=7,
    )

    assert text == service.UNVERIFIED_REPLY
    assert refs[0]["block_id"] == "blk_fake"
    assert refs[0]["locatable"] is False


def test_insufficient_evidence_is_a_formal_refusal() -> None:
    """相关但撑不住时走标准拒答，不挂引用。"""
    text, refs = service._validated_reply(
        _payload("", (), insufficient=True),
        (_candidate(),),
        file_id="f1",
        parse_revision=7,
    )

    assert text == service.NO_EVIDENCE_REPLY
    assert refs == []


def test_unparseable_or_empty_answer_is_not_citable() -> None:
    """解析不出结构或答案为空，都不提交成可引用回答。"""
    assert service._validated_reply(None, (_candidate(),), file_id="f1", parse_revision=7) == (
        service.UNVERIFIED_REPLY,
        [],
    )
    assert service._validated_reply(
        _payload("", ("blk_real",)),
        (_candidate(),),
        file_id="f1",
        parse_revision=7,
    ) == (service.UNVERIFIED_REPLY, [])


def test_parse_answer_accepts_fenced_json() -> None:
    """模型把 JSON 包在代码块里也能取出来，编号去重保序。"""
    raw = '```json\n{"answer": "8 个。", "citations": ["a", "a", "b"], "evidence_insufficient": false}\n```'

    payload = service._parse_answer(raw)

    assert payload is not None
    assert payload.answer == "8 个。"
    assert payload.citations == ("a", "b")
    assert payload.insufficient is False


def test_parse_answer_tolerates_missing_fields() -> None:
    """证据不足时模型省略 answer 与 citations，也要认成正规拒答。"""
    payload = service._parse_answer('{"evidence_insufficient": true}')

    assert payload is not None
    assert payload.insufficient is True
    assert payload.answer == ""
    assert payload.citations == ()


def test_parse_answer_returns_none_on_broken_json() -> None:
    """不是 JSON 就返回 None，由上层走不可引用。"""
    assert service._parse_answer("我觉得是 8 个") is None


def _patch_retrieve(
    monkeypatch: pytest.MonkeyPatch,
    results: list[retrieval.RetrievalResult],
    *,
    questions: list[str] | None = None,
) -> list[tuple[str, ...]]:
    """按调用次序返回预设结果，并记下问题与额外词。"""
    calls: list[tuple[str, ...]] = []

    def fake(
        _blocks: list[Block],
        question: str,
        *,
        extra_terms: tuple[str, ...] = (),
    ) -> retrieval.RetrievalResult:
        calls.append(extra_terms)
        if questions is not None:
            questions.append(question)
        return results[min(len(calls) - 1, len(results) - 1)]

    monkeypatch.setattr(service.retrieval, "retrieve", fake)
    return calls


def _patch_rewrite(
    monkeypatch: pytest.MonkeyPatch,
    terms: tuple[str, ...],
) -> list[str]:
    """记下改写调用。"""
    calls: list[str] = []

    async def fake(_settings: ModelSettings, question: str) -> retrieval.Rewrite:
        calls.append(question)
        return retrieval.Rewrite(terms=terms, usage=USAGE)

    monkeypatch.setattr(service.retrieval, "rewrite_query", fake)
    return calls


def _patch_complete(monkeypatch: pytest.MonkeyPatch, reply: str) -> list[list[dict[str, str]]]:
    """记下结构化问答的提示词。"""
    calls: list[list[dict[str, str]]] = []

    async def fake(
        _settings: ModelSettings,
        messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        calls.append(messages)
        return Completion(text=reply, usage=USAGE)

    monkeypatch.setattr(service, "complete", fake)
    return calls


def test_paper_reply_rewrites_once_when_no_valid_terms(monkeypatch: pytest.MonkeyPatch) -> None:
    """原问题一个有效词都没有时，只改写一次再检索。"""
    candidate = _candidate()
    calls = _patch_retrieve(
        monkeypatch,
        [
            retrieval.RetrievalResult(terms=("多头",), valid_terms=(), candidates=()),
            retrieval.RetrievalResult(
                terms=("attention",),
                valid_terms=("attention",),
                candidates=(candidate,),
            ),
        ],
    )
    rewrites = _patch_rewrite(monkeypatch, ("attention",))
    prompts = _patch_complete(
        monkeypatch,
        json.dumps(
            {
                "answer": "8 个。",
                "citations": ["blk_real"],
                "evidence_insufficient": False,
            },
            ensure_ascii=False,
        ),
    )

    text, refs = asyncio.run(service._paper_reply("s1", SETTINGS, "用了多少个头", _doc([])))

    assert calls == [(), ("attention",)]
    assert rewrites == ["用了多少个头"]
    assert text == "8 个。"
    assert refs[0]["block_id"] == "blk_real"
    assert prompts and "候选文字块" in prompts[0][1]["content"]


def test_paper_reply_skips_rewrite_when_terms_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """有效词能命中时不再调模型改写。"""
    candidate = _candidate()
    calls = _patch_retrieve(
        monkeypatch,
        [
            retrieval.RetrievalResult(
                terms=("attention",),
                valid_terms=("attention",),
                candidates=(candidate,),
            )
        ],
    )

    async def boom(_settings: ModelSettings, _question: str) -> retrieval.Rewrite:
        raise AssertionError("不该改写")

    monkeypatch.setattr(service.retrieval, "rewrite_query", boom)
    _patch_complete(
        monkeypatch,
        json.dumps(
            {"answer": "8 个。", "citations": ["blk_real"], "evidence_insufficient": False},
            ensure_ascii=False,
        ),
    )

    text, _refs = asyncio.run(service._paper_reply("s1", SETTINGS, "attention heads", _doc([])))

    assert calls == [()]
    assert text == "8 个。"


def test_paper_reply_refuses_without_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    """改写后仍没有候选，直接拒答，不再调模型生成。"""
    _patch_retrieve(
        monkeypatch,
        [retrieval.RetrievalResult(terms=("多头",), valid_terms=(), candidates=())],
    )
    rewrites = _patch_rewrite(monkeypatch, ())

    async def boom(
        _settings: ModelSettings,
        _messages: list[dict[str, str]],
        **_kwargs: object,
    ) -> Completion:
        raise AssertionError("没有候选不该调生成")

    monkeypatch.setattr(service, "complete", boom)

    text, refs = asyncio.run(service._paper_reply("s1", SETTINGS, "问", _doc([])))

    assert rewrites == ["问"]
    assert text == service.NO_EVIDENCE_REPLY
    assert refs == []


def _collect_with_file(file_id: str) -> list[dict[str, object]]:
    """收一轮带文件的流。"""

    async def run() -> list[dict[str, object]]:
        return [event async for event in service.stream_turn("s-paper", "问", file_id=file_id)]

    return asyncio.run(run())


def test_file_stream_sends_text_then_done_after_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """单篇问答先推 text，落库时才带 refs，done 在落库之后。"""
    doc = _doc([block(id="blk_real")])
    refs: list[schemas.MessageRef] = [
        {
            "kind": "evidence",
            "file_id": "f1",
            "parse_revision": 7,
            "block_id": "blk_real",
            "page": 1,
            "snippet": "原文",
            "locatable": True,
        }
    ]
    writes: list[dict[str, object]] = []

    async def load(_session_id: str, _file_id: str) -> BlocksDoc:
        return doc

    async def first_turn(_session_id: str) -> bool:
        return True

    async def no_target(_session_id: str, _file_id: str) -> None:
        return None

    async def reply(
        _session_id: str,
        _settings: ModelSettings,
        _content: str,
        _doc: BlocksDoc,
    ) -> tuple[str, list[schemas.MessageRef]]:
        return "8 个。", refs

    async def write(
        _session_id: str,
        content: str,
        answer: str,
        **kwargs: object,
    ) -> TurnResult:
        writes.append({"content": content, "answer": answer, **kwargs})
        return _turn_result(content, answer)

    monkeypatch.setattr(service, "_load_paper", load)
    monkeypatch.setattr(service, "_hybrid_target_for_file", no_target)
    monkeypatch.setattr(service, "_is_first_turn", first_turn)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "_paper_reply", reply)
    monkeypatch.setattr(service, "_write_turn", write)

    events = _collect_with_file("f1")

    assert [event["type"] for event in events] == ["text", "done"]
    assert events[-1]["assistant"]["content"] == "8 个。"
    assert writes[0]["user_refs"] == [{"kind": "file", "file_id": "f1"}]
    assert writes[0]["assistant_refs"] == refs


def test_file_stream_cancel_releases_lock_without_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """浏览器在 text 之后断开：不落库，锁还能被下一轮拿到。"""
    writes: list[dict[str, object]] = []

    async def load(_session_id: str, _file_id: str) -> BlocksDoc:
        return _doc([])

    async def first_turn(_session_id: str) -> bool:
        return True

    async def no_target(_session_id: str, _file_id: str) -> None:
        return None

    async def reply(
        _session_id: str,
        _settings: ModelSettings,
        _content: str,
        _doc: BlocksDoc,
    ) -> tuple[str, list[schemas.MessageRef]]:
        return "8 个。", []

    async def write(
        _session_id: str,
        _content: str,
        _answer: str,
        **_kwargs: object,
    ) -> TurnResult:
        writes.append({})
        return _turn_result("", "")

    monkeypatch.setattr(service, "_load_paper", load)
    monkeypatch.setattr(service, "_hybrid_target_for_file", no_target)
    monkeypatch.setattr(service, "_is_first_turn", first_turn)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "_paper_reply", reply)
    monkeypatch.setattr(service, "_write_turn", write)

    async def run_first() -> dict[str, object]:
        events = service.stream_turn("s-paper-cancel", "问", file_id="f1")
        first = await events.__anext__()
        await events.aclose()
        return first

    first = asyncio.run(run_first())

    assert first["type"] == "text"
    assert writes == []
    assert not service._lock_for("s-paper-cancel").locked()


def test_fast_effort_keeps_retrieval_and_user_question_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """fast 只进最终生成 system；检索问题与用户原文不被拼接。"""
    question = "用了多少个头"
    retrieval_questions: list[str] = []
    _patch_retrieve(
        monkeypatch,
        [
            retrieval.RetrievalResult(
                terms=("attention",),
                valid_terms=("attention",),
                candidates=(_candidate(),),
            )
        ],
        questions=retrieval_questions,
    )
    prompts = _patch_complete(
        monkeypatch,
        json.dumps(
            {"answer": "8 个。", "citations": ["blk_real"], "evidence_insufficient": False},
            ensure_ascii=False,
        ),
    )
    writes: list[tuple[str, str]] = []

    async def load(_session_id: str, _file_id: str) -> BlocksDoc:
        return _doc([])

    async def first_turn(_session_id: str) -> bool:
        return True

    async def no_target(_session_id: str, _file_id: str) -> None:
        return None

    async def write(
        _session_id: str,
        content: str,
        answer: str,
        **_kwargs: object,
    ) -> TurnResult:
        writes.append((content, answer))
        return _turn_result(content, answer)

    monkeypatch.setattr(service, "_load_paper", load)
    monkeypatch.setattr(service, "_hybrid_target_for_file", no_target)
    monkeypatch.setattr(service, "_is_first_turn", first_turn)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "_write_turn", write)

    async def run() -> list[dict[str, object]]:
        return [
            event
            async for event in service.stream_turn("s-fast", question, effort="fast", file_id="f1")
        ]

    events = asyncio.run(run())

    assert retrieval_questions == [question]
    assert prompts[0][0]["role"] == "system"
    assert "先给结论" in prompts[0][0]["content"]
    assert question in prompts[0][1]["content"]
    assert "先给结论" not in prompts[0][1]["content"]
    assert writes == [(question, "8 个。")]
    assert events[-1]["type"] == "done"
    assert cast(dict[str, Any], events[-1]["user"])["content"] == question


def test_file_stream_provider_error_keeps_half_turn_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """生成失败只发 error，不落库也不发 done。"""
    writes: list[dict[str, object]] = []

    async def load(_session_id: str, _file_id: str) -> BlocksDoc:
        return _doc([])

    async def first_turn(_session_id: str) -> bool:
        return True

    async def no_target(_session_id: str, _file_id: str) -> None:
        return None

    async def reply(
        _session_id: str,
        _settings: ModelSettings,
        _content: str,
        _doc: BlocksDoc,
    ) -> tuple[str, list[schemas.MessageRef]]:
        raise ProviderError("连接失败")

    async def write(
        _session_id: str,
        _content: str,
        _answer: str,
        **_kwargs: object,
    ) -> TurnResult:
        writes.append({})
        return _turn_result("", "")

    monkeypatch.setattr(service, "_load_paper", load)
    monkeypatch.setattr(service, "_hybrid_target_for_file", no_target)
    monkeypatch.setattr(service, "_is_first_turn", first_turn)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "_paper_reply", reply)
    monkeypatch.setattr(service, "_write_turn", write)

    events = _collect_with_file("f1")

    assert events == [{"type": "error", "message": "连接失败"}]
    assert writes == []


def test_quick_answer_marker_requires_the_same_candidates() -> None:
    """短编号只能指向当前提示里出现且列入 citations 的候选。"""
    candidates = (_candidate(),)
    assert "[E1] 块编号 blk_real" in service._answer_prompt("多少", candidates)
    for key in ("blk_real", "E1"):
        _, refs = service._validated_reply(
            _payload("八个头 [E1]。", (key,)), candidates, file_id="f1", parse_revision=3
        )
        assert refs[0]["evidence_ids"] == ["E1"]
    _, refs = service._validated_reply(
        _payload("八个头 [E2]。", ("blk_real",)), candidates, file_id="f1", parse_revision=3
    )
    assert "evidence_ids" not in refs[0]
    text, refs = service._validated_reply(
        _payload("八个头 [E1]。", ("not_found",)), candidates, file_id="f1", parse_revision=3
    )
    assert text == service.UNVERIFIED_REPLY and not refs[0]["locatable"]
