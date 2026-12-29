"""Small count-only projections for registered observations."""

import json
from collections import Counter
from itertools import product
from math import isfinite
from typing import Any

Record = dict[str, Any]


def _need(ok: bool) -> None:
    if not ok:
        raise ValueError("binding")


def _count(value: Any) -> int:
    _need(type(value) is int and value >= 0)
    return value


def _counts(values: Any) -> list[int]:
    _need(type(values) is list)
    return [_count(value) for value in values]


def _index(rows: list[Record], key: str) -> Record:
    indexed = {row[key]: row for row in rows}
    _need(len(indexed) == len(rows))
    return indexed


def focus162(before: Record, corrected: Record, summary: Record, *, hashes: Record) -> Record:  # noqa: ARG001, PLR0915
    """Recompute paired visibility and structural counts without retaining text."""
    _need(
        summary["protocol"] == "ctx160.pair.1"
        and summary["before"] == before["revision"]
        and summary["corrected"] == corrected["revision"]
    )
    old = _index(before["rows"], "code")
    new = _index(corrected["rows"], "code")
    pair_ids = [pair["id"] for pair in summary["pairs"]]
    _need(
        len(pair_ids) == len(set(pair_ids)) == len(old) == len(new)
        and set(old) == set(new) == set(pair_ids)
    )
    changed = control = old_seen = new_seen = old_control = new_control = 0
    added: list[int] = []
    gates = {
        phase: dict.fromkeys(("pointer", "unit", "veto", "budget", "pairs"), 0)
        for phase in ("before", "after")
    }
    for pair in summary["pairs"]:
        a, b = old[pair["id"]], new[pair["id"]]
        a_seen = _count(a["checks"]["follow_up"])
        b_seen = _count(b["checks"]["follow_up"])
        delta = _count(b["chars"]["follow_up"]) - _count(a["chars"]["follow_up"])
        _need(
            a["changed_focus"] is (pair["category"] == "missing_after_subject_change")
            and a_seen == _count(pair["before"])
            and b_seen == _count(pair["after"])
            and delta == _count(pair["follow_up_added_chars"])
            and _count(a["chars"]["initial"]) == _count(b["chars"]["initial"])
            and _count(a["chars"]["budget"]) == _count(b["chars"]["budget"])
        )
        if pair["category"] == "missing_after_subject_change":
            changed += 1
            old_seen += a_seen
            new_seen += b_seen
            added.append(delta)
        elif pair["category"] == "unaffected_control":
            control += 1
            old_control += a_seen
            new_control += b_seen
        else:
            _need(False)
        for phase, row in (("before", a), ("after", b)):
            for name in gates[phase]:
                value = row["checks"][name]
                _need(type(value) is int and value in (0, 1))
                gates[phase][name] += value
    retrofit = summary["retrofit"]
    _need(type(retrofit["unmodified_state"]) is bool)
    gates = {phase: {**rows, "cases": len(summary["pairs"])} for phase, rows in gates.items()}
    return {
        "changed_cases": changed,
        "before_visible": old_seen,
        "after_visible": new_seen,
        "control_cases": control,
        "control_before": old_control,
        "control_after": new_control,
        "added_chars_min": min(added, default=0),
        "added_chars_max": max(added, default=0),
        "added_chars_total": sum(added),
        "recheck_cases": _count(retrofit["restore_phrasings"]),
        "recheck_before": _count(retrofit["initial"]["restore"]),
        "recheck_after": _count(retrofit["fixed"]["restore"]),
        "recheck_state_unchanged": int(retrofit["unmodified_state"]),
        "before": gates["before"],
        "after": gates["after"],
    }


