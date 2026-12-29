"""OpenAI Chat Completions 客户端，用官方 SDK 的异步客户端。

四条调用路径都从这里走：非流式对话、流式对话、模型列表、连接测试。业务消息在这里
转成 SDK 的 ChatCompletionMessageParam，上游类型不出这个模块。
SDK 的自动重试与自动重定向都关掉：一次业务请求只发一次，Authorization 不会被带到
另一个地址。错误只留状态码与类别，不回显上游异常体、请求正文与凭据。
"""

import time
from collections.abc import AsyncGenerator, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Required, TypedDict, cast

from openai import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AsyncStream,
    AuthenticationError,
    DefaultAsyncHttpxClient,
    Omit,
    OpenAIError,
    PermissionDeniedError,
    omit,
)
from openai.types.chat import (
    ChatCompletionAssistantMessageParam,
    ChatCompletionMessageParam,
    ChatCompletionMessageToolCallUnionParam,
    ChatCompletionToolChoiceOptionParam,
    ChatCompletionToolUnionParam,
)
from openai.types.chat.chat_completion import ChatCompletion
from openai.types.chat.chat_completion_chunk import ChatCompletionChunk, ChoiceDelta
from openai.types.chat.chat_completion_message import ChatCompletionMessage
from openai.types.chat.chat_completion_message_function_tool_call import (
    ChatCompletionMessageFunctionToolCall,
)
from openai.types.completion_usage import CompletionUsage

from .settings import ModelSettings, SettingsInvalidError, normalize_base_url

# 拉列表只读一小段，等太久说明上游不通
MODELS_TIMEOUT = 15.0

# 一轮对话等模型多久。流式下这是两段数据之间允许的最长间隔
CHAT_TIMEOUT = 60.0

# 连接测试只发一条短消息，等太久没有意义
TEST_TIMEOUT = 10.0

# 3xx 一律当重定向，不跟随
REDIRECT_MIN = 300
REDIRECT_MAX = 400

# 思考过程的上游字段名。官方叫 reasoning_content，部分网关沿用 reasoning
REASONING_KEYS = ("reasoning_content", "reasoning")


class ChatMessage(TypedDict):
    """发往模型的一条纯业务消息。"""

    role: Literal["user", "assistant", "system"]
    content: str


class TokenUsage(TypedDict):
    """一次调用消耗的 token 数。上游没给整条就不出现，不补零。"""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class TextEvent(TypedDict):
    """流式响应里的一段：reasoning 是思考过程，text 是正文。"""

    type: Literal["reasoning", "text"]
    delta: str


class UsageEvent(TypedDict):
    """流式收尾时的 token 统计，只给后端记账，不发给浏览器。"""

    type: Literal["usage"]
    usage: TokenUsage


type ProviderEvent = TextEvent | UsageEvent


@dataclass(frozen=True, slots=True)
class Completion:
    """非流式的一次完整回复与 token 统计。"""

    text: str
    usage: TokenUsage | None


@dataclass(frozen=True, slots=True)
class ToolCallRequest:
    """模型发出的一条函数工具调用请求。"""

    id: str
    name: str
    arguments: str


class ToolFunctionDefinition(TypedDict):
    """OpenAI Chat Completions 标准 function tool 的函数元数据与参数 Schema。"""

    name: str
    description: str
    parameters: dict[str, Any]


class ToolDefinition(TypedDict):
    """OpenAI Chat Completions 标准的工具定义。"""

    type: Literal["function"]
    function: ToolFunctionDefinition


class ToolCallPayloadFunction(TypedDict):
    """发往上游的 assistant tool_calls 条目内的函数名与参数串。"""

    name: str
    arguments: str


class ToolCallPayload(TypedDict):
    """发往上游的 assistant tool_calls 条目。"""

    id: str
    type: Literal["function"]
    function: ToolCallPayloadFunction


class ToolChatMessage(TypedDict, total=False):
    """支持多轮工具调用的消息结构：system / user / assistant（可选 tool_calls）/ tool。"""

    role: Required[Literal["system", "user", "assistant", "tool"]]
    content: str | None
    image_png_base64: str
    tool_calls: list[ToolCallPayload]
    tool_call_id: str
    name: str


