"""检索模型配置、Embedding / Reranker 客户端与设置路由的纯离线测试。"""

from __future__ import annotations

import asyncio
import json
import stat
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from quill_agent import config
from quill_agent.main import app
from quill_agent.model_providers import embeddings, reranker, settings
from quill_agent.model_providers.client import (
    ProviderAuthError,
    ProviderConfigError,
    ProviderError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from quill_agent.model_providers.settings import (
    EmbeddingSettings,
    EmbeddingUpdate,
    RerankerSettings,
    RerankerUpdate,
    SettingsInvalidError,
)

EMB_KEY = "sk-emb-secret-value"
RR_KEY = "sk-rr-secret-value"
CHAT_KEY = "sk-chat-secret-value"
UPSTREAM_LEAK = "upstream-secret-marker"


class _MockRetrievalServer(ThreadingHTTPServer):
    """本地假上游：同时支持 /v1/embeddings 与 /v1/rerank。"""

    daemon_threads = True
    mode: str
    redirect_to: str
    return_dims: int | None
    requests: list[tuple[str, str, dict[str, str], bytes]]


class _RetrievalHandler(BaseHTTPRequestHandler):
    """模拟 SiliconFlow / OpenAI 兼容的 Embedding 与 Rerank 接口。"""

    protocol_version = "HTTP/1.1"
    server: _MockRetrievalServer

    def log_message(self, format: str, *args: object) -> None:
        """测试静默访问日志。"""

    def do_POST(self) -> None:
        """记录请求并按 mode 与路径返回固定响应。"""
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.requests.append((self.command, self.path, dict(self.headers), body))
        mode = self.server.mode
        if mode == "auth":
            self._json({"error": {"message": f"bad key {UPSTREAM_LEAK}"}}, status=401)
            return
        if mode == "error500":
            self._json({"error": {"message": f"boom {UPSTREAM_LEAK}"}}, status=500)
            return
        if mode == "redirect":
            self._redirect(self.server.redirect_to)
            return
        if mode == "slow":
            time.sleep(0.5)
        if self.path.endswith("/embeddings"):
            self._handle_embeddings(json.loads(body), mode)
            return
        if self.path.endswith("/rerank"):
            self._handle_rerank(json.loads(body), mode)
            return
        self._json({"error": "not found"}, status=404)

    def _handle_embeddings(self, payload: dict[str, Any], mode: str) -> None:
        """返回向量列表；支持乱序 index、维度漂移与非法结构。"""
        if mode == "bad_json":
            self._raw(b"not-json", content_type="text/plain")
            return
        inputs = payload["input"]
        dims = self.server.return_dims or int(payload.get("dimensions") or 4)
        rows = [
            {
                "object": "embedding",
                "index": idx,
                "embedding": [float(idx + 1)] + [0.0] * (dims - 1),
            }
            for idx in range(len(inputs))
        ]
        if mode == "reverse_order":
            rows.reverse()
        self._json(
            {
                "object": "list",
                "model": payload["model"],
                "data": rows,
                "usage": {"prompt_tokens": len(inputs), "total_tokens": len(inputs)},
            }
        )

    def _handle_rerank(self, payload: dict[str, Any], mode: str) -> None:
        """返回重排结果，故意不按分数顺序以验证客户端排序。"""
        if mode == "bad_json":
            self._raw(b"not-json", content_type="text/plain")
            return
        if mode == "bad_index":
            self._json({"results": [{"index": 99, "relevance_score": 0.9}]})
            return
        docs: list[str] = payload["documents"]
        results = [
            {
                "index": idx,
                "relevance_score": round(0.1 + 0.25 * ((idx + 1) % max(len(docs), 1)), 4),
            }
            for idx in range(len(docs))
        ]
        if mode == "score_alias":
            results = [
                {"index": item["index"], "score": item["relevance_score"]} for item in results
            ]
        self._json({"id": "rr-test", "results": results})

    def _json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        """发送定长 JSON 响应。"""
        data = json.dumps(payload, ensure_ascii=False).encode()
        self._raw(data, status=status, content_type="application/json")

    def _raw(self, data: bytes, *, status: int = 200, content_type: str) -> None:
        """发送定长原始字节响应。"""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location: str) -> None:
        """返回 302 重定向，检验客户端绝不跟随。"""
        data = b'{"error": "moved"}'
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def mock_upstream() -> Iterator[Callable[..., tuple[_MockRetrievalServer, str]]]:
    """启动本地假上游的工厂 fixture。"""
    servers: list[_MockRetrievalServer] = []

    def start(
        mode: str = "ok",
        *,
        redirect_to: str = "",
        return_dims: int | None = None,
    ) -> tuple[_MockRetrievalServer, str]:
        server = _MockRetrievalServer(("127.0.0.1", 0), _RetrievalHandler)
        server.mode = mode
        server.redirect_to = redirect_to
        server.return_dims = return_dims
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server, f"http://127.0.0.1:{server.server_address[1]}/v1"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """隔离 QUILL_DATA_DIR，确保不碰宿主机真实设置文件。"""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