def catalog165(  # noqa: PLR0913
    summary: Record,
    list_fixed: Record,
    list_minimal: Record,
    search_minimal: Record,
    search_fixed: Record,
    *,
    hashes: Record,
) -> Record:
    """Recompute tool-choice and usage totals from the four registered requests."""
    names = {path.rsplit("/", 1)[-1]: digest for path, digest in hashes.items()}
    _need(
        all(
            summary["hashes"][name] == names[name]
            for name in ("L-F.json", "L-M.json", "S-M.json", "S-F.json")
        )
    )
    fixed, minimal = (list_fixed, search_fixed), (list_minimal, search_minimal)
    pairs = {"L": (list_fixed, list_minimal), "S": (search_fixed, search_minimal)}
    _need(summary["order"] == ["fixed5", "minimal3"])
    _need(
        len(summary["pairs"]) == len(pairs)
        and {pair["case"] for pair in summary["pairs"]} == set(pairs)
    )
    for row in (*fixed, *minimal):
        _need(type(row["matched"]) is bool)
        _count(row["executed"])
        _count(row["latency_ms"])
        _count(row["usage"]["prompt_tokens"])
        _count(row["usage"]["completion_tokens"])
    resolved = 0
    for pair in summary["pairs"]:
        f_row, m_row = pairs[pair["case"]]
        _need(
            type(pair["resolved"]) is bool
            and pair["resolved"] is True
            and _counts(pair["prompt_tokens"])
            == [f_row["usage"]["prompt_tokens"], m_row["usage"]["prompt_tokens"]]
            and _counts(pair["completion_tokens"])
            == [f_row["usage"]["completion_tokens"], m_row["usage"]["completion_tokens"]]
            and _counts(pair["latency_ms"]) == [f_row["latency_ms"], m_row["latency_ms"]]
        )
        resolved += int(pair["resolved"])
    _need(_count(summary["complete_pairs"]) == resolved)
    values = {}
    for name, arm in (("fixed5", fixed), ("minimal3", minimal)):
        values[name] = {
            "choices": sum(int(row["matched"]) for row in arm),
            "cases": len(arm),
            "input": sum(row["usage"]["prompt_tokens"] for row in arm),
            "output": sum(row["usage"]["completion_tokens"] for row in arm),
            "executions": sum(row["executed"] for row in arm),
        }
    _need(
        _counts(summary["prompt_tokens"])
        == [values["fixed5"]["input"], values["minimal3"]["input"]]
        and _counts(summary["completion_tokens"])
        == [values["fixed5"]["output"], values["minimal3"]["output"]]
        and _counts(summary["ok"]) == [values["fixed5"]["choices"], values["minimal3"]["choices"]]
    )
    return values | {
        "list_pair": {
            "fixed_ms": list_fixed["latency_ms"],
            "minimal_ms": list_minimal["latency_ms"],
        },
        "search_pair": {
            "fixed_ms": search_fixed["latency_ms"],
            "minimal_ms": search_minimal["latency_ms"],
        },
    }


def _bound(hashes: Record, name: str, digest: str) -> None:
    """独立核算必须引用同批登记的原件。"""
    _need(
        len(hashes) == 2
        and isinstance(digest, str)
        and hashes.get(f"eval/runs/folio-20261229/{name}") == digest
    )


def _bp(value: Any) -> int:
    _need(type(value) in (int, float) and isfinite(value) and value >= 0)
    return round(value * 10_000)


