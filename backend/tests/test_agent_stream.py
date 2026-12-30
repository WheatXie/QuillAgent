"""流式回合的回归测试：done 只在落库后发，失败与取消都不写半轮。"""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from test_agent_hybrid_qa import _setup_env

from quill_agent import schemas
from quill_agent.agent import service
from quill_agent.agent.service import TurnResult
from quill_agent.db.models import Message, Session, utcnow
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers.client import (
    ChatMessage,
    Completion,
    ProviderError,
    TokenUsage,
)
from quill_agent.model_providers.settings import ModelSettings

SETTINGS = ModelSettings(base_url="http://upstream.test/v1", model="m", api_key="k")

USAGE: TokenUsage = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}


def _turn_result(content: str, reply: str) -> TurnResult:
    """造一轮落库结果，不碰数据库。"""
    now = utcnow()
    session = Session(id="s1", project_id="p1", title="t", created_at=now, updated_at=now)
    user = Message(
        id="m1",
        session_id="s1",
        role="user",
        content=content,
        refs=[],
        created_at=now,
    )
    assistant = Message(
        id="m2",
        session_id="s1",
        role="assistant",
        content=reply,
        refs=[],
        created_at=now + timedelta(microseconds=1),
    )
    return TurnResult(session=session, user=user, assistant=assistant)


def _fake_stream(
    events: list[dict[str, object]],
    *,
    fail_after: int | None = None,
    closed: list[bool] | None = None,
    error: str = "连接失败",
) -> Callable[..., AsyncGenerator[dict[str, object]]]:
    """造一条假的流：发到 fail_after 条就抛上游错误，退出时记一笔关闭。"""

    async def stream(
        _settings: ModelSettings,
        _messages: list[ChatMessage],
        **_kwargs: object,
    ) -> AsyncGenerator[dict[str, object]]:
        try:
            for index, event in enumerate(events):
                yield event
                if fail_after is not None and index + 1 >= fail_after:
                    raise ProviderError(error)
        finally:
            if closed is not None:
                closed.append(True)

    return stream


def _patch_prepare(monkeypatch: pytest.MonkeyPatch) -> None:
    """跳过读历史与读设置，直接给一套配置。"""

    async def history(_session_id: str) -> tuple[list[ChatMessage], bool]:
        return [], True

    monkeypatch.setattr(service, "_read_history", history)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)