def test_legacy_file_loads_default_retrieval_and_preserves_both_sections(
    isolated_data_dir: Path,
) -> None:
    """旧设置文件无 retrieval 子键时返回默认空配置，且 Chat 与 Retrieval 保存互不覆盖。"""
    legacy_file = isolated_data_dir / settings.SETTINGS_FILE
    legacy_file.write_text(
        json.dumps(
            {
                "base_url": "https://chat.example.com/v1",
                "model": "gpt-4o-mini",
                "api_key": CHAT_KEY,
            }
        ),
        encoding="utf-8",
    )

    loaded = settings.load_retrieval_settings()
    assert loaded.embedding == EmbeddingSettings("", "", "", 1024)
    assert loaded.embedding.configured is False
    assert loaded.reranker == RerankerSettings("", "", "", False)
    assert loaded.reranker.configured is False

    saved = settings.save_retrieval_settings(
        embedding=EmbeddingUpdate(
            base_url="https://api.siliconflow.cn/v1/",
            model="Qwen/Qwen3-Embedding-8B",
            api_key=EMB_KEY,
            dimensions=1024,
        ),
        reranker=RerankerUpdate(
            enabled=True,
            base_url="https://api.siliconflow.cn/v1",
            model="Qwen/Qwen3-Reranker-8B",
            api_key=None,
        ),
    )
    assert saved.embedding.configured is True
    assert saved.embedding.base_url == "https://api.siliconflow.cn/v1"
    assert saved.reranker.configured is True
    assert saved.reranker.api_key == EMB_KEY

    mode = stat.S_IMODE(legacy_file.stat().st_mode)
    assert mode == 0o600

    chat_after_retrieval = settings.load_settings()
    assert chat_after_retrieval.base_url == "https://chat.example.com/v1"
    assert chat_after_retrieval.model == "gpt-4o-mini"
    assert chat_after_retrieval.api_key == CHAT_KEY

    settings.save_settings(
        base_url="https://chat.example.com/v1",
        model="gpt-4.1",
        api_key=None,
    )
    retrieval_after_chat = settings.load_retrieval_settings()
    assert retrieval_after_chat == saved
    assert settings.load_settings().api_key == CHAT_KEY


def test_same_origin_key_reuse_and_cross_origin_clearing(isolated_data_dir: Path) -> None:
    """同源保存沿用旧 Key，跨源清空 Key；Reranker 仅在同源时复用 Embedding Key。"""
    _ = isolated_data_dir
    settings.save_retrieval_settings(
        embedding=EmbeddingUpdate(
            base_url="https://api.siliconflow.cn/v1",
            model="Qwen/Qwen3-Embedding-8B",
            api_key=EMB_KEY,
            dimensions=1024,
        ),
        reranker=RerankerUpdate(
            enabled=True,
            base_url="https://api.siliconflow.cn/v1",
            model="Qwen/Qwen3-Reranker-8B",
            api_key="",
        ),
    )
    first = settings.load_retrieval_settings()
    assert first.reranker.api_key == EMB_KEY

    same_origin_update = settings.save_retrieval_settings(
        embedding=EmbeddingUpdate(
            base_url="https://api.siliconflow.cn/v2",
            model="Qwen/Qwen3-Embedding-8B",
            api_key=None,
            dimensions=512,
        ),
        reranker=RerankerUpdate(
            enabled=True,
            base_url="https://other-reranker.example.com/v1",
            model="bge-reranker-v2-m3",
            api_key=None,
        ),
    )
    assert same_origin_update.embedding.api_key == EMB_KEY
    assert same_origin_update.embedding.dimensions == 512
    assert same_origin_update.reranker.api_key == ""
    assert same_origin_update.reranker.configured is False

    cross_origin_emb = settings.save_retrieval_settings(
        embedding=EmbeddingUpdate(
            base_url="https://another-emb.example.com/v1",
            model="text-embedding-3-small",
            api_key=None,
            dimensions=1024,
        ),
    )
    assert cross_origin_emb.embedding.api_key == ""
    assert cross_origin_emb.embedding.configured is False


