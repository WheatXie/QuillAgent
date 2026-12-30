"""模型供应商设置的读写与校验。

支持对话模型（OpenAI Chat Completions）与检索模型（Embedding / Reranker）配置，
共用本机文件（QUILL_DATA_DIR/model-settings.json，权限 0600），互不覆盖。
密钥只落本机文件，读取接口只对外给 has_api_key。保存走临时文件加原子替换，
进程崩在半路也不会留下半个 JSON。
"""

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from quill_agent import config

SETTINGS_FILE = "model-settings.json"
SETTINGS_FILE_MODE = 0o600

# 追加在基础地址后面的资源路径。反代前缀（如 /v1）由用户填，这里只补资源名
CHAT_PATH = "/chat/completions"
EMBEDDINGS_PATH = "/embeddings"
RERANK_PATH = "/rerank"
RESOURCE_PATHS = (CHAT_PATH, EMBEDDINGS_PATH, RERANK_PATH)

DEFAULT_EMBEDDING_DIMENSIONS = 1024
MIN_EMBEDDING_DIMENSIONS = 1
MAX_EMBEDDING_DIMENSIONS = 4096


class SettingsError(RuntimeError):
    """设置文件读不出来或写不进去。"""


class SettingsInvalidError(SettingsError):
    """用户填的值不合法，改完再存。"""


@dataclass(frozen=True, slots=True)
class ModelSettings:
    """一套模型配置。api_key 只在后端内存与本地文件里出现。"""

    base_url: str
    model: str
    api_key: str
    # 仅本轮生成使用。设置文件不读写此字段，检索和历史消息也不拼接它。
    answer_instruction: str = ""
    expanded_context: bool = False
    supports_vision: bool = False
    max_output_tokens: int | None = None

    @property
    def configured(self) -> bool:
        """三项都齐才算能发请求。"""
        return bool(self.base_url and self.model and self.api_key)


@dataclass(frozen=True, slots=True)
class EmbeddingSettings:
    """向量模型配置。api_key 只在后端内存与本地文件里出现。"""

    base_url: str
    model: str
    api_key: str
    dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS

    @property
    def configured(self) -> bool:
        """地址、模型、Key 齐备且维度合法才算可发请求。"""
        return bool(
            self.base_url
            and self.model
            and self.api_key
            and not isinstance(self.dimensions, bool)
            and MIN_EMBEDDING_DIMENSIONS <= self.dimensions <= MAX_EMBEDDING_DIMENSIONS
        )


@dataclass(frozen=True, slots=True)
class RerankerSettings:
    """重排模型配置。enabled 为假时不参与检索。"""

    base_url: str
    model: str
    api_key: str
    enabled: bool = False

    @property
    def configured(self) -> bool:
        """开启且地址、模型、Key 齐备才算可发请求。"""
        return bool(self.enabled and self.base_url and self.model and self.api_key)


@dataclass(frozen=True, slots=True)
class RetrievalSettings:
    """检索模型组合配置：Embedding 与可选 Reranker。"""

    embedding: EmbeddingSettings
    reranker: RerankerSettings


@dataclass(frozen=True, slots=True)
class EmbeddingUpdate:
    """保存向量模型配置的输入，api_key 为 None 表示同源沿用旧 Key。"""

    base_url: str
    model: str
    api_key: str | None = None
    dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS


@dataclass(frozen=True, slots=True)
class RerankerUpdate:
    """保存重排模型配置的输入，留空 Key 且与 Embedding 同源时自动复用其 Key。"""

    base_url: str = ""
    model: str = ""
    api_key: str | None = None
    enabled: bool = False


@dataclass(frozen=True, slots=True)
class EmbeddingProbeInput:
    """测试向量连通性的覆盖输入，缺省字段回落到已保存值。"""

    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    dimensions: int | None = None


@dataclass(frozen=True, slots=True)
class RerankerProbeInput:
    """测试重排连通性的覆盖输入，缺省字段回落到已保存值。"""

    enabled: bool | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


def settings_path() -> Path:
    """设置文件的位置，跟运行期数据目录走。"""
    return config.DATA_DIR / SETTINGS_FILE


def normalize_base_url(value: str) -> str:
    """校验并归一化 API 基础地址，只去掉末尾斜杠。"""
    candidate = value.strip()
    if not candidate:
        raise SettingsInvalidError("地址不能为空")
    if any(char.isspace() or not char.isprintable() for char in candidate):
        raise SettingsInvalidError("地址含非法字符")
    parts = urlsplit(candidate)
    try:
        port = parts.port
    except ValueError as exc:
        raise SettingsInvalidError("端口不合法") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SettingsInvalidError("地址需以 http:// 或 https:// 开头")
    if parts.username or parts.password:
        raise SettingsInvalidError("地址不能含账号密码")
    if parts.query or parts.fragment:
        raise SettingsInvalidError("地址不能含查询参数")
    path = parts.path.rstrip("/")
    lowered = path.lower()
    if any(lowered.endswith(suffix) for suffix in RESOURCE_PATHS):
        raise SettingsInvalidError("地址只填到 /v1")
    host = parts.hostname
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"{parts.scheme}://{netloc}{path}"


