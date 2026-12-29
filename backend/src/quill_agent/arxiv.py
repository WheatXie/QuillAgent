"""仅处理用户单次提交的 arXiv 关键词，和项目上下文、模型工具分离。"""

import asyncio
import re
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from secrets import token_urlsafe
from typing import Literal
from xml.etree import ElementTree as ET

import httpx
from pydantic import BaseModel, StrictBool, field_validator

from . import config
from .errors import ApiError, ErrorCode

try:
    import fcntl
except ImportError:
    fcntl = None


class Search(BaseModel, extra="forbid"):
    """单行检索词，拒绝链接、路径、常见凭据与额外上下文字段。"""

    query: str
    allow_external: StrictBool = False

    @field_validator("query")
    @classmethod
    def keywords(cls, value: str) -> str:
        """只接受主题词，不接收任意 arXiv 查询语言或 URL。"""
        if not re.fullmatch(r"[\w \-+,.]{1,160}", value) or not any(c.isalnum() for c in value):
            raise ValueError
        if re.search(
            r"(?i)\b(bearer\b|password\b|token\b|api[_ -]?key|sk-|ghp_|github_pat_|www\.)"
            r"|[\w-]\.[a-z]{2,}\b|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b|[a-z0-9_-]{40}",
            value,
        ):
            raise ValueError
        return " ".join(value.split())


_LIMIT = 5
_MAX_BYTES = 256 * 1024
_ATOM = "{http://www.w3.org/2005/Atom}"
_AX = "{http://arxiv.org/schemas/atom}"
_SOURCE = re.compile(
    r"https?://arxiv\.org/abs/((?:[0-9]{4}\.[0-9]{4,5}|[a-zA-Z][a-zA-Z\-]{0,30}(?:\.[a-zA-Z]{2})?/[0-9]{7})(?:v[1-9][0-9]{0,3})?)"
)
_LICENSE = re.compile(
    r"https?://(?:creativecommons\.org/(?:licenses/by(?:-nc)?(?:-sa|-nd)?|publicdomain/zero)/[1-4]\.0|arxiv\.org/licenses/nonexclusive-distrib/1\.0)/?"
)


class Bibliography(BaseModel):
    """仅收录书目字段，许可链接是上游声明，并未核验权限。"""

    arxiv_id: str
    source_url: str
    title: str
    authors: list[str]
    doi: str | None
    license_status: Literal["unknown", "reported"]
    license_url: str | None


class Candidate(Bibliography):
    """指纹只覆盖规范化书目和许可，同一内容再次获取时保持一致。"""

    candidate_id: str
    fetched_at: datetime
    fingerprint: str


def _field(value: str | None, limit: int) -> str:
    text = " ".join((value or "").split())
    if not text or len(text) > limit or not text.isprintable():
        raise ValueError
    return text


def _entry(entry: ET.Element, fetched: datetime) -> Candidate:
    source = _SOURCE.fullmatch(_field(entry.findtext(_ATOM + "id"), 128))
    authors = entry.findall(_ATOM + "author")
    if not source or not authors:
        raise ValueError
    doi = entry.findtext(_AX + "doi")
    license_url = next(
        (
            node.get("href")
            for node in entry.findall(_ATOM + "link")
            if node.get("rel") == "license" and _LICENSE.fullmatch(node.get("href", ""))
        ),
        None,
    )
    data = Bibliography(
        arxiv_id=source[1],
        source_url="https://arxiv.org/abs/" + source[1],
        title=_field(entry.findtext(_ATOM + "title"), 1024),
        authors=[_field(author.findtext(_ATOM + "name"), 200) for author in authors],
        doi=_field(doi, 256) if doi else None,
        license_status="reported" if license_url else "unknown",
        license_url=license_url,
    )
    return Candidate(
        **data.model_dump(),
        candidate_id=token_urlsafe(24),
        fetched_at=fetched,
        fingerprint=sha256(data.model_dump_json().encode()).hexdigest(),
    )