@dataclass(frozen=True, slots=True)
class ToolCompletion:
    """支持工具调用的一次模型回复：正文、思考过程、工具调用列表与 token 统计。"""

    text: str
    reasoning: str
    tool_calls: tuple[ToolCallRequest, ...]
    usage: TokenUsage | None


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


async def complete(
    settings: ModelSettings,
    messages: list[ChatMessage],
    *,
    timeout_seconds: float = CHAT_TIMEOUT,
) -> Completion:
    """发一轮非流式对话，返回助手文本与 token 统计。"""
    base_url = _chat_base_url(settings)
    client = _open(settings, base_url, timeout_seconds=timeout_seconds)
    try:
        raw = await client.chat.completions.with_raw_response.create(
            model=settings.model,
            messages=_sdk_messages(messages),
        )
        # 先看状态码：不跟重定向，3xx 要在解析响应体之前拦下
        _ensure_not_redirected(raw.status_code)
        completion = raw.parse()
    except OpenAIError as exc:
        raise _provider_error(exc) from exc
    finally:
        await client.close()
    return Completion(text=_text_of(completion), usage=_usage_of(completion.usage))


async def complete_with_tools(
    settings: ModelSettings,
    messages: Sequence[ToolChatMessage],
    *,
    tools: Sequence[ToolDefinition] | None = None,
    tool_choice: str | None = None,
    timeout_seconds: float = CHAT_TIMEOUT,
) -> ToolCompletion:
    """发一轮支持 function calling 的非流式对话，返回正文、思考过程、工具调用与用量。"""
    base_url = _chat_base_url(settings)
    client = _open(settings, base_url, timeout_seconds=timeout_seconds)
    sdk_tools: list[ChatCompletionToolUnionParam] | Omit = (
        cast(list[ChatCompletionToolUnionParam], list(tools)) if tools else omit
    )
    sdk_tool_choice: ChatCompletionToolChoiceOptionParam | Omit = (
        cast(ChatCompletionToolChoiceOptionParam, tool_choice)
        if tools and tool_choice is not None
        else omit
    )
    try:
        raw = await client.chat.completions.with_raw_response.create(
            model=settings.model,
            messages=_sdk_tool_messages(messages),
            tools=sdk_tools,
            tool_choice=sdk_tool_choice,
            max_tokens=settings.max_output_tokens
            if settings.max_output_tokens is not None
            else omit,
        )
        _ensure_not_redirected(raw.status_code)
        completion = raw.parse()
    except OpenAIError as exc:
        raise _provider_error(exc) from exc
    finally:
        await client.close()
    return _tool_completion_of(completion)


async def test_connection(
    settings: ModelSettings, *, timeout_seconds: float = TEST_TIMEOUT
) -> tuple[str, int]:
    """发一条短消息确认推理通路，返回模型回的文字与耗时毫秒。"""
    messages: list[ChatMessage] = [{"role": "user", "content": "请只回复 OK"}]
    started = time.perf_counter()
    result = await complete(settings, messages, timeout_seconds=timeout_seconds)
    return result.text, int((time.perf_counter() - started) * 1000)


async def list_models(
    settings: ModelSettings, *, timeout_seconds: float = MODELS_TIMEOUT
) -> list[str]:
    """拉上游的模型列表，只要 id。按 id 排序去重，方便前端直接铺。"""
    if not settings.api_key:
        raise ProviderConfigError("Key 必填")
    base_url = _base_url_of(settings)
    client = _open(settings, base_url, timeout_seconds=timeout_seconds)
    try:
        page = await client.models.list()
        ids = [row.id async for row in page]
    except OpenAIError as exc:
        raise _provider_error(exc) from exc
    finally:
        await client.close()
    return sorted({model_id for model_id in ids if model_id})