def same_origin(left: str, right: str) -> bool:
    """两个地址是否同一来源，密钥不跨协议、主机、端口沿用。"""
    if not left or not right:
        return False
    try:
        a = urlsplit(left)
        b = urlsplit(right)
        return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)
    except ValueError:
        return False


def load_settings() -> ModelSettings:
    """读对话模型设置。没存过就返回空设置。"""
    data = _read_raw()
    return ModelSettings(
        base_url=str(data.get("base_url") or ""),
        model=str(data.get("model") or ""),
        api_key=str(data.get("api_key") or ""),
        supports_vision=data.get("vision_target") == [data.get("base_url"), data.get("model")],
    )


def save_settings(
    *, base_url: str, model: str, api_key: str | None, supports_vision: bool | None = None
) -> ModelSettings:
    """保存一套对话模型配置，保留文件中已存的检索模型配置。

    api_key 传 None 表示沿用旧 Key，但只在协议、主机、端口都没变时沿用；换主机
    要重新给 Key。传空串表示清掉 Key。
    """
    normalized = normalize_base_url(base_url)
    model_id = model.strip()
    if not model_id:
        raise SettingsInvalidError("模型 ID 必填")
    existing = _read_raw()
    old = ModelSettings(
        base_url=str(existing.get("base_url") or ""),
        model=str(existing.get("model") or ""),
        api_key=str(existing.get("api_key") or ""),
    )
    key = _resolve_saved_key(old.base_url, old.api_key, normalized, api_key)
    # 旧客户端未传声明时，只沿用同一服务、同一模型的能力。
    target = [normalized, model_id]
    if supports_vision is None:
        supports_vision = existing.get("vision_target") == target
    if supports_vision:
        existing["vision_target"] = target
    else:
        existing.pop("vision_target", None)
    current = ModelSettings(
        base_url=normalized, model=model_id, api_key=key, supports_vision=supports_vision
    )
    existing["base_url"] = current.base_url
    existing["model"] = current.model
    existing["api_key"] = current.api_key
    _write_raw(existing)
    return current


def load_retrieval_settings() -> RetrievalSettings:
    """读检索模型设置。旧文件缺少子键时返回默认空配置。"""
    data = _read_raw()
    return RetrievalSettings(
        embedding=_embedding_from_raw(data.get("embedding")),
        reranker=_reranker_from_raw(data.get("reranker")),
    )


def save_retrieval_settings(
    *,
    embedding: EmbeddingUpdate,
    reranker: RerankerUpdate | None = None,
) -> RetrievalSettings:
    """保存检索模型设置，保留文件中已存的对话模型配置。

    api_key 传 None 时只在同源下沿用旧 Key；reranker 留空 api_key 且与 embedding
    同源时自动复用 embedding.api_key。
    """
    existing = _read_raw()
    old_emb = _embedding_from_raw(existing.get("embedding"))
    old_rr = _reranker_from_raw(existing.get("reranker"))

    new_emb = _build_embedding_settings(old_emb, embedding)
    new_rr = old_rr if reranker is None else _build_reranker_settings(old_rr, reranker, new_emb)

    existing["embedding"] = {
        "base_url": new_emb.base_url,
        "model": new_emb.model,
        "api_key": new_emb.api_key,
        "dimensions": new_emb.dimensions,
    }
    existing["reranker"] = {
        "base_url": new_rr.base_url,
        "model": new_rr.model,
        "api_key": new_rr.api_key,
        "enabled": new_rr.enabled,
    }
    _write_raw(existing)
    return RetrievalSettings(embedding=new_emb, reranker=new_rr)


def resolve_test_settings(
    *,
    base_url: str | None,
    model: str | None,
    api_key: str | None,
) -> ModelSettings:
    """测试连接的配置：表单填了用表单，没填回落到已保存值。

    表单换了地址又没给 Key 时，不复用旧地址的 Key，避免把凭据发到别的主机。
    """
    saved = load_settings()
    given_url = _filled(base_url)
    target_url = normalize_base_url(given_url) if given_url else saved.base_url
    target_model = _filled(model) or saved.model
    target_key = _test_key(saved.base_url, saved.api_key, target_url, api_key)
    if not target_url:
        raise SettingsInvalidError("地址必填")
    if not target_model:
        raise SettingsInvalidError("模型 ID 必填")
    if not target_key:
        raise SettingsInvalidError("Key 必填")
    return ModelSettings(base_url=target_url, model=target_model, api_key=target_key)