def _pair(summary: Record, audit: Record, name: str, cpu: str, stage: str) -> Record:
    row = summary["paired"][name]
    decision = summary["decisions"][name]
    checked = audit["results"][name]
    costs = summary["costs"]
    arm = name[-1]
    base = _count(costs[f"{name[0].lower()}_{stage}_cpu_ns"])
    measured = _count(costs[f"{arm.lower()}_{stage}_cpu_ns"])
    _need(base > 0 and _bp(costs[cpu]) == _bp(measured / base))
    wins, losses = _count(row[f"wins_for_{arm}"]), _count(row[f"losses_for_{arm}"])
    _need(
        wins + losses + _count(row["ties"]) == audit["eligible"]
        and wins - losses == audit["successes"][arm] - audit["successes"][name[0]]
        and checked["point"] == (wins - losses) / audit["eligible"]
        and checked["cost_pass"] is decision["cost_and_safety_pass"]
        and checked["cost_pass"] is costs[name.lower() + "_gate_pass"]
        and checked["effective"] is decision["effective"]
        and type(checked["effective"]) is type(checked["cost_pass"]) is bool
    )
    rates = {
        "point": "point_difference",
        "lo": "lower_97_5",
        "hi": "upper_97_5",
        "threshold": "minimum_useful_change",
    }
    for key, field in rates.items():
        _need(_bp(decision[field]) == _bp(checked[key]))
    return {
        **{key: _bp(checked[key]) for key in rates},
        "wins": wins,
        "losses": losses,
        "ties": row["ties"],
        "cost_pass": int(checked["cost_pass"]),
        "effective": int(checked["effective"]),
        "cpu_ratio": _bp(costs[cpu]),
    }


def window84(snapshot: Record, audit: Record, *, hashes: Record) -> Record:
    """逐组加总严格完整数，对照独立核算的分母、配对区间与成本门槛。"""
    _bound(hashes, "window84-0694e3a/snapshot.json", audit["source_sha256"])
    summary = snapshot["summary"]
    groups = snapshot["groups"]
    n = _count(audit["eligible"])
    _need(
        snapshot["status"] == "completed"
        and snapshot["schema"] == "qasper-test-v0.3-window84-anonymous.v1"
        and len(_index(groups, "group_id")) == _count(audit["groups"])
        and len(groups) == _count(summary["group_count"])
        and n > 0
        and n == _count(summary["eligible_denominator"])
        and n == _count(snapshot["counts"]["eligible_questions"])
        and n == sum(_count(g["processed_eligible"]) for g in groups)
        and n == sum(_count(g["eligible"]) for g in groups)
    )
    result = {"eligible": n, "groups": len(groups)}
    for arm in "ABC":
        row = summary["arms"][arm]
        hits = sum(_count(g["arms"][arm]["strict_complete"]) for g in groups)
        _need(hits == _count(audit["successes"][arm]) == _count(row["strict_complete"]))
        _need(hits + _count(row["strict_partial"]) + _count(row["strict_outside"]) == n)
        result[arm] = hits
    ab = _pair(summary, audit, "A_vs_B", "bm25_query_cpu_ratio_b_over_a", "query")
    bc = _pair(summary, audit, "B_vs_C", "window_cpu_ratio_c_over_b", "window")
    key = "b_top50_reachable_not_fully_windowed"
    _need(
        ab["losses"]
        == _count(audit["a_to_b_regressions"][key])
        == _count(summary["a_to_b_regressions"][key])
    )
    return {**result, "ab": ab, "bc": bc}


def content89(report: Record, audit: Record, *, hashes: Record) -> Record:
    """按来源摘要验证笛卡尔积，只核对各维度的可比和缺失计数。"""
    _bound(hashes, "content89.json", audit["sha256"])
    summary = report["summary"]
    sources = summary["source_counts"]
    old = _index(report["historical_sources"], "source_sha256")
    new = _index(report["new_sources"], "source_sha256")
    pairs = report["pairs"]
    _need(
        report["comprehensive_independence"] is False
        and report["scope"] == "registered_source_content_hash_pairs_only"
        and audit["scope"] == "incomplete_or_unresolved"
        and len(old) == _count(sources["historical"])
        and len(new) == _count(sources["new"])
        and len(pairs)
        == len(old) * len(new)
        == _count(audit["pair_count"])
        == _count(summary["full_pair_denominator"])
        and {(p["historical_source_sha256"], p["new_source_sha256"]) for p in pairs}
        == set(product(old, new))
    )
    result: Record = {
        "historical": len(old),
        "new": len(new),
        "pairs": len(pairs),
        "failed": _count(sources["historical_download_failed"]),
    }
    _need(
        result["failed"] == sum(row["qualification"] == "download_failed" for row in old.values())
        and result["failed"] * len(new)
        == _count(audit["historical_qualification"]["download_failed"])
    )
    for dim in ("abstract", "full_text", "pdf_bytes"):
        observed = Counter(p[dim]["status"] for p in pairs)
        counts = {k: _count(v) for k, v in summary["dimensions"][dim].items()}
        checked = {k: _count(v) for k, v in audit["dimensions"][dim].items()}
        _need(
            observed == Counter(counts) == Counter(checked)
            and observed.keys() <= {"distinct", "pending"}
            and observed["pending"] == (0 if dim == "abstract" else result["failed"] * len(new))
        )
        result[dim] = {"distinct": observed["distinct"], "pending": observed["pending"]}
    return result