async def stream_complete(
    settings: ModelSettings,
    messages: list[ChatMessage],
    *,
    timeout_seconds: float = CHAT_TIMEOUT,
) -> AsyncGenerator[ProviderEvent]:
    """发一轮流式对话，边读边产出事件。

    思考取 reasoning_content（部分上游叫 reasoning），正文取 content；usage 读完时
    单独产出一次，上游没给就不产出。调用方提前退出时，流与 client 都在 finally 里关掉。
    """
    base_url = _chat_base_url(settings)
    client = _open(settings, base_url, timeout_seconds=timeout_seconds)
    try:
        try:
            stream = await client.chat.completions.create(
                model=settings.model,
                messages=_sdk_messages(messages),
                stream=True,
                stream_options={"include_usage": True},
            )
        except OpenAIError as exc:
            raise _provider_error(exc) from exc
        try:
            _ensure_not_redirected(stream.response.status_code)
            async for event in _read_stream(stream):
                yield event
        except OpenAIError as exc:
            raise _provider_error(exc) from exc
        finally:
            await stream.close()
    finally:
        await client.close()


async def _read_stream(stream: AsyncStream[ChatCompletionChunk]) -> AsyncGenerator[ProviderEvent]:
    """读完一条流，按顺序产出思考、正文与收尾的 usage。

    连接正常结束却没有 finish_reason 时按中断处理：这轮是半截的，不能当完成落库。
    """
    usage: TokenUsage | None = None
    finished = False
    async for chunk in stream:
        usage = _usage_of(chunk.usage) or usage
        for choice in chunk.choices:
            if choice.finish_reason is not None:
                finished = True
        for event in _events_of(chunk):
            yield event
    if not finished:
        raise ProviderError("上游中断")
    if usage is not None:
        yield {"type": "usage", "usage": usage}


def _open(settings: ModelSettings, base_url: str, *, timeout_seconds: float) -> AsyncOpenAI:
    """按一次调用建客户端：超时、重试、重定向都在这里定死。"""
    # SDK 默认的 async client 会跟随重定向，这里显式关掉，凭据不跨地址；
    # 同时不读系统代理，本机反代不该被系统代理截走，凭据也不经过第三方
    http_client = DefaultAsyncHttpxClient(
        timeout=timeout_seconds,
        follow_redirects=False,
        trust_env=False,
    )
    return AsyncOpenAI(
        api_key=settings.api_key,
        base_url=base_url,
        timeout=timeout_seconds,
        max_retries=0,
        http_client=http_client,
    )


def _chat_base_url(settings: ModelSettings) -> str:
    """对话类调用的基础地址：模型与 Key 必填，地址只保留反代前缀。"""
    if not settings.model:
        raise ProviderConfigError("模型 ID 必填")
    return _base_url_of(settings)


def _base_url_of(settings: ModelSettings) -> str:
    """校验 Key 与地址，返回归一化后的基础地址。"""
    if not settings.api_key:
        raise ProviderConfigError("Key 必填")
    try:
        return normalize_base_url(settings.base_url)
    except SettingsInvalidError as exc:
        raise ProviderConfigError(str(exc)) from exc


def _sdk_messages(messages: list[ChatMessage]) -> list[ChatCompletionMessageParam]:
    """业务消息逐条转成 SDK 的消息类型。"""
    params: list[ChatCompletionMessageParam] = []
    for message in messages:
        role = message["role"]
        content = message["content"]
        if role == "assistant":
            params.append({"role": "assistant", "content": content})
        elif role == "system":
            params.append({"role": "system", "content": content})
        else:
            params.append({"role": "user", "content": content})
    return params


def _text_of(completion: object) -> str:
    """取第一条候选的正文。上游回的不是对话结构就按格式错误收场。"""
    if not isinstance(completion, ChatCompletion):
        raise ProviderResponseError("响应格式错误")
    choices = completion.choices
    if not choices:
        raise ProviderResponseError("无候选回复")
    message = choices[0].message
    text = message.content if isinstance(message, ChatCompletionMessage) else None
    if not isinstance(text, str) or not text.strip():
        raise ProviderResponseError("空回复")
    return text


def _events_of(chunk: ChatCompletionChunk) -> Iterator[TextEvent]:
    """一块 delta 可能同时带思考与正文，按先思考后正文产出。"""
    if not chunk.choices:
        return
    delta = chunk.choices[0].delta
    reasoning = _reasoning_of(delta)
    if reasoning:
        yield {"type": "reasoning", "delta": reasoning}
    if delta.content:
        yield {"type": "text", "delta": delta.content}


