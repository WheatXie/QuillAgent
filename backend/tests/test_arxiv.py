"""外部检索只接 MockTransport，入库走临时项目与离线解析。"""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from test_markdown_source import _drain, _isolated, _TestEnv

from quill_agent import config, main
from quill_agent.db.engine import get_session
from quill_agent.reading_doc import build_reading_doc


def _client(project: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url=f"http://test/api/projects/{project}/",
    )


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _TestEnv:
    """每例独立的项目、限流与网络。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_kw: pytest.fail("禁止真实联网"))
    env = _isolated(tmp_path, monkeypatch)

    async def session() -> AsyncIterator[AsyncSession]:
        async with env.session_factory() as db:
            yield db

    monkeypatch.setitem(main.app.dependency_overrides, get_session, session)

    return env


def test_external_consent(env: _TestEnv) -> None:
    """缺省、字符串确认、附加上下文及 URL 都不得发给外部服务。"""

    async def check() -> None:
        async with _client(env.project_id) as client:
            response = await client.post("arxiv/search", json={"query": "RAG"})
            assert response.json()["code"] == 40955
            for extra in [
                {"allow_external": "true"},
                {"context": "private"},
                {"query": "https://private"},
                {"query": "user@example.com"},
                {"query": "sk-test-not-a-real-key"},
                {"query": "127.0.0.1"},
            ]:
                body = {"query": "RAG", "allow_external": True, **extra}
                result = await client.post("arxiv/search", json=body)
                assert result.status_code == 422
                assert "private" not in result.text
        await env.engine.dispose()

    asyncio.run(check())


FEED = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:ax="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/2601.01234v2</id><title> A
   study </title><author><name>A. Writer</name></author>
<ax:doi>10.1234/abc</ax:doi><link title="pdf" href="https://private"/>
<summary>DO NOT IMPORT</summary></entry></feed>"""
QUERY = {"query": "图 neural", "allow_external": True}


