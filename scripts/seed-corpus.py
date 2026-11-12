#!/usr/bin/env python3
"""把 data/fixtures/papers 里的素材灌进 folio。

素材清单在 data/fixtures/manifest.json，脚本按文件名去重，重复跑不会灌两遍。

    python3 scripts/seed-corpus.py                 # 默认 http://127.0.0.1:8000
    python3 scripts/seed-corpus.py --api http://127.0.0.1:8001 --name "自定义项目名"
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures"
MANIFEST = FIXTURES / "manifest.json"


def api_get(base: str, path: str):
    with urllib.request.urlopen(f"{base}{path}", timeout=30) as resp:
        return json.loads(resp.read())


def api_post_json(base: str, path: str, payload: dict):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{base}{path}", data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def api_upload(base: str, workspace_id: str, pdf: Path):
    """手写 multipart，省得为这个脚本装 requests。"""
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(pdf.name)[0] or "application/pdf"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="workspace_id"\r\n\r\n{workspace_id}\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{pdf.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    body = head + pdf.read_bytes() + tail
    req = urllib.request.Request(
        f"{base}/api/documents",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--name", default="Agent 论文素材（30 篇）")
    args = ap.parse_args()

    if not MANIFEST.exists():
        print(f"缺清单：{MANIFEST}", file=sys.stderr)
        return 1
    rows = json.loads(MANIFEST.read_text())

    workspaces = api_get(args.api, "/api/workspaces")
    ws = next((w for w in workspaces if w["name"] == args.name), None)
    if ws is None:
        ws = api_post_json(args.api, "/api/workspaces", {"name": args.name})
        print(f"新建项目 {ws['id']} {ws['name']}")
    else:
        print(f"复用项目 {ws['id']} {ws['name']}，已有 {len(ws['documents'])} 篇")

    have = {d["filename"] for d in ws["documents"]}
    ok = skipped = failed = 0
    for row in rows:
        pdf = FIXTURES / "papers" / row["file"]
        if row["file"] in have:
            skipped += 1
            continue
        if not pdf.exists():
            print(f"  跳过（文件不在）：{row['file']}")
            failed += 1
            continue
        try:
            doc = api_upload(args.api, ws["id"], pdf)
            ok += 1
            print(f"  + {doc['filename']} ({doc['size_bytes'] // 1024} KB)")
        except Exception as exc:  # noqa: BLE001 批量脚本，单篇失败不影响其余
            failed += 1
            print(f"  ! {row['file']} 上传失败：{exc}")

    total = len(api_get(args.api, "/api/workspaces"))
    print(f"\n完成：新增 {ok}，已存在 {skipped}，失败 {failed}；项目总数 {total}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
