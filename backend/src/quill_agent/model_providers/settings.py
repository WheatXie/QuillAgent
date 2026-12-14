"""模型供应商设置的读写与校验。

只支持一套 OpenAI Chat Completions：API 基础地址、模型 ID、API Key。
密钥只落本机文件（QUILL_DATA_DIR/model-settings.json，权限 0600），读取接口只
对外给 has_api_key。保存走临时文件加原子替换，进程崩在半路也不会留下半个 JSON。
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

# 追加在基础地址后面的资源路径。反代前缀（如 /v1）由用户填，这里只补资源名
CHAT_PATH = "/chat/completions"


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

    @property
    def configured(self) -> bool:
        """三项都齐才算能发请求。"""
        return bool(self.base_url and self.model and self.api_key)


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
    if path.lower().endswith(CHAT_PATH):
        raise SettingsInvalidError("地址只填到 /v1")
    host = parts.hostname
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"{parts.scheme}://{netloc}{path}"


def same_origin(left: str, right: str) -> bool:
    """两个地址是否同一来源，密钥不跨协议、主机、端口沿用。"""
    try:
        a = urlsplit(left)
        b = urlsplit(right)
        return (a.scheme, a.hostname, a.port) == (b.scheme, b.hostname, b.port)
    except ValueError:
        return False


def load_settings() -> ModelSettings:
    """读设置文件。没存过就返回空设置。"""
    path = settings_path()
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ModelSettings("", "", "")
    except OSError as exc:
        raise SettingsError("设置读取失败") from exc
    try:
        raw: object = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SettingsError("设置格式错误") from exc
    if not isinstance(raw, dict):
        raise SettingsError("设置格式错误")
    data = cast(dict[str, object], raw)
    return ModelSettings(
        base_url=str(data.get("base_url") or ""),
        model=str(data.get("model") or ""),
        api_key=str(data.get("api_key") or ""),
    )


def save_settings(*, base_url: str, model: str, api_key: str | None) -> ModelSettings:
    """保存一套配置。

    api_key 传 None 表示沿用旧 Key，但只在协议、主机、端口都没变时沿用；换主机
    要重新给 Key。传空串表示清掉 Key。
    """
    normalized = normalize_base_url(base_url)
    model_id = model.strip()
    if not model_id:
        raise SettingsInvalidError("模型 ID 必填")
    old = load_settings()
    if api_key is None:
        keep = old.api_key and same_origin(old.base_url, normalized)
        key = old.api_key if keep else ""
    else:
        key = api_key.strip()
    current = ModelSettings(base_url=normalized, model=model_id, api_key=key)
    _write(current)
    return current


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
    target_key = _test_key(saved, target_url, api_key)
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
    target_key = _test_key(saved, target_url, api_key)
    if not target_url:
        raise SettingsInvalidError("地址必填")
    if not target_key:
        raise SettingsInvalidError("Key 必填")
    return ModelSettings(base_url=target_url, model=saved.model, api_key=target_key)


def _filled(value: str | None) -> str:
    """去掉首尾空白，全空当没填。"""
    return value.strip() if value else ""


def _test_key(saved: ModelSettings, target_url: str, api_key: str | None) -> str:
    """测试连接用哪个 Key：显式给了就用，否则只在本机同源时沿用。"""
    if api_key is not None:
        return api_key.strip()
    if saved.api_key and saved.base_url and same_origin(saved.base_url, target_url):
        return saved.api_key
    return ""


def _write(settings: ModelSettings) -> None:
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
    payload = {
        "base_url": settings.base_url,
        "model": settings.model,
        "api_key": settings.api_key,
    }
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.chmod(0o600)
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
