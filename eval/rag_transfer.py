"""Replay PDF evidence-location diagnostics from positions and context counts alone."""

import hashlib
import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROTOCOL = HERE / "datasets/rag-transfer.v1.json"
CHOICE = HERE / "baselines/rag-choice.json"
SNAPSHOT = HERE / "baselines/rag-transfer.json"
PIN = json.loads(PROTOCOL.read_bytes())
SYSTEMS = PIN["systems"]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _clip_hits(target, entry):
    page, left, right = target
    key, length, offset, full_cost, prefix_cost, query_cost = entry
    source, pos = key.rsplit(":", 1)
    start = int(pos)
    if (
        start < 0
        or start % 680
        or not 0 < length <= 900
        or not 0 <= offset <= max(0, length - 450)
        or min(full_cost, prefix_cost, query_cost) < 1
    ):
        raise ValueError("Invalid window or clipping position")
    page_hit = source == page
    full = page_hit and start <= left and right <= start + length
    return {
        "paper": source.split(":")[0] == page.split(":")[0],
        "page": page_hit,
        "full": full,
        "prefix": full and right <= start + 450,
        "query": full and start + offset <= left and right <= start + offset + 450,
        "full_tokens": full_cost,
        "prefix_tokens": prefix_cost,
        "query_tokens": query_cost,
        "full_chars": length,
        "clip_chars": min(length, 450),
        "shifted": int(offset > 0),
    }


def measure(target: list, entries: list) -> dict[str, int]:
    """Only an intact positive span in one retrieved window counts."""
    papers = [e[0].split(":")[0] for e in entries]
    if (
        len(entries) > 5
        or len({e[0] for e in entries}) != len(entries)
        or not 0 <= target[1] < target[2]
    ):
        raise ValueError("Invalid top five or target")
    parts = [_clip_hits(target, e) for e in entries]
    result = {
        k: int(any(p[k] for p in parts)) for k in ("paper", "page", "full", "prefix", "query")
    }
    for k in (
        "full_tokens",
        "prefix_tokens",
        "query_tokens",
        "full_chars",
        "clip_chars",
        "shifted",
    ):
        result[k] = sum(p[k] for p in parts)
    result.update(
        windows=len(entries),
        redundant=len(entries) - len(set(papers)),
        off_target=sum(not p["paper"] for p in parts),
        wrong_page=sum(p["paper"] and not p["page"] for p in parts),
        prefix_lost=result["full"] - result["prefix"],
        query_lost=result["full"] - result["query"],
        gained=int(result["query"] > result["prefix"]),
        lost=int(result["query"] < result["prefix"]),
        net=result["query"] - result["prefix"],
    )
    return result


def summarize(rows: list) -> dict:
    """Totals use query counts for evidence and window counts for context cost."""
    by_system = {}
    for name in SYSTEMS:
        total = Counter()
        for row in rows:
            positions = row["top"][name]
            if any(type(i) is not int or not 0 <= i < len(row["windows"]) for i in positions):
                raise ValueError("Invalid index")
            total.update(measure(row["target"], [row["windows"][i] for i in positions]))
        by_system[name] = dict(total)
    return {"queries": len(rows), "systems": by_system}


def _crop_followup(rows: dict) -> dict:
    """Separate post-hoc diagnostic on the registered windows. Never run the encoder."""
    protocol = HERE / "datasets/rag-crop.v1.json"
    positions = HERE / "baselines/rag-crop.json"
    raw = positions.read_bytes()
    if (
        hashlib.sha256(raw).hexdigest()
        != "7b60adcfc3bd256bb838545b494c99b06b8aa29a06a62798aa74544fc9385917"
    ):
        raise ValueError("Frozen crop choices changed")
    snapshot = json.loads(raw)
    if snapshot["protocol"] != _digest(protocol):
        raise ValueError("Crop protocol changed")
    counts = {s: {m: {"center": 0, "semantic": 0} for m in ("rrf", "convex")} for s in ("D", "H")}
    for q, row in rows.items():
        for system, total in counts[q[0]].items():
            found = set()
            for index in row["top"][system]:
                key, length, _, *costs = row["windows"][index]
                selected, scores = snapshot["positions"][q][key]
                last = max(0, length - 450)
                starts = sorted({0, last // 2, last})
                if len(starts) != len(scores) or starts[scores.index(max(scores))] != selected:
                    raise ValueError("Incorrect semantic crop")
                for strategy, offset in (("center", last // 2), ("semantic", selected)):
                    if _clip_hits(row["target"], [key, length, offset, *costs])["query"]:
                        found.add(strategy)
            for strategy in found:
                total[strategy] += 1
    return counts


def replay(path: Path = SNAPSHOT) -> dict:
    """Check fingerprints and document-disjoint splits before reporting totals."""
    expected = "d569ad3a14313d8bea7809a1bf30df96795e85d22901638bcfa5ccbcaad9c86f"
    raw = path.read_bytes()
    if path == SNAPSHOT and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Frozen transfer snapshot changed")
    data = json.loads(raw)
    if data["protocol"] != _digest(PROTOCOL) or data["choice"] != _digest(CHOICE):
        raise ValueError("Incorrect protocol or weight source")
    rows = data["rows"]
    docs = {row["target"][0].split(":")[0] for row in rows.values()}
    domains = sorted({row["domain"] for row in rows.values()})
    if len(rows) != 48 or len(docs) != 48 or len(domains) != 8:
        raise ValueError("Unexpected sources")
    result = {"corpus": data["corpus"], "weight": json.loads(CHOICE.read_bytes())["weight"]}
    for split, n in (("D", 2), ("H", 4)):
        selected = [row for q, row in rows.items() if q.startswith(split)]
        if Counter(row["domain"] for row in selected) != dict.fromkeys(domains, n):
            raise ValueError("Unbalanced split")
        result[split] = summarize(selected)
        if split == "H":
            result["H_domains"] = {
                d: summarize([r for r in selected if r["domain"] == d]) for d in domains
            }
    if path == SNAPSHOT:
        result["crop_followup"] = _crop_followup(rows)
    return result


if __name__ == "__main__":
    print(json.dumps(replay(), allow_nan=False))