def test_candidate_isolation(env: _TestEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实出站边界只看到公开关键词，候选没有本地文件。"""
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=FEED)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_kw: httpx.MockTransport(respond))

    async def check() -> None:
        async with _client(env.project_id) as client:
            result = await client.post(
                "arxiv/search",
                json=QUERY,
                headers={"Authorization": "private", "Cookie": "private"},
            )
            assert result.status_code == 200
            (item,) = result.json()["candidates"]
            assert item["title"] == "A study" and item["doi"] == "10.1234/abc"
            assert item["authors"] == ["A. Writer"]
            assert item["source_url"] == "https://arxiv.org/abs/2601.01234v2"
            assert item["license_status"] == "unknown" and item["fetched_at"]
            assert len(item["fingerprint"]) == 64 and item["candidate_id"]
            assert "private" not in result.text and "DO NOT IMPORT" not in result.text
            assert (await client.get("tree")).json()["files"] == []
        await env.engine.dispose()

    asyncio.run(check())
    (request,) = requests
    assert (
        request.method == "GET"
        and str(request.url).split("?")[0] == "https://export.arxiv.org/api/query"
    )
    assert dict(request.url.params) == {
        "search_query": "all:图 AND all:neural",
        "start": "0",
        "max_results": "5",
    }
    assert "authorization" not in request.headers and "cookie" not in request.headers


@pytest.mark.parametrize(
    "case",
    [
        "offline",
        "timeout",
        "redirect",
        "rate",
        "error",
        "invalid",
        "dtd",
        "large",
        "spoof",
        "traversal",
        "empty",
    ],
)
def test_isolated_failure(case: str, env: _TestEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """空结果正常返回，所有失败均无重试、限速且本地文件仍可读。"""
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if case == "offline":
            raise httpx.ConnectError("private")
        if case == "timeout":
            raise httpx.ReadTimeout("private")
        bodies = {
            "invalid": "<feed",
            "dtd": "<!DOCTYPE feed>" + FEED,
            "large": FEED + " " * 262144,
            "traversal": FEED.replace("2601.01234v2", "../1234567"),
            "spoof": FEED.replace("arxiv.org/abs", "private/abs"),
            "empty": '<feed xmlns="http://www.w3.org/2005/Atom"/>',
        }
        return httpx.Response(
            {"redirect": 302, "rate": 429, "error": 500}.get(case, 200),
            headers={"Location": "https://private"},
            stream=httpx.ByteStream(bodies.get(case, FEED).encode()),
        )

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_kw: httpx.MockTransport(respond))

    async def check() -> None:
        async with _client(env.project_id) as client:
            response = await client.post("arxiv/search", json=QUERY)
            if case == "empty":
                assert response.json() == {"candidates": []}
            else:
                assert response.json()["code"] == {"rate": 40957, "timeout": 40958}.get(case, 40956)
                assert "private" not in response.text
            assert (await client.post("arxiv/search", json=QUERY)).json()["code"] == 40957
            assert (await client.get("tree")).json()["files"] == []
        await env.engine.dispose()

    asyncio.run(check())
    assert len(requests) == 1


def test_confirmed_import(env: _TestEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """按项目单次确认，正式解析后能定位书目，不能定位论文正文。"""
    requests = []
    url = "https://creativecommons.org/licenses/by/4.0/"
    xml = FEED.replace("</entry>", f'<link rel="license" href="{url}"/></entry>').replace(
        "A\n   study", "A study ![img](https://private)"
    )

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(xml.encode()))

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_kw: httpx.MockTransport(respond))
    monkeypatch.setattr(main, "PROJECTS_DIR", tmp_path)

    async def check() -> None:
        async with _client(env.project_id) as client:
            (item,) = (await client.post("arxiv/search", json=QUERY)).json()["candidates"]
            assert item["license_url"] == url and item["license_status"] == "reported"
            selection = {"candidate_id": item["candidate_id"]}
            assert (await client.post("arxiv/import", json=selection)).json()["code"] == 40955
            selection["confirm_import"] = True
            other = (await client.post("http://test/api/projects", json={"name": "other"})).json()[
                "id"
            ]
            async with _client(other) as second:
                assert (await second.post("arxiv/import", json=selection)).json()["code"] == 40959
            assert (await client.get("tree")).json()["files"] == []
            result = await client.post("arxiv/import", json=selection)
            assert result.json()["status"] == "pending"
            await _drain()
            assert (await client.post("arxiv/import", json=selection)).json()["code"] == 40959
            await _check_bookmark(client, item["fingerprint"])
        await env.engine.dispose()

    asyncio.run(check())
    assert len(requests) == 1


async def _check_bookmark(client: httpx.AsyncClient, fingerprint: str) -> None:
    (row,) = (await client.get("tree")).json()["files"]
    assert row["status"] == "ready" and row["name"].endswith(".md")
    doc = (await client.get(f"http://test/api/files/{row['id']}/blocks")).json()
    reading = build_reading_doc(doc)
    start = reading.markdown.index("A study")
    (loc,) = reading.index.locate(start, start + 7)
    assert loc["quote"] == "A study" and loc["block_id"]
    assert "仅书目" in reading.markdown and fingerprint in reading.markdown
    assert "DO NOT IMPORT" not in reading.markdown and "![" not in reading.markdown


def test_shared_connection(env: _TestEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """一个项目在途等待时，另一项目直接收到限流，仍能查本地文件。"""
    monkeypatch.setattr(main, "PROJECTS_DIR", tmp_path)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def respond(_request: httpx.Request) -> httpx.Response:
        assert not entered.is_set()
        entered.set()
        await release.wait()
        return httpx.Response(200, text=FEED)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_kw: httpx.MockTransport(respond))

    async def check() -> None:
        async with _client(env.project_id) as client:
            other = (await client.post("http://test/api/projects", json={"name": "other"})).json()[
                "id"
            ]
            first = asyncio.create_task(client.post("arxiv/search", json=QUERY))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                async with _client(other) as second:
                    assert (await second.post("arxiv/search", json=QUERY)).json()["code"] == 40957
                    assert (await second.get("tree")).json()["files"] == []
            finally:
                release.set()
                assert (await first).status_code == 200
        await env.engine.dispose()

    asyncio.run(check())