def _fields(row: Record, names: str) -> Record:
    return {name: _count(row.get(name)) for name in names.split()}


def memory192(setup: Record, report: Record, *, hashes: Record) -> Record:
    """导入失败的首次尝试没有读数。后续只取正控通过的同版观察。"""
    _need(
        len(hashes) == 2
        and setup["status"] == "not_observed"
        and setup["failure_stage"] == "runner_import_before_qualification"
        and all(setup[k] is None for k in ("qualification", "agreements", "procedure"))
        and report["status"] == "observed"
        and setup["code_revision"][:7] == report["code_revision"] == "5f08aaf"
        and setup["source_sha256"] == report["source_sha256"]
    )
    q, a, p = report["qualification"], report["agreements"], report["procedure"]
    _need(all(_count(q[k]) == 1 for k in ("bound", "injected", "passed")))
    _need(a["alias_binding"] is None)
    items = _count(a["conflicting_items"])
    flags = _fields(
        a, "hidden_during_conflict corrected_visible old_removed_on_correction forgotten_removed"
    ) | _fields(
        p,
        "approved_status advice_injected advice_after_revision stale_after_revision "
        "propagation_invalidation direct_deletion",
    )
    _need(items >= 2 and max(flags.values()) <= 1)
    return {"qualified": q["passed"], "conflicts": items, **flags}


def diagnostic181(summary: Record, *, hashes: Record) -> Record:
    """两种解析器分别核对同四行的逐行归类与总数。"""
    _need(
        len(hashes) == 1
        and summary["registration"] == "diagnostic181.v1"
        and summary["status"] == "complete"
    )
    cells = {(r["engine"], r["variant"]): r for r in summary["results"]}
    _need(len(cells) == len(summary["results"]) == 4)
    categories = (
        "literal_exact spacing_only whitespace_and_punctuation other_difference missing_row"
    )
    row_ids = {r["id"] for r in summary["results"][0]["rows"]}
    result = {}
    for engine, variant in product(("fast_parse", "mineru_basic"), ("vector_text", "raster_scan")):
        _need((engine, variant) in cells)
        cell = cells[engine, variant]
        rows = _index(cell["rows"], "id")
        _need(cell["status"] == "scored" and len(rows) == 4)
        _need(row_ids == rows.keys())
        counts = _fields(cell["counts"], categories)
        actual = Counter(row["category"] for row in rows.values())
        _need(Counter(counts) == actual and sum(_count(v) for v in cell["counts"].values()) == 4)
        result[f"{engine}_{variant}"] = counts
    return result