def test_settings_validation_rejects_invalid_dimensions_and_resource_suffix(
    isolated_data_dir: Path,
) -> None:
    """维度越界或地址误带 /embeddings /rerank 时拒绝保存。"""
    _ = isolated_data_dir
    with pytest.raises(SettingsInvalidError):
        settings.save_retrieval_settings(
            embedding=EmbeddingUpdate(
                base_url="https://api.siliconflow.cn/v1",
                model="m",
                api_key=EMB_KEY,
                dimensions=4097,
            )
        )
    with pytest.raises(SettingsInvalidError):
        settings.normalize_base_url("https://api.siliconflow.cn/v1/embeddings")
    with pytest.raises(SettingsInvalidError):
        settings.normalize_base_url("https://api.siliconflow.cn/v1/rerank")


def test_embed_texts_batching_reordering_and_empty_input(
    mock_upstream: Callable[..., tuple[_MockRetrievalServer, str]],
) -> None:
    """embed_texts 支持空输入短路、分批请求、传递 dimensions 与乱序 index 重排。"""
    server, base_url = mock_upstream("reverse_order")
    cfg = EmbeddingSettings(
        base_url=base_url,
        model="Qwen/Qwen3-Embedding-8B",
        api_key=EMB_KEY,
        dimensions=4,
    )

    assert asyncio.run(embeddings.embed_texts(cfg, [])) == []
    assert server.requests == []

    vectors = asyncio.run(embeddings.embed_texts(cfg, ["a", "b", "c", "d", "e"], batch_size=2))
    assert len(vectors) == 5
    assert [v[0] for v in vectors] == [1.0, 2.0, 1.0, 2.0, 1.0]
    assert all(len(v) == 4 for v in vectors)
    assert len(server.requests) == 3

    for method, path, headers, body in server.requests:
        assert (method, path) == ("POST", "/v1/embeddings")
        assert {k.lower(): v for k, v in headers.items()}["authorization"] == f"Bearer {EMB_KEY}"
        parsed = json.loads(body)
        assert parsed["model"] == "Qwen/Qwen3-Embedding-8B"
        assert parsed["dimensions"] == 4


def test_embed_texts_dimension_mismatch_and_error_mapping(
    mock_upstream: Callable[..., tuple[_MockRetrievalServer, str]],
) -> None:
    """维度不匹配、鉴权失败、500 不重试、302 不跳转、超时与配置缺失均按契约报错。"""
    _mismatch_srv, mismatch_url = mock_upstream("ok", return_dims=8)
    with pytest.raises(ProviderResponseError) as mismatch_err:
        asyncio.run(
            embeddings.embed_texts(
                EmbeddingSettings(mismatch_url, "m", EMB_KEY, dimensions=4),
                ["hello"],
            )
        )
    assert "维度不匹配" in str(mismatch_err.value)

    _auth_srv, auth_url = mock_upstream("auth")
    with pytest.raises(ProviderAuthError) as auth_err:
        asyncio.run(embeddings.embed_texts(EmbeddingSettings(auth_url, "m", EMB_KEY, 4), ["hello"]))
    assert "401" in str(auth_err.value)
    assert UPSTREAM_LEAK not in str(auth_err.value)
    assert EMB_KEY not in str(auth_err.value)

    err_srv, err_url = mock_upstream("error500")
    with pytest.raises(ProviderError) as err500:
        asyncio.run(embeddings.embed_texts(EmbeddingSettings(err_url, "m", EMB_KEY, 4), ["hello"]))
    assert "HTTP 500" in str(err500.value)
    assert len(err_srv.requests) == 1

    target_srv, target_url = mock_upstream("ok")
    redir_srv, redir_url = mock_upstream("redirect", redirect_to=f"{target_url}/embeddings")
    with pytest.raises(ProviderError) as redir_err:
        asyncio.run(
            embeddings.embed_texts(EmbeddingSettings(redir_url, "m", EMB_KEY, 4), ["hello"])
        )
    assert "HTTP 302" in str(redir_err.value)
    assert len(redir_srv.requests) == 1
    assert target_srv.requests == []

    _slow_srv, slow_url = mock_upstream("slow")
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(
            embeddings.embed_texts(
                EmbeddingSettings(slow_url, "m", EMB_KEY, 4),
                ["hello"],
                timeout_seconds=0.1,
            )
        )

    with pytest.raises(ProviderConfigError):
        asyncio.run(embeddings.embed_texts(EmbeddingSettings("", "m", EMB_KEY, 4), ["hello"]))


