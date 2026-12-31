"""Build or check a read-only, searchable Markdown project memory."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from scripts import study_history as history

SECTIONS = (
    ("problem", "问题"),
    ("options", "备选"),
    ("decision", "选择"),
    ("reason", "依据"),
    ("failure", "失效情形"),
    ("verification", "核验方法"),
    ("retest", "复测"),
    ("conclusion", "结论边界"),
)


def _append_refs(lines: list[str], proof: dict[str, Any]) -> None:
    """Append safe repository-relative evidence references."""
    if proof["refs"]:
        lines.extend(["", "### 引用", ""])
        for ref, digest in proof["refs"].items():
            path = PurePosixPath(ref)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in ref
                or ref.startswith("/")
                or ":" in ref.split("/", 1)[0]
            ):
                raise ValueError("unsafe source path")
            lines.append(f"- `{ref}` (`sha256:{digest}`)")


def _append_evidence(
    lines: list[str],
    node: dict[str, Any],
    proof: dict[str, Any] | None,
    view: dict[str, Any] | None,
) -> None:
    """Append the retained status and registered evidence details."""
    if node["status"] == "not_run":
        lines.extend(["", "## 证据", "", "- 未实测，结果未知"])
    elif proof is not None and view is not None:
        lines.extend(["", "## 证据", "", f"- **key** `{node['evidence']}`"])
        for key in ("date", "version", "kind", "execution_source", "grading_source", "intent"):
            if proof.get(key) is not None:
                lines.append(f"- **{key}** `{proof[key]}`")
        lines.append(f"- **tags** {', '.join(f'`{tag}`' for tag in proof['tags'])}")
        lines.extend([f"- **label** {view['label']}", f"- **scope** {view['scope']}"])
        for section, heading in (("readings", "读数"), ("series", "序列")):
            if view.get(section):
                lines.extend(["", f"### {heading}", ""])
                for item in view[section]:
                    unit = f" {item['unit']}" if item.get("unit") is not None else ""
                    note = f" — {item['note']}" if item.get("note") else ""
                    lines.append(f"- {item['label']}: {item['value']}{unit}{note}")
        _append_refs(lines, proof)


def render(payload: dict[str, Any], titles: dict[str, str]) -> dict[str, str]:
    """Render registered nodes to deterministic Markdown records and JSONL catalog."""
    files: dict[str, str] = {}
    catalog = []
    for node in payload["nodes"]:
        ident = node["id"]
        title = titles[ident]
        status = node["status"]
        proof = payload["evidence"].get(node["evidence"])
        view = payload["display"].get(node["evidence"])
        if proof is not None and view is None:
            raise ValueError("evidence display missing")
        parents = node["parents"]
        lines = [
            f"# {title}",
            "",
            f"- **id** `{ident}`",
            f"- **日期** {node['date']}",
            f"- **主题** `{node['topic']}`",
            f"- **状态** `{status}`",
            f"- **上游父节点** {', '.join(f'`{parent}`' for parent in parents) if parents else '无'}",
        ]
        for field, heading in SECTIONS:
            value = node.get(field)
            if field == "options" and value:
                lines.extend(["", f"## {heading}", "", *(f"- {item}" for item in value)])
            elif field != "options" and isinstance(value, str) and value.strip():
                lines.extend(["", f"## {heading}", "", value])
        _append_evidence(lines, node, proof, view)
        files[f"records/{ident}.md"] = "\n".join(lines) + "\n"
        catalog.append(
            {
                "id": ident,
                "title": title,
                "date": node["date"],
                "topic": node["topic"],
                "status": status,
                "path": f"records/{ident}.md",
                "parents": parents,
                "evidence": node["evidence"],
                "tags": proof["tags"] if proof else [],
                "execution_source": proof.get("execution_source") if proof else None,
                "grading_source": proof.get("grading_source") if proof else None,
                "version": proof.get("version") if proof else None,
            }
        )
    files["catalog.jsonl"] = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in catalog)
    return files


def check_dir(target: Path, expected: dict[str, str]) -> None:
    """Read-only check that a directory contains exactly the expected files."""
    if target.is_symlink() or not target.is_dir():
        raise ValueError("invalid output directory")
    found: set[str] = set()
    found_dirs: set[str] = set()
    for root, dirs, names in os.walk(target, followlinks=False):
        base = Path(root)
        if any((base / name).is_symlink() for name in [*dirs, *names]):
            raise ValueError("symlink in output")
        found_dirs.update((base / name).relative_to(target).as_posix() for name in dirs)
        found.update((base / name).relative_to(target).as_posix() for name in names)
    expected_dirs = {PurePosixPath(rel).parent.as_posix() for rel in expected} - {"."}
    if found != set(expected) or found_dirs != expected_dirs:
        raise ValueError("output file set mismatch")
    for rel, content in expected.items():
        if (target / rel).read_bytes() != content.encode("utf-8"):
            raise ValueError("output content mismatch")


def build_dir(target: Path, expected: dict[str, str]) -> None:
    """Create a new output directory exclusively and verify it after writing."""
    target.mkdir(parents=True, exist_ok=False)
    (target / "records").mkdir()
    for rel, content in expected.items():
        path = target / rel
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    check_dir(target, expected)


def load_registered() -> tuple[dict[str, Any], dict[str, str]]:
    """Load the already validated history snapshot and its reviewed titles."""
    payload = json.loads(history.build_registered())
    return payload, history.review_copy(payload["nodes"])["titles"]


def main(argv: list[str] | None = None) -> int:
    """Build a new directory or check one without modifying it."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", type=Path)
    mode.add_argument("--check", type=Path)
    args = parser.parse_args(argv)
    try:
        payload, titles = load_registered()
        expected = render(payload, titles)
        if args.build is not None:
            build_dir(args.build, expected)
        else:
            check_dir(args.check, expected)
    except (OSError, ValueError, KeyError, UnicodeDecodeError) as exc:
        print(f"study_memory: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
