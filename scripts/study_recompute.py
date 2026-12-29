"""从已锁定的只读备份复建本地手册数值契约。产物限本机，不写入仓库。"""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from scripts import study_archive as archive
from scripts import study_policy as policy
from scripts.study_recompute_rag import rag
from scripts.study_recompute_studio import studio

Row = dict[str, Any]
DIGESTS = {
    "guide": "1a1ac30ce342ca221bc3af12372b885838a1e89de171ea9e5323079dc13eb1b7",
    "decision": "2f4a9479ca40bedb86909931a0ebdfc59b6a5487b906394b0b2ff89e09f65c42",
    "studio": "5a679c72a268e6e455f94d094bf98d040d110d76573d616f1626916461cc8572",
    "qa": "3c4adb39bb7a147150470ed1545c06dbd4a8f4fa5a78e7f47e1f5b83e30e01e4",
    "agent": "b3c1ed005857573fd33dc5075f07b31c1c3918d9e69601cd5b1afe08526db9b1",
    "industry": "f288a621ff1694f45a72a96df70f9356ae3fa7e8184a22c95cf6d4e7a6313822",
    "rag": "17494114d242d4670e336e25b8193b9e209878e09d5e1ea57743c526ef040f65",
}


def _verify(pages: dict[str, str]) -> None:
    if {k: hashlib.sha256(v.encode()).hexdigest() for k, v in pages.items()} != DIGESTS:
        raise ValueError("snapshot")


def _links(item: archive.Node, archives: set[str]) -> Row:
    links = [
        n.attrs.get("href", "").removeprefix("#")
        for n in item.walk()
        if n.tag == "a" and n.attrs.get("href", "").startswith("#")
    ]
    mentions = sorted(set(re.findall(r"P[0-9]{3}(?![0-9])", item.plain())) - set(links))
    if (set(links) | set(mentions)) - archives:
        raise ValueError("reference")
    return {"refs": links, "mentions": mentions}


def _item(node: archive.Node, archives: set[str]) -> Row:
    key = node.attrs["id"]
    if not re.fullmatch(r"Q[0-9]{3}|[NX][0-9]{3}[ab]", key):
        raise ValueError("id")
    row = {
        "id": key,
        "domain": node.attrs["data-domain"],
        "kind": node.attrs["data-kind"],
        "result": node.attrs["class"],
        **_links(node, archives),
    }
    if len(row["refs"]) != {"Q": 1, "N": 0, "X": 2}[key[0]]:
        raise ValueError("links")
    return row


def _industry(html: str, projection: dict[str, archive.Node]) -> Row:
    # 单独读取链接和编号，不能从已移除样本内容的投影猜测关联。
    details = [
        n for n in archive._parse("links", html).walk() if n.tag == "details" and "id" in n.attrs
    ]
    archives = [n.attrs["id"] for n in details if "data-kind" not in n.attrs]
    if archives != [f"P{i:03}" for i in range(1, 97)]:
        raise ValueError("archive order")
    items = [_item(n, set(archives)) for n in details if "data-kind" in n.attrs]
    if len(items) != 128 or Counter(r["result"] for r in items) != {"fail": 4, "pass": 124}:
        raise ValueError("items")
    for i, row in enumerate(items, 1):
        attrs = projection[row["id"]].attrs
        if attrs["data-ordinal"] != str(i) or any(
            attrs["data-" + k] != row[k] for k in ("domain", "kind", "result")
        ):
            raise ValueError("item projection")
    if any(
        projection[k].attrs["data-archive-ordinal"] != str(i) for i, k in enumerate(archives, 1)
    ):
        raise ValueError("archive projection")
    return {
        "article": "legacy-industry",
        "list": "list",
        "counter": "count",
        "items": items,
        "archives": archives,
        "textFields": ["id", "domain", "kind", "result", "refs", "mentions"],
        "rawTextSearch": False,
    }


def filter_ids(
    data: Row, *, domain: str = "", kind: str = "", result: str = "", text: str = ""
) -> list[str]:
    """四个条件取交集。文本仅搜代号和枚举，归档本身不随题目一起隐藏。"""
    fields = {"domain": domain, "kind": kind, "result": result}
    for key, allowed in (
        ("domain", policy.DOMAINS),
        ("kind", policy.KINDS),
        ("result", {"pass", "fail"}),
    ):
        if fields[key] and fields[key] not in allowed:
            raise ValueError("filter")
    matches = []
    for row in data["items"]:
        tokens = [
            row["id"],
            row["domain"],
            row["kind"],
            row["result"],
            *row["refs"],
            *row["mentions"],
        ]
        if (
            all(not v or row[k] == v for k, v in fields.items())
            and text.strip().lower() in " ".join(tokens).lower()
        ):
            matches.append(row["id"])
    return matches


def _controls(ledger: Row, groups: Row, nodes: dict[str, archive.Node]) -> list[Row]:
    controls = [
        c
        for c in ledger["controls"]
        if c["article"] in {"legacy-industry", "legacy-rag"}
        or c["field"].removeprefix("data-") in groups
    ]
    for key, group in groups.items():
        actual = [c["value"] for c in controls if c["field"] == "data-" + key]
        if sorted(actual) != sorted(group["states"]) or set(group["targets"]) - nodes.keys():
            raise ValueError("studio controls")
    if len(controls) != 30 or not {"list", "count", "matches"} <= nodes.keys():
        raise ValueError("controls")
    return controls


def build(root: Path) -> Row:
    """传入包含 sha256.json 和 study/ 的绝对备份目录，返回可序列化的数值与锚点。"""
    pages = archive._sources(root)
    _verify(pages)
    html, ledger = archive.project(pages)
    archive._validate(html, ledger)
    archive.verify_baseline(html, ledger)
    nodes = {n.attrs["id"]: n for n in archive._parse("projection", html).walk() if "id" in n.attrs}
    groups = studio(pages["studio"])
    return {
        "version": 1,
        "sha256": DIGESTS.copy(),
        "projectionSha256": hashlib.sha256(html.encode()).hexdigest(),
        "controls": _controls(ledger, groups, nodes),
        "studio": groups,
        "industry": _industry(pages["industry"], nodes),
        "rag": rag(archive._parse("rag", pages["rag"]), nodes["legacy-rag"]),
    }


def write(root: Path, destination: Path) -> None:
    """仅在已存在的私有目录中新建文件，不覆盖备份和已有产物。"""
    parent = destination.parent
    if (
        parent.resolve() != parent
        or parent.stat().st_mode & 0o777 != 0o700
        or parent.is_relative_to(root)
    ):
        raise ValueError("private output")
    data = json.dumps(build(root), allow_nan=False, indent=2).encode()
    with destination.open("xb") as output:
        destination.chmod(0o600)
        output.write(data)
