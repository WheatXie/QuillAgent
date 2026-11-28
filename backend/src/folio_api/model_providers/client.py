"""OpenAI Chat Completions 客户端。

只用标准库 urllib，请求放线程里跑，不阻塞事件循环；一次调用同步拿完整文本。
不跟随重定向，Authorization 不会被带到别的地址。错误信息里不带地址与凭据。
"""

import json
import re
import time
import urllib.error
import urllib.request
from typing import TypedDict, cast

from .settings import CHAT_PATH, ModelSettings, SettingsInvalidError, normalize_base_url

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
        raise ProviderConfigError("还没有填模型 ID")
    if not settings.api_key:
        raise ProviderConfigError("还没有填 API Key")
    try:
        url = normalize_base_url(settings.base_url) + CHAT_PATH
    except SettingsInvalidError as exc:
        raise ProviderConfigError(str(exc)) from exc

    request = _build_request(settings, messages, url)
    body = _send(request, timeout=timeout, api_key=settings.api_key)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ProviderResponseError("模型返回内容过大")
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
        raise ProviderTimeoutError(f"模型服务超过 {timeout:.0f} 秒没有响应") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ProviderTimeoutError(f"模型服务超过 {timeout:.0f} 秒没有响应") from exc
        raise ProviderError("连不上模型服务，检查 API 基础地址") from exc
    except OSError as exc:
        raise ProviderError("模型服务连接中断") from exc


def test_connection(settings: ModelSettings, *, timeout: float = TEST_TIMEOUT) -> int:
    """发一条短消息确认推理通路，返回耗时毫秒。"""
    messages: list[ChatMessage] = [{"role": "user", "content": "请只回复 OK"}]
    started = time.perf_counter()
    complete(settings, messages, timeout=timeout)
    return int((time.perf_counter() - started) * 1000)


def _build_request(
    settings: ModelSettings,
    messages: list[ChatMessage],
    url: str,
) -> urllib.request.Request:
    """拼请求。请求头和请求体只在本函数与线程里出现，不写日志。"""
    payload = {"model": settings.model, "messages": messages, "stream": False}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {settings.api_key}",
    }
    return urllib.request.Request(url, data=data, headers=headers, method="POST")


def _content_of(body: bytes) -> str:
    """从 Chat Completions 响应里取 choices[0].message.content。"""
    try:
        payload: object = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProviderResponseError("模型服务返回的不是 JSON") from exc
    if not isinstance(payload, dict):
        raise ProviderResponseError("模型服务返回的结构不对")
    data = cast(dict[str, object], payload)
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderResponseError("模型服务没有返回候选回复")
    first = cast(list[object], choices)[0]
    if not isinstance(first, dict):
        raise ProviderResponseError("模型服务返回的结构不对")
    message = cast(dict[str, object], first).get("message")
    if not isinstance(message, dict):
        raise ProviderResponseError("模型服务没有返回消息内容")
    text = _text_of(cast(dict[str, object], message).get("content"))
    if not text.strip():
        raise ProviderResponseError("模型返回了空回复")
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
        return ProviderAuthError(f"模型服务拒绝了凭据（HTTP {exc.code}）{suffix}")
    if REDIRECT_MIN <= exc.code < REDIRECT_MAX:
        return ProviderError(f"模型服务返回重定向（HTTP {exc.code}），地址可能配错")
    return ProviderError(f"模型服务返回 HTTP {exc.code}{suffix}")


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
