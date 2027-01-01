"""Synthetic checks for searchable Markdown memory generation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts import study_memory as memory


@pytest.fixture
def sample() -> tuple[dict, dict[str, str]]:
    """Supply one planned, observed, and archived node with synthetic evidence."""
    proof = {
        "tags": ["#18", "ev-1"],
        "date": "2027-01-01",
        "version": "v1",
        "kind": "synthetic",
        "execution_source": "local",
        "grading_source": "rules",
        "intent": "history_only",
        "refs": {"eval/a.json": "a" * 64, "eval/b.json": "b" * 64},
    }
    plan = {
        "id": "plan",
        "date": "2026-12-29",
        "topic": "memory",
        "status": "not_run",
        "parents": [],
        "evidence": None,
        "problem": "计划。",
        "options": [],
        "decision": "未运行。",
    }
    seen = {
        "id": "seen",
        "date": "2027-01-01",
        "topic": "runtime",
        "status": "observed",
        "parents": ["plan"],
        "evidence": "ev-1",
        "problem": "只看回执无法确认结果。",
        "options": ["只看回执", "分层核对"],
        "decision": "分层核对。",
        "conclusion": "未测网络延迟。",
    }
    archive = {
        "id": "archive",
        "date": "2026-12-30",
        "topic": "runtime",
        "status": "archived",
        "parents": [],
        "evidence": "old",
        "problem": "旧记录。",
    }
    payload = {
        "nodes": [plan, seen, archive],
        "evidence": {"ev-1": proof, "old": proof | {"refs": {}, "tags": ["archive"]}},
        "display": {
            "ev-1": {
                "label": "读数",
                "scope": "合成。",
                "readings": [{"label": "失败", "value": 0, "note": "零次"}],
                "series": [{"label": "延迟", "value": 0, "unit": "ms"}],
            },
            "old": {"label": "历史", "scope": "归档。", "readings": [], "series": []},
        },
    }
    return payload, {"plan": "计划", "seen": "回执核验", "archive": "旧记录"}


def test_render_preserves_states_values_and_sources(sample: tuple[dict, dict[str, str]]) -> None:
    """Preserve catalog relations, every status, zero values, and source hashes."""
    files = memory.render(*sample)
    rows = [json.loads(line) for line in files["catalog.jsonl"].splitlines()]
    assert [row["status"] for row in rows] == ["not_run", "observed", "archived"]
    assert rows[1]["parents"] == ["plan"] and rows[1]["path"] == "records/seen.md"
    md = files["records/seen.md"]
    assert all(
        s in md
        for s in (
            "0 — 零次",
            "0 ms",
            "eval/a.json",
            "sha256:" + "b" * 64,
            "## 结论边界",
            "**主题**",
        )
    )
    assert "未实测，结果未知" in files["records/plan.md"]
    assert "<html" not in "".join(files.values()).lower()


def test_build_check_is_exclusive_and_detects_drift(
    sample: tuple[dict, dict[str, str]], tmp_path: Path
) -> None:
    """Reject overwrites, added files, symlinks, and changed content."""
    expected = memory.render(*sample)
    target = tmp_path / "memory"
    memory.build_dir(target, expected)
    memory.check_dir(target, expected)
    with pytest.raises(FileExistsError):
        memory.build_dir(target, expected)
    path = target / "records/seen.md"
    saved = path.read_text()
    path.write_bytes(saved.replace("\n", "\r\n").encode())
    with pytest.raises(ValueError):
        memory.check_dir(target, expected)
    path.write_text(saved)
    path.write_text(saved + "changed\n")
    with pytest.raises(ValueError):
        memory.check_dir(target, expected)
    path.write_text(saved)
    extra = target / "extra"
    extra.write_text("extra")
    with pytest.raises(ValueError):
        memory.check_dir(target, expected)
    extra.unlink()
    (target / "records/link").symlink_to(path)
    with pytest.raises(ValueError):
        memory.check_dir(target, expected)


def test_render_rejects_escaping_source(sample: tuple[dict, dict[str, str]]) -> None:
    """Keep source references repository-relative."""
    payload, titles = sample
    payload["evidence"]["ev-1"]["refs"] = {"../private.json": "c" * 64}
    with pytest.raises(ValueError):
        memory.render(payload, titles)