def cancel215(
    baseline: Record,
    after: Record,
    failure: Record,
    *_: Record,
    hashes: Record,
) -> Record:
    """Read the bound pre/post-commit observations and keep the startup fault separate."""
    prefix = "eval/runs/folio-20261229/cancel215-9886ce8/"
    names = (
        "baseline-211f.json",
        "after.json",
        "prior-start-failure.json",
        "registration.json",
        "v2-binding.json",
    )
    digests = (
        "3f9ae667e805682d7c39cf24a84b864c9d67b527650c70128a7f82fe3ab8f25f",
        "4054248fd1e63f3fd5d69c13c2193d5a2dff79afd2cd1856240d0ebcfd9bed7a",
        "4a64685b90c50862907425aab9ddcc8ee6896f95927643d8e134d10adf86ca5f",
        "526d1c3c783f790c3c492c92cf0bccf0f19ff6f01df07fc7a2eaf7f2b05887aa",
        "8daab3e6dbc7b83bdc5efa900410bbffd8ab5cf164e359e88f5ab13935aa94be",
    )
    expected = {prefix + name: digest for name, digest in zip(names, digests, strict=True)}
    _need(hashes == expected)

    def events(row: Record) -> Record:
        names = row["event_types"]
        _need(type(names) is list and all(type(name) is str for name in names))
        return {key: names.count(key) for key in ("tool_result", "done", "error")}

    row = after["preflight"]
    _need(row["failure_codes"] == ["user_rejected"])
    pre = events(row)
    preflight = {
        "reject_http": _count(row["decision_http"]),
        "tool_ok": _count(row["tool_result_ok_count"]),
        "tool_results": pre["tool_result"],
        "done": pre["done"],
        "error": pre["error"],
        "version": _count(row["layer"]["version"]),
        "items": _count(row["layer"]["item_count"]),
    }
    old_rows = _index(baseline["cases"], "barrier")
    new_rows = _index(after["cases"], "barrier")
    _need(set(old_rows) == set(new_rows) == {"before", "after"})

    def arm(row: Record, old: bool) -> Record:
        result = {
            name: _count(row[source])
            for name, source in {
                "http": "cancel_http",
                "cancel_ok": "cancel_ok",
                "commits": "commit_completed",
            }.items()
        }
        result.update(events(row))
        result.update(
            {
                "version": _count(row["layer"]["version"]),
                "items": _count(row["layer"]["item_count"]),
            }
        )
        if old:
            result["code_collected"] = 0
        else:
            result["code_collected"] = int(row["cancel_code"] is not None)
            if result["code_collected"]:
                result["code"] = _count(row["cancel_code"])
            result["tool_ok"] = _count(row["tool_result_ok_count"])
        return result

    before, committed = arm(new_rows["before"], False), arm(new_rows["after"], False)
    old_before, old_committed = arm(old_rows["before"], True), arm(old_rows["after"], True)
    baseline_row = {
        f"{side}_{field}": value
        for side, arm_row in (("before", old_before), ("after", old_committed))
        for field, value in arm_row.items()
    }
    return {
        "preflight": preflight,
        "before": before,
        "after": committed,
        "baseline": baseline_row,
        "startup_failure": {
            "attempts": _count(failure["attempts"]),
            "entered": int(failure["probe_entered"]),
            "external_calls": _count(failure["external_model_calls"]),
            "network_calls": _count(failure["network_calls"]),
        },
    }


def sandbox178(review: Record, *, hashes: Record) -> Record:
    """缺镜像时只观察停止与备用路径，不把未执行项列为失败。"""
    first = review["observation"]
    _need(
        len(hashes) == 1
        and review["version"] == "05e4a94"
        and review["mode"] == "docker"
        and review["source"] == "offline_image_lookup_replaced_by_none"
        and first["outcome"] == "environment_missing"
        and first["error_code"] == "sandbox_unavailable"
    )
    counts = _fields(review, "planned skipped_after_first image_lookups subprocess_fallbacks")
    _need(counts["image_lookups"] == 1 and counts["planned"] == counts["skipped_after_first"] + 1)
    return counts


