"""OpenAI Chat Completions 客户端。

只用标准库 urllib，请求放线程里跑，不阻塞事件循环；一次调用同步拿完整文本。
不跟随重定向，Authorization 不会被带到别的地址。错误信息里不带地址与凭据。
"""

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from typing import TypedDict, cast

from .settings import CHAT_PATH, ModelSettings, SettingsInvalidError, normalize_base_url

# 模型列表的路径，挂在基础地址后面
MODELS_PATH = "/models"

# 拉列表只读一小段，等太久说明上游不通
MODELS_TIMEOUT = 15.0

# 一轮对话等模型多久。同步接口，等满就报超时，不留半轮
CHAT_TIMEOUT = 60.0

# 连接测试只发一条短消息，等太久没有意义
TEST_TIMEOUT = 10.0

# 响应体上限，正常对话远小于这个数
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

# 上游错误体只读到够解析一条 message
MAX_ERROR_BYTES = 8 * 1024

# 3xx 一律当重定向错误，不跟随
REDIRECT_MIN = 300
REDIRECT_MAX = 400


class ChatMessage(TypedDict):
    """发往模型的一条消息。"""

    role: str
    content: str


class ProviderError(RuntimeError):
    """模型服务调用失败。"""


class ProviderConfigError(ProviderError):
    """配置不完整或不合法，还没发出去请求。"""


class ProviderAuthError(ProviderError):
    """上游拒绝了凭据。"""


class ProviderTimeoutError(ProviderError):
    """上游在超时时间内没有回完。"""


class ProviderResponseError(ProviderError):
    """上游回了，但结构不是预期的那套。"""


