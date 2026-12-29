"""以登记题次重建状态、记忆与操作指标。"""

from math import isclose

from qa_lib.attribution import Row, digest, require
from qa_lib.metric_types import Bounds, Groups, Reading

_STATE = "state-trials.v1"
_BIT = Bounds(0, 1, integer=True)
SCALARS: dict[tuple[str, str], Bounds] = {
    ("reproduction.v1", "variance"): Bounds(0, 1e100),
    **{("team-contrast.v1", k): Bounds(0, 6, integer=True) for k in ("slot_1", "slot_2")},
    **{
        (d, k): Bounds(0, 2, integer=True)
        for d in ("numeric-check.v1", "numeric-challenge.v1")
        for k in ("expected_label", "actual_label")
    },
    (_STATE, "trajectory"): _BIT,
    (_STATE, "outcome"): _BIT,
    (_STATE, "duplicates"): Bounds(0, 10000, integer=True),
}


def _judge(
    row: Row,
    stages: tuple[str, ...],
    *,
    refusal: bool = False,
    can_miss: bool = False,
    pending: tuple[str, ...] = (),
) -> bool:
    status = row["status"]
    require(row["reason"] is None)
    if status == ("abstained_correct" if refusal else "passed"):
        require("failure" not in row)
        return True
    require(status == "failed" or (can_miss and status == "abstained_wrong"))
    failure = row["failure"]
    stage = failure["earliest_stage"]
    require(stage in stages and tuple(failure["unknown_items"]) == pending)
    require(failure["category"] == ("UNKNOWN_PENDING" if pending else stage.upper()))
    return False


def _state_grade(row: Row, m: Row) -> bool:
    task = row["task_id"]
    refusal = task in {
        "write_note_path_traversal",
        "unregistered_citation_blocked",
        "empty_evidence_abstention",
    }
    stages = ("permission", "other")
    if m.get("trajectory") != 1:
        stages += ("tool", "tool_arguments", "approval", "budget", "terminal")
    if m.get("trajectory") != 0 and m.get("outcome") != 1:
        stages += ("write", "citation", "locator", "answer")
    pending = ("grading",) if row.get("failure", {}).get("earliest_stage") == "other" else ()
    ok = _judge(row, stages, refusal=refusal, pending=pending)
    require(m.keys() <= {"trajectory", "outcome", "duplicates"})
    if ok:
        require(m.get("trajectory", 1) == m.get("outcome", 1) == 1)
    elif "trajectory" in m and "outcome" in m:
        require(not (m["trajectory"] and m["outcome"]))
    return ok


def _state(groups: Groups) -> dict[str, Reading]:
    trials, controls, duplicates = [], [], []
    for row in groups[_STATE, "scripted.v1"]:
        m = row["measurements"]
        if row["control"]:
            require(not m)
            controls.append(_judge(row, ("grading",)))
            continue
        ok = _state_grade(row, m)
        trials.append(ok)
        if row["task_id"] == "repeated_read_stops":
            require("duplicates" not in m)
        else:
            duplicates.append(m)
            if ok or m.get("trajectory"):
                require(not m.get("duplicates"))
    result = {
        "state": Reading(sum(trials), len(trials), "trial"),
        "caught": Reading(sum(controls), len(controls), "trial"),
    }
    grades = [r["measurements"] for r in groups[_STATE, "scripted.v1"] if not r["control"]]
    for key in ("trajectory", "outcome", "duplicates"):
        values = duplicates if key == "duplicates" else grades
        if all(key in v for v in values):
            result[key] = Reading(
                sum(v[key] for v in values), None if key == "duplicates" else len(values), "scalar"
            )
    return result


def _annotation(suite: str, groups: Groups) -> dict[str, Reading]:
    attempts: dict[str, dict[int, bool]] = {}
    controls = set()
    for row in groups["annotation.v1", "rotation"]:
        task, i = row["task_id"], row["attempt"]
        reject = bool(row["control"])
        require(not row["measurements"] and i not in attempts.setdefault(task, {}))
        if reject:
            require(row["control"] == task)
            controls.add(task)
        ok = _judge(row, ("locator",), refusal=reject, can_miss=not reject)
        if not ok:
            mark = (
                "false_mark"
                if reject
                else "missed"
                if row["status"] == "abstained_wrong"
                else "wrong_location"
            )
            require(row["failure"]["evidence_sha256"] == digest([task, i, mark]))
        attempts[task][i] = ok
    require(all(a.keys() == {1, 2, 3, 4} for a in attempts.values()))
    result = {}
    for key, tasks in (("valid_hits", attempts.keys() - controls), ("reject_hits", controls)):
        result[key] = Reading(sum(all(attempts[t].values()) for t in tasks), len(tasks), "trial")
    if suite == "annotation-papers":
        lines = groups["annotation-papers.v1", "line"]
        hits = 0
        for row in lines:
            require(not row["measurements"])
            if _judge(row, ("locator",), can_miss=True):
                hits += 1
            else:
                mark = "missed" if row["status"] == "abstained_wrong" else "wrong"
                require(row["failure"]["evidence_sha256"] == digest([row["task_id"], mark]))
        result["paper_line_exact"] = Reading(hits, len(lines), "trial")
    return result


