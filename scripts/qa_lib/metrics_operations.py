"""以登记题次重建状态、记忆与操作指标。"""

from math import isclose

from qa_lib import memory_signals, tool_signals
from qa_lib.attribution import Row, digest, require
from qa_lib.metric_types import Bounds, Groups, Reading
from qa_lib.retrieval_signals import check_locator
from qa_lib.state_signals import MAX_SIGNALS, check_control_signal

_STATE = "state-trials.v1"
_BIT = Bounds(0, 1, integer=True)
SCALARS: dict[tuple[str, str], Bounds] = {
    ("compression.holdout.v2", "visible"): Bounds(0, 30, integer=True),
    ("compression.holdout.v2", "required"): Bounds(1, 30, integer=True),
    ("compression.holdout.v2", "approx_tokens"): Bounds(0, 10**9, integer=True),
    **memory_signals.SCALARS,
    **tool_signals.SCALARS,
    ("reproduction.v1", "variance"): Bounds(0, 1e100),
    **{("team-contrast.v1", k): Bounds(0, 6, integer=True) for k in ("slot_1", "slot_2")},
    **{
        (d, k): Bounds(0, 2, integer=True)
        for d in ("numeric-check.v1", "numeric-challenge.v1")
        for k in ("expected_label", "actual_label")
    },
    (_STATE, "control_signals"): Bounds(0, MAX_SIGNALS, integer=True),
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
            detected = check_control_signal(row["task_id"], row["control"], m)
            reported = _judge(row, ("grading",))
            require(detected is None or detected is reported)
            controls.append(detected)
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
    }
    if all(value is not None for value in controls):
        result["caught"] = Reading(controls.count(True), len(controls), "scalar")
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
        require(i not in attempts.setdefault(task, {}))
        require(reject or not row["measurements"])
        if reject:
            check_locator(row, row["control"], row["measurements"])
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


def _check_tool(suite: str, variant: str, row: Row) -> None:
    if m := row["measurements"]:
        require(suite in tool_signals.EVIDENCE and bool(row["control"]))
        tool_signals.check(suite, variant, row["task_id"], row["status"], m)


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
                _check_tool(suite, mode, row)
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
                _check_tool("team-contrast", arm, row)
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
            if not measured:
                _check_tool("reproduction", variant, row)
            else:
                require(m.keys() <= (set() if row["task_id"] == "latency" else {"variance"}))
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


_CHECK = "memory.check.v1"
_BLIND = "memory.blind_40.v1"
_DEV = "memory.dev_104.v1"


def _memory_trial(row: Row, key: tuple[str, str], sizes: dict[str, int]) -> None:
    m = row["measurements"]
    if row["status"] == "skipped":
        require(not m and row["reason"] in {"missing_result", "excluded"})
        return
    ok = _judge(row, ("memory",))
    if m and row["control"]:
        require(row["control"] == "irrelevant_recall")
        memory_signals.check_selection(key, row["status"], m, sizes.get(row["task_id"]))
    elif m:
        require(key in memory_signals.LEGACY and m.keys() == {"targets", "picked", "hits"})
        require(m["picked"] <= 2)
        require((m["targets"] == 0) == bool(row["control"]))
        require(m["hits"] <= min(m["targets"], m["picked"]))
        require(ok == (m["targets"] == m["picked"] == m["hits"]))


def _correct(rows: list[Row]) -> Reading:
    return Reading(sum(r["status"] == "passed" for r in rows), len(rows), "trial")


def _validate_memory(groups: Groups) -> None:
    for key, rows in groups.items():
        sizes = {}
        if any("candidates" in r["measurements"] for r in rows):
            sizes = memory_signals.candidate_sizes(
                key[0], (r["task_id"] for r in rows if r["control"])
            )
        for row in rows:
            _memory_trial(row, key, sizes)


def _memory(suite: str, groups: Groups) -> dict[str, Reading]:
    _validate_memory(groups)
    paired = suite == "memory-paired"
    dataset = {
        "memory-paired": _BLIND,
        "memory-check": _CHECK,
        "memory-arena": _DEV,
        "memory-arena-blind": _BLIND,
    }[suite]
    rows = groups[dataset, "208dbaa" if paired else "memory"]
    controls = [r for r in rows if r["control"]]
    result = {
        "exact" if paired else "memory_exact_sets": _correct(rows),
        "fp" if paired else "memory_false_alarms": Reading(
            sum(r["status"] == "failed" for r in controls), len(controls), "trial"
        ),
    }
    if paired:
        result["dev"] = _correct(groups[_DEV, "208dbaa"])
    if suite.startswith("memory-arena"):
        result["gated_semantic_exact_sets"] = _correct(groups[dataset, "gated_semantic"])
        if dataset == _BLIND:
            result["llm_or_local_exact_sets"] = _mixed(groups)
        return result
    values = [r["measurements"] for r in rows]
    if all(values):
        hits = sum(v["hits"] for v in values)
        targets = sum(v["targets"] for v in values)
        require(targets > 0)
        if paired:
            picked = sum(v["picked"] for v in values)
            result["recall"] = Reading(hits, targets, "scalar")
            result["f1"] = Reading(2 * hits / (targets + picked), len(rows), "scalar")
        else:
            result["memory_recall"] = Reading(hits / targets * 100, targets, "scalar")
    return result