class StreamEvent(TypedDict):
    """流式响应里的一段：reasoning 是思考过程，text 是正文。"""

    type: str
    delta: str


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不让 urllib 跟随重定向，避免把 Authorization 带到另一个地址。"""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """不返回新请求，urllib 随后把 3xx 当 HTTPError 抛出。"""


def complete(
    settings: ModelSettings,
    messages: list[ChatMessage],
    *,
    timeout: float = CHAT_TIMEOUT,
) -> str:
    """发一轮非流式对话，返回助手文本。"""
    if not settings.model:
        raise ProviderConfigError("模型 ID 必填")
    if not settings.api_key:
        raise ProviderConfigError("Key 必填")
    try:
        url = normalize_base_url(settings.base_url) + CHAT_PATH
    except SettingsInvalidError as exc:
        raise ProviderConfigError(str(exc)) from exc

    request = _build_request(settings, messages, url)
    body = _send(request, timeout=timeout, api_key=settings.api_key)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProviderResponseError("响应过大")
    return _content_of(body)


def _send(request: urllib.request.Request, *, timeout: float, api_key: str) -> bytes:
    """发请求并读完响应体，把 urllib 的异常换成统一的 Provider 错误。"""
    # 每次新建 opener，线程之间不共享处理器的内部状态
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise _http_error(exc, api_key) from exc
    except TimeoutError as exc:
        raise ProviderTimeoutError("请求超时") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ProviderTimeoutError("请求超时") from exc
        raise ProviderError("连接失败") from exc
    except OSError as exc:
        raise ProviderError("连接中断") from exc


def test_connection(settings: ModelSettings, *, timeout: float = TEST_TIMEOUT) -> tuple[str, int]:
    """发一条短消息确认推理通路，返回模型回的文字与耗时毫秒。"""
    messages: list[ChatMessage] = [{"role": "user", "content": "请只回复 OK"}]
    started = time.perf_counter()
    reply = complete(settings, messages, timeout=timeout)
    return reply, int((time.perf_counter() - started) * 1000)


def _build_request(
    settings: ModelSettings,
    messages: list[ChatMessage],
    url: str,
    *,
    stream: bool = False,
) -> urllib.request.Request:
    """拼请求。请求头和请求体只在本函数与线程里出现，不写日志。"""
    payload = {"model": settings.model, "messages": messages, "stream": stream}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
        "Authorization": f"Bearer {settings.api_key}",
    }
    return urllib.request.Request(url, data=data, headers=headers, method="POST")


def list_models(settings: ModelSettings, *, timeout: float = MODELS_TIMEOUT) -> list[str]:
    """拉上游的模型列表，只要 id。按 id 排序去重，方便前端直接铺。"""
    if not settings.api_key:
        raise ProviderConfigError("Key 必填")
    try:
        url = normalize_base_url(settings.base_url) + MODELS_PATH
    except SettingsInvalidError as exc:
        raise ProviderConfigError(str(exc)) from exc

    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {settings.api_key}",
        },
        method="GET",
    )
    body = _send(request, timeout=timeout, api_key=settings.api_key)
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ProviderResponseError("列表格式错误") from exc
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ProviderResponseError("列表格式错误")
    ids = [
        row["id"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
    ]
    return sorted(set(ids))


def _stream_lines(request: urllib.request.Request, timeout: float, api_key: str) -> Iterator[bytes]:
    """打开流式响应，逐行吐出原始字节，遇到 [DONE] 收手。

    错误统一在这里翻译成 Provider* 异常，读循环本身不关心传输细节。
    """
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            for raw in response:
                if raw.decode("utf-8", "replace").strip().startswith("data: [DONE]"):
                    return
                yield raw
    except urllib.error.HTTPError as exc:
        raise _http_error(exc, api_key) from exc
    except TimeoutError as exc:
        raise ProviderTimeoutError("请求超时") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ProviderTimeoutError("请求超时") from exc
        raise ProviderError("连接失败") from exc
    except OSError as exc:
        raise ProviderError("连接中断") from exc


def _sse_chunk(raw: bytes) -> dict[str, object] | None:
    """一行 SSE 转成 JSON 对象；注释行、坏行与非对象都给 None。"""
    line = raw.decode("utf-8", "replace").strip()
    if not line.startswith("data:"):
        return None
    try:
        chunk: object = json.loads(line[len("data:") :].strip())
    except json.JSONDecodeError:
        return None
    return cast(dict[str, object], chunk) if isinstance(chunk, dict) else None


def _delta_of(chunk: dict[str, object]) -> dict[str, object] | None:
    """取 choices[0].delta；结构不对就是这一块没有内容。"""
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = cast(list[object], choices)[0]
    if not isinstance(first, dict):
        return None
    delta = cast(dict[str, object], first).get("delta")
    return cast(dict[str, object], delta) if isinstance(delta, dict) else None


def _events_of(delta: dict[str, object]) -> Iterator[StreamEvent]:
    """一块 delta 可能同时带思考与正文，按先思考后正文的顺序产出。"""
    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        yield {"type": "reasoning", "delta": reasoning}
    text = delta.get("content")
    if isinstance(text, str) and text:
        yield {"type": "text", "delta": text}


def stream_complete(
    settings: ModelSettings,
    messages: list[ChatMessage],
    *,
    timeout: float = CHAT_TIMEOUT,
    should_stop: Callable[[], bool] | None = None,
) -> Iterator[StreamEvent]:
    """发一轮流式对话，边读边产出事件。

    只解析标准 SSE 的 data 行；思考过程取 reasoning_content（部分上游叫 reasoning），
    没有就只产正文。客户端断开时由 should_stop 让循环收手。
    """
    if not settings.model:
        raise ProviderConfigError("模型 ID 必填")
    if not settings.api_key:
        raise ProviderConfigError("Key 必填")
    try:
        url = normalize_base_url(settings.base_url) + CHAT_PATH
    except SettingsInvalidError as exc:
        raise ProviderConfigError(str(exc)) from exc

    request = _build_request(settings, messages, url, stream=True)
    for raw in _stream_lines(request, timeout, settings.api_key):
        if should_stop is not None and should_stop():
            return
        chunk = _sse_chunk(raw)
        if chunk is None:
            continue
        delta = _delta_of(chunk)
        if delta is None:
            continue
        yield from _events_of(delta)


def _content_of(body: bytes) -> str:
    """从 Chat Completions 响应里取 choices[0].message.content。"""
    try:
        payload: object = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProviderResponseError("响应格式错误") from exc
    if not isinstance(payload, dict):
        raise ProviderResponseError("响应格式错误")
    data = cast(dict[str, object], payload)
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderResponseError("无候选回复")
    first = cast(list[object], choices)[0]
    if not isinstance(first, dict):
        raise ProviderResponseError("响应格式错误")
    message = cast(dict[str, object], first).get("message")
    if not isinstance(message, dict):
        raise ProviderResponseError("无消息内容")
    text = _text_of(cast(dict[str, object], message).get("content"))
    if not text.strip():
        raise ProviderResponseError("空回复")
    return text


def _text_of(content: object) -> str:
    """content 可能是字符串，也可能是分段数组，只拼文字段。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in cast(list[object], content):
            if not isinstance(item, dict):
                continue
            text = cast(dict[str, object], item).get("text")
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts)
    return ""


def _http_error(exc: urllib.error.HTTPError, api_key: str) -> ProviderError:
    """把上游状态码换成可展示的错误，细节里不留凭据。"""
    detail = _detail_of(exc, api_key)
    suffix = f"：{detail}" if detail else ""
    if exc.code in (401, 403):
        return ProviderAuthError(f"凭据无效（HTTP {exc.code}）")
    if REDIRECT_MIN <= exc.code < REDIRECT_MAX:
        return ProviderError(f"地址异常（HTTP {exc.code}）")
    return ProviderError(f"HTTP {exc.code}{suffix}")


def _detail_of(exc: urllib.error.HTTPError, api_key: str) -> str:
    """从错误体里取一条 message，抹掉可能回显的凭据再截断。"""
    try:
        raw = exc.read(MAX_ERROR_BYTES)
    except OSError:
        return ""
    try:
        payload: object = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    error = cast(dict[str, object], payload).get("error")
    message: object = error.get("message") if isinstance(error, dict) else error
    if not isinstance(message, str):
        return ""
    return _scrub(" ".join(message.split()), api_key)[:160]


def _scrub(text: str, api_key: str) -> str:
    """抹掉文本里的 Key 与 Bearer 头样式。"""
    if api_key:
        text = text.replace(api_key, "[已隐藏]")
    return re.sub(r"(?i)bearer\s+\S+", "Bearer [已隐藏]", text)
