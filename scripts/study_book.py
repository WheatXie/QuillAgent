"""python -m scripts.study_book --build 或 --check 私有暂存目录，仅生成待审离线单页。"""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from scripts import study_archive as archive
from scripts import study_history as history
from scripts import study_recompute as recompute

WORKSPACE = Path("/private/tmp/folio-20261229")
READER = Path(__file__).parent / "study_reader"
CSP = (
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
    "script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
    'base-uri \'none\'; form-action \'none\'">'
)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _render(payload: dict[str, Any], articles: str) -> tuple[bytes, bool]:
    template = archive._read(READER / "reader.html").decode()
    css = archive._read(READER / "reader.css").decode()
    js = archive._read(READER / "reader.js").decode()
    extension = any(p.name in {"legacy.js", "legacy.css"} for p in READER.iterdir())
    if extension:
        css += "\n" + archive._read(READER / "legacy.css").decode()
        js += "\n;\n" + archive._read(READER / "legacy.js").decode()
    if re.search(r"</style", css, re.I) or re.search(r"</script|<!--", js, re.I):
        raise ValueError("inline")
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    slots = {
        "<head>": "<head>\n  " + CSP,
        "/*__STUDY_CSS__*/": css,
        "/*__STUDY_JS__*/": js,
        "__STUDY_JSON__": data.translate({ord(c): f"\\u{ord(c):04x}" for c in "<>&\u2028\u2029"}),
        "<!--__STUDY_ARTICLES__-->": articles,
    }
    if any(template.count(token) != 1 for token in slots):
        raise ValueError("template")
    # 只扫描原模板，避免再次替换脚本或正文里的同名字符串。
    pattern = "|".join(map(re.escape, slots))
    return re.sub(pattern, lambda m: slots[m[0]], template).encode(), extension


def _files(root: Path, edits: Path | None) -> dict[str, bytes]:
    payload = json.loads(history.build_registered())
    payload.update(history.review_copy(payload["nodes"]))
    legacy = recompute.build(root)
    payload["legacy"] = legacy
    projection = archive._files(root, baseline=True, edits=edits)
    ledger = json.loads(projection["ledger.json"])
    articles = projection["articles.html"]
    sources = {k: row["sha256"] for k, row in ledger["pages"].items()}
    if sources != legacy["sha256"] or _digest(articles) != ledger["html_sha256"]:
        raise ValueError("snapshot")
    if not ledger["applied"] and _digest(articles) != legacy["projectionSha256"]:
        raise ValueError("projection")
    html, extension = _render(payload, articles.decode())
    manifest = {
        "status": "preview",
        "html_sha256": _digest(html),
        "source_sha256": sources,
        "articles_sha256": _digest(articles),
        "base_articles_sha256": legacy["projectionSha256"],
        "nodes": [node["id"] for node in payload["nodes"]],
        "articles": list(ledger["articles"]),
        "anchors": len(ledger["anchors"]),
        "edits": len(ledger["applied"]),
        "legacy_assets": extension,
        "controls": len(legacy["controls"]),
    }
    return {"index.html": html, "manifest.json": json.dumps(manifest, indent=2).encode()}


def rebuild(root: Path, folder: Path, *, check: bool = False, edits: Path | None = None) -> None:
    """仅允许私有工作目录下的新目录。复查时从输入重建并逐字节核对。"""
    if (
        folder.parent != WORKSPACE
        or WORKSPACE.resolve() != WORKSPACE
        or WORKSPACE.stat().st_mode & 0o777 != 0o700
        or folder.name == ".."
        or folder.is_symlink()
        or folder.is_relative_to(root)
        or folder.is_relative_to(history.ROOT)
        or (edits is not None and edits.parent != WORKSPACE)
    ):
        raise ValueError("path")
    files = _files(root, edits)
    if not check:
        folder.mkdir(mode=0o700)
        for name, data in files.items():
            with (folder / name).open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(data)
    archive._check(folder, files)


def main() -> None:
    """从固定只读备份复建，不接受任意 HTML 输入。"""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build", type=Path)
    mode.add_argument("--check", type=Path)
    parser.add_argument("--edits", type=Path)
    args = parser.parse_args()
    root = Path.home() / ".local/share/folio/backups/20261229-study-6e4ca82"
    rebuild(root, args.build or args.check, check=args.check is not None, edits=args.edits)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, IndexError, TypeError, RecursionError, StopIteration):
        sys.exit("invalid_preview")
