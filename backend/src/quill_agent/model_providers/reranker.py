"""通用 `/v1/rerank` 客户端，兼容 SiliconFlow / Jina / Cohere 协议。

直接复用随 `openai` SDK 安装的异步 HTTP 客户端（零新增依赖），关闭重定向与系统代理
继承；未启用或输入为空时遵循安全降级契约，不发起网络请求。
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

import httpx2

from quill_agent.model_providers.client import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from quill_agent.model_providers.settings import (
    RerankerSettings,
    SettingsInvalidError,
    normalize_base_url,
)

DEFAULT_TIMEOUT_SECONDS = 20.0
PROBE_TIMEOUT_SECONDS = 15.0
PROBE_QUERY = "attention mechanism"
PROBE_DOCUMENTS = (
    "Multi-head attention allows the model to jointly attend to information.",
    "Daily weather forecast for coastal cities.",
)

REDIRECT_MIN = 300
REDIRECT_MAX = 400
AUTH_STATUS_CODES = (401, 403)


@dataclass(frozen=True, slots=True)
class RerankItem:
    """重排后的一条候选，index 指向原始 documents 下标，score 为相关性得分。"""

    index: int
    score: float


@dataclass(frozen=True, slots=True)
class RerankProbeResult:
    """重排连通性探针结果：返回条数、耗时毫秒与模型名。"""

    result_count: int
    latency_ms: int
    model: str


async def rerank_documents(
    settings: RerankerSettings,
    query: str,
    documents: Sequence[str],
    *,
    top_n: int | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> list[RerankItem]:
    """对候选文档调用 `/rerank` 重排，按相关性得分降序返回。

    安全契约：
    - `documents` 为空或 `top_n == 0` 时直接返回 `[]`；
    - `not settings.configured`（未开启或配置未齐）时不发网络请求，按原序返回
      递减降权得分 `1 / (index + 1)`（受 `top_n` 截断）。
    """
    if top_n is not None and top_n < 0:
        raise ProviderConfigError("top_n 不能为负数")
    if not documents or top_n == 0:
        return []
    docs = list(documents)
    limit = len(docs) if top_n is None else min(top_n, len(docs))
    if not settings.configured:
        return _fallback_order(limit)

    base_url = _validate_base_url(settings.base_url)
    payload: dict[str, object] = {
        "model": settings.model,
        "query": query,
        "documents": docs,
        "top_n": limit,
    }
    raw = await _post_rerank(
        base_url=base_url,
        api_key=settings.api_key,
        payload=payload,
        timeout_seconds=timeout_seconds,
    )
    return _parse_results(raw, doc_count=len(docs), limit=limit)


async def probe_reranker(
    settings: RerankerSettings,
    *,
    timeout_seconds: float = PROBE_TIMEOUT_SECONDS,
) -> RerankProbeResult:
    """发两条短文档探测重排服务连通性，返回有效条数与耗时毫秒。"""
    if not settings.enabled:
        raise ProviderConfigError("重排模型未开启")
    if not settings.base_url:
        raise ProviderConfigError("重排模型地址必填")
    if not settings.model:
        raise ProviderConfigError("重排模型 ID 必填")
    if not settings.api_key:
        raise ProviderConfigError("重排模型 Key 必填")
    _validate_base_url(settings.base_url)

    started = time.perf_counter()
    items = await rerank_documents(
        settings,
        PROBE_QUERY,
        PROBE_DOCUMENTS,
        top_n=len(PROBE_DOCUMENTS),
        timeout_seconds=timeout_seconds,
    )
    if not items:
        raise ProviderResponseError("重排服务返回空结果")
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return RerankProbeResult(
        result_count=len(items),
        latency_ms=elapsed_ms,
        model=settings.model,
    )


def _fallback_order(limit: int) -> list[RerankItem]:
    """未配置重排模型时保持原序并给出单调递减降权得分。"""
    return [RerankItem(index=idx, score=1.0 / (idx + 1)) for idx in range(limit)]


def _validate_base_url(base_url: str) -> str:
    """校验并归一化重排服务基础地址。"""
    try:
        return normalize_base_url(base_url)
    except SettingsInvalidError as exc:
        raise ProviderConfigError(str(exc)) from exc


async def _post_rerank(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, object],
    timeout_seconds: float,
) -> object:
    """发送 `/rerank` POST 请求，校验状态码并解析 JSON 响应。"""
    url = f"{base_url}/rerank"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        async with httpx2.AsyncClient(
            timeout=timeout_seconds,
            follow_redirects=False,
            trust_env=False,
        ) as http_client:
            response = await http_client.post(url, json=payload, headers=headers)
    except httpx2.TimeoutException as exc:
        raise ProviderTimeoutError("重排请求超时") from exc
    except httpx2.HTTPError as exc:
        raise ProviderError("重排服务连接失败") from exc

    _check_status(response.status_code)
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderResponseError("重排响应格式错误") from exc


def _check_status(status: int) -> None:
    """按状态码映射异常，只留状态码不回显上游正文。"""
    if REDIRECT_MIN <= status < REDIRECT_MAX:
        raise ProviderError(f"地址异常（HTTP {status}）")
    if status in AUTH_STATUS_CODES:
        raise ProviderAuthError(f"重排服务凭据无效（HTTP {status}）")
    if status >= REDIRECT_MAX:
        raise ProviderError(f"HTTP {status}")


def _parse_results(raw: object, *, doc_count: int, limit: int) -> list[RerankItem]:
    """解析 results 列表，校验索引与分数并按分数降序排序。"""
    if not isinstance(raw, dict):
        raise ProviderResponseError("重排响应格式错误")
    body = cast(dict[str, object], raw)
    rows = body.get("results")
    if not isinstance(rows, list):
        raise ProviderResponseError("重排响应缺少 results")

    seen: set[int] = set()
    items: list[RerankItem] = []
    for entry in rows:
        item = _parse_item(entry, doc_count=doc_count)
        if item.index in seen:
            raise ProviderResponseError("重排响应存在重复索引")
        seen.add(item.index)
        items.append(item)
    items.sort(key=lambda item: (-item.score, item.index))
    return items[:limit]


def _parse_item(entry: object, *, doc_count: int) -> RerankItem:
    """解析单条重排结果，优先读取 relevance_score，兼容 score。"""
    if not isinstance(entry, dict):
        raise ProviderResponseError("重排响应格式错误")
    row = cast(dict[str, object], entry)
    raw_index = row.get("index")
    if isinstance(raw_index, bool) or not isinstance(raw_index, int):
        raise ProviderResponseError("重排响应索引非法")
    if not (0 <= raw_index < doc_count):
        raise ProviderResponseError("重排响应索引越界")
    raw_score = row.get("relevance_score") if "relevance_score" in row else row.get("score")
    if isinstance(raw_score, bool) or not isinstance(raw_score, int | float):
        raise ProviderResponseError("重排响应分值非法")
    return RerankItem(index=raw_index, score=float(raw_score))