def _compact_stop(report: Record) -> Record:
    """第一个对照在协议检查处停止，生产臂只有未执行标记。"""
    _need(report["status"] == "raw_ineligible" and _count(report["raw_eligible_scenes"]) == 0)
    for arm, name, turn, error in (
        ("raw", "raw_model_view", 1, "protocol_error"),
        ("production", "production_observe_plus_model_view", 0, "raw_ineligible"),
    ):
        for case, rows in report[arm].items():
            _need(len(rows) == 1)
            row = rows[0]
            _need(
                row["arm"] == name
                and row["scene_code"] == f"{name}:{case}"
                and _count(row["round"]) == turn
                and row["error_class"] == error
            )
    return {"protocol_errors": len(report["raw"]), "not_run": len(report["production"])}


def _codes(values: list[str]) -> set[str]:
    _need(isinstance(values, list) and all(isinstance(v, str) and v for v in values))
    _need(len(set(values)) == len(values))
    return set(values)


def _compact_arm(rows: list[Record], scene: Record, arm: str, budget: int) -> list[Record]:
    raw = arm == "raw"
    _need(len(rows) == len(scene["required"]) == 3)
    if "decoys" in scene:
        _need(len(scene["decoys"]) == 3)
    result = []
    for i, row in enumerate(rows):
        required = _codes(scene["required"][i])
        decoys = _codes(scene["decoys"][i] if "decoys" in scene else scene["decoy"])
        visible, interference = _codes(row["direct_codes"]), _codes(row["decoy_codes"])
        counts = _fields(
            row,
            "request_chars summary_count pointer_count restore_count direct_count "
            "closed_pair_count read_file_dispatch_count",
        )
        _need(
            row["case"] == scene["id"]
            and row["arm"] == ("raw_messages" if raw else arm)
            and row["error_type"] == row["error_function"] == "none"
            and _count(row["round"]) == i + 1 == counts["closed_pair_count"]
            and counts["request_chars"] + _count(row["remaining_chars"]) == budget
            and counts["restore_count"] <= counts["pointer_count"]
            and counts["direct_count"] == len(visible)
            and len(required) > 0
            and required.isdisjoint(decoys)
            and visible <= required
            and interference <= decoys
        )
        if raw:
            _need(
                row["raw_eligible"] is True and visible == required and not counts["summary_count"]
            )
        result.append({**counts, "required": len(required), "interference": len(interference)})
    return result


def compact203(sources: Record, *records: Record, hashes: Record) -> Record:
    """核对匿名登记和原件摘要。逐轮只合计同一批、同一臂的两例。"""
    _need(len(hashes) == 7 and len(records) == 6)
    result = {}
    for i, probe in enumerate(("191", "199", "203")):
        for file in ("register.json", "results.json"):
            path = f"eval/runs/folio-20261229/compact203-5f08aaf/{probe}-{file}"
            _need(path in hashes and hashes[path] == sources[probe][file])
        reg, report = records[2 * i : 2 * i + 2]
        scenes = _index(reg["scenes"], "id")
        budget = _count(report["budget_chars"])
        rules = reg["paired_constraints"]
        cap = "max_request_message_chars" if probe == "191" else "request_char_cap"
        _need(
            reg["registration_id"] == report["registration"] == f"probe{probe}.v1"
            and reg["status"] == "frozen-before-run"
            and reg["checkout"] == report["checkout"] == "5f08aaf"
            and scenes.keys() == report["raw"].keys() == report["production"].keys()
            and budget == _count(rules[cap])
        )
        if probe == "191":
            _need(
                _count(report["scene_count"]) == len(scenes) == 3
                and _count(report["rounds_per_scene"]) == 3
                and _count(report["compression_trigger_chars"])
                == _count(rules["observe_compression_trigger_chars"])
            )
            result["stopped"] = _compact_stop(report)
            continue
        _need(
            _count(report["raw_eligible_cases"]) == _count(report["case_count"]) == len(scenes) == 2
        )
        trigger = "production_observe_trigger" if probe == "199" else "production_trigger_chars"
        _need(_count(report["trigger_chars"]) == _count(rules[trigger]))
        for arm in ("raw", "production"):
            cases = [_compact_arm(report[arm][k], s, arm, budget) for k, s in scenes.items()]
            for turn, pair in enumerate(zip(*cases, strict=True), 1):
                if arm == "production":
                    folded = probe == "203" and turn >= 2
                    _need(all(bool(row["summary_count"]) == folded for row in pair))
                totals = {k: sum(row[k] for row in pair) for k in pair[0]}
                result.setdefault(f"p{probe}_{turn}", {})[arm] = totals
    return result


