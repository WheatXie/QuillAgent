#!/usr/bin/env python3
"""检查 Markdown 文档中的仓库相对路径与相对链接是否失效。

默认扫描 AGENTS.md 与 docs/ 下全部 Markdown 文件，也可通过命令行指定文件或目录。
外部仓库路径（../...）与占位模板路径自动放行。
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 仅校验以这些仓库顶级目录开头的反引号相对路径
REPO_PREFIXES = ("docs/", "scripts/", "backend/", "frontend/", "eval/")

# 匹配单行反引号包裹片段与 Markdown 链接目标
BACKTICK_RE = re.compile(r"`([^`\n]+)`")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")
# 匹配尾部行号或锚点，如 :12-34、:12,34、#L10-L20
LINE_SUFFIX_RE = re.compile(r"(?::\d[\d,-]*|#\S*)$")

# 含有这些字符说明是占位符或通配模板，不按真实路径校验
TEMPLATE_MARKERS = ("<", ">", "*", "{", "}", "...", "…")
EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "file://", "#")


@dataclass(frozen=True)
class BrokenRef:
    """一条失效的文档路径或链接引用。"""

    source: Path
    line: int
    raw: str
    kind: str


def _is_template(raw: str) -> bool:
    """判断路径文本是否属于占位模板或通配表达式。"""
    return any(marker in raw for marker in TEMPLATE_MARKERS)


def _strip_suffix(raw: str) -> str:
    """去掉路径尾部的行号、锚点与多余标点。"""
    cleaned = raw.strip().rstrip(".,;:")
    return LINE_SUFFIX_RE.sub("", cleaned)


def _is_within_root(path: Path, root: Path) -> bool:
    """判断解析后的路径是否仍在仓库根目录下。"""
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _check_backticks(line: str, md_file: Path, line_no: int, root: Path) -> list[BrokenRef]:
    """检查一行中的反引号仓库相对路径。"""
    broken: list[BrokenRef] = []
    for match in BACKTICK_RE.finditer(line):
        for piece in match.group(1).split():
            token = _strip_suffix(piece)
            if not token or token.startswith("../") or _is_template(token):
                continue
            normalized = token.removeprefix("./")
            if not normalized.startswith(REPO_PREFIXES):
                continue
            if not (root / normalized).exists():
                broken.append(BrokenRef(md_file, line_no, token, "backtick"))
    return broken


def _check_links(line: str, md_file: Path, line_no: int, root: Path) -> list[BrokenRef]:
    """检查一行中的 Markdown 相对链接目标。"""
    broken: list[BrokenRef] = []
    for match in MD_LINK_RE.finditer(line):
        raw_target = match.group(1).strip()
        if not raw_target or raw_target.startswith(EXTERNAL_SCHEMES):
            continue
        target = raw_target.split("#", 1)[0].split("?", 1)[0]
        if not target or _is_template(target):
            continue
        resolved = (md_file.parent / target).resolve()
        # 指向仓库外部的相对链接（如 ../WeKnora）自动放行
        if not _is_within_root(resolved, root):
            continue
        if not resolved.exists():
            broken.append(BrokenRef(md_file, line_no, raw_target, "link"))
    return broken


def check_markdown_file(md_file: Path, root: Path) -> list[BrokenRef]:
    """扫描单个 Markdown 文件，跳过围栏代码块，返回全部失效引用。"""
    broken: list[BrokenRef] = []
    in_fence = False
    for line_no, line in enumerate(md_file.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        broken.extend(_check_backticks(line, md_file, line_no, root))
        broken.extend(_check_links(line, md_file, line_no, root))
    return broken


def collect_markdown_files(targets: list[str], root: Path) -> list[Path]:
    """收集待扫描的 Markdown 文件；未传目标时默认扫 AGENTS.md 与 docs/。"""
    if not targets:
        defaults: list[Path] = []
        agents = root / "AGENTS.md"
        if agents.is_file():
            defaults.append(agents)
        docs_dir = root / "docs"
        if docs_dir.is_dir():
            # tickets/ 描述待新建的未来交付路径，默认跳过以免把未实现目标误报为死链
            defaults.extend(sorted(p for p in docs_dir.rglob("*.md") if "tickets" not in p.parts))
        return defaults

    files: list[Path] = []
    for raw in targets:
        candidate = Path(raw)
        path = candidate if candidate.is_absolute() else root / candidate
        if path.is_dir():
            files.extend(sorted(path.rglob("*.md")))
        elif path.is_file():
            files.append(path)
    return files


def scan(targets: list[str], root: Path = REPO_ROOT) -> list[BrokenRef]:
    """扫描全部目标 Markdown 文件并返回失效引用列表。"""
    broken: list[BrokenRef] = []
    for md_file in collect_markdown_files(targets, root):
        broken.extend(check_markdown_file(md_file, root))
    return broken


def main(argv: list[str] | None = None) -> int:
    """命令行入口：打印失效路径，发现死链返回 1，否则返回 0。"""
    parser = argparse.ArgumentParser(description="检查 Markdown 文档中的死链与失效路径")
    parser.add_argument(
        "paths", nargs="*", help="待扫描的 Markdown 文件或目录（默认 AGENTS.md 与 docs/）"
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="仓库根目录")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    broken = scan(args.paths, root=root)
    if not broken:
        print("文档路径检查通过：0 处死链")
        return 0

    for item in broken:
        try:
            display = item.source.resolve().relative_to(root)
        except ValueError:
            display = item.source
        print(f"{display}:{item.line}: [{item.kind}] {item.raw}")
    print(f"共发现 {len(broken)} 处文档死链")
    return 1


if __name__ == "__main__":
    sys.exit(main())
