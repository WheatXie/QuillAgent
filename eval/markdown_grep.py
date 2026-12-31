"""Deterministic read-only ripgrep baseline for isolated Markdown evaluation."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

__all__ = ["rg_search"]
_TIMEOUT = 10.0


def _parse_matches(stdout: str, limit: int) -> list[dict[str, Any]]:
    """Parse newline-delimited rg JSON without splitting Unicode line separators in content."""
    results = []
    for raw in stdout.split("\n"):
        if not raw:
            continue
        try:
            event = json.loads(raw)
            if event.get("type") != "match":
                continue
            data = event["data"]
            path, line, text = data["path"]["text"], data["line_number"], data["lines"]["text"]
            if (
                not isinstance(path, str)
                or not isinstance(text, str)
                or type(line) is not int
                or line < 1
            ):
                raise TypeError
        except (AttributeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            raise RuntimeError("rg returned invalid output") from None
        results.append({"path": Path(path).name, "line": line, "text": text.rstrip("\r\n")})
        if len(results) >= limit:
            break
    if not results:
        raise RuntimeError("rg returned no matches for a successful search")
    return results


def rg_search(corpus_dir: Path, query: str, files: list[Path], limit: int) -> list[dict[str, Any]]:
    """Search validated Markdown files with ripgrep using fixed-string, case-sensitive matching."""
    try:
        if not (
            isinstance(corpus_dir, Path)
            and corpus_dir.is_absolute()
            and ".." not in corpus_dir.parts
            and stat.S_ISDIR(os.lstat(corpus_dir).st_mode)
        ):
            raise ValueError("invalid corpus_dir")
        root = corpus_dir.resolve(strict=True)
    except OSError:
        raise ValueError("invalid corpus_dir") from None
    if (
        not isinstance(query, str)
        or not query.strip()
        or "\x00" in query
        or query.splitlines() != [query]
    ):
        raise ValueError("invalid query")
    if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(files, list):
        raise ValueError("invalid limit or files")
    paths: list[Path] = []
    for path in files:
        try:
            if not (
                isinstance(path, Path)
                and path.is_absolute()
                and ".." not in path.parts
                and path.parent in (corpus_dir, root)
                and path.suffix == ".md"
                and stat.S_ISREG(os.lstat(path).st_mode)
                and (resolved := path.resolve(strict=True)) == root / path.name
            ):
                raise ValueError("invalid file")
        except OSError:
            raise ValueError("invalid file") from None
        paths.append(resolved)
    if paths != sorted(paths) or len(paths) != len(set(paths)):
        raise ValueError("files must be uniquely sorted")
    if not paths:
        return []
    cmd = [
        "rg",
        "--no-config",
        "--json",
        "-n",
        "-F",
        "-s",
        "--with-filename",
        "--no-heading",
        "--color",
        "never",
        "--threads",
        "1",
        "-m",
        str(limit),
        "--",
        query,
        *map(str, paths),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=_TIMEOUT,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        msg = "rg timed out" if isinstance(exc, subprocess.TimeoutExpired) else "rg unavailable"
        raise RuntimeError(msg) from None
    if proc.returncode == 1:
        return []
    if proc.returncode != 0:
        raise RuntimeError(f"rg failed with exit code {proc.returncode}")
    return _parse_matches(proc.stdout, limit)
