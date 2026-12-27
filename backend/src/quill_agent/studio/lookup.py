"""优先使用稿件本身查找。用户显式选语义时才对当前稿中新增的片段做向量化。"""

import asyncio
import math
import struct
from dataclasses import dataclass
from hashlib import sha256
from typing import TypedDict

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent.db.models import DraftVector
from quill_agent.errors import ApiError, ErrorCode
from quill_agent.model_providers import client, embeddings, settings

from . import store
from .search import DraftHit, search_draft
from .types import SearchRequest

_LENGTH = 1200
_STEP = 1080
_LIMIT = 12
_TIMEOUT = 90
# 一次主动语义查找的工作集上限。过大时保留本地字词搜索。
_MAX_BYTES = 48 * 1024 * 1024
_SQL_BATCH = 400


class Matches(TypedDict):
    """定位只对所查版本有效。计数不含每次新增的查询向量。"""

    version: int
    hits: list[DraftHit]
    reused: int
    embedded: int


@dataclass(frozen=True, slots=True)
class _Part:
    key: str
    text: str
    fingerprint: str


def _segments(rows: list[tuple[str, str]], config: settings.EmbeddingSettings) -> list[_Part]:
    prefix = f"v1\0{config.base_url.rstrip('/')}\0{config.model}\0{config.dimensions}\0"
    segments: list[_Part] = []
    for key, raw in rows:
        text = raw.strip()
        for start in range(0, len(text), _STEP):
            fragment = text[start : start + _LENGTH]
            digest = sha256((prefix + fragment).encode()).hexdigest()
            segments.append(_Part(key, fragment, digest))
            if start + _LENGTH >= len(text):
                break
    return segments


def _rank(
    parts: list[_Part], query: list[float], cache: dict[str, bytes], codec: struct.Struct
) -> list[DraftHit]:
    distances: dict[str, float] = {}
    qnorm = math.sqrt(math.sumprod(query, query))
    if not qnorm:
        raise ApiError(ErrorCode.PROVIDER_REJECTED, "查询向量为空，请使用关键词查找")
    for key, packed in cache.items():
        vector = codec.unpack(packed)
        norm = math.sqrt(math.sumprod(vector, vector))
        if norm:
            distances[key] = math.sumprod(query, vector) / (qnorm * norm)
    # 同一段有多个候选片段时，只返回最贴近问题的一段摘录。
    best: dict[str, DraftHit] = {}
    for part in sorted(parts, key=lambda p: -distances.get(p.fingerprint, -2.0)):
        if part.fingerprint not in distances or part.key in best:
            continue
        best[part.key] = {"block_id": part.key, "match": "semantic", "excerpt": part.text[:280]}
        if len(best) >= _LIMIT:
            break
    return list(best.values())


async def _cache(db: AsyncSession, file_id: str, wanted: set[str], size: int) -> dict[str, bytes]:
    rows = await db.execute(
        select(DraftVector.fingerprint, DraftVector.vector).where(DraftVector.file_id == file_id)
    )
    return {key: data for key, data in rows if key in wanted and len(data) == size}


async def _store(db: AsyncSession, file_id: str, version: int, vectors: dict[str, bytes]) -> None:
    # 等服务回复期间用户仍可修改。重新取写锁验证版本，不把慢请求的片段写进新版本。
    await store.layer(db, store.Target(file_id, "draft"), version, write=True)
    # 这是当前文稿的一份可再生缓存。只留一套模型、维度和当前内容，避免换模型后磁盘无界增长。
    sizes = await db.execute(
        select(DraftVector.fingerprint, func.length(DraftVector.vector)).where(
            DraftVector.file_id == file_id
        )
    )
    existing: set[str] = set()
    obsolete: list[str] = []
    for digest, length in sizes:
        if digest in vectors and len(vectors[digest]) == length:
            existing.add(digest)
        else:
            obsolete.append(digest)
    for i in range(0, len(obsolete), _SQL_BATCH):
        await db.execute(
            delete(DraftVector).where(
                DraftVector.file_id == file_id,
                DraftVector.fingerprint.in_(obsolete[i : i + _SQL_BATCH]),
            )
        )
    # 两个窗口可能同时生成相同向量，重新读过缓存清单再写缺失的部分。
    db.add_all(
        DraftVector(file_id=file_id, fingerprint=k, vector=vectors[k])
        for k in vectors.keys() - existing
    )
    await db.commit()


async def _semantic(
    db: AsyncSession, file_id: str, rows: list[tuple[str, str]], body: SearchRequest
) -> Matches:
    config = settings.load_retrieval_settings().embedding
    if not config.configured:
        raise ApiError(ErrorCode.MODEL_NOT_CONFIGURED, "先在设置中配置向量模型，或改用本地查找")
    codec = struct.Struct(f"<{config.dimensions}f")
    parts = _segments(rows, config)
    texts = {part.fingerprint: part.text for part in parts}
    if len(texts) * codec.size > _MAX_BYTES:
        raise ApiError(ErrorCode.LAYER_INVALID, "文稿较长，请改用本地查找")
    cache = await _cache(db, file_id, set(texts), codec.size)
    await db.rollback()
    created = [key for key in texts if key not in cache]
    reused = len(cache)
    hits: list[DraftHit] = []
    if parts:
        async with asyncio.timeout(_TIMEOUT):
            vectors = await embeddings.embed_texts(
                config, [body.query, *[texts[k] for k in created]]
            )
        for key, vector in zip(created, vectors[1:], strict=True):
            cache[key] = codec.pack(*vector)
        hits = await asyncio.to_thread(_rank, parts, vectors[0], cache, codec)
    await _store(db, file_id, body.version, cache)
    return Matches(version=body.version, hits=hits, reused=reused, embedded=len(created))


async def find(db: AsyncSession, file_id: str, body: SearchRequest) -> Matches:
    """默认本地处理，语义查找失败时明确告知，避免偷偷更换搜索逻辑。"""
    if not body.query.strip():
        raise ApiError(ErrorCode.LAYER_INVALID, "请输入要找的内容")
    target = store.Target(file_id, "draft")
    row = await store.layer(db, target, body.version)
    draft = store.as_draft(row)
    rows = [(p.id, p.text) for p in draft.blocks if p.text.strip()]
    if body.mode != "semantic":
        await db.rollback()
        results = await asyncio.to_thread(search_draft, rows, body.query, mode=body.mode)
        return Matches(version=body.version, hits=results, reused=0, embedded=0)
    try:
        return await _semantic(db, file_id, rows, body)
    except settings.SettingsError as exc:
        raise ApiError(ErrorCode.SETTINGS_UNREADABLE) from exc
    except (TimeoutError, client.ProviderTimeoutError) as exc:
        raise ApiError(ErrorCode.PROVIDER_TIMEOUT, "语义查找超时，请尝试本地查找") from exc
    except client.ProviderError as exc:
        raise ApiError(ErrorCode.PROVIDER_UNREACHABLE, "向量服务不可用，请检查检索模型") from exc