def test_probe_embedding_reports_dimensions_and_latency(
    mock_upstream: Callable[..., tuple[_MockRetrievalServer, str]],
) -> None:
    """probe_embedding 返回实际维度与非负耗时。"""
    _server, base_url = mock_upstream("ok")
    result = asyncio.run(
        embeddings.probe_embedding(
            EmbeddingSettings(base_url, "Qwen/Qwen3-Embedding-8B", EMB_KEY, 6)
        )
    )
    assert result.dimensions == 6
    assert result.model == "Qwen/Qwen3-Embedding-8B"
    assert result.latency_ms >= 0


def test_rerank_documents_contract_payload_sorting_and_fallback(
    mock_upstream: Callable[..., tuple[_MockRetrievalServer, str]],
) -> None:
    """rerank_documents 验证请求体格式、按 relevance_score 降序解析以及未启用时的降权回退。"""
    disabled = RerankerSettings("", "", "", enabled=False)
    assert asyncio.run(reranker.rerank_documents(disabled, "q", [])) == []
    fallback = asyncio.run(reranker.rerank_documents(disabled, "q", ["d0", "d1", "d2"], top_n=2))
    assert [item.index for item in fallback] == [0, 1]
    assert fallback[0].score > fallback[1].score > 0

    server, base_url = mock_upstream("ok")
    cfg = RerankerSettings(
        base_url=base_url,
        model="Qwen/Qwen3-Reranker-8B",
        api_key=RR_KEY,
        enabled=True,
    )
    items = asyncio.run(reranker.rerank_documents(cfg, "attention", ["d0", "d1", "d2"], top_n=2))
    assert len(items) == 2
    assert items[0].score >= items[1].score
    # 根据假上游公式：idx=0 -> 0.35, idx=1 -> 0.60, idx=2 -> 0.10，降序应为 1, 0
    assert [item.index for item in items] == [1, 0]

    method, path, headers, body = server.requests[0]
    assert (method, path) == ("POST", "/v1/rerank")
    assert {k.lower(): v for k, v in headers.items()}["authorization"] == f"Bearer {RR_KEY}"
    parsed = json.loads(body)
    assert parsed == {
        "model": "Qwen/Qwen3-Reranker-8B",
        "query": "attention",
        "documents": ["d0", "d1", "d2"],
        "top_n": 2,
    }

    _alias_srv, alias_url = mock_upstream("score_alias")
    alias_items = asyncio.run(
        reranker.rerank_documents(
            RerankerSettings(alias_url, "bge-reranker", RR_KEY, enabled=True),
            "q",
            ["d0", "d1"],
        )
    )
    assert [item.index for item in alias_items] == [0, 1]


def test_rerank_error_mapping_and_probe(
    mock_upstream: Callable[..., tuple[_MockRetrievalServer, str]],
) -> None:
    """Reranker 覆盖 401/500/302/超时/非法索引错误映射及 probe_reranker。"""
    _auth_srv, auth_url = mock_upstream("auth")
    with pytest.raises(ProviderAuthError) as auth_err:
        asyncio.run(
            reranker.rerank_documents(
                RerankerSettings(auth_url, "m", RR_KEY, enabled=True),
                "q",
                ["doc"],
            )
        )
    assert "401" in str(auth_err.value)
    assert UPSTREAM_LEAK not in str(auth_err.value)
    assert RR_KEY not in str(auth_err.value)

    _err_srv, err_url = mock_upstream("error500")
    with pytest.raises(ProviderError) as err500:
        asyncio.run(
            reranker.rerank_documents(
                RerankerSettings(err_url, "m", RR_KEY, enabled=True),
                "q",
                ["doc"],
            )
        )
    assert "HTTP 500" in str(err500.value)

    target_srv, target_url = mock_upstream("ok")
    _redir_srv, redir_url = mock_upstream("redirect", redirect_to=f"{target_url}/rerank")
    with pytest.raises(ProviderError) as redir_err:
        asyncio.run(
            reranker.rerank_documents(
                RerankerSettings(redir_url, "m", RR_KEY, enabled=True),
                "q",
                ["doc"],
            )
        )
    assert "HTTP 302" in str(redir_err.value)
    assert target_srv.requests == []

    _slow_srv, slow_url = mock_upstream("slow")
    with pytest.raises(ProviderTimeoutError):
        asyncio.run(
            reranker.rerank_documents(
                RerankerSettings(slow_url, "m", RR_KEY, enabled=True),
                "q",
                ["doc"],
                timeout_seconds=0.1,
            )
        )

    _bad_idx_srv, bad_idx_url = mock_upstream("bad_index")
    with pytest.raises(ProviderResponseError):
        asyncio.run(
            reranker.rerank_documents(
                RerankerSettings(bad_idx_url, "m", RR_KEY, enabled=True),
                "q",
                ["doc"],
            )
        )

    with pytest.raises(ProviderConfigError):
        asyncio.run(reranker.probe_reranker(RerankerSettings("", "", "", enabled=False)))

    _ok_srv, ok_url = mock_upstream("ok")
    probe = asyncio.run(
        reranker.probe_reranker(RerankerSettings(ok_url, "Qwen/Qwen3-Reranker-8B", RR_KEY, True))
    )
    assert probe.result_count == 2
    assert probe.model == "Qwen/Qwen3-Reranker-8B"
    assert probe.latency_ms >= 0


