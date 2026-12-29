"""同题四臂。两个证据槽共同判一道题，按可见位置链复核最早失配。"""

import json

from qa_lib import tool_signals
from qa_lib.attribution import digest, require
from qa_lib.case_projection import Gap, Group, Row
from qa_lib.evidence_checks import fields, registered, trial

_FIXTURE = "df5df82c27a5b995aadbce17e3dedf612c8b332432bca13069901795bd9c981c"
_SOURCES = "0dfe0cab6355559f12ba4007113793b50429bb2ad57115ceeca8e771ddedc0d1"
_DEPTH = {"one3": [3], "wide6": [6], "pooled": [3, 3], "team": [3, 3]}
_STAGES = {
    "retrieval": "retrieval",
    "selection": "context",
    "truncated": "crop",
    "unused": "citation",
    "verifier": "citation",
    "wrong_slot": "locator",
}


def _judge(item: Row, spec: Row, arm: str, labels: set[str]) -> Row:
    fields(item, "refused delivered picked ranks sent used hits stages ok")
    ranks = item["ranks"]
    require(isinstance(ranks, list))
    found: set[str] = set()
    for pool, limit in zip(ranks, _DEPTH[arm], strict=True):
        require(
            isinstance(pool, list) and len(set(pool)) == len(pool) <= limit and set(pool) <= labels
        )
        found.update(pool)
    sent = set(item["sent"].values())
    require(len(sent) == len(item["sent"]) <= 4 and sent <= found)
    require(item["sent"].keys() == {f"E{i + 1}" for i in range(len(sent))})
    delivered = set(item["delivered"])
    require(item["delivered"] == sorted(delivered) and delivered <= sent)
    picked, used = item["picked"], item["used"]
    require(isinstance(picked, list) and isinstance(used, list) and len(picked) == len(used) == 2)
    for p, u in zip(picked, used, strict=True):
        require((p is None or p in sent) and (u is None or p == u))
    refused = item["refused"]
    require(type(refused) is bool and not (refused and any(used)))
    cited = delivered.intersection(used)
    need = spec["need"]
    require(digest(item["hits"]) == digest([len(set(need) & s) for s in (found, delivered, cited)]))
    stages = {}
    for index, label in enumerate(need):
        chain = {
            "retrieval": found,
            "selection": sent,
            "truncated": delivered,
            "unused": picked,
            "verifier": cited,
            "wrong_slot": [used[index]],
        }
        stages[label] = next((k for k, v in chain.items() if label not in v), "aligned")
    require(item["stages"] == stages)
    missed = next((stage for k, stage in _STAGES.items() if k in stages.values()), None)
    passed = missed is None if need else refused
    require(item["ok"] is passed)
    row = trial(
        spec["id"], passed, missed or "abstention", [arm, spec["id"], item], refused=refused
    )
    row["measurements"] = _measurements(arm, spec, item)
    return row


def _measurements(arm: str, spec: Row, item: Row) -> Row:
    need = spec["need"]
    if not need:
        return tool_signals.team_slots(arm, spec["id"], item)
    if arm != "team":
        return {}
    order = (*_STAGES, "aligned")
    return {f"slot_{i}": order.index(item["stages"][label]) for i, label in enumerate(need, 1)}


def contrast(data: Row) -> list[Group]:
    """只对四组各自复核汇总，不跨策略合并分母。"""
    if "questions" not in data:
        raise Gap("aggregate_only")
    fields(data, "version sources summary questions")
    fixture = json.loads(registered("eval/datasets/team-contrast.v1.json", _FIXTURE))
    source = json.loads(registered("eval/datasets/research-benchmark.v2.json", _SOURCES))
    labels = {e["id"] for e in source["evidence"]}
    labels.update(label for doc in fixture["synthetic"].values() for label, _ in doc)
    require(len(labels) == 62 and digest([data["version"], data["sources"]]) == digest([1, 62]))
    specs = fixture["cases"]
    tasks = {s["id"]: 1 for s in specs}
    controls = {s["id"]: "no_evidence" for s in specs if not s["need"]}
    questions = data["questions"]
    require(questions.keys() == tasks.keys() and data["summary"].keys() == _DEPTH.keys())
    for arms in questions.values():
        require(arms.keys() == _DEPTH.keys())
        require(arms["one3"]["ranks"] == [arms["wide6"]["ranks"][0][:3]])
        require(arms["pooled"]["ranks"] == arms["team"]["ranks"])
    groups = []
    for arm in _DEPTH:
        rows = [_judge(questions[s["id"]][arm], s, arm, labels) for s in specs]
        results = [q[arm] for q in questions.values()]
        complete = sum(r["ok"] for r in results if r["stages"])
        refusal = sum(r["ok"] for r in results if not r["stages"])
        aligned = sum(stage == "aligned" for r in results for stage in r["stages"].values())
        require(
            digest(data["summary"][arm])
            == digest(
                {"complete": [complete, 12], "refusal": [refusal, 3], "aligned": [aligned, 24]}
            )
        )
        groups.append(
            Group(
                "team-contrast.v1",
                digest([_FIXTURE, _SOURCES]),
                "v1",
                arm,
                "synthetic",
                tasks,
                rows,
                controls,
            )
        )
    return groups
