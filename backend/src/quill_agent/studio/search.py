"""直接查当前版本的文稿。按文字找段落，必要时在相同快照上按关键词补找。"""

import unicodedata
from collections.abc import Sequence
from typing import Literal, TypedDict

from quill_agent.retrieval.bm25 import volatile_bm25


class DraftHit(TypedDict):
    """原稿的证据编号不用于编辑稿。按文稿版本和块 ID 重新定位。"""

    block_id: str
    match: Literal["literal", "keywords", "semantic"]
    excerpt: str


def fold(text: str) -> str:
    """大小写、全半角、连续空白的差异不影响原句查找。"""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def literal_search(
    rows: Sequence[tuple[str, str]], query: str, *, limit: int = 12
) -> list[DraftHit]:
    """常规字面查找，不执行用户输入的代码、命令或正则。"""
    target = fold(query)
    if not target or limit < 1:
        return []
    matches: list[DraftHit] = []
    for block_id, text in rows:
        content = fold(text)
        at = content.find(target)
        if at >= 0:
            # 用原文做展示。字符折叠可能改变长度，定位只使用段落 ID。
            pos = max(0, at - 80)
            matches.append(
                {"block_id": block_id, "match": "literal", "excerpt": text[pos : pos + 280]}
            )
            if len(matches) >= limit:
                break
    return matches


def search_draft(
    rows: Sequence[tuple[str, str]],
    query: str,
    *,
    limit: int = 12,
    mode: Literal["auto", "literal", "keywords"] = "auto",
) -> list[DraftHit]:
    """没有精确命中才按词搜索。候选只作跳转提示，不能据此直接做替换。"""
    if not query.strip() or limit < 1:
        return []
    if mode != "keywords":
        hits = literal_search(rows, query, limit=limit)
        if hits or mode == "literal":
            return hits
    contents = dict(rows)
    return [
        {"block_id": key, "match": "keywords", "excerpt": contents[key][:280]}
        for key, _ in volatile_bm25(rows, query, top_k=limit)
    ]