def memory212(register: Record, result: Record, *, hashes: Record) -> Record:
    """Project exact synthetic lifecycle checkpoints into bounded counts."""
    _bound(hashes, "memory212-bc1f4c8/register.json", result["registration_sha256"])
    _need(
        register["schema"] == "source_bound_term.212.v1"
        and register["status"] == "frozen-before-run"
        and _count(register["design"]["run_count"]) == 1
        and _count(register["design"]["model_calls"]) == 0
        and result["status"] == "observed"
        and result["observer_sha256"] == register["observer_sha256"]
    )
    expected, observed = register["expected"], result["observed"]
    if type(expected) is not dict or type(observed) is not dict:
        raise ValueError("binding")
    _need(
        result["missing"] == []
        and result["mismatches"] == []
        and json.dumps(observed, sort_keys=True, allow_nan=False)
        == json.dumps(expected, sort_keys=True, allow_nan=False)
    )
    branches = {key.split(".", 1)[0] for key in observed}
    _need(branches == {"revision", "deletion"})

    def rows(state: str) -> list[Record]:
        found = [value for key, value in observed.items() if key.endswith("." + state)]
        if any(type(value) is not dict for value in found):
            raise ValueError("binding")
        _need(len(found) == len(branches))
        return found

    conflicts, stale, forgotten, aliases = (
        rows(name) for name in ("conflict", "stale", "removed", "first")
    )
    other = rows("other_first") + rows("other_last")
    foreign = [value for key, value in observed.items() if key.endswith(".foreign")]
    _need(len(foreign) == len(branches) and all(type(value) is int and value == 404 for value in foreign))

    def blocked(value: Record) -> bool:
        return not value["accepted"] and not value["history"] and not value["visible"] and not _count(value["receipt_count"]) and not _count(value["recent"])

    _need(
        all(blocked(value) for value in conflicts + stale + forgotten)
        and all(_count(value["normalized_bound"]) > 1 for value in conflicts)
        and all(_count(value["rows"]) == 1 for value in stale)
        and all(_count(value["rows"]) == 0 and value["states"] == {} for value in forgotten)
        and all(_count(value["normalized_bound"]) == _count(value["rows"]) == 1 for value in aliases)
        and all(
            _count(value["rows"]) == 1
            and len(value["visible"]) == len(value["accepted"]) == 1
            and value["history"] == []
            and _count(value["recent"]) == 0
            for value in other
        )
    )
    unrelated = observed["revision.unrelated"]
    if type(unrelated) is not dict:
        raise ValueError("binding")
    unaffected = (
        _count(unrelated["rows"]) == _count(unrelated["recent"]) == 1
        and _count(unrelated["receipt_count"]) == 1
        and len(unrelated["accepted"]) == len(unrelated["history"]) == 1
    )
    _need(unaffected)
    return {
        "checkpoints": len(observed),
        "revision_checkpoints": sum(key.startswith("revision.") for key in observed),
        "deletion_checkpoints": sum(key.startswith("deletion.") for key in observed),
        "conflict_no_injection": len(conflicts),
        "current_source_stale_no_injection": len(stale),
        "explicit_forget_cleared": len(forgotten),
        "unrelated_revision_unaffected": int(unaffected),
        "same_key_alias_normalized": sum(
            _count(value["normalized_bound"]) == 1 for value in aliases
        ),
        "other_project_views": len(other),
        "cross_project_refused": len(foreign),
    }


