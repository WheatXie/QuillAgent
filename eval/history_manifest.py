"""按条目固定历史清单。版本追加需审阅新条目并登记，旧指纹保持不变。"""

import hashlib
import json
from pathlib import Path
from typing import Any

# 规范 JSON 的 SHA-256。头部与条目分开固定，保留每个版本的完整字段。
_HEADER = "51e076c02206fd594d98459cb8754b5f38216939c904caacd5ab7c04eddc90e7"
_ENTRIES = {
    # 61e0e08
    ("memory-check-v1", "v1"): "87d866d4fa5531402b920e084853e5b90a15e2c14b35c1ef8f83695956998493",
    ("memory-arena-dev", "v1"): "4007908907250883a8ee87ac5491614ba81a80af498da58885185e2f3e6f136d",
    (
        "memory-arena-blind",
        "v1",
    ): "1ba42beefdc230f3a70a7182353265d04fcb367d5c530699e49400d3133ac736",
    (
        "rank-replay-holdout-1800",
        "v2-holdout-1800",
    ): "9ea852ab3f9a4d72739b1506306646b093d99408cde6730fe2335b8a7de57627",
    (
        "compression-holdout",
        "v2-holdout",
    ): "c0f3ec1f9f8c594994e2a230a76337b0d622a9088fba6b7eedbe51c209e6dd11",
    ("edit-bench-v1", "v1"): "cc4c660d21d32489634e9f2b4038e2a870205c5d9c83cbdd8364b2889c7bdc90",
    ("passages-v2", "v2"): "dfa935672cd9d946884fccf8e0b1aa2a1be35681775bc7ad79e290559deaf3e1",
    ("search-bench-bm25", "v1"): "64c8a345f804033ae079aeec54727141e1886a2bd77bd1b0e6aaf025e8bf18b4",
    ("numeric-check-v1", "v1"): "30027f86e37c5dbc81cc36687bb94f029eba2b8c40c8187560a126c11838efa0",
    (
        "numeric-challenge-v1",
        "v1",
    ): "6b9665ea2b18a7d70d76a0b01c9b6e2dc9caeb935d8c06d57a91b7ad4a655ef4",
    ("numeric-replay-v1", "v1"): "137e84fb45626035ae2426b7f5523c0fe344160c7def64bdb8c328439501e770",
    ("team-contrast-v1", "v1"): "efff3a0254a1f1ca6649dfb0156bb19c7a0538820eb28530dd5a4dbf48bdf29b",
    (
        "annotation-synthetic",
        "v1",
    ): "528b9b0a618bfb6b2bd0d76d4c7c2fe5ce58f225e287dc7170dd91e332ec0eb6",
    (
        "annotation-papers",
        "v1-8papers",
    ): "64067779c1311d3b75e42331e9f36de41ef3b8f35bfa94ae6b2a48e1fba19f9b",
    (
        "stage1-chunking-v1",
        "v1",
    ): "d5d2b1db3c9ebc8c939561eb8fe391f76bf8bcf5a320fb3bbaf64e4c3206f43d",
    (
        "stage2-hybrid-dev",
        "v1-dev",
    ): "9ecc4d38f0832aceed8bd92e44b597721ced2ac5b8d011ce2b0f70b122461f60",
    (
        "stage3-agent-dev",
        "v1-dev",
    ): "49bafff6b895e0d1df669ab173453e38a56416cef27f41244bd8ac4c0f910c78",
    (
        "stage3-agent-holdout",
        "v2-holdout",
    ): "86993f52b584927177040f1bbae18bc2b49d87120307179ede8b591b3f30a6ab",
    (
        "reproduction-docker",
        "v1",
    ): "4bf20bd4b936b68f777bf38eeeb99b750052543b5ac649fc27f2fa140d845450",
    (
        "frontend-initial-bundle",
        "4e35e69",
    ): "7d0247aadbaa887a8a953069d0028e52bfe42b77662fed550a2c8d9520050d4d",
    (
        "team-live-smoke",
        "56d8e3e/6bff98c",
    ): "16cb71e006373f483a27b0fc95f6619413eeab821045b9433f44951e8dd7a825",
    ("industry-v1", "v1"): "2d18c540510e710fb0aad0c3217c8918073d25cfffc6aad33137d46a66a8347c",
    ("agent-state-v1", "v1"): "0571c3c8241a20e4704d68292205b87da000b08bdadf56c167d02fbb1f5bee98",
    ("memory-paired-v1", "v1"): "42edb93599612a0dc6a27f0a184d5353a22b512f3413e714976719ba38022272",
    (
        "compression-paired-v1",
        "v1",
    ): "bb6e893dbdef05ee6e2d9315d511bc3236bae55cde8ecb5a49d46a806af5011a",
    (
        "agent-reliability-v1",
        "v2",
    ): "8f471ef9ec5210ad83af51e6b93bc154180cd837b55842733375695f2e49a1cb",
    ("rag-scifact-v1", "v1"): "c67b5503ad1cfda2734b6f414899cb2c2478b6da4702d03d99d59502c0d0e177",
    ("rag-transfer-v1", "v1"): "f8c88a77a61f5f1119d6c1a513128b867e58c5bbbf68b35c1c2c5cdfd4bdb407",
    # 378daeb
    (
        "qasper-evidence-v1",
        "0.3.0",
    ): "cd468128907699cb73df441fe955dddd4e807f879e58f5d326a032603d5e32bb",
}


def _digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate historical field")
    return fields


def load_history(path: Path) -> dict[str, Any]:
    """只返回已登记的完整历史清单，保留原指标与缺失分母。"""
    history = json.loads(path.read_bytes(), object_pairs_hook=_unique_fields)
    if not isinstance(history, dict) or not isinstance(history.get("entries"), list):
        raise ValueError("invalid history manifest")
    if _digest({k: v for k, v in history.items() if k != "entries"}) != _HEADER:
        raise ValueError("historical header changed")
    expected = _ENTRIES.copy()
    for item in history["entries"]:
        if not isinstance(item, dict) or not isinstance(item.get("scope"), dict):
            raise ValueError("invalid historical entry")
        name, version = item.get("id"), item["scope"].get("data_version")
        if not isinstance(name, str) or not isinstance(version, str):
            raise ValueError("invalid historical identity")
        if expected.pop((name, version), None) != _digest(item):
            raise ValueError("unknown, duplicate or changed historical entry")
    if expected:
        raise ValueError("missing historical entry")
    return history