def _sdk_tool_messages(messages: Sequence[ToolChatMessage]) -> list[ChatCompletionMessageParam]:
    """把含工具调用轨迹的业务消息转为 SDK 所需的消息列表。"""
    params: list[ChatCompletionMessageParam] = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        if role == "system":
            params.append({"role": "system", "content": content or ""})
        elif role == "user":
            if image := message.get("image_png_base64"):
                params.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": content or ""},
                            {
                                "type": "image_url",
                                "image_url": {"url": "data:image/png;base64," + image},
                            },
                        ],
                    }
                )
            else:
                params.append({"role": "user", "content": content or ""})
        elif role == "tool":
            params.append(
                {
                    "role": "tool",
                    "tool_call_id": message.get("tool_call_id") or "",
                    "content": content or "",
                }
            )
        else:
            assistant_msg: ChatCompletionAssistantMessageParam = {
                "role": "assistant",
                "content": content,
            }
            tool_calls = message.get("tool_calls")
            if tool_calls:
                assistant_msg["tool_calls"] = cast(
                    list[ChatCompletionMessageToolCallUnionParam],
                    list(tool_calls),
                )
            params.append(assistant_msg)
    return params


def _tool_calls_of(message: ChatCompletionMessage) -> tuple[ToolCallRequest, ...]:
    """提取模型返回的函数工具调用列表。"""
    parsed: list[ToolCallRequest] = []
    for call in message.tool_calls or []:
        if isinstance(call, ChatCompletionMessageFunctionToolCall):
            parsed.append(
                ToolCallRequest(
                    id=call.id,
                    name=call.function.name,
                    arguments=call.function.arguments,
                )
            )
    return tuple(parsed)


def _tool_completion_of(completion: object) -> ToolCompletion:
    """解析工具调用响应：正文与工具调用可二选一，同时为空才视为异常。"""
    if not isinstance(completion, ChatCompletion):
        raise ProviderResponseError("响应格式错误")
    if not completion.choices:
        raise ProviderResponseError("无候选回复")
    message = completion.choices[0].message
    if not isinstance(message, ChatCompletionMessage):
        raise ProviderResponseError("响应格式错误")
    text = message.content if isinstance(message.content, str) else ""
    reasoning = _extra_reasoning(message.model_extra)
    calls = _tool_calls_of(message)
    if not text.strip() and not calls:
        raise ProviderResponseError("空回复")
    return ToolCompletion(
        text=text,
        reasoning=reasoning,
        tool_calls=calls,
        usage=_usage_of(completion.usage),
    )


def _extra_reasoning(extra: Mapping[str, Any] | None) -> str:
    """从 Pydantic model_extra 里读取上游扩展的思考过程字段。"""
    if not extra:
        return ""
    for key in REASONING_KEYS:
        value = extra.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _reasoning_of(delta: ChoiceDelta) -> str:
    """思考过程：SDK 的类型里没有这个字段，上游扩展留在 model_extra。"""
    return _extra_reasoning(delta.model_extra)


def _usage_of(usage: CompletionUsage | None) -> TokenUsage | None:
    """只取三个 token 数；上游没给就返回 None。"""
    if usage is None:
        return None
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens,
    }


def _ensure_not_redirected(status: int) -> None:
    """不跟重定向，3xx 直接当地址配错。"""
    if REDIRECT_MIN <= status < REDIRECT_MAX:
        raise ProviderError(f"地址异常（HTTP {status}）")


def _provider_error(exc: OpenAIError) -> ProviderError:
    """把 SDK 异常换成统一的 Provider 错误，细节只留状态码与类别。"""
    if isinstance(exc, APITimeoutError):
        return ProviderTimeoutError("请求超时")
    if isinstance(exc, APIConnectionError):
        return ProviderError("连接失败")
    if isinstance(exc, AuthenticationError | PermissionDeniedError):
        return ProviderAuthError(f"凭据无效（HTTP {exc.status_code}）")
    if isinstance(exc, APIStatusError | APIResponseValidationError):
        return _status_error(exc.status_code)
    return ProviderError("上游返回错误")


def _status_error(status: int) -> ProviderError:
    """按状态码分重定向、上游错误与结构不对三种。"""
    if REDIRECT_MIN <= status < REDIRECT_MAX:
        return ProviderError(f"地址异常（HTTP {status}）")
    if status >= REDIRECT_MAX:
        return ProviderError(f"HTTP {status}")
    return ProviderResponseError("响应格式错误")