@contextmanager
def _slot() -> Iterator[None]:
    """共享数据目录内只允许单连接，结束后至少间隔 3 秒；不支持文件锁时保持离线。"""
    if fcntl is None:
        raise ApiError(ErrorCode.ARXIV_UNAVAILABLE)
    cooldown = 3
    with (config.DATA_DIR / "arxiv.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ApiError(ErrorCode.ARXIV_LIMIT) from None
        lock.seek(0)
        if float(lock.read(32) or 0) > time.time():
            raise ApiError(ErrorCode.ARXIV_LIMIT)
        try:
            yield
        except ApiError as exc:
            if exc.code == ErrorCode.ARXIV_LIMIT:
                cooldown = 60
            raise
        finally:
            lock.truncate(0)
            lock.write(str(time.time() + cooldown))
            lock.flush()


async def _fetch(query: str) -> bytes:
    # 直接使用传输层，禁用代理、自动跳转、Cookie 和请求 URL 日志。
    request = httpx.Request(
        "GET",
        "https://export.arxiv.org/api/query",
        params={
            "search_query": " AND ".join("all:" + word for word in query.split()),
            "start": 0,
            "max_results": _LIMIT,
        },
        headers={
            "Accept": "application/atom+xml",
            "Accept-Encoding": "identity",
            "User-Agent": "Folio/1.0",
        },
    )
    async with httpx.AsyncHTTPTransport(trust_env=False, retries=0) as transport:
        response = await transport.handle_async_request(request)
        try:
            if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
                raise ApiError(ErrorCode.ARXIV_LIMIT)
            if (
                response.status_code != httpx.codes.OK
                or response.headers.get("content-encoding", "identity") != "identity"
            ):
                raise ValueError
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > _MAX_BYTES:
                    raise ValueError
                data.extend(chunk)
            return bytes(data)
        finally:
            await response.aclose()


async def search(project_id: str, query: str) -> list[Candidate]:
    """一次只取首屏，不跟随 Atom 链接。"""
    try:
        with _slot():
            async with asyncio.timeout(10):
                xml = (await _fetch(query)).decode("utf-8")
        if "<!DOCTYPE" in xml or "\x00" in xml:
            raise ValueError
        root = ET.fromstring(xml)
        entries = root.findall(_ATOM + "entry")
        if root.tag != _ATOM + "feed" or len(entries) > _LIMIT:
            raise ValueError
        fetched = datetime.now(UTC)
        items = [_entry(entry, fetched) for entry in entries]
        _remember(project_id, items)
        return items
    except (TimeoutError, httpx.TimeoutException):
        raise ApiError(ErrorCode.ARXIV_TIMEOUT) from None
    except (OSError, httpx.HTTPError, ET.ParseError, ValueError):
        raise ApiError(ErrorCode.ARXIV_UNAVAILABLE) from None


class Selection(BaseModel, extra="forbid"):
    """每次只接收服务端生成的一个候选句柄。"""

    candidate_id: str
    confirm_import: StrictBool = False


_TTL_SECONDS = 600
_CAPACITY = 128
_pending: OrderedDict[tuple[str, str], tuple[float, Candidate]] = OrderedDict()


def _remember(project_id: str, items: list[Candidate]) -> None:
    deadline = time.monotonic() + _TTL_SECONDS
    for item in items:
        _pending[project_id, item.candidate_id] = (deadline, item)
        if len(_pending) > _CAPACITY:
            _pending.popitem(last=False)


def claim(project_id: str, body: Selection) -> Candidate:
    """同一单机进程内一次性消费，重启、超时、跨项目或重放一律失效。"""
    if not body.confirm_import:
        raise ApiError(ErrorCode.ARXIV_CONSENT)
    value = _pending.pop((project_id, body.candidate_id), None)
    if not value or time.monotonic() >= value[0]:
        raise ApiError(ErrorCode.ARXIV_EXPIRED)
    return value[1]


def _literal(text: str) -> str:
    text = re.sub(r"([\\\[\]<>*_`~|&])", r"\\\1", text)
    text = re.sub(r"(?i)\b(https?|ftp):", r"\1\\:", text)
    return re.sub(r"(?i)\bwww\.", r"www\\.", text)


def metadata(item: Candidate) -> bytes:
    """单行外部字段只作文字，禁止插入标题、图片、链接和原始 HTML。"""
    return (
        "# arXiv 仅书目信息（未获取摘要和全文）\n\n"
        f"题名：{_literal(item.title)}\n\n"
        f"作者：{_literal('、'.join(item.authors))}\n\n"
        f"DOI：{_literal(item.doi or '未提供')}\n\n"
        f"出处：{item.source_url}\n\n"
        f"获取时间：{item.fetched_at.isoformat()}\n\n"
        f"全文许可（未经核验）：{item.license_url or '未知'}\n\n"
        f"书目指纹（SHA-256）：{item.fingerprint}\n"
    ).encode()
