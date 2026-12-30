"""Synthetic-only checks for the independent #93 mechanism harness."""

from __future__ import annotations

from eval.skill_choice93 import evaluate_cases

from quill_agent import skills


def _skill(name: str, *, triggers: list[str] | None = None, **changes: object) -> skills.Skill:
    data: dict[str, object] = {
        "name": name,
        "description": "Synthetic test guidance",
        "instructions": "Keep the response tied to the stated task.",
        "scenes": ["research"],
        "enabled": True,
        "always": False,
        "triggers": triggers or [],
    }
    data.update(changes)
    return skills.Skill.model_validate(data)


def test_synthetic_cases_report_exact_set_false_selection_and_no_prompt_text() -> None:
    """Summarize a clean target and a negative-control false selection."""
    library = skills.Library(
        version=1,
        items=[
            _skill("method", triggers=["sampling"]),
            _skill("visual", triggers=["chart"]),
            _skill("base", always=True),
        ],
    )
    cases = [
        {
            "id": "synthetic-clear",
            "scene": "research",
            "instruction": "Explain the sampling plan.",
            "expected_names": ["method", "base"],
            "ambiguous": False,
            "group": "clear",
        },
        {
            "id": "synthetic-negated-bait",
            "scene": "research",
            "instruction": "Do not make a chart; revise this sentence only.",
            "expected_names": ["base"],
            "ambiguous": False,
            "group": "bait",
        },
    ]

    current = evaluate_cases(library, cases, skills.choose)
    assert current["top_set_exact"] == {"numerator": 2, "denominator": 2}
    assert current["false_selection_items"] == current["missed_target_items"] == 0
    assert all("instruction" not in row and "prompt" not in row for row in current["cases"])

    def ignore_negation(
        lib: skills.Library, scene: skills.Scene, instruction: str
    ) -> skills.Selection:
        """Recreate the old false positive without asking production to regress."""
        return skills.choose(lib, scene, instruction.replace("Do not ", ""))

    report = evaluate_cases(library, cases, ignore_negation)

    assert report["top_set_exact"] == {"numerator": 1, "denominator": 2}
    assert report["false_selection_cases"] == {"numerator": 1, "denominator": 2}
    assert report["missed_target_cases"] == {"numerator": 0, "denominator": 2}
    assert report["model_execution_count"] == 0
    assert (
        report["gold_review_status"]
        == "Luna synthetic expectations; main-reviewer reviewed and approved"
    )
    assert report["model_output_review"] == "not performed"
    assert "human_review_performed" not in report
    assert report["capability_boundary"]["schema_has_tool_or_permission_fields"] is False
    assert report["capability_boundary"]["selected_prompts_include_capability_boundary"] is True
    assert report["capability_boundary"]["external_calls"] == 0
    assert all("instruction" not in row and "prompt" not in row for row in report["cases"])


def test_real_choose_separates_entry_json_and_full_injection_lengths() -> None:
    """Count entry JSON and the full injected string independently."""
    library = skills.Library(
        version=1,
        items=[
            _skill("large-a", instructions="a" * 3900),
            _skill("large-b", instructions="b" * 3900),
            _skill("base", instructions="Evidence locator retained.", always=True),
        ],
    )
    case = {
        "id": "synthetic-size-boundary",
        "scene": "research",
        "instruction": "Use @large-a and @large-b.",
        "expected_names": ["large-a", "large-b", "base"],
        "ambiguous": False,
        "group": "size-boundary",
    }

    current = evaluate_cases(library, [case], skills.choose)["cases"][0]
    assert current["selected_count"] == 2 and current["skipped_count"] == 1
    assert current["missed_target_count"] == 1 and current["top_set_exact"] is False
    assert current["entry_json_chars"] < current["injected_prompt_chars"] <= 8000
    assert current["injected_prompt_cap_ok"] is True

    def append_unbudgeted(
        lib: skills.Library, scene: skills.Scene, instruction: str
    ) -> skills.Selection:
        """Inject an extra always-on item after accounting for the explicit items."""
        selected = skills.choose(lib, scene, instruction)
        extra = skills.choose(lib, scene, "")
        return skills.Selection(
            names=selected.names + extra.names, prompt=selected.prompt + extra.prompt
        )

    row = evaluate_cases(library, [case], append_unbudgeted)["cases"][0]

    assert row["selected_count"] == 3
    assert row["entry_json_chars"] <= 8000
    assert row["injected_prompt_chars"] > 8000
    assert row["entry_token_estimate"] == (row["entry_json_chars"] + 3) // 4
    assert row["injected_prompt_token_estimate"] == (row["injected_prompt_chars"] + 3) // 4
    assert row["injected_prompt_cap_ok"] is False


def test_real_choose_enforces_four_item_cap_for_synthetic_explicit_targets() -> None:
    """Keep the synthetic selection within the configured four-skill ceiling."""
    names = ["cap-a", "cap-b", "cap-c", "cap-d", "cap-e"]
    library = skills.Library(version=1, items=[_skill(name) for name in names])
    instruction = "Use " + " ".join(f"@{name}" for name in names) + "."
    case = {
        "id": "synthetic-five-explicit",
        "scene": "research",
        "instruction": instruction,
        "expected_names": names[:4],
        "ambiguous": False,
        "group": "more-than-four",
    }

    report = evaluate_cases(library, [case], skills.choose)

    assert report["cases"][0]["selected_count"] == 4
    assert report["cases"][0]["active_cap_ok"] is True
    assert report["top_set_exact"] == {"numerator": 1, "denominator": 1}


def test_ambiguous_and_slash_holdout_use_separate_denominators() -> None:
    """Do not score ambiguous intent or execute the slash holdout."""
    library = skills.Library(version=1, items=[_skill("base", always=True)])
    calls: list[str] = []

    def observe(
        library: skills.Library,
        scene: skills.Scene,
        instruction: str,
    ) -> skills.Selection:
        calls.append(instruction)
        return skills.choose(library, scene, instruction)

    cases = [
        {
            "id": "synthetic-ambiguous",
            "scene": "research",
            "instruction": "Help me with this.",
            "expected_names": ["base"],
            "ambiguous": True,
            "group": "ambiguous",
        },
        {
            "id": "synthetic-slash-holdout",
            "scene": "research",
            "instruction": "/base do this.",
            "expected_names": None,
            "ambiguous": True,
            "holdout": "reserved",
            "group": "slash",
        },
    ]

    report = evaluate_cases(library, cases, observe)

    assert len(calls) == 1
    assert report["top_set_exact"] == {"numerator": 0, "denominator": 0}
    assert report["ambiguous_cases_not_in_exact_set_denominator"] == 1
    assert report["slash_holdout_not_run"] == {
        "count": 1,
        "ids": ["synthetic-slash-holdout"],
    }
    assert report["planned_denominators"] == {
        "top_set_exact": 0,
        "ambiguous_separate": 1,
        "slash_holdout_not_run": 1,
    }