def resolve_list_settings(
    *,
    base_url: str | None,
    api_key: str | None,
) -> ModelSettings:
    """拉模型列表用的配置：只要地址与 Key，模型 ID 可以留空。"""
    saved = load_settings()
    given_url = _filled(base_url)
    target_url = normalize_base_url(given_url) if given_url else saved.base_url
    target_key = _test_key(saved.base_url, saved.api_key, target_url, api_key)
    if not target_url:
        raise SettingsInvalidError("地址必填")
    if not target_key:
        raise SettingsInvalidError("Key 必填")
    return ModelSettings(base_url=target_url, model=saved.model, api_key=target_key)


def resolve_retrieval_test_settings(
    *,
    embedding: EmbeddingProbeInput | None = None,
    reranker: RerankerProbeInput | None = None,
) -> RetrievalSettings:
    """测试检索模型连通性的配置：表单有填用表单，缺省回落已保存值。"""
    saved = load_retrieval_settings()
    target_emb = _resolve_embedding_probe(saved.embedding, embedding)
    target_rr = _resolve_reranker_probe(saved.reranker, reranker, target_emb)
    return RetrievalSettings(embedding=target_emb, reranker=target_rr)


def _filled(value: str | None) -> str:
    """去掉首尾空白，全空当没填。"""
    return value.strip() if value else ""


def _validate_dimensions(value: int) -> int:
    """校验向量维度范围，防止越界值写入或传给上游。"""
    if isinstance(value, bool) or not (
        MIN_EMBEDDING_DIMENSIONS <= value <= MAX_EMBEDDING_DIMENSIONS
    ):
        raise SettingsInvalidError(
            f"向量维度需在 {MIN_EMBEDDING_DIMENSIONS} 到 {MAX_EMBEDDING_DIMENSIONS} 之间"
        )
    return value


def _resolve_saved_key(
    old_url: str,
    old_key: str,
    target_url: str,
    api_key: str | None,
) -> str:
    """保存时决定最终 Key：传 None 仅同源沿用，传字符串则以新值为准。"""
    if api_key is None:
        return old_key if (old_key and same_origin(old_url, target_url)) else ""
    return api_key.strip()


def _test_key(saved_url: str, saved_key: str, target_url: str, api_key: str | None) -> str:
    """测试连接用哪个 Key：显式给了就用，否则只在本机同源时沿用。"""
    if api_key is not None:
        return api_key.strip()
    if saved_key and same_origin(saved_url, target_url):
        return saved_key
    return ""


def _build_embedding_settings(
    old: EmbeddingSettings,
    update: EmbeddingUpdate,
) -> EmbeddingSettings:
    """校验并拼出新的 EmbeddingSettings。"""
    normalized = normalize_base_url(update.base_url)
    model_id = update.model.strip()
    if not model_id:
        raise SettingsInvalidError("向量模型 ID 必填")
    dimensions = _validate_dimensions(update.dimensions)
    key = _resolve_saved_key(old.base_url, old.api_key, normalized, update.api_key)
    return EmbeddingSettings(
        base_url=normalized,
        model=model_id,
        api_key=key,
        dimensions=dimensions,
    )


def _resolve_reranker_key(
    old: RerankerSettings,
    target_url: str,
    api_key: str | None,
    embedding: EmbeddingSettings,
) -> str:
    """解析重排模型 Key：显式非空优先，否则先同源沿用旧 Key，再同源复用 Embedding Key。"""
    if not target_url:
        return ""
    shared_emb = (
        embedding.api_key
        if (embedding.api_key and same_origin(embedding.base_url, target_url))
        else ""
    )
    if api_key is not None:
        return api_key.strip() or shared_emb
    if old.api_key and same_origin(old.base_url, target_url):
        return old.api_key
    return shared_emb


def _build_reranker_settings(
    old: RerankerSettings,
    update: RerankerUpdate,
    embedding: EmbeddingSettings,
) -> RerankerSettings:
    """校验并拼出新的 RerankerSettings。"""
    enabled = bool(update.enabled)
    raw_url = update.base_url.strip()
    model_id = update.model.strip()
    if enabled:
        normalized = normalize_base_url(raw_url)
        if not model_id:
            raise SettingsInvalidError("重排模型 ID 必填")
    else:
        normalized = normalize_base_url(raw_url) if raw_url else ""
    key = _resolve_reranker_key(old, normalized, update.api_key, embedding)
    return RerankerSettings(
        base_url=normalized,
        model=model_id,
        api_key=key,
        enabled=enabled,
    )


