"""2025-11-25 Streamable HTTP 的 JSON 子集；不启动进程、不提供客户端能力。"""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

import httpx

from quill_agent.errors import ApiError, ErrorCode

_VERSION = "2025-11-25"
_TIMEOUT = 5
_MAX_CHARS = 8192
_MAX_BYTES = 64 * 1024
_MAX_PAGES = 4
_MAX_ACTIVE = 4
_slots = asyncio.Semaphore(_MAX_ACTIVE)

type Object = dict[str, Any]


def _unique(pairs: list[tuple[str, object]]) -> Object:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


async def _result(response: httpx.Response, request_id: int) -> Object:
    media = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if (
        response.status_code != httpx.codes.OK
        or media != "application/json"
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        raise ValueError
    body = bytearray()
    async for part in response.aiter_bytes():
        if len(body) + len(part) > _MAX_BYTES:
            raise ApiError(ErrorCode.MCP_LIMIT)
        body.extend(part)
    data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    if (
        not isinstance(data, dict)
        or data.keys() != {"jsonrpc", "id", "result"}
        or data["jsonrpc"] != "2.0"
        or type(data["id"]) is not int
        or data["id"] != request_id
        or not isinstance(data["result"], dict)
    ):
        raise ValueError
    return data["result"]


class Connection:
    """一次发现或调用独占一次协议会话。"""

    def __init__(self, client: httpx.AsyncClient, port: int) -> None:
        self.client = client
        self.url = f"http://127.0.0.1:{port}/mcp"
        self.next_id = 0
        self.headers = {
            "accept": "application/json, text/event-stream",
            "accept-encoding": "identity",
        }

    async def rpc(self, method: str, params: Object) -> Object:
        """拒绝非应答消息、批量和服务端请求。"""
        self.next_id += 1
        data: Object = {"jsonrpc": "2.0", "method": method, "params": params}
        notify = method == "notifications/initialized"
        if not notify:
            data["id"] = self.next_id
        self.client.cookies.clear()
        async with self.client.stream(
            "POST", self.url, headers=self.headers, json=data
        ) as response:
            if notify:
                if response.status_code != httpx.codes.ACCEPTED:
                    raise ValueError
                return {}
            if method == "initialize" and (sid := response.headers.get("mcp-session-id")):
                if not re.fullmatch(r"[!-~]{1,128}", sid):
                    raise ValueError
                self.headers["mcp-session-id"] = sid
            return await _result(response, self.next_id)

    async def initialize(self) -> None:
        """确认版本和工具能力后才通知服务端。"""
        result = await self.rpc(
            "initialize",
            {
                "protocolVersion": _VERSION,
                "capabilities": {},
                "clientInfo": {"name": "Folio", "version": "1"},
            },
        )
        caps = result.get("capabilities")
        info = result.get("serverInfo")
        if (
            result.get("protocolVersion") != _VERSION
            or not isinstance(caps, dict)
            or not isinstance(caps.get("tools"), dict)
            or not isinstance(info, dict)
            or not all(isinstance(info.get(field), str) for field in ("name", "version"))
        ):
            raise ValueError
        self.headers["mcp-protocol-version"] = _VERSION
        await self.rpc("notifications/initialized", {})

    async def listing(self) -> AsyncIterator[Object]:
        """有限翻页，不把游标传给应用或沿用到下次发现。"""
        params: Object = {}
        for _ in range(_MAX_PAGES):
            page = await self.rpc("tools/list", params)
            if not isinstance(page.get("tools"), list):
                raise ValueError
            for tool in page["tools"]:
                if not isinstance(tool, dict):
                    raise ValueError
                yield tool
            cursor = page.get("nextCursor")
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor:
                raise ValueError
            params = {"cursor": cursor}
        raise ApiError(ErrorCode.MCP_LIMIT)

    async def call(self, name: str, arguments: dict[str, object]) -> str:
        """仅投影纯文本，拒绝错误、资源、附加请求和混合内容。"""
        result = await self.rpc("tools/call", {"name": name, "arguments": arguments})
        content = result.get("content")
        if (
            result.get("isError", False) is not False
            or not isinstance(content, list)
            or not content
            or result.keys() - {"content", "isError", "structuredContent", "_meta"}
        ):
            raise ValueError
        parts = []
        for item in content:
            if (
                not isinstance(item, dict)
                or item.get("type") != "text"
                or not isinstance(item.get("text"), str)
            ):
                raise ValueError
            parts.append(item["text"])
        text = "\n".join(parts)
        if len(text) > _MAX_CHARS:
            raise ApiError(ErrorCode.MCP_LIMIT)
        text.encode("utf-8")
        return text

    async def close(self) -> None:
        """尽力释放服务端会话，清理失败不改变已知调用结果。"""
        if "mcp-session-id" in self.headers:
            self.client.cookies.clear()
            with suppress(httpx.HTTPError, httpx.InvalidURL, OSError, RuntimeError, ValueError):
                async with (
                    asyncio.timeout(0.25),
                    self.client.stream("DELETE", self.url, headers=self.headers),
                ):
                    return


@asynccontextmanager
async def connect(port: int) -> AsyncIterator[Connection]:
    """总时限覆盖握手、目录、调用。无排队、重试、代理或重定向。"""
    if _slots.locked():
        raise ApiError(ErrorCode.MCP_LIMIT)
    try:
        async with (
            _slots,
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(trust_env=False),
                trust_env=False,
                follow_redirects=False,
                timeout=_TIMEOUT,
            ) as client,
        ):
            connection = Connection(client, port)
            try:
                async with asyncio.timeout(_TIMEOUT):
                    await connection.initialize()
                    yield connection
            finally:
                await connection.close()
    except (TimeoutError, httpx.TimeoutException):
        raise ApiError(ErrorCode.MCP_LIMIT, "timeout") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, RuntimeError, OverflowError, OSError):
        raise ApiError(ErrorCode.MCP_UNAVAILABLE) from None
