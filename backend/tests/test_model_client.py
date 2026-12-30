"""模型客户端的回归测试：四条调用路径、两种 reasoning 字段、两种 usage 形状与错误面。

上游是本地起的一个 HTTP 服务，按 mode 回固定响应并记录收到的请求，因此重定向、
重试、超时、断流都能在真实 socket 上验证。
"""

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterable, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openai._models import construct_type
from openai.types.chat import ChatCompletionChunk

from quill_agent.main import app
from quill_agent.model_providers import client, settings
from quill_agent.model_providers.client import (
    ProviderAuthError,
    ProviderError,
    ProviderResponseError,
    ProviderTimeoutError,
    TokenUsage,
)
from quill_agent.model_providers.settings import ModelSettings

API_KEY = "test-key"
SECRET_MARKER = "test-secret"

STREAM_USAGE: TokenUsage = {"prompt_tokens": 21, "completion_tokens": 9, "total_tokens": 30}


def _completion(text: str) -> dict[str, Any]:
    """非流式响应体，token 数与正文都固定。"""
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
    }


def _stream_payloads(mode: str) -> list[dict[str, Any]]:
    """三种流式形状：usage 独占空 choices、usage 跟最后 choice、整条流没有 usage。"""
    if mode == "stream_usage_only":
        return [
            {"choices": [{"index": 0, "delta": {"role": "assistant"}}]},
            {"choices": [{"index": 0, "delta": {"reasoning_content": "先比整数位"}}]},
            {"choices": [{"index": 0, "delta": {"content": "9.9"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": STREAM_USAGE},
        ]
    if mode == "stream_usage_with_choice":
        return [
            {"choices": [{"index": 0, "delta": {"reasoning": "先比整数位"}}]},
            {
                "choices": [{"index": 0, "delta": {"content": "9.9"}, "finish_reason": "stop"}],
                "usage": STREAM_USAGE,
            },
        ]
    return [
        {"choices": [{"index": 0, "delta": {"content": "没有"}}]},
        {"choices": [{"index": 0, "delta": {"content": "统计"}, "finish_reason": "stop"}]},
    ]


class _Upstream(ThreadingHTTPServer):
    """按 mode 回响应的假上游。"""

    daemon_threads = True
    mode: str
    redirect_to: str
    requests: list[tuple[str, str, dict[str, str], bytes]]


class _Handler(BaseHTTPRequestHandler):
    """最小 OpenAI 兼容接口：GET /models、POST /chat/completions。"""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        """测试里不打访问日志。"""

    def log_error(self, format: str, *args: object) -> None:
        """客户端提前断开时也别往 stderr 打栈。"""

    def do_GET(self) -> None:
        """模型列表，故意带一条重复 id。"""
        self._record(b"")
        self._json(
            {
                "object": "list",
                "data": [
                    {"id": "b-model", "object": "model", "created": 1, "owned_by": "test"},
                    {"id": "a-model", "object": "model", "created": 1, "owned_by": "test"},
                    {"id": "a-model", "object": "model", "created": 1, "owned_by": "test"},
                ],
            }
        )

    def do_POST(self) -> None:
        """按 server.mode 回非流式、流式或各类错误。"""
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self._record(body)
        self._respond(self.server.mode)

    def _respond(self, mode: str) -> None:
        """把 mode 分到对应响应，正常对话是兜底。"""
        if mode == "auth":
            self._json({"error": {"message": f"invalid key {SECRET_MARKER}"}}, status=401)
            return
        if mode == "redirect":
            self._redirect(self.server.redirect_to)
            return
        if mode == "slow":
            time.sleep(0.6)
            self._json(_completion("慢"))
            return
        if mode == "flaky":
            if len(self.server.requests) == 1:
                self._json({"error": {"message": "boom"}}, status=500)
            else:
                self._json(_completion("好"))
            return
        if mode.startswith("stream"):
            self._stream(mode)
            return
        self._json(_completion("好的"))

    def _record(self, body: bytes) -> None:
        """留一份请求，断言路径、请求头与请求体。"""
        self.server.requests.append((self.command, self.path, dict(self.headers), body))

    def _json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        """回一段 JSON，带定长请求体。"""
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        """302 到另一个主机，用来确认客户端没有跟过去。"""
        body = json.dumps({"error": {"message": "moved"}}).encode()
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stream(self, mode: str) -> None:
        """按 chunked 发 SSE；stream_cut 发半条就断，用来模拟上游中断。"""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        if mode == "stream_cut":
            payload = json.dumps({"choices": [{"index": 0, "delta": {"content": "半"}}]})
            self._chunk(f"data: {payload}\n\n".encode())
            self.close_connection = True
            return
        if mode == "stream_stall":
            payload = json.dumps({"choices": [{"index": 0, "delta": {"content": "半"}}]})
            self._chunk(f"data: {payload}\n\n".encode())
            time.sleep(0.6)
            return
        if mode == "stream_clean_eof":
            payloads = [{"choices": [{"index": 0, "delta": {"content": "半"}}]}]
            done = False
        elif mode == "stream_clean_eof_usage":
            payloads = [
                {"choices": [{"index": 0, "delta": {"content": "半"}}]},
                {"choices": [], "usage": STREAM_USAGE},
            ]
            done = False
        else:
            payloads = _stream_payloads(mode)
            done = True
        for payload in payloads:
            self._chunk(b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n")
        if done:
            self._chunk(b"data: [DONE]\n\n")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def _chunk(self, data: bytes) -> None:
        """写一个 chunked 分片并立刻刷出去。"""
        self.wfile.write(f"{len(data):X}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()


@pytest.fixture
def upstream() -> Iterator[Callable[..., tuple[_Upstream, str]]]:
    """起假上游的工厂，用例结束统一关掉。"""
    servers: list[_Upstream] = []

    def start(mode: str, *, redirect_to: str = "") -> tuple[_Upstream, str]:
        server = _Upstream(("127.0.0.1", 0), _Handler)
        server.mode = mode
        server.redirect_to = redirect_to
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server, f"http://127.0.0.1:{server.server_address[1]}/v1"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _settings(base_url: str) -> ModelSettings:
    """指向假上游的一套配置。"""
    return ModelSettings(base_url=base_url, model="m", api_key=API_KEY)


def _collect(events: AsyncIterable[Any]) -> list[Any]:
    """把流式事件收成一个列表。"""

    async def run() -> list[Any]:
        return [event async for event in events]

    return asyncio.run(run())


def test_list_models_sorted_and_deduped(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """模型发现走 /models，只回 id 且排序去重。"""
    server, base_url = upstream("models")
    ids = asyncio.run(client.list_models(_settings(base_url)))
    assert ids == ["a-model", "b-model"]
    assert [request[1] for request in server.requests] == ["/v1/models"]


def test_list_models_form_is_temporary(
    upstream: Callable[..., tuple[_Upstream, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """发现模型只接受请求体里的临时配置，不跨源复用，也不写回设置。"""
    saved, url = upstream("models")
    other, target = upstream("models")
    monkeypatch.setattr(settings, "load_settings", lambda: _settings(url))
    monkeypatch.setattr(settings, "_write_raw", lambda _: pytest.fail("发现模型不能写配置"))
    api = TestClient(app)
    path = "/api/model-settings/models"
    assert api.post(path, json={}).json() == ["a-model", "b-model"]
    assert api.post(path, json={"base_url": target}).status_code == 400
    assert not other.requests
    form = {"base_url": target, "api_key": SECRET_MARKER}
    assert api.post(path, json=form).json() == ["a-model", "b-model"]
    [(_, route, headers, _)] = other.requests
    assert route == "/v1/models" and f"Bearer {SECRET_MARKER}" in headers.values()
    assert api.get(path).json() == ["a-model", "b-model"]
    monkeypatch.setattr(settings, "load_settings", lambda: pytest.fail("查询参数应先被拒绝"))
    for method in ("GET", "POST"):
        rejected = api.request(method, path, params=form, json={})
        assert rejected.status_code == 400 and SECRET_MARKER not in rejected.text
    assert len(saved.requests) == 2 and len(other.requests) == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/model-settings/models"),
        ("POST", "/api/model-settings/test"),
        ("PUT", "/api/model-settings"),
        ("POST", "/api/retrieval-settings/test"),
        ("PUT", "/api/retrieval-settings"),
    ],
)
def test_settings_validation_hides_form(method: str, path: str) -> None:
    """拒绝错误表单时不回送原始输入。"""
    response = TestClient(app).request(method, path, json=[{"api_key": SECRET_MARKER}])
    assert response.status_code == 422 and SECRET_MARKER not in response.text


def test_complete_keeps_prefix_and_returns_usage(
    upstream: Callable[..., tuple[_Upstream, str]],
) -> None:
    """非流式对话保留 base_url 前缀，返回正文与三个 token 数。"""
    server, base_url = upstream("ok")
    result = asyncio.run(client.complete(_settings(base_url), [{"role": "user", "content": "问"}]))
    assert result.text == "好的"
    assert result.usage == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    method, path, headers, body = server.requests[0]
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert {key.lower(): value for key, value in headers.items()}["authorization"] == (
        f"Bearer {API_KEY}"
    )
    assert json.loads(body)["messages"] == [{"role": "user", "content": "问"}]


def test_test_connection_returns_reply_and_elapsed(
    upstream: Callable[..., tuple[_Upstream, str]],
) -> None:
    """连接测试发一条短消息，回模型文字与耗时。"""
    _server, base_url = upstream("ok")
    reply, elapsed = asyncio.run(client.test_connection(_settings(base_url)))
    assert reply == "好的"
    assert elapsed >= 0


def test_stream_usage_only_chunk(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """usage 独占 choices 为空的末块，也要收下并放在正文之后。"""
    _server, base_url = upstream("stream_usage_only")
    events = _collect(
        client.stream_complete(_settings(base_url), [{"role": "user", "content": "问"}])
    )
    assert [event["type"] for event in events] == ["reasoning", "text", "usage"]
    assert events[0]["delta"] == "先比整数位"
    assert events[1]["delta"] == "9.9"
    assert events[2]["usage"] == STREAM_USAGE


def test_stream_usage_on_last_choice(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """最后一个 choice 同时带 usage，且 reasoning 扩展字段也认。"""
    _server, base_url = upstream("stream_usage_with_choice")
    events = _collect(
        client.stream_complete(_settings(base_url), [{"role": "user", "content": "问"}])
    )
    assert [event["type"] for event in events] == ["reasoning", "text", "usage"]
    assert events[-1]["usage"] == STREAM_USAGE


def test_stream_without_usage_still_completes(
    upstream: Callable[..., tuple[_Upstream, str]],
) -> None:
    """上游不给 usage 时照常收正文，不补零也不报错。"""
    _server, base_url = upstream("stream_no_usage")
    events = _collect(
        client.stream_complete(_settings(base_url), [{"role": "user", "content": "问"}])
    )
    assert [event["type"] for event in events] == ["text", "text"]
    assert "".join(event["delta"] for event in events) == "没有统计"


def test_auth_error_hides_body_and_key(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """401 只报状态，不回显上游错误体里的内容与 Key。"""
    _server, base_url = upstream("auth")
    with pytest.raises(ProviderAuthError) as info:
        asyncio.run(client.complete(_settings(base_url), [{"role": "user", "content": "问"}]))
    message = str(info.value)
    assert "401" in message
    assert SECRET_MARKER not in message
    assert API_KEY not in message


def test_timeout_maps_to_provider_timeout(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """上游迟迟不回，按超时错误收场。"""
    _server, base_url = upstream("slow")
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(
            client.complete(
                _settings(base_url),
                [{"role": "user", "content": "问"}],
                timeout_seconds=0.15,
            )
        )


def test_retries_are_disabled(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """500 不自动重试：假上游只该收到一次请求。"""
    server, base_url = upstream("flaky")
    with pytest.raises(ProviderError) as info:
        asyncio.run(client.complete(_settings(base_url), [{"role": "user", "content": "问"}]))
    assert "HTTP 500" in str(info.value)
    assert len(server.requests) == 1


def test_redirects_are_not_followed(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """302 不跟过去，凭据不会被带到另一个主机。"""
    target, target_base = upstream("ok")
    source, base_url = upstream("redirect", redirect_to=target_base + "/chat/completions")
    with pytest.raises(ProviderError) as info:
        asyncio.run(client.complete(_settings(base_url), [{"role": "user", "content": "问"}]))
    assert "地址异常（HTTP 302）" in str(info.value)
    with pytest.raises(ProviderError) as stream_info:
        _collect(client.stream_complete(_settings(base_url), [{"role": "user", "content": "问"}]))
    assert "地址异常（HTTP 302）" in str(stream_info.value)
    assert len(source.requests) == 2
    assert target.requests == []


def test_complete_rejects_non_json_body(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """非流式调用收到 SSE 这类非对话结构时，报格式错误而不是崩在属性访问上。"""
    _server, base_url = upstream("stream_no_usage")
    with pytest.raises(ProviderResponseError) as info:
        asyncio.run(client.complete(_settings(base_url), [{"role": "user", "content": "问"}]))
    assert "响应格式错误" in str(info.value)


def test_clean_eof_without_finish_reason_is_error(
    upstream: Callable[..., tuple[_Upstream, str]],
) -> None:
    """连接正常结束但没 finish_reason：按中断收场，不产 usage。"""
    _server, base_url = upstream("stream_clean_eof")
    received: list[dict[str, Any]] = []

    async def run() -> None:
        async for event in client.stream_complete(
            _settings(base_url), [{"role": "user", "content": "问"}]
        ):
            received.append(event)

    with pytest.raises(ProviderError) as info:
        asyncio.run(run())
    assert "上游中断" in str(info.value)
    assert [event["type"] for event in received] == ["text"]


def test_clean_eof_with_usage_is_still_error(
    upstream: Callable[..., tuple[_Upstream, str]],
) -> None:
    """即使带了 usage，没有 finish_reason 也不能当完成。"""
    _server, base_url = upstream("stream_clean_eof_usage")
    received: list[dict[str, Any]] = []

    async def run() -> None:
        async for event in client.stream_complete(
            _settings(base_url), [{"role": "user", "content": "问"}]
        ):
            received.append(event)

    with pytest.raises(ProviderError) as info:
        asyncio.run(run())
    assert "上游中断" in str(info.value)
    assert [event["type"] for event in received] == ["text"]


def test_stream_read_timeout_maps_to_provider_timeout(
    upstream: Callable[..., tuple[_Upstream, str]],
) -> None:
    """流读到一半超时，SDK 的超时被换成 ProviderTimeoutError。"""
    _server, base_url = upstream("stream_stall")
    with pytest.raises(ProviderTimeoutError):
        _collect(
            client.stream_complete(
                _settings(base_url),
                [{"role": "user", "content": "问"}],
                timeout_seconds=0.2,
            )
        )


def test_cut_stream_raises_provider_error(upstream: Callable[..., tuple[_Upstream, str]]) -> None:
    """上游发半条就断，读循环抛 ProviderError，不会当成正常完结。"""
    _server, base_url = upstream("stream_cut")
    with pytest.raises(ProviderError) as info:
        _collect(client.stream_complete(_settings(base_url), [{"role": "user", "content": "问"}]))
    assert not isinstance(info.value, ProviderTimeoutError)
    assert "连接失败" in str(info.value)


class _FakeStream:
    """假的 AsyncStream：只实现读到一半与关闭。"""

    def __init__(self) -> None:
        self.response = SimpleNamespace(status_code=200)
        self.closed = False
        self._chunks = [
            construct_type(
                type_=ChatCompletionChunk,
                value={"choices": [{"index": 0, "delta": {"content": content}}]},
            )
            for content in ("一", "二")
        ]

    def __aiter__(self) -> "_FakeStream":
        return self

    async def __anext__(self) -> object:
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0)

    async def close(self) -> None:
        self.closed = True


class _FakeClient:
    """假的 AsyncOpenAI：只实现对话创建与关闭。"""

    def __init__(self, stream: _FakeStream) -> None:
        self.closed = False
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create),
        )
        self._stream = stream

    async def _create(self, **_kwargs: object) -> _FakeStream:
        return self._stream

    async def close(self) -> None:
        self.closed = True


def test_stream_closes_stream_and_client_on_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    """调用方提前退出时，上游流与 client 都在 finally 里关掉。"""
    stream = _FakeStream()
    fake = _FakeClient(stream)
    monkeypatch.setattr(client, "_open", lambda *_args, **_kwargs: fake)

    async def run() -> object:
        events = client.stream_complete(
            _settings("http://upstream.test/v1"), [{"role": "user", "content": "问"}]
        )
        first = await events.__anext__()
        await events.aclose()
        return first

    assert asyncio.run(run()) == {"type": "text", "delta": "一"}
    assert stream.closed is True
    assert fake.closed is True
