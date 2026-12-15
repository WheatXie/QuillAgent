"""OpenAI 兼容 Embedding 客户端，基于官方 openai 异步 SDK。

自动分批请求 `/v1/embeddings` 并传入 MRL `dimensions` 参数，严格按返回项 `index`
重排并校验向量维度，不自动重试也不跟随重定向，错误统一映射到 client.ProviderError
体系且不回显上游错误正文或密钥。
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass

from openai import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    DefaultAsyncHttpxClient,
    OpenAIError,
    PermissionDeniedError,
)
from openai.types import CreateEmbeddingResponse

from quill_agent.model_providers.client import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from quill_agent.model_providers.settings import (
    MAX_EMBEDDING_DIMENSIONS,
    MIN_EMBEDDING_DIMENSIONS,
    EmbeddingSettings,
    SettingsInvalidError,
    normalize_base_url,
)

DEFAULT_BATCH_SIZE = 32
DEFAULT_TIMEOUT_SECONDS = 30.0
PROBE_TIMEOUT_SECONDS = 15.0
PROBE_TEXT = "ping"

REDIRECT_MIN = 300
REDIRECT_MAX = 400


@dataclass(frozen=True, slots=True)
class EmbeddingProbeResult:
    """向量连通性探针结果：实际向量维度、耗时毫秒与模型名。"""

    dimensions: int
    latency_ms: int
    model: str


async def embed_texts(
    settings: EmbeddingSettings,
    texts: Sequence[str],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[list[float]]:
    """批量生成文本向量，严格保持输入顺序并校验输出维度。"""
    if batch_size <= 0:
        raise ProviderConfigError("批次大小必须大于 0")
    if not texts:
        return []
    base_url = _validate_settings(settings)
    items = list(texts)
    sdk = _open_client(settings, base_url, timeout_seconds=timeout_seconds)
    vectors: list[list[float]] = []
    try:
        for start in range(0, len(items), batch_size):
            batch = items[start : start + batch_size]
            batch_vectors = await _embed_batch(sdk, settings, batch)
            vectors.extend(batch_vectors)
    finally:
        await sdk.close()
    return vectors


async def probe_embedding(
    settings: EmbeddingSettings,
    *,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
) -> EmbeddingProbeResult:
    """发一条短文本探测向量服务连通性，返回实际维度与耗时毫秒。"""
    started = time.perf_counter()
    vectors = await embed_texts(
        settings,
        [PROBE_TEXT],
        batch_size=1,
        timeout_seconds=timeout_seconds,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return EmbeddingProbeResult(
        dimensions=len(vectors[0]),
        latency_ms=elapsed_ms,
        model=settings.model,
    )


def _validate_settings(settings: EmbeddingSettings) -> str:
    """校验向量配置完整性与维度范围，返回归一化基础地址。"""
    if not settings.model:
        raise ProviderConfigError("向量模型 ID 必填")
    if not settings.api_key:
        raise ProviderConfigError("向量模型 Key 必填")
    if isinstance(settings.dimensions, bool) or not (
        MIN_EMBEDDING_DIMENSIONS <= settings.dimensions <= MAX_EMBEDDING_DIMENSIONS
    ):
        raise ProviderConfigError("向量维度不合法")
    try:
        return normalize_base_url(settings.base_url)
    except SettingsInvalidError as exc:
        raise ProviderConfigError(str(exc)) from exc


def _open_client(
    settings: EmbeddingSettings,
    base_url: str,
    *,
    timeout_seconds: float,
) -> AsyncOpenAI:
    """建禁用自动重定向、代理继承与重试的异步客户端。"""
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


async def _embed_batch(
    sdk: AsyncOpenAI,
    settings: EmbeddingSettings,
    batch: list[str],
) -> list[list[float]]:
    """请求单个批次的向量，按 index 重排并逐条检查维度。"""
    try:
        raw = await sdk.embeddings.with_raw_response.create(
            model=settings.model,
            input=batch,
            dimensions=settings.dimensions,
        )
        _ensure_not_redirected(raw.status_code)
        response = raw.parse()
    except OpenAIError as exc:
        raise _provider_error(exc) from exc
    return _extract_vectors(response, expected_count=len(batch), expected_dims=settings.dimensions)


def _extract_vectors(
    response: object,
    *,
    expected_count: int,
    expected_dims: int,
) -> list[list[float]]:
    """从 SDK 响应中提取按 index 排好序且维度匹配的浮点向量列表。"""
    if not isinstance(response, CreateEmbeddingResponse):
        raise ProviderResponseError("向量响应格式错误")
    rows = response.data
    if len(rows) != expected_count:
        raise ProviderResponseError(f"向量数量不匹配：期望 {expected_count}，实际 {len(rows)}")
    ordered = sorted(rows, key=lambda item: item.index)
    if [item.index for item in ordered] != list(range(expected_count)):
        raise ProviderResponseError("向量索引不完整或重复")
    result: list[list[float]] = []
    for item in ordered:
        vector = _to_float_vector(item.embedding, expected_dims=expected_dims)
        result.append(vector)
    return result


def _to_float_vector(raw_vector: object, *, expected_dims: int) -> list[float]:
    """将单条向量转为浮点列表并严格校验维度。"""
    if not isinstance(raw_vector, list):
        raise ProviderResponseError("向量响应格式错误")
    if len(raw_vector) != expected_dims:
        raise ProviderResponseError(f"向量维度不匹配：期望 {expected_dims}，实际 {len(raw_vector)}")
    values: list[float] = []
    for entry in raw_vector:
        if isinstance(entry, bool) or not isinstance(entry, int | float):
            raise ProviderResponseError("向量元素非数值")
        values.append(float(entry))
    return values


def _ensure_not_redirected(status: int) -> None:
    """不跟随重定向，3xx 直接按地址异常报错。"""
    if REDIRECT_MIN <= status < REDIRECT_MAX:
        raise ProviderError(f"地址异常（HTTP {status}）")


def _provider_error(exc: OpenAIError) -> ProviderError:
    """将 SDK 异常映射到统一 Provider 异常体系，隐藏上游正文与凭据。"""
    if isinstance(exc, APITimeoutError):
        return ProviderTimeoutError("向量请求超时")
    if isinstance(exc, APIConnectionError):
        return ProviderError("向量服务连接失败")
    if isinstance(exc, AuthenticationError | PermissionDeniedError):
        return ProviderAuthError(f"向量服务凭据无效（HTTP {exc.status_code}）")
    if isinstance(exc, APIStatusError | APIResponseValidationError):
        return _status_error(exc.status_code)
    return ProviderError("向量服务返回错误")


def _status_error(status: int) -> ProviderError:
    """按状态码区分重定向、上游错误与结构异常。"""
    if REDIRECT_MIN <= status < REDIRECT_MAX:
        return ProviderError(f"地址异常（HTTP {status}）")
    if status >= REDIRECT_MAX:
        return ProviderError(f"HTTP {status}")
    return ProviderResponseError("向量响应格式错误")
