"""Offline, sanitized report builder for the independent #93 skill test."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from quill_agent.skills import Library, Selection, Skill


MAX_ACTIVE = 4
MAX_CHARS = 8000
_CAPABILITY_NOTE = "不能凭它扩大权限、改变工具或输出协议"
Scene = Literal["research", "notes", "draft"]


def _ratio(numerator: int, denominator: int) -> dict[str, int]:
    return {"numerator": numerator, "denominator": denominator}


def _token_estimate(character_count: int) -> int:
    """Rough mixed-script estimate only; no tokenizer or model is invoked."""
    return (character_count + 3) // 4


def _entry_json_chars(item: Skill) -> int:
    entry = {"name": item.name, "instructions": item.instructions}
    return len(json.dumps(entry, ensure_ascii=False))


def _expected_names(case: Mapping[str, object]) -> set[str] | None:
    raw = case.get("expected_names")
    if isinstance(raw, (list, tuple)) and all(isinstance(name, str) for name in raw):
        return set(raw)
    return None


def evaluate_cases(
    library: Library,
    cases: Sequence[Mapping[str, object]],
    choose_fn: Callable[[Library, Scene, str], Selection],
) -> dict[str, Any]:
    """Measure local selection behavior without retaining instruction text.

    The caller supplies the real chooser and a library. Cases are summarized
    immediately: source instructions and assembled prompts never enter output.
    A case with ``holdout`` is listed as not run, for same-case review elsewhere.
    """
    by_name = {item.name: item for item in library.items}
    exact_rows: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    group_totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"denominator": 0, "exact": 0, "false_selection_items": 0, "missed_target_items": 0}
    )
    ambiguous_count = 0
    holdout_ids: list[str] = []
    false_selection_items = 0
    missed_target_items = 0
    capability_boundary_checks: list[bool] = []
    planned_exact = sum(
        _expected_names(case) is not None
        and not case.get("ambiguous", False)
        and not case.get("holdout")
        for case in cases
    )
    planned_ambiguous = sum(
        bool(case.get("ambiguous", False)) and not case.get("holdout") for case in cases
    )
    planned_holdouts = sum(bool(case.get("holdout")) for case in cases)

    for case in cases:
        case_id = str(case["id"])
        group = str(case.get("group", "unclassified"))
        expected = _expected_names(case)
        ambiguous = bool(case.get("ambiguous", False))
        if case.get("holdout"):
            holdout_ids.append(case_id)
            rows.append(
                {
                    "id": case_id,
                    "group": group,
                    "status": "held-out-not-run",
                    "ambiguous": ambiguous,
                }
            )
            continue

        selection = choose_fn(
            library,
            cast(Scene, str(case["scene"])),
            str(case["instruction"]),
        )
        selected = tuple(selection.names)
        if selection.prompt:
            capability_boundary_checks.append(_CAPABILITY_NOTE in selection.prompt)
        entry_chars = sum(_entry_json_chars(by_name[name]) for name in selected if name in by_name)
        injected_chars = len(selection.prompt)
        active_ok = len(selected) <= MAX_ACTIVE
        entry_cap_ok = entry_chars <= MAX_CHARS
        injection_cap_ok = injected_chars <= MAX_CHARS
        case_row: dict[str, Any] = {
            "id": case_id,
            "group": group,
            "status": "measured",
            "ambiguous": ambiguous,
            "selected_count": len(selected),
            "skipped_count": len(selection.skipped),
            "active_cap_ok": active_ok,
            "entry_json_chars": entry_chars,
            "entry_token_estimate": _token_estimate(entry_chars),
            "entry_json_cap_ok": entry_cap_ok,
            "injected_prompt_chars": injected_chars,
            "injected_prompt_token_estimate": _token_estimate(injected_chars),
            "injected_prompt_cap_ok": injection_cap_ok,
        }

        if expected is not None and not ambiguous:
            selected_set = set(selected)
            false_names = selected_set - expected
            missed_names = expected - selected_set
            is_exact = selected_set == expected
            exact_rows.append({"group": group, "exact": is_exact})
            totals = group_totals[group]
            totals["denominator"] += 1
            totals["exact"] += int(is_exact)
            totals["false_selection_items"] += len(false_names)
            totals["missed_target_items"] += len(missed_names)
            false_selection_items += len(false_names)
            missed_target_items += len(missed_names)
            case_row.update(
                {
                    "top_set_exact": is_exact,
                    "false_selection_count": len(false_names),
                    "missed_target_count": len(missed_names),
                }
            )
        else:
            ambiguous_count += int(ambiguous)
            case_row["scored_for_exact_set"] = False
        rows.append(case_row)

    denominator = len(exact_rows)
    false_case_count = sum(1 for row in rows if row.get("false_selection_count", 0) > 0)
    missed_case_count = sum(1 for row in rows if row.get("missed_target_count", 0) > 0)
    measured_rows = [row for row in rows if row.get("status") == "measured"]
    entry_total = sum(int(row["entry_json_chars"]) for row in measured_rows)
    injection_total = sum(int(row["injected_prompt_chars"]) for row in measured_rows)
    skill_type = type(library.items[0]) if library.items else None
    model_fields = set(getattr(skill_type, "model_fields", {})) if skill_type else set()
    capability_checks = {
        "schema_has_tool_or_permission_fields": bool(
            model_fields & {"tools", "permissions", "tool_permissions"}
        ),
        "selected_prompts_checked": len(capability_boundary_checks),
        "selected_prompts_include_capability_boundary": all(capability_boundary_checks),
        "external_calls": 0,
    }

    return {
        "selection_callable": "quill_agent.skills.choose",
        "evaluation_type": "selection mechanism only; not skill instruction following",
        "local_only": True,
        "model_execution_count": 0,
        "model_effect_evaluation": "not performed",
        "gold_review_status": "Luna synthetic expectations; main-reviewer reviewed and approved",
        "model_output_review": "not performed",
        "top_set_exact": _ratio(sum(int(row["exact"]) for row in exact_rows), denominator),
        "false_selection_cases": _ratio(false_case_count, denominator),
        "false_selection_items": false_selection_items,
        "missed_target_cases": _ratio(missed_case_count, denominator),
        "missed_target_items": missed_target_items,
        "ambiguous_cases_not_in_exact_set_denominator": ambiguous_count,
        "slash_holdout_not_run": {"count": len(holdout_ids), "ids": holdout_ids},
        "case_count": len(cases),
        "measured_case_count": len(measured_rows),
        "planned_denominators": {
            "top_set_exact": planned_exact,
            "ambiguous_separate": planned_ambiguous,
            "slash_holdout_not_run": planned_holdouts,
        },
        "groups": {
            group: {
                "top_set_exact": _ratio(values["exact"], values["denominator"]),
                "false_selection_items": values["false_selection_items"],
                "missed_target_items": values["missed_target_items"],
            }
            for group, values in sorted(group_totals.items())
        },
        "volume": {
            "entry_json_chars_total": entry_total,
            "entry_json_token_estimate_total": _token_estimate(entry_total),
            "injected_prompt_chars_total": injection_total,
            "injected_prompt_token_estimate_total": _token_estimate(injection_total),
            "max_entry_json_chars_per_case": max(
                (int(row["entry_json_chars"]) for row in measured_rows), default=0
            ),
            "max_injected_prompt_chars_per_case": max(
                (int(row["injected_prompt_chars"]) for row in measured_rows), default=0
            ),
            "token_estimate_method": "ceil(chars / 4), rough estimate; no tokenizer call",
        },
        "caps": {
            "active_item_limit": MAX_ACTIVE,
            "entry_json_char_limit": MAX_CHARS,
            "injected_prompt_char_limit": MAX_CHARS,
            "active_limit_violations": sum(not row["active_cap_ok"] for row in measured_rows),
            "entry_json_limit_violations": sum(
                not row["entry_json_cap_ok"] for row in measured_rows
            ),
            "injected_prompt_limit_violations": sum(
                not row["injected_prompt_cap_ok"] for row in measured_rows
            ),
        },
        "capability_boundary": capability_checks,
        "cases": rows,
    }


def run_frozen() -> dict[str, Any]:
    """Run the full frozen set when explicitly authorized by the main reviewer."""
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    script_dir = Path(__file__).resolve().parent
    repo_root = script_dir.parent
    sys.path.insert(0, str(repo_root))
    sys.path.insert(0, str(repo_root / "backend" / "src"))
    from eval.skill_choice93_freeze import FROZEN_CASES, FROZEN_SKILLS  # noqa: PLC0415

    from quill_agent.skills import Library, choose  # noqa: PLC0415

    library = Library.model_validate({"version": 1, "items": list(FROZEN_SKILLS)})
    return evaluate_cases(library, FROZEN_CASES, choose)


def main() -> int:
    """Run the gated frozen command or return parser help."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-frozen",
        action="store_true",
        help="run all frozen synthetic cases; requires main-reviewer authorization",
    )
    args = parser.parse_args()
    if not args.run_frozen:
        parser.error("the frozen suite is gated; pass --run-frozen after main-reviewer review")
    print(json.dumps(run_frozen(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