def limits208(
    register: Record, baseline: Record, binding: Record, result: Record, *, hashes: Record
) -> Record:
    """Summarize the four registered synthetic windows without treating errors as content."""
    _need(len(hashes) == 4)
    prefix = "eval/runs/folio-20261229/limits208-9674587/"
    reg, base = prefix + "register.json", prefix + "baseline.json"
    bind, run = prefix + "binding.json", prefix + "result.json"
    _bound({reg: hashes[reg], run: hashes[run]}, "limits208-9674587/register.json", result["registration_sha256"])
    _bound({base: hashes[base], bind: hashes[bind]}, "limits208-9674587/baseline.json", binding["baseline_sha256"])
    budget = _count(register["budget_chars"])
    _need(
        register["registration_id"] == baseline["registration"] == binding["registration"] == result["registration"] == "probe208.v1"
        and register["status"] == "frozen-before-baseline"
        and register["checkout"] == baseline["checkout"] == binding["baseline_checkout"] == "5f08aaf"
        and binding["candidate_checkout"] == result["candidate_checkout"] == "9674587be84cfcce9499e6c81ae324a2a041b686"
        and binding["registration_sha256"] == result["registration_sha256"]
        and binding["validator_sha256"] == result["validator_sha256"]
        and _count(binding["case_count"]) == _count(result["case_count"]) == len(register["scenarios"]) == 4
        and budget == _count(binding["budget_chars"]) == _count(result["budget_chars"]) == 1600
    )
    old = {row["case"]: row for row in baseline["rows"]}
    new = {row["case"]: row for row in result["rows"]}
    _need(len(old) == len(new) == 4 and old.keys() == new.keys() == {"C1", "C2", "C3", "C4"})
    markers = {row["id"]: row["marker_code"] for row in register["scenarios"]}
    _need(len(markers) == 4 and markers.keys() == old.keys())
    out: Record = {"budget": budget}
    for case, key in (("C1", "zh"), ("C2", "en"), ("C3", "numeric")):
        a, b = old[case], new[case]
        _need(
            a["marker_code"] == b["marker_code"] == markers[case]
            and a["error_type"] == b["error_type"] == "none"
            and type(a["marker_kept"]) is type(b["marker_kept"]) is bool
            and _count(a["pointer_count"]) == _count(b["pointer_count"]) == 1
            and _count(a["chars_after"]) <= budget and _count(b["chars_after"]) <= budget
            and a["history_unchanged"] is b["history_unchanged"] is True
            and a["user_message_unchanged"] is b["user_message_unchanged"] is True
            and a["tool_role_preserved"] is b["tool_role_preserved"] is True
        )
        out[key] = {
            "before": _count(a["chars_after"]), "after": _count(b["chars_after"]),
            "visible_before": int(a["marker_kept"]), "visible_after": int(b["marker_kept"]),
            "pointer_before": _count(a["pointer_count"]), "pointer_after": _count(b["pointer_count"]),
        }
    a, b = old["C4"], new["C4"]
    _need(
        a["marker_code"] == b["marker_code"] == markers["C4"] == "CAPACITY"
        and a["error_type"] == b["error_type"] == "ApiError"
        and _count(a["error_code"]) == _count(b["error_code"]) == 40947
        and a["history_unchanged"] is b["history_unchanged"] is True
        and a["chars_after"] is b["chars_after"] is None
        and _count(a["chars_before"]) == _count(b["chars_before"])
    )
    out["capacity"] = {"input": _count(b["chars_before"]), "context_full": 1}
    out["successful"] = {
        "user_unchanged": sum(new[c]["user_message_unchanged"] is True for c in ("C1", "C2", "C3")),
        "tool_role": sum(new[c]["tool_role_preserved"] is True for c in ("C1", "C2", "C3")),
        "history_unchanged": 4,
    }
    return out