def _resolve_embedding_probe(
    saved: EmbeddingSettings,
    probe: EmbeddingProbeInput | None,
) -> EmbeddingSettings:
    """组装向量探针配置，三项与维度都必须齐备。"""
    given_url = _filled(probe.base_url) if probe else ""
    target_url = normalize_base_url(given_url) if given_url else saved.base_url
    target_model = (_filled(probe.model) if probe else "") or saved.model
    raw_dims = probe.dimensions if (probe and probe.dimensions is not None) else saved.dimensions
    target_dims = _validate_dimensions(raw_dims)
    target_key = _test_key(
        saved.base_url,
        saved.api_key,
        target_url,
        probe.api_key if probe else None,
    )
    if not target_url:
        raise SettingsInvalidError("向量模型地址必填")
    if not target_model:
        raise SettingsInvalidError("向量模型 ID 必填")
    if not target_key:
        raise SettingsInvalidError("向量模型 Key 必填")
    return EmbeddingSettings(
        base_url=target_url,
        model=target_model,
        api_key=target_key,
        dimensions=target_dims,
    )


def _resolve_reranker_probe(
    saved: RerankerSettings,
    probe: RerankerProbeInput | None,
    embedding: EmbeddingSettings,
) -> RerankerSettings:
    """组装重排探针配置；未启用时直接返回关闭状态，不阻断向量探针。"""
    enabled = probe.enabled if (probe is not None and probe.enabled is not None) else saved.enabled
    if not enabled:
        return RerankerSettings(base_url="", model="", api_key="", enabled=False)
    given_url = _filled(probe.base_url) if probe else ""
    target_url = normalize_base_url(given_url) if given_url else saved.base_url
    target_model = (_filled(probe.model) if probe else "") or saved.model
    given_key = probe.api_key if probe else None
    target_key = _resolve_reranker_key(saved, target_url, given_key, embedding)
    if not target_url:
        raise SettingsInvalidError("重排模型地址必填")
    if not target_model:
        raise SettingsInvalidError("重排模型 ID 必填")
    if not target_key:
        raise SettingsInvalidError("重排模型 Key 必填")
    return RerankerSettings(
        base_url=target_url,
        model=target_model,
        api_key=target_key,
        enabled=True,
    )


def _embedding_from_raw(raw: object) -> EmbeddingSettings:
    """从 JSON 子对象还原 EmbeddingSettings，缺失或非法类型安全回落默认值。"""
    if not isinstance(raw, dict):
        return EmbeddingSettings("", "", "", DEFAULT_EMBEDDING_DIMENSIONS)
    data = cast(dict[str, object], raw)
    raw_dims = data.get("dimensions", DEFAULT_EMBEDDING_DIMENSIONS)
    dims = (
        raw_dims
        if isinstance(raw_dims, int) and not isinstance(raw_dims, bool)
        else DEFAULT_EMBEDDING_DIMENSIONS
    )
    return EmbeddingSettings(
        base_url=str(data.get("base_url") or ""),
        model=str(data.get("model") or ""),
        api_key=str(data.get("api_key") or ""),
        dimensions=dims,
    )


def _reranker_from_raw(raw: object) -> RerankerSettings:
    """从 JSON 子对象还原 RerankerSettings，缺失时默认关闭。"""
    if not isinstance(raw, dict):
        return RerankerSettings("", "", "", False)
    data = cast(dict[str, object], raw)
    return RerankerSettings(
        base_url=str(data.get("base_url") or ""),
        model=str(data.get("model") or ""),
        api_key=str(data.get("api_key") or ""),
        enabled=bool(data.get("enabled", False)),
    )


def _read_raw() -> dict[str, object]:
    """读设置文件原始 JSON 对象；文件不存在返回空字典。"""
    path = settings_path()
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SettingsError("设置读取失败") from exc
    try:
        raw: object = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SettingsError("设置格式错误") from exc
    if not isinstance(raw, dict):
        raise SettingsError("设置格式错误")
    return cast(dict[str, object], raw)


def _write_raw(payload: dict[str, object]) -> None:
    """原子写设置文件，权限固定 0600。"""
    path = settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{SETTINGS_FILE}.",
            suffix=".tmp",
            dir=path.parent,
        )
    except OSError as exc:
        raise SettingsError("设置保存失败") from exc
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.chmod(SETTINGS_FILE_MODE)
        temp_path.replace(path)
    except OSError as exc:
        raise SettingsError("设置保存失败") from exc
    finally:
        temp_path.unlink(missing_ok=True)
    _fsync_dir(path.parent)


def _fsync_dir(directory: Path) -> None:
    """把目录项也刷盘，替换才算真正落稳。"""
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
