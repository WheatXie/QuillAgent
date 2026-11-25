#!/usr/bin/env python3
"""按 manifest 重新拉取缺失的论文 PDF。

素材本身不进版本库，换台机器就靠这个脚本复原。已有文件不覆盖。

    python3 scripts/fetch-corpus.py            # 只补缺失
    python3 scripts/fetch-corpus.py --force    # 全部重下
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures"
PAPERS = FIXTURES / "papers"
MANIFEST = FIXTURES / "manifest.json"

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) folio-corpus/1.0"


def fetch(url: str, dest: Path) -> int:
    """下载到临时文件再改名，中途断掉不会留下半个 PDF。"""
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as out:
        while chunk := resp.read(1 << 20):
            out.write(chunk)
    if tmp.read_bytes()[:4] != b"%PDF":
        tmp.unlink(missing_ok=True)
        raise ValueError("返回的不是 PDF，可能被拦了")
    tmp.replace(dest)
    return dest.stat().st_size


def main() -> int:
    """命令行入口：把评测用的论文从 arXiv 拉进 data/fixtures。"""
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    if not MANIFEST.exists():
        print(f"缺清单：{MANIFEST}", file=sys.stderr)
        return 1

    PAPERS.mkdir(parents=True, exist_ok=True)
    rows = json.loads(MANIFEST.read_text())
    got = skipped = failed = 0
    for row in rows:
        dest = PAPERS / row["file"]
        if dest.exists() and not args.force:
            skipped += 1
            continue
        url = row.get("pdf_url") or row["url"]
        try:
            size = fetch(url, dest)
            got += 1
            print(f"  + {row['file']} ({size // 1024} KB)")
        except Exception as exc:  # noqa: BLE001 单篇失败不影响整批
            failed += 1
            print(f"  ! {row['file']} 失败：{exc}  <- {url}")

    print(f"\n完成：下载 {got}，已有 {skipped}，失败 {failed}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
