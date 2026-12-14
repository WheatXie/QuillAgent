"""依赖准入白名单（R04）与前端工具链版本锁定（R08）测试。"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APPROVED_DEPS_PATH = REPO_ROOT / "scripts" / "approved-deps.json"
BACKEND_PYPROJECT_PATH = REPO_ROOT / "backend" / "pyproject.toml"
FRONTEND_PACKAGE_PATH = REPO_ROOT / "frontend" / "package.json"

PEP508_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+")
MAJOR_VERSION_RE = re.compile(r"(\d+)")


def _parse_pkg_name(spec: str) -> str:
    """从 PEP 508 依赖声明中提取规范化后的包名。"""
    match = PEP508_NAME_RE.match(spec.strip())
    assert match is not None, f"无法解析依赖声明：{spec!r}"
    return match.group(0).lower()


def _parse_major(version_spec: str) -> int:
    """提取语义化版本范围中的主版本号。"""
    match = MAJOR_VERSION_RE.search(version_spec)
    assert match is not None, f"无法解析版本号：{version_spec!r}"
    return int(match.group(1))


def test_backend_runtime_dependencies_match_allowlist() -> None:
    """R04：后端运行时依赖集合必须与 scripts/approved-deps.json 严格一致。"""
    approved = json.loads(APPROVED_DEPS_PATH.read_text(encoding="utf-8"))
    pyproject = tomllib.loads(BACKEND_PYPROJECT_PATH.read_text(encoding="utf-8"))
    raw_deps: list[str] = pyproject["project"]["dependencies"]

    actual = {_parse_pkg_name(item) for item in raw_deps}
    expected_list: list[str] = approved["backend"]
    assert expected_list == sorted(set(expected_list)), (
        "approved-deps.json backend 须去重并按字母排序"
    )
    assert actual == set(expected_list)


def test_frontend_runtime_dependencies_match_allowlist() -> None:
    """R04：前端运行时依赖集合必须与 scripts/approved-deps.json 严格一致。"""
    approved = json.loads(APPROVED_DEPS_PATH.read_text(encoding="utf-8"))
    package = json.loads(FRONTEND_PACKAGE_PATH.read_text(encoding="utf-8"))
    actual = set(package["dependencies"].keys())

    expected_list: list[str] = approved["frontend"]
    assert expected_list == sorted(set(expected_list)), (
        "approved-deps.json frontend 须去重并按字母排序"
    )
    assert actual == set(expected_list)


def test_frontend_typescript_and_typescript_eslint_versions() -> None:
    """R08：typescript-eslint 8 不支持 TS 7，锁定 TS 主版本 ≤ 6 且 typescript-eslint == 8。"""
    package = json.loads(FRONTEND_PACKAGE_PATH.read_text(encoding="utf-8"))
    dev_deps: dict[str, str] = package["devDependencies"]

    ts_major = _parse_major(dev_deps["typescript"])
    ts_eslint_major = _parse_major(dev_deps["typescript-eslint"])

    assert ts_major <= 6
    assert ts_eslint_major == 8
