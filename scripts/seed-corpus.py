#!/usr/bin/env python3
"""把 data/fixtures/papers 里的素材灌进 QuillAgent。

素材清单在 data/fixtures/manifest.json，脚本按文件名去重，重复跑不会灌两遍。

    python3 scripts/seed-corpus.py                 # 默认 http://127.0.0.1:8000
    python3 scripts/seed-corpus.py --api http://127.0.0.1:8001 --name "自定义项目名"
"""

import argparse
import json
import mimetypes
import sys
import urllib.request
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "data" / "fixtures"
MANIFEST = FIXTURES / "manifest.json"


def api_get(base: str, path: str) -> Any:
    """GET 一个接口并解出 JSON。"""
    with urllib.request.urlopen(f"{base}{path}", timeout=30) as resp:
        return json.loads(resp.read())


def api_post_json(base: str, path: str, payload: dict[str, Any]) -> Any:
    """POST 一段 JSON。"""
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"{base}{path}",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def api_upload(base: str, project_id: str, pdf: Path) -> Any:
    """手写 multipart，省得为这个脚本装 requests。"""
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(pdf.name)[0] or "application/pdf"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{pdf.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{base}/api/projects/{project_id}/files",
        data=head + pdf.read_bytes() + tail,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read())


def ensure_project(base: str, name: str) -> str:
    """按名字找项目，没有就建一个，返回项目 id。"""
    for project in api_get(base, "/api/projects"):
        if project["name"] == name:
            print(f"复用项目 {project['id']} {project['name']}")
            return str(project["id"])
    created = api_post_json(base, "/api/projects", {"name": name})
    print(f"新建项目 {created['id']} {created['name']}")
    return str(created["id"])


def existing_files(base: str, project_id: str) -> set[str]:
    """项目里已有的文件名，用来跳过已经灌过的。"""
    tree = api_get(base, f"/api/projects/{project_id}/tree")
    return {item["name"] for item in tree["files"]}


def upload_missing(base: str, project_id: str, rows: list[dict[str, Any]]) -> tuple[int, int, int]:
    """逐条补灌缺失的论文，返回新增、已存在、失败三个计数。"""
    have = existing_files(base, project_id)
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
            item = api_upload(base, project_id, pdf)
        # 批量脚本，单篇失败不影响其余
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ! {row['file']} 上传失败：{exc}")
            continue
        ok += 1
        print(f"  + {item['name']} ({item['size_bytes'] // 1024} KB)")
    return ok, skipped, failed


def main() -> int:
    """命令行入口：按清单把论文灌进指定项目，重复跑跳过已有的。"""
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--name", default="Agent 论文素材（30 篇）")
    args = ap.parse_args()

    if not MANIFEST.exists():
        print(f"缺清单：{MANIFEST}", file=sys.stderr)
        return 1
    rows = json.loads(MANIFEST.read_text())

    project_id = ensure_project(args.api, args.name)
    ok, skipped, failed = upload_missing(args.api, project_id, rows)
    total = len(api_get(args.api, "/api/projects"))
    print(f"\n完成：新增 {ok}，已存在 {skipped}，失败 {failed}；项目总数 {total}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