def test_retrieval_settings_routes_save_and_hide_keys(
    isolated_data_dir: Path,
    mock_upstream: Callable[..., tuple[_MockRetrievalServer, str]],
) -> None:
    """FastAPI 路由 GET/PUT /api/retrieval-settings 契约、密文隐藏与 Chat 隔离测试。"""
    _ = isolated_data_dir
    _server, base_url = mock_upstream("ok")
    client = TestClient(app)

    assert (
        client.put(
            "/api/model-settings",
            json={
                "base_url": "https://chat.example.com/v1",
                "model": "gpt-4o",
                "api_key": CHAT_KEY,
            },
        ).status_code
        == 200
    )

    initial = client.get("/api/retrieval-settings")
    assert initial.status_code == 200
    assert initial.json()["embedding"]["dimensions"] == 1024
    assert initial.json()["embedding"]["has_api_key"] is False
    assert initial.json()["reranker"]["enabled"] is False

    put_resp = client.put(
        "/api/retrieval-settings",
        json={
            "embedding": {
                "base_url": base_url,
                "model": "Qwen/Qwen3-Embedding-8B",
                "api_key": EMB_KEY,
                "dimensions": 8,
            },
            "reranker": {
                "enabled": True,
                "base_url": base_url,
                "model": "Qwen/Qwen3-Reranker-8B",
            },
        },
    )
    assert put_resp.status_code == 200
    assert EMB_KEY not in put_resp.text
    assert CHAT_KEY not in put_resp.text
    put_body = put_resp.json()
    assert put_body["embedding"]["has_api_key"] is True
    assert put_body["embedding"]["configured"] is True
    assert put_body["reranker"]["has_api_key"] is True
    assert "api_key" not in put_body["embedding"]
    assert "api_key" not in put_body["reranker"]

    get_resp = client.get("/api/retrieval-settings")
    assert get_resp.status_code == 200
    assert EMB_KEY not in get_resp.text
    assert get_resp.json() == put_body

    chat_get = client.get("/api/model-settings")
    assert chat_get.status_code == 200
    assert chat_get.json() == {
        "supports_vision": False,
        "base_url": "https://chat.example.com/v1",
        "model": "gpt-4o",
        "has_api_key": True,
    }


def test_retrieval_settings_probe_route(
    isolated_data_dir: Path,
    mock_upstream: Callable[..., tuple[_MockRetrievalServer, str]],
) -> None:
    """POST /api/retrieval-settings/test 同时支持探测 Embedding 与可选 Reranker。"""
    _ = isolated_data_dir
    _server, base_url = mock_upstream("ok")
    client = TestClient(app)

    client.put(
        "/api/retrieval-settings",
        json={
            "embedding": {
                "base_url": base_url,
                "model": "Qwen/Qwen3-Embedding-8B",
                "api_key": EMB_KEY,
                "dimensions": 8,
            },
            "reranker": {
                "enabled": True,
                "base_url": base_url,
                "model": "Qwen/Qwen3-Reranker-8B",
            },
        },
    )

    probe_both = client.post("/api/retrieval-settings/test", json={})
    assert probe_both.status_code == 200
    assert EMB_KEY not in probe_both.text
    probe_body = probe_both.json()
    assert probe_body["ok"] is True
    assert probe_body["embedding"]["dimensions"] == 8
    assert probe_body["reranker"]["result_count"] == 2

    probe_emb_only = client.post(
        "/api/retrieval-settings/test",
        json={"reranker": {"enabled": False}},
    )
    assert probe_emb_only.status_code == 200
    assert probe_emb_only.json()["reranker"] is None