def _patch_write(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """记下落库的每一轮，不碰数据库。"""
    writes: list[tuple[str, str]] = []

    async def write(
        _session_id: str,
        content: str,
        reply: str,
        **_kwargs: object,
    ) -> TurnResult:
        writes.append((content, reply))
        return _turn_result(content, reply)

    monkeypatch.setattr(service, "_write_turn", write)
    return writes


def _collect(session_id: str) -> list[dict[str, object]]:
    """把一轮流式事件收成列表。"""

    async def run() -> list[dict[str, object]]:
        return [event async for event in service.stream_turn(session_id, "问")]

    return asyncio.run(run())


def test_stream_writes_once_before_done(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """整轮成功：先思考后正文，落库一次，done 在落库之后。"""
    _patch_prepare(monkeypatch)
    monkeypatch.setattr(
        service,
        "stream_complete",
        _fake_stream(
            [
                {"type": "reasoning", "delta": "想"},
                {"type": "text", "delta": "答"},
                {"type": "usage", "usage": USAGE},
            ]
        ),
    )
    writes = _patch_write(monkeypatch)

    async def run() -> list[dict[str, object]]:
        events = []
        async for event in service.stream_turn("s-success", "问"):
            if event["type"] == "done":
                assert writes == [("问", "答")], "done 必须在落库之后"
            events.append(event)
        return events

    with caplog.at_level(logging.INFO, logger=service.__name__):
        events = asyncio.run(run())
    assert [event["type"] for event in events] == ["reasoning", "text", "done"]
    assert events[-1]["assistant"]["content"] == "答"
    assert writes == [("问", "答")]
    assert "usage session=s-success prompt=3 completion=4 total=7" in caplog.text


def test_upstream_error_keeps_half_turn_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游中途报错：发 error、不发 done、不落库。"""
    _patch_prepare(monkeypatch)
    monkeypatch.setattr(
        service,
        "stream_complete",
        _fake_stream([{"type": "text", "delta": "半"}], fail_after=1),
    )
    writes = _patch_write(monkeypatch)

    events = _collect("s-fail")
    assert [event["type"] for event in events] == ["text", "error"]
    assert events[-1]["message"] == "连接失败"
    assert writes == []


def test_cancel_closes_stream_and_releases_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """浏览器断开：上游流立刻关掉，不落库，锁还能被下一轮拿到。"""
    _patch_prepare(monkeypatch)
    closed: list[bool] = []
    monkeypatch.setattr(
        service,
        "stream_complete",
        _fake_stream(
            [
                {"type": "text", "delta": "一"},
                {"type": "text", "delta": "二"},
                {"type": "usage", "usage": USAGE},
            ],
            closed=closed,
        ),
    )
    writes = _patch_write(monkeypatch)

    async def run_first() -> dict[str, Any]:
        events = service.stream_turn("s-cancel", "问")
        first = await events.__anext__()
        await events.aclose()
        return first

    first = asyncio.run(run_first())
    assert first["type"] == "text"
    assert closed == [True]
    assert writes == []
    assert not service._lock_for("s-cancel").locked()

    monkeypatch.setattr(service, "stream_complete", _fake_stream([{"type": "text", "delta": "答"}]))
    events = _collect("s-cancel")
    assert [event["type"] for event in events] == ["text", "done"]


def test_clean_eof_after_text_keeps_half_turn_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游正常 EOF 却没有结束标记：只发 error，不落两条，也不发 done。"""
    _patch_prepare(monkeypatch)
    monkeypatch.setattr(
        service,
        "stream_complete",
        _fake_stream([{"type": "text", "delta": "半"}], fail_after=1, error="上游中断"),
    )
    writes = _patch_write(monkeypatch)

    events = _collect("s-clean-eof")
    assert [event["type"] for event in events] == ["text", "error"]
    assert events[-1]["message"] == "上游中断"
    assert writes == []


def test_empty_reply_is_error_without_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """只有 usage 没有正文：报「没有返回内容」，不落库。"""
    _patch_prepare(monkeypatch)
    monkeypatch.setattr(
        service,
        "stream_complete",
        _fake_stream([{"type": "usage", "usage": USAGE}]),
    )
    writes = _patch_write(monkeypatch)

    events = _collect("s-empty")
    assert [event["type"] for event in events] == ["error"]
    assert events[-1]["message"] == "模型没有返回内容"
    assert writes == []


def test_busy_session_rejects_second_turn() -> None:
    """同一会话已有回合在跑，第二个请求回忙。"""

    async def run() -> ErrorCode:
        lock = service._lock_for("s-busy")
        async with lock:
            events = service.stream_turn("s-busy", "问")
            with pytest.raises(ApiError) as info:
                await events.__anext__()
        return info.value.code

    assert asyncio.run(run()) is ErrorCode.SESSION_BUSY


def test_run_turn_uses_completion_text(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """非流式路径直接用回复文本落库，并按 token 数记一行日志。"""

    async def history(_session_id: str) -> tuple[list[ChatMessage], bool]:
        return [], True

    async def ask(
        _settings: ModelSettings,
        _messages: list[ChatMessage],
        **_kwargs: object,
    ) -> Completion:
        return Completion(text="答", usage=USAGE)

    monkeypatch.setattr(service, "_read_history", history)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "complete", ask)
    writes = _patch_write(monkeypatch)

    with caplog.at_level(logging.INFO, logger=service.__name__):
        result = asyncio.run(service.run_turn("s-plain", "问"))
    assert writes == [("问", "答")]
    assert result.assistant.content == "答"
    assert "usage session=s-plain prompt=3 completion=4 total=7" in caplog.text


def test_run_turn_without_usage_logs_nothing(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """上游没给 usage 时不写零值日志，正常落库。"""

    async def history(_session_id: str) -> tuple[list[ChatMessage], bool]:
        return [], True

    async def ask(
        _settings: ModelSettings,
        _messages: list[ChatMessage],
        **_kwargs: object,
    ) -> Completion:
        return Completion(text="答", usage=None)

    monkeypatch.setattr(service, "_read_history", history)
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)
    monkeypatch.setattr(service, "complete", ask)
    writes = _patch_write(monkeypatch)

    with caplog.at_level(logging.INFO, logger=service.__name__):
        asyncio.run(service.run_turn("s-nousage", "问"))
    assert writes == [("问", "答")]
    assert "usage session=" not in caplog.text


def test_chat_model_survives_switch_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """临时切换模型只影响本轮，重新读取时不依赖当前设置，也不进入上下文。"""
    env = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(service, "stream_complete", _fake_stream([{"type": "text", "delta": "答"}]))
    monkeypatch.setattr(service, "_load_settings", lambda: SETTINGS)

    async def scenario() -> None:
        try:
            for model in ("glm-4.6", "openai/o3", None):
                events = [e async for e in service.stream_turn(env.session_id, "问", model=model)]
                assert events[-1]["assistant"]["model_id"] == (model or SETTINGS.model)
                assert "model_id" not in events[-1]["user"]
            async with env.session_factory() as db:
                rows = await service.list_messages(db, env.session_id)
                assert [schemas.message_out(r).get("model_id") for r in rows] == [
                    None,
                    "glm-4.6",
                    None,
                    "openai/o3",
                    None,
                    SETTINGS.model,
                ]
            history, _ = await service._read_history(env.session_id)
            assert len(history) == 6 and all("model_id" not in m for m in history)
        finally:
            await env.engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "m" * 201,
        "https://example.test",
        "/tmp/model",
        "tmp/model",
        "./model",
        "../model",
        "openai/",
        "openai/o3/extra",
        "openai/o..3",
        "openai/sk-12345678",
        "sk-12345678/o3",
        "openai/" + SETTINGS.api_key,
        "openai/" + "m" * 194,
        r"C:\models",
        "sk-12345678",
        "Bearer sample",
        "api_key=sample",
        SETTINGS.api_key,
    ],
)
def test_unsafe_model_is_unknown(value: str) -> None:
    """请求设置照旧，敏感或无效标识不用于消息署名。"""
    assert service._model_id(replace(SETTINGS, model=value)) is None


@pytest.mark.parametrize(
    "value",
    [
        "openai/o3",
        "google/gemini-2.5-pro",
        "qwen/qwen3-32b",
        "mistralai/mistral-small",
        "openai/" + "m" * 193,
    ],
)
def test_known_model_namespace(value: str) -> None:
    """供应商限定名原样保存，长度上限包含供应商和斜杠。"""
    assert service._model_id(replace(SETTINGS, model=value)) == value
