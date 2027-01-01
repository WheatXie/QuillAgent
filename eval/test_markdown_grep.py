"""Unit and integration tests for eval.markdown_grep."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from eval import markdown_grep
from eval.markdown_grep import rg_search

_REQUIRE_RG = pytest.mark.skipif(shutil.which("rg") is None, reason="rg binary unavailable")


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


@_REQUIRE_RG
def test_single_file_chinese_spaces_and_case(tmp_path: Path) -> None:
    """Match Chinese and single-file text while preserving spaces and case sensitivity."""
    doc = _write(tmp_path / "doc.md", "  中文检索 Alpha  \nalpha\n  中文检索\r\nmark\u2028end\n")
    first = {"path": "doc.md", "line": 1, "text": "  中文检索 Alpha  "}
    assert rg_search(tmp_path, "中文检索", [doc], 10) == [
        first,
        {"path": "doc.md", "line": 3, "text": "  中文检索"},
    ]
    assert rg_search(tmp_path, "Alpha", [doc], 10) == [first]
    assert rg_search(tmp_path, "mark", [doc], 10)[0]["text"] == "mark\u2028end"


@_REQUIRE_RG
def test_colons_literal_regex_and_leading_dash(tmp_path: Path) -> None:
    """Handle colons in path/content, literal regex chars, and dash-prefixed queries."""
    corpus = tmp_path / "dir:1"
    doc = _write(corpus / "a:b.md", "k:v:1\na.*(b)+[c]$\naxb\n-v --flag\n")
    cases = [("k:v:1", 1, "k:v:1"), ("a.*(b)+[c]$", 2, "a.*(b)+[c]$"), ("-v", 4, "-v --flag")]
    for q, line, text in cases:
        assert rg_search(corpus, q, [doc], 5) == [{"path": "a:b.md", "line": line, "text": text}]


@_REQUIRE_RG
def test_multi_file_order_topk_and_no_match(tmp_path: Path) -> None:
    """Preserve explicit file/line order, enforce global top-k, and return [] on no match."""
    f1 = _write(tmp_path / "01.md", "hit 1\nmiss\nhit 2\n")
    f2 = _write(tmp_path / "02.md", "hit 3\nhit 4\n")
    assert rg_search(tmp_path, "hit", [f1, f2], 3) == [
        {"path": "01.md", "line": 1, "text": "hit 1"},
        {"path": "01.md", "line": 3, "text": "hit 2"},
        {"path": "02.md", "line": 1, "text": "hit 3"},
    ]
    with pytest.raises(ValueError):
        rg_search(tmp_path, "hit", [f2, f1], 3)
    assert rg_search(tmp_path, "absent-token", [f1, f2], 5) == []


def test_empty_files_skips_rg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Return [] on empty file list without running rg or scanning corpus_dir."""
    _write(tmp_path / "a.md", "needle\n")

    def fail_run(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("rg called")

    monkeypatch.setattr(markdown_grep.subprocess, "run", fail_run)
    assert rg_search(tmp_path, "needle", [], 5) == []


def test_validation_rejects_bad_paths_and_params(tmp_path: Path) -> None:
    """Reject out-of-bounds, subdir, symlink, non-md, non-file paths and invalid args."""
    corpus = tmp_path / "corpus"
    good = _write(corpus / "ok.md", "x\n")
    (dir_md := corpus / "dir.md").mkdir()
    (link := corpus / "link.md").symlink_to(good)
    bad_files = (
        Path("ok.md"),
        _write(tmp_path / "out.md", "x\n"),
        _write(corpus / "sub" / "a.md", "x\n"),
        _write(corpus / "note.txt", "x\n"),
        dir_md,
        link,
        corpus / ".." / "corpus" / "ok.md",
    )
    for bad in bad_files:
        with pytest.raises(ValueError):
            rg_search(corpus, "x", [bad], 5)
    bad_args: list[tuple[str, Any]] = [
        ("", 5),
        ("   ", 5),
        ("a\nb", 5),
        ("a\rb", 5),
        ("x", 0),
        ("x", 101),
        ("x", True),
        ("x", False),
    ]
    for bad_q, bad_lim in bad_args:
        with pytest.raises(ValueError):
            rg_search(corpus, bad_q, [good], bad_lim)


def test_runtime_failures_and_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise RuntimeError on missing rg, timeout, or exit error without leaking secrets."""
    secret = "SECRET_CORPUS_TOKEN"
    doc = _write(tmp_path / "secret_file.md", f"{secret}\n")

    def missing(*_args: Any, **_kwargs: Any) -> None:
        raise FileNotFoundError(str(doc))

    def timeout(*_args: Any, **_kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(["rg", secret], 1.0)

    def exit_error(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(cmd, 2, "", f"{doc}: {secret}")

    def invalid_json(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(cmd, 0, f"not-json {secret}\n", "")

    def empty_success(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(cmd, 0, '{"type":"begin","data":{}}\n', "")

    fakes = (missing, timeout, exit_error, invalid_json, empty_success)
    for fake_run in fakes:
        monkeypatch.setattr(markdown_grep.subprocess, "run", fake_run)
        with pytest.raises(RuntimeError) as exc_info:
            rg_search(tmp_path, secret, [doc], 5)
        msg = str(exc_info.value)
        assert secret not in msg and str(tmp_path) not in msg and doc.name not in msg


@_REQUIRE_RG
def test_rg_search_limit_truncation_hides_shared_file(tmp_path: Path) -> None:
    """Global limit=5 drops a later shared file. Widening to 6 recovers it."""
    files = [
        _write(tmp_path / "a.md", "alpha\n" * 5),
        _write(tmp_path / "b.md", "beta\n" * 5),
        _write(tmp_path / "c.md", "alpha beta\n"),
    ]
    narrow_a = {r["path"] for r in rg_search(tmp_path, "alpha", files, limit=5)}
    narrow_b = {r["path"] for r in rg_search(tmp_path, "beta", files, limit=5)}
    assert narrow_a == {"a.md"} and narrow_b == {"b.md"}
    assert narrow_a & narrow_b == set()
    wide_a = {r["path"] for r in rg_search(tmp_path, "alpha", files, limit=6)}
    wide_b = {r["path"] for r in rg_search(tmp_path, "beta", files, limit=6)}
    assert wide_a & wide_b == {"c.md"}


@_REQUIRE_RG
def test_rg_search_same_line_intersection_excludes_adjacent_lines(tmp_path: Path) -> None:
    """Adjacent lines intersect by file. (path, line) keeps only true same-line hits."""
    files = [
        _write(tmp_path / "a.md", "alpha\nbeta\n"),
        _write(tmp_path / "b.md", "alpha beta\n"),
    ]
    hits_a = rg_search(tmp_path, "alpha", files, limit=10)
    hits_b = rg_search(tmp_path, "beta", files, limit=10)
    assert {r["path"] for r in hits_a} & {r["path"] for r in hits_b} == {"a.md", "b.md"}
    locs_a = {(r["path"], r["line"]) for r in hits_a}
    locs_b = {(r["path"], r["line"]) for r in hits_b}
    assert locs_a == {("a.md", 1), ("b.md", 1)}
    assert locs_b == {("a.md", 2), ("b.md", 1)}
    assert locs_a & locs_b == {("b.md", 1)}