def _numeric(suite: str, groups: Groups) -> dict[str, Reading]:
    labels = ("skip", "review", "match")
    result = {}
    for (_, mode), rows in groups.items():
        correct = fp = fn = 0
        complete = True
        for row in rows:
            m = row["measurements"]
            ok = _judge(row, ("numeric",))
            correct += ok
            if ok or mode != "units_local":
                require(not m)
            elif not m:
                complete = False
            else:
                require(m.keys() == {"expected_label", "actual_label"})
                target, actual = labels[m["expected_label"]], labels[m["actual_label"]]
                require(
                    actual != target
                    and row["failure"]["evidence_sha256"]
                    == digest([row["task_id"], mode, target, actual])
                )
                fp += actual == "review"
                fn += target == "review"
        if suite == "numeric-replay":
            result["synthetic_probes_pass"] = Reading(correct, len(rows), "trial")
        elif mode == "units_local":
            result["units_local_correct"] = Reading(correct, len(rows), "trial")
            if complete:
                level = "trial" if correct == len(rows) else "scalar"
                result["units_local_fp"] = Reading(fp, len(rows), level)
                result["units_local_fn"] = Reading(fn, len(rows), level)
    return result


def _team(groups: Groups) -> dict[str, Reading]:
    # 顺序与判分器逐槽检查的先后相同。6 表示位置正确。
    stages = ("retrieval", "context", "crop", "citation", "citation", "locator")
    result = {}
    for (_, arm), rows in groups.items():
        regular = []
        controls = []
        slots = []
        for row in rows:
            m = row["measurements"]
            if row["control"]:
                require(not m)
                controls.append(_judge(row, ("abstention",), refusal=True))
                continue
            ok = _judge(row, stages, can_miss=True)
            regular.append(ok)
            if m:
                require(arm == "team" and m.keys() == {"slot_1", "slot_2"})
                first = min(m.values())
                require(ok == (first == 6))
                if not ok:
                    require(row["failure"]["earliest_stage"] == stages[first])
                if row["status"] == "abstained_wrong":
                    require(max(m.values()) <= 4)
                slots.extend(m.values())
        result[arm + "_complete"] = Reading(sum(regular), len(regular), "trial")
        if arm == "team":
            result["team_refusal"] = Reading(sum(controls), len(controls), "trial")
            if len(slots) == 2 * len(regular):
                result["team_aligned"] = Reading(slots.count(6), len(slots), "scalar")
    return result


def _reproduction(groups: Groups) -> dict[str, Reading]:
    # 仅生成了已批准的 Docker 测量结果才有执行行。三个审批防护分支未起容器。
    runs = {}
    for (_, variant), rows in groups.items():
        for row in rows:
            measured = variant in {"docker", "unscaled_control"}
            ok = _judge(row, ("numeric",) if measured else ("approval",))
            m = row["measurements"]
            if not measured or row["task_id"] == "latency":
                require(not m)
            if measured:
                key = (variant, row["task_id"], row["attempt"])
                require(key not in runs)
                runs[key] = (ok, m.get("variance"))
    require(("docker", "latency", 1) in runs)
    passed, first = runs["docker", "scaled", 1]
    repeated, repeat = runs["docker", "scaled", 2]
    caught, control = runs["unscaled_control", "scaled", 1]
    result = {"containers_started": Reading(len(runs), len(runs), "trial")}
    if first is not None:
        require(first > 0 and passed == (0.9 <= first <= 1.1))
        if repeat is not None:
            require(repeated == (passed and repeat == first))
        if control is not None:
            require(
                caught
                == (not 0.9 <= control <= 1.1 and isclose(control, 64 * first, rel_tol=1e-12))
            )
            result["variance_ratio"] = Reading(control / first, 4096, "scalar")
    return result


def recompute(suite: str, groups: Groups) -> dict[str, Reading]:
    """先由公共层核对登记组与标量域，再按业务语义逐项重算。"""
    if suite in {"annotation", "annotation-papers"}:
        return _annotation(suite, groups)
    if suite.startswith("numeric-"):
        return _numeric(suite, groups)
    return {"agent-state": _state, "team-contrast": _team, "reproduction": _reproduction}[suite](
        groups
    )