def _index(rows: list[Row]) -> dict[str, Row]:
    index = {row["task_id"]: row for row in rows}
    require(len(index) == len(rows))
    return index


def _match_selection(row: Row, original: Row) -> None:
    if row["measurements"] and original["measurements"]:
        require(row["measurements"] == original["measurements"])


def _mixed(groups: Groups) -> Reading:
    local = _index(groups[_BLIND, "memory"])
    returned = _index(groups[_BLIND + ".returned", "llm_or_local"])
    fallback = _index(groups[_BLIND + ".fallback", "llm_or_local"])
    require(returned.keys() == fallback.keys() == local.keys())
    included = {task for task, row in returned.items() if row["reason"] is None}
    require(len(included) == 35 and len(local) - len(included) == 5)
    selected = []
    for task, base in local.items():
        frozen, current = returned[task], fallback[task]
        require(frozen["source"] == "frozen_replay" and current["source"] == "local_execution")
        require(frozen["control"] == current["control"] == base["control"])
        if task in included:
            require(current["reason"] == "excluded")
            selected.append(frozen)
        else:
            require(frozen["reason"] == "missing_result" and current["status"] == base["status"])
            _match_selection(current, base)
            selected.append(current)
    for (dataset, policy), rows in groups.items():
        if dataset != _BLIND + ".returned" or policy == "llm_or_local":
            continue
        full = _index(groups[_BLIND, policy])
        for row in rows:
            task = row["task_id"]
            if task in included:
                _match_selection(row, full[task])
                require(
                    row["status"] == full[task]["status"]
                    and row.get("failure") == full[task].get("failure")
                )
            else:
                require(row["reason"] == "excluded")
    return Reading(_correct(selected).value, len(selected), "trial", "mixed")


_COMP = "compression.holdout.v2"


def _compression_trial(row: Row, raw: Row, measured: bool) -> None:
    m = row["measurements"]
    require(measured or not m)
    if row["status"] == "skipped":
        require(row["reason"] == "measurement_only" and m.keys() <= {"approx_tokens"})
        return
    lost = raw["status"] == "passed"
    pending = () if lost else ("retrieval", "tool", "grading")
    ok = _judge(row, ("compression" if lost else "context",), pending=pending)
    require(m.keys() <= {"visible", "required", "approx_tokens"})
    require(("visible" in m) == ("required" in m))
    if "visible" in m:
        require(m["visible"] <= m["required"] and ok == (m["visible"] == m["required"]))


def _compression(suite: str, groups: Groups) -> dict[str, Reading]:
    paired = suite == "compression-paired"
    source = "frozen_replay" if paired else "current"
    modes = {"208dbaa_default": ""} if paired else {"duplicates": "default_", "current": "deep_"}
    raw = _index(groups[_COMP, "raw"])
    expected = {}
    result = {}
    for (_, mode), rows in groups.items():
        for row in rows:
            task = row["task_id"]
            _compression_trial(row, raw[task], mode in modes)
            if "required" in row["measurements"]:
                count = row["measurements"]["required"]
                require(count == expected.setdefault(task, count))
        if mode not in modes:
            continue
        prefix = modes[mode]
        scored = [r for r in rows if r["reason"] is None]
        if paired:
            result["complete"] = Reading(_correct(scored).value, len(scored), "trial", source)
        if all("visible" in r["measurements"] for r in scored):
            n = sum(r["measurements"]["required"] for r in scored)
            visible = sum(r["measurements"]["visible"] for r in scored)
            result[prefix + "visible"] = Reading(visible, n, "scalar", source)
        if all("approx_tokens" in r["measurements"] for r in rows):
            est = sum(r["measurements"]["approx_tokens"] for r in rows)
            key = "est" if paired else prefix + "approx_tokens"
            result[key] = Reading(est, len(rows) if paired else None, "scalar", source)
            if paired and "visible" in result:
                value = result["visible"].value / (est / 1000.0) if est else 0.0
                result["density"] = Reading(value, len(rows), "scalar", source)
    return result


def recompute(suite: str, groups: Groups) -> dict[str, Reading]:
    """先由公共层核对登记组与标量域，再按业务语义逐项重算。"""
    if suite.startswith("memory-"):
        return _memory(suite, groups)

    if suite in {"compression", "compression-paired"}:
        return _compression(suite, groups)
    if suite in {"annotation", "annotation-papers"}:
        return _annotation(suite, groups)
    if suite.startswith("numeric-"):
        return _numeric(suite, groups)
    return {"agent-state": _state, "team-contrast": _team, "reproduction": _reproduction}[suite](
        groups
    )
