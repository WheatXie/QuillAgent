"""文档死链检查脚本（R01）的单元测试。"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check-docs.py"


def _load_script() -> ModuleType:
    """按路径加载 scripts/check-docs.py，避免受连字符文件名限制。"""
    spec = importlib.util.spec_from_file_location("check_docs", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _make_mini_repo(tmp_path: Path) -> Path:
    """搭一个最小假仓库，包含真实存在的目录与文件。"""
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "backend" / "src").mkdir(parents=True)
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / "eval").mkdir()

    (tmp_path / "docs" / "adr" / "0001-demo.md").write_text("# 0001\n", encoding="utf-8")
    (tmp_path / "scripts" / "check.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    (tmp_path / "backend" / "src" / "app.py").write_text("", encoding="utf-8")
    (tmp_path / "frontend" / "src" / "App.tsx").write_text("", encoding="utf-8")
    (tmp_path / "eval" / "run.py").write_text("", encoding="utf-8")
    return tmp_path


def test_allows_valid_external_and_template_refs(tmp_path: Path) -> None:
    """有效路径、外部仓库路径、模板占位符与代码块内容都应放行。"""
    repo = _make_mini_repo(tmp_path)
    (repo / "AGENTS.md").write_text(
        "\n".join(
            [
                "# 入口",
                "有效路径：`./scripts/check.sh`、`backend/src/app.py:10-20`、`frontend/src/App.tsx`、`eval/run.py`。",
                "有效目录：`docs/adr/`。",
                "外部参考：`../WeKnora`、`../PaperSage`、`../论文合集`。",
                "模板占位：`docs/adr/<id>.md`、`backend/src/*.py`、`frontend/src/{a,b}`。",
                "有效链接：[ADR](docs/adr/0001-demo.md#top) 与 [外链](https://example.com) 与 [外部](../WeKnora/README.md)。",
                "```bash",
                "cat docs/not-checked-inside-code-fence.md",
                "```",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    mod = _load_script()
    assert mod.scan([], root=repo) == []
    assert mod.main(["--root", str(repo)]) == 0


def test_catches_broken_backtick_and_markdown_links(tmp_path: Path) -> None:
    """反引号失效路径与 Markdown 相对死链都必须被精准检出。"""
    repo = _make_mini_repo(tmp_path)
    (repo / "AGENTS.md").write_text(
        "缺失文档：`docs/decisions.md` 与命令 `node scripts/missing.mjs <arg>`。\n",
        encoding="utf-8",
    )
    (repo / "docs" / "guide.md").write_text(
        "失效链接：[规范](adr/9999-missing.md) 与 `docs/SKILLS-FRONTEND.md`。\n",
        encoding="utf-8",
    )

    mod = _load_script()
    broken = mod.scan([], root=repo)
    summary = {(item.source.relative_to(repo).as_posix(), item.kind, item.raw) for item in broken}
    assert summary == {
        ("AGENTS.md", "backtick", "docs/decisions.md"),
        ("AGENTS.md", "backtick", "scripts/missing.mjs"),
        ("docs/guide.md", "link", "adr/9999-missing.md"),
        ("docs/guide.md", "backtick", "docs/SKILLS-FRONTEND.md"),
    }


def test_cli_accepts_explicit_paths_and_returns_status_code(tmp_path: Path) -> None:
    """命令行传入指定文件时只扫该目标，有死链退出码为 1，无死链为 0。"""
    repo = _make_mini_repo(tmp_path)
    ok_doc = repo / "docs" / "ok.md"
    bad_doc = repo / "docs" / "bad.md"
    ok_doc.write_text("正常：`scripts/check.sh` 与 [0001](adr/0001-demo.md)\n", encoding="utf-8")
    bad_doc.write_text("死链：`frontend/src/Ghost.tsx`\n", encoding="utf-8")

    ok_run = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--root", str(repo), "docs/ok.md"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_run.returncode == 0

    bad_run = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--root", str(repo), "docs/bad.md"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_run.returncode == 1
    assert "frontend/src/Ghost.tsx" in bad_run.stdout
