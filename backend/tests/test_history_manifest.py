"""历史清单按版本和条目核验，排版变化不应破坏回放。"""

import importlib
import json
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

BASE = Path(__file__).resolve().parents[2] / "eval"
HISTORY = BASE / "baselines/history.v1.json"


@pytest.fixture
def manifest(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """接入离线历史清单校验。"""
    monkeypatch.syspath_prepend(str(BASE))
    return importlib.import_module("history_manifest")


def test_registered_append(manifest: ModuleType, tmp_path: Path) -> None:
    """独立核对新增与既有版本，允许调整条目顺序和格式。"""
    history = json.loads(HISTORY.read_bytes())
    history["entries"].reverse()
    path = tmp_path / HISTORY.name
    path.write_text(json.dumps(history, sort_keys=True))
    entries = manifest.load_history(path)["entries"]
    assert len(entries) == 29
    assert entries[0]["id"] == "qasper-evidence-v1"
    assert entries[-1]["id"] == "memory-check-v1"


def test_duplicate_field(manifest: ModuleType, tmp_path: Path) -> None:
    """重复键不能借 JSON 最后一个同名字段遮蔽篡改。"""
    path = tmp_path / HISTORY.name
    path.write_text(
        HISTORY.read_text().replace('"denominator": 888', '"denominator": 0, "denominator": 888', 1)
    )
    with pytest.raises(ValueError):
        manifest.load_history(path)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda e: e.append(e[-1] | {"id": "unregistered"}), id="unknown"),
        pytest.param(lambda e: e.append(e[0]), id="duplicate"),
        pytest.param(lambda e: e.pop(0), id="missing_original"),
        pytest.param(lambda e: e.pop(), id="missing_append"),
        pytest.param(lambda e: e[-1]["scope"].update(data_version="0.3.1"), id="impersonation"),
        pytest.param(lambda e: e[0]["metrics"][0].update(denominator=0), id="zero_denominator"),
        pytest.param(lambda e: e[-1]["metrics"][0].update(denominator=1005), id="denominator"),
        pytest.param(lambda e: e[0]["metrics"].pop(), id="dropped_metric"),
        pytest.param(lambda e: e[0]["metrics"][0].update(direction="neutral"), id="direction"),
        pytest.param(lambda e: e[-1]["metrics"][2].update(note="1pp"), id="threshold"),
        pytest.param(lambda e: e[-1].update(unregistered=True), id="extra_field"),
    ],
)
def test_reject_drift(
    manifest: ModuleType, tmp_path: Path, change: Callable[[list[dict[str, Any]]], object]
) -> None:
    """固定新旧记录，拒绝未知、冒名、删除或改动。"""
    history = json.loads(HISTORY.read_bytes())
    change(history["entries"])
    path = tmp_path / HISTORY.name
    path.write_text(json.dumps(history))
    with pytest.raises(ValueError):
        manifest.load_history(path)


def test_header(manifest: ModuleType, tmp_path: Path) -> None:
    """不能用更新条目的名义改变清单策略。"""
    history = json.loads(HISTORY.read_bytes())
    history["policy"]["desensitized"] = False
    path = tmp_path / HISTORY.name
    path.write_text(json.dumps(history))
    with pytest.raises(ValueError):
        manifest.load_history(path)
