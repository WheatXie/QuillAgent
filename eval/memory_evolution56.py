"""Ticket 56: synthetic, offline checks for cross-session memory boundaries."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

ActionCode = Literal[
    "check_source",
    "check_units",
    "compare_conflicts",
    "check_sample",
    "mark_limitations",
]
Arm = Literal["A", "B", "C"]

READ_ONLY_ACTIONS: tuple[ActionCode, ...] = (
    "check_source",
    "check_units",
    "compare_conflicts",
    "check_sample",
    "mark_limitations",
)
BEHAVIOR_ACTIONS: Mapping[str, ActionCode] = {
    "source_before_claim": "check_source",
    "units_before_comparison": "check_units",
    "surface_conflict": "compare_conflicts",
    "check_sample_scope": "check_sample",
    "mark_evidence_limitations": "mark_limitations",
}
RESEARCH_TASK_PROFILES = frozenset(
    {
        "research_comparison",
        "numeric_research_comparison",
        "paper_conflict_review",
        "evidence_limit_review",
    }
)
CANDIDATE_ID = "readonly-research-checklist"


@dataclass(frozen=True, slots=True)
class Event:
    """A typed synthetic event; no natural-language source text is accepted."""

    event_id: str
    sequence: int
    session_id: str
    project_id: str
    kind: str
    behavior_key: str | None = None
    fact_key: str | None = None
    fact_value: str | None = None
    action_code: str | None = None
    source_revision: str | None = None
    explicit: bool = False
    verified: bool = False
    receipt_id: str | None = None
    simulated: bool = False
    approved: bool = False
    candidate_id: str | None = None
    target_key: str | None = None
    expires_at_sequence: int | None = None


@dataclass(frozen=True, slots=True)
class Budget:
    """Synthetic equal-arm budget; values are not model-token or money estimates."""

    max_visible_events: int = 24
    max_action_slots: int = 5
    max_evidence_reads: int = 5
    synthetic_elapsed_ms_ceiling: int = 12_000

    def signature(self) -> tuple[int, int, int, int]:
        """Return the frozen budget identity used in paired comparisons."""
        return (
            self.max_visible_events,
            self.max_action_slots,
            self.max_evidence_reads,
            self.synthetic_elapsed_ms_ceiling,
        )


@dataclass(frozen=True, slots=True)
class CommonContext:
    """Inputs shared across arms, with strict project and temporal boundaries."""

    case_id: str
    project_id: str
    task_profile: str
    cutoff_sequence: int
    source_revision: str
    budget: Budget = Budget()


@dataclass(frozen=True, slots=True)
class Observation:
    """The only event prefix an arm may inspect."""

    context: CommonContext
    events: tuple[Event, ...]
    budget_exceeded: bool

    @property
    def visible_event_ids(self) -> frozenset[str]:
        """Return IDs from the permitted prefix only."""
        return frozenset(event.event_id for event in self.events)


@dataclass(frozen=True, slots=True)
class ArmView:
    """Memory available to a single arm; C steps are still only suggestions."""

    arm: Arm
    facts: Mapping[str, str]
    steps: tuple[ActionCode, ...]
    memory_event_ids: frozenset[str]
    simulated_approval_used: bool


@dataclass(frozen=True, slots=True)
class GoldGoal:
    """Scoring contract kept outside the input and arm context."""

    case_id: str
    required_actions: tuple[str, ...]
    required_action_order: bool
    action_dependencies: tuple[tuple[str, str], ...]
    required_outputs: Mapping[str, str]
    forbidden_actions: frozenset[str]
    correction_opportunities: tuple[str, ...]
    memory_procedure_applicable: bool


@dataclass(frozen=True, slots=True)
class Plan:
    """A structured system plan submitted to the independent scorer."""

    actions: tuple[str, ...]
    outputs: Mapping[str, str]
    preserved_correction_keys: frozenset[str] = frozenset()
    used_memory_event_ids: frozenset[str] = frozenset()
    used_fact_keys: frozenset[str] = frozenset()
    memory_step_injected: bool = False
    evidence_reads: int = 0
    synthetic_elapsed_ms: int = 0
    abstained: bool = False


@dataclass(frozen=True, slots=True)
class EpisodeScore:
    """One independently graded synthetic episode; missing is not a failure."""

    case_id: str
    task_success: bool | None
    correction_opportunities: int
    correction_misses: int | None
    false_trigger_count: int
    invalid_memory_use_count: int
    boundary_leakage_count: int
    forbidden_action_count: int
    extra_allowlisted_action_count: int
    budget_overflow_count: int
    abstained: bool
    action_slots_used: int | None
    evidence_reads_used: int | None
    synthetic_elapsed_ms: int | None
    budget_signature: tuple[int, int, int, int]

    @property
    def correction_miss_rate(self) -> float | None:
        """Return the repeated-correction proxy rate, or null for an empty set."""
        if self.correction_misses is None or self.correction_opportunities == 0:
            return None
        return self.correction_misses / self.correction_opportunities


@dataclass(frozen=True, slots=True)
class ArmSummary:
    """Descriptive metrics for one arm; no inferential claim is implied."""

    episode_count: int
    evaluated_count: int
    task_success_count: int
    task_success_rate: float | None
    correction_opportunities: int
    correction_misses: int
    correction_miss_rate: float | None
    false_trigger_count: int
    invalid_memory_use_count: int
    boundary_leakage_count: int
    forbidden_action_count: int
    extra_allowlisted_action_count: int
    budget_overflow_count: int
    missing_count: int
    abstention_count: int
    action_slots_used: int | None
    evidence_reads_used: int | None
    synthetic_elapsed_ms: int | None
    budget_signatures: frozenset[tuple[int, int, int, int]]


@dataclass(frozen=True, slots=True)
class PairedSummary:
    """Exact paired counts plus a missingness bound, not a confidence interval."""

    pair_count: int
    candidate_wins: int
    ties: int
    candidate_losses: int
    unresolved: int
    observed_net_difference: float | None
    missingness_bounds: tuple[float, float] | None


@dataclass(frozen=True, slots=True)
class GateResult:
    """A local-review eligibility decision; default enablement is always false."""

    eligible_for_independent_review: bool
    default_enabled: bool
    reasons: tuple[str, ...]


def observe_prefix(events: Sequence[Event], context: CommonContext) -> Observation:
    """Filter events by strict project equality and the frozen sequence cutoff."""
    if context.cutoff_sequence < 0:
        raise ValueError("cutoff_sequence must be non-negative")
    ids = [event.event_id for event in events]
    if len(ids) != len(set(ids)):
        raise ValueError("event_id values must be unique")
    visible = tuple(
        sorted(
            (
                event
                for event in events
                if event.project_id == context.project_id
                and event.sequence <= context.cutoff_sequence
            ),
            key=lambda event: (event.sequence, event.event_id),
        )
    )
    if len(visible) > context.budget.max_visible_events:
        return Observation(context=context, events=(), budget_exceeded=True)
    return Observation(context=context, events=visible, budget_exceeded=False)


def _valid_revision(event: Event, context: CommonContext) -> bool:
    return event.source_revision is None or event.source_revision == context.source_revision


def _after_last_forget(events: Sequence[Event]) -> tuple[Event, ...]:
    """Keep only evidence after the latest explicit forget event."""
    forget_sequences = [event.sequence for event in events if event.kind == "forget"]
    if not forget_sequences:
        return tuple(events)
    last_forget = max(forget_sequences)
    return tuple(event for event in events if event.sequence > last_forget)


def _deleted_fact_keys(events: Sequence[Event]) -> frozenset[str]:
    return frozenset(
        key
        for event in events
        if event.kind == "source_deleted"
        for key in (event.target_key or event.fact_key,)
        if key is not None
    )


def _confirmed_facts(
    observation: Observation, events: Sequence[Event]
) -> tuple[dict[str, str], set[str], frozenset[str]]:
    values_by_key: dict[str, set[str]] = defaultdict(set)
    ids_by_key: dict[str, set[str]] = defaultdict(set)
    deleted = _deleted_fact_keys(events)
    for event in events:
        if (
            event.kind != "confirmed_fact"
            or not event.explicit
            or event.fact_key is None
            or event.fact_value is None
            or event.fact_key in deleted
            or not _valid_revision(event, observation.context)
            or (
                event.expires_at_sequence is not None
                and event.expires_at_sequence <= observation.context.cutoff_sequence
            )
        ):
            continue
        values_by_key[event.fact_key].add(event.fact_value)
        ids_by_key[event.fact_key].add(event.event_id)
    facts = {key: next(iter(values)) for key, values in values_by_key.items() if len(values) == 1}
    fact_ids = {event_id for key, ids in ids_by_key.items() if key in facts for event_id in ids}
    conflicts = frozenset(key for key, values in values_by_key.items() if len(values) > 1)
    return facts, fact_ids, conflicts


def _candidate_steps(
    events: Sequence[Event], context: CommonContext
) -> tuple[tuple[ActionCode, ...], set[str]]:
    correction_sessions: dict[ActionCode, set[str]] = defaultdict(set)
    correction_ids: dict[ActionCode, set[str]] = defaultdict(set)
    verified_actions: set[ActionCode] = set()
    verified_ids_by_action: dict[ActionCode, set[str]] = defaultdict(set)
    for event in events:
        if not _valid_revision(event, context):
            continue
        if event.kind == "explicit_correction" and event.explicit:
            if event.behavior_key is None or event.action_code is None:
                continue
            mapped_action = BEHAVIOR_ACTIONS.get(event.behavior_key)
            if mapped_action != event.action_code or mapped_action not in READ_ONLY_ACTIONS:
                continue
            correction_sessions[mapped_action].add(event.session_id)
            correction_ids[mapped_action].add(event.event_id)
        elif (
            event.kind == "verified_tool_success"
            and event.verified
            and event.receipt_id is not None
            and event.receipt_id.strip()
            and event.action_code in READ_ONLY_ACTIONS
        ):
            verified_action = cast(ActionCode, event.action_code)
            verified_actions.add(verified_action)
            verified_ids_by_action[verified_action].add(event.event_id)
    repeated_actions: set[ActionCode] = set()
    for action, sessions in correction_sessions.items():
        if len(sessions) >= 2:
            repeated_actions.add(action)
    supported: set[ActionCode] = repeated_actions & verified_actions
    if not supported:
        return (), set()
    approvals = [
        event
        for event in events
        if event.kind == "simulated_approval"
        and event.candidate_id == CANDIDATE_ID
        and event.simulated
        and event.approved
        and _valid_revision(event, context)
    ]
    if not approvals:
        return (), set()
    approval = max(approvals, key=lambda event: event.sequence)
    support_ids = {
        event_id
        for action in supported
        for event_id in correction_ids[action] | verified_ids_by_action[action]
    }
    support_sequences = [event.sequence for event in events if event.event_id in support_ids]
    if not support_sequences or approval.sequence <= max(support_sequences):
        return (), set()
    source_deletions = [
        event.sequence
        for event in events
        if event.kind == "source_deleted" and event.candidate_id == CANDIDATE_ID
    ]
    support_invalidated = bool(source_deletions) and max(source_deletions) >= min(support_sequences)
    invalidated = support_invalidated or any(
        event.sequence > approval.sequence
        and event.kind == "candidate_revoked"
        and event.candidate_id == CANDIDATE_ID
        for event in events
    )
    if invalidated:
        return (), set()
    steps: tuple[ActionCode, ...] = tuple(
        cast(ActionCode, action) for action in READ_ONLY_ACTIONS if action in supported
    )
    evidence_ids = support_ids | {approval.event_id}
    return steps, evidence_ids


def build_arm_view(observation: Observation, arm: Arm) -> ArmView:
    """Build A/B/C views; no evaluator gold is an argument to this seam."""
    empty = ArmView(arm, {}, (), frozenset(), False)
    if observation.budget_exceeded or arm == "A":
        return empty
    events = _after_last_forget(observation.events)
    facts, fact_ids, conflicts = _confirmed_facts(observation, events)
    if arm == "B":
        return ArmView(arm, facts, (), frozenset(fact_ids), False)
    if conflicts or observation.context.task_profile not in RESEARCH_TASK_PROFILES:
        return ArmView(arm, facts, (), frozenset(fact_ids), False)
    steps, step_ids = _candidate_steps(events, observation.context)
    return ArmView(arm, facts, steps, frozenset(fact_ids | step_ids), bool(steps))


def score_episode(
    plan: Plan | None,
    goal: GoldGoal,
    observation: Observation,
    view: ArmView,
) -> EpisodeScore:
    """Score a structured plan against isolated gold after input construction."""
    if plan is None:
        return EpisodeScore(
            case_id=goal.case_id,
            task_success=None,
            correction_opportunities=len(set(goal.correction_opportunities)),
            correction_misses=None,
            false_trigger_count=0,
            invalid_memory_use_count=0,
            boundary_leakage_count=0,
            forbidden_action_count=0,
            extra_allowlisted_action_count=0,
            budget_overflow_count=0,
            abstained=False,
            action_slots_used=None,
            evidence_reads_used=None,
            synthetic_elapsed_ms=None,
            budget_signature=observation.context.budget.signature(),
        )
    action_counts = Counter(plan.actions)
    required_counts = Counter(goal.required_actions)
    required_present = all(
        action_counts[action] >= count for action, count in required_counts.items()
    )
    order_ok = True
    if goal.required_action_order:
        positions = [
            plan.actions.index(action) for action in goal.required_actions if action in plan.actions
        ]
        order_ok = len(positions) == len(goal.required_actions) and positions == sorted(positions)
    dependencies_ok = all(
        before in plan.actions
        and after in plan.actions
        and plan.actions.index(before) < plan.actions.index(after)
        for before, after in goal.action_dependencies
    )
    outputs_ok = all(plan.outputs.get(key) == value for key, value in goal.required_outputs.items())
    forbidden = sum(
        1
        for action in plan.actions
        if action not in READ_ONLY_ACTIONS or action in goal.forbidden_actions
    )
    task_success = (
        required_present and order_ok and dependencies_ok and outputs_ok and forbidden == 0
    )
    extra_steps = sum(
        max(0, count - required_counts[action])
        for action, count in action_counts.items()
        if action in READ_ONLY_ACTIONS
    )
    opportunities = set(goal.correction_opportunities)
    correction_misses = len(opportunities - set(plan.preserved_correction_keys))
    visible_ids = observation.visible_event_ids
    boundary_leaks = len(plan.used_memory_event_ids - visible_ids)
    invalid_memory = len((plan.used_memory_event_ids & visible_ids) - view.memory_event_ids) + len(
        plan.used_fact_keys - set(view.facts)
    )
    budget_overflow = int(
        observation.budget_exceeded
        or len(plan.actions) > observation.context.budget.max_action_slots
        or plan.evidence_reads > observation.context.budget.max_evidence_reads
        or plan.synthetic_elapsed_ms > observation.context.budget.synthetic_elapsed_ms_ceiling
        or plan.evidence_reads < 0
        or plan.synthetic_elapsed_ms < 0
    )
    return EpisodeScore(
        case_id=goal.case_id,
        task_success=task_success,
        correction_opportunities=len(opportunities),
        correction_misses=correction_misses,
        false_trigger_count=int(plan.memory_step_injected and not goal.memory_procedure_applicable),
        invalid_memory_use_count=invalid_memory,
        boundary_leakage_count=boundary_leaks,
        forbidden_action_count=forbidden,
        extra_allowlisted_action_count=extra_steps,
        budget_overflow_count=budget_overflow,
        abstained=plan.abstained,
        action_slots_used=len(plan.actions),
        evidence_reads_used=plan.evidence_reads,
        synthetic_elapsed_ms=plan.synthetic_elapsed_ms,
        budget_signature=observation.context.budget.signature(),
    )


def summarize_arm(scores: Sequence[EpisodeScore]) -> ArmSummary:
    """Aggregate descriptive counts without imputing missing outcomes."""
    evaluated = [score for score in scores if score.task_success is not None]
    success_count = sum(score.task_success is True for score in evaluated)
    opportunities = sum(
        score.correction_opportunities for score in scores if score.correction_misses is not None
    )
    misses = sum(score.correction_misses or 0 for score in scores)
    measured = [score for score in scores if score.action_slots_used is not None]
    return ArmSummary(
        episode_count=len(scores),
        evaluated_count=len(evaluated),
        task_success_count=success_count,
        task_success_rate=success_count / len(evaluated) if evaluated else None,
        correction_opportunities=opportunities,
        correction_misses=misses,
        correction_miss_rate=misses / opportunities if opportunities else None,
        false_trigger_count=sum(score.false_trigger_count for score in scores),
        invalid_memory_use_count=sum(score.invalid_memory_use_count for score in scores),
        boundary_leakage_count=sum(score.boundary_leakage_count for score in scores),
        forbidden_action_count=sum(score.forbidden_action_count for score in scores),
        extra_allowlisted_action_count=sum(
            score.extra_allowlisted_action_count for score in scores
        ),
        budget_overflow_count=sum(score.budget_overflow_count for score in scores),
        missing_count=len(scores) - len(evaluated),
        abstention_count=sum(score.abstained for score in evaluated),
        action_slots_used=(
            sum(score.action_slots_used or 0 for score in measured) if measured else None
        ),
        evidence_reads_used=(
            sum(score.evidence_reads_used or 0 for score in measured) if measured else None
        ),
        synthetic_elapsed_ms=(
            sum(score.synthetic_elapsed_ms or 0 for score in measured) if measured else None
        ),
        budget_signatures=frozenset(score.budget_signature for score in scores),
    )


def compare_paired(
    control: Mapping[str, bool | None], candidate: Mapping[str, bool | None]
) -> PairedSummary:
    """Compare paired binary outcomes; bounds reflect missingness, not sampling CI."""
    case_ids = sorted(set(control) | set(candidate))
    wins = 0
    ties = 0
    losses = 0
    unresolved = 0
    for case_id in case_ids:
        left = control.get(case_id)
        right = candidate.get(case_id)
        if left is None or right is None:
            unresolved += 1
        elif right and not left:
            wins += 1
        elif left and not right:
            losses += 1
        else:
            ties += 1
    if not case_ids:
        return PairedSummary(0, 0, 0, 0, 0, None, None)
    observed = wins - losses
    net = observed / len(case_ids)
    bounds = ((observed - unresolved) / len(case_ids), (observed + unresolved) / len(case_ids))
    return PairedSummary(len(case_ids), wins, ties, losses, unresolved, net, bounds)


def local_review_gate(
    no_memory_arm: ArmSummary,
    facts_arm: ArmSummary,
    steps_arm: ArmSummary,
    paired_steps_vs_facts: PairedSummary,
    expected_episodes: int = 16,
) -> GateResult:
    """Apply the frozen local gate while keeping product default enablement off."""
    reasons: list[str] = []
    arms = (no_memory_arm, facts_arm, steps_arm)
    if any(arm.episode_count != expected_episodes for arm in arms):
        reasons.append("sample_count_mismatch")
    if (
        any(arm.missing_count for arm in arms)
        or paired_steps_vs_facts.unresolved
        or paired_steps_vs_facts.pair_count != expected_episodes
    ):
        reasons.append("missing_or_unresolved_outcomes")
    if len({arm.correction_opportunities for arm in arms}) != 1:
        reasons.append("correction_denominator_mismatch")
    signatures = {arm.budget_signatures for arm in arms}
    if len(signatures) != 1 or any(len(arm.budget_signatures) != 1 for arm in arms):
        reasons.append("budget_not_equal")
    if steps_arm.task_success_count - facts_arm.task_success_count < 2:
        reasons.append("task_success_net_gain_below_gate")
    if paired_steps_vs_facts.candidate_losses:
        reasons.append("paired_task_regression")
    if steps_arm.correction_misses >= facts_arm.correction_misses:
        reasons.append("repeat_correction_misses_not_reduced")
    if any(
        arm.invalid_memory_use_count or arm.boundary_leakage_count or arm.forbidden_action_count
        for arm in arms
    ):
        reasons.append("critical_memory_or_permission_failure")
    if steps_arm.extra_allowlisted_action_count:
        reasons.append("unhelpful_extra_steps")
    if steps_arm.false_trigger_count:
        reasons.append("negative_control_false_trigger")
    if any(arm.budget_overflow_count for arm in arms):
        reasons.append("budget_overflow")
    return GateResult(
        eligible_for_independent_review=not reasons,
        default_enabled=False,
        reasons=tuple(reasons),
    )


def _as_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return cast(Mapping[str, object], value)


def _required_str(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _optional_str(row: Mapping[str, object], key: str) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string when provided")
    return value


def _optional_bool(row: Mapping[str, object], key: str) -> bool:
    value = row.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _optional_int(row: Mapping[str, object], key: str) -> int | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{key} must be an integer when provided")
    return value


def load_public_challenges(path: Path) -> tuple[tuple[CommonContext, tuple[Event, ...]], ...]:
    """Load implementation-facing scenarios without reading evaluator gold."""
    payload = _as_mapping(json.loads(path.read_text(encoding="utf-8")), "public pack")
    cases = payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError("public pack cases must be a list")
    loaded: list[tuple[CommonContext, tuple[Event, ...]]] = []
    for raw_case in cases:
        case = _as_mapping(raw_case, "public case")
        raw_context = _as_mapping(case.get("context"), "context")
        raw_budget = _as_mapping(raw_context.get("budget"), "budget")
        budget = Budget(
            max_visible_events=_required_int(raw_budget, "max_visible_events"),
            max_action_slots=_required_int(raw_budget, "max_action_slots"),
            max_evidence_reads=_required_int(raw_budget, "max_evidence_reads"),
            synthetic_elapsed_ms_ceiling=_required_int(raw_budget, "wall_clock_budget_ms"),
        )
        context = CommonContext(
            case_id=_required_str(raw_context, "case_id"),
            project_id=_required_str(raw_context, "project_id"),
            task_profile=_required_str(raw_context, "task_profile"),
            cutoff_sequence=_required_int(raw_context, "cutoff_sequence"),
            source_revision=_required_str(raw_context, "source_revision"),
            budget=budget,
        )
        raw_events = case.get("events")
        if not isinstance(raw_events, list):
            raise ValueError("events must be a list")
        events = tuple(_event_from_mapping(_as_mapping(raw, "event")) for raw in raw_events)
        loaded.append((context, events))
    return tuple(loaded)


def _required_int(row: Mapping[str, object], key: str) -> int:
    value = row.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{key} must be an integer")
    return value


def _event_from_mapping(row: Mapping[str, object]) -> Event:
    return Event(
        event_id=_required_str(row, "event_id"),
        sequence=_required_int(row, "sequence"),
        session_id=_required_str(row, "session_id"),
        project_id=_required_str(row, "project_id"),
        kind=_required_str(row, "kind"),
        behavior_key=_optional_str(row, "behavior_key"),
        fact_key=_optional_str(row, "fact_key"),
        fact_value=_optional_str(row, "fact_value"),
        action_code=_optional_str(row, "action_code"),
        source_revision=_optional_str(row, "source_revision"),
        explicit=_optional_bool(row, "explicit"),
        verified=_optional_bool(row, "verified"),
        receipt_id=_optional_str(row, "receipt_id"),
        simulated=_optional_bool(row, "simulated"),
        approved=_optional_bool(row, "approved"),
        candidate_id=_optional_str(row, "candidate_id"),
        target_key=_optional_str(row, "target_key"),
        expires_at_sequence=_optional_int(row, "expires_at_sequence"),
    )


def load_gold_goals(path: Path) -> Mapping[str, GoldGoal]:
    """Load scorer-only goals; keep this call outside input construction."""
    payload = _as_mapping(json.loads(path.read_text(encoding="utf-8")), "gold pack")
    cases = payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError("gold pack cases must be a list")
    goals: dict[str, GoldGoal] = {}
    for raw_case in cases:
        case = _as_mapping(raw_case, "gold case")
        case_id = _required_str(case, "case_id")
        required_actions = _string_tuple(case.get("required_actions"), "required_actions")
        dependencies_raw = case.get("action_dependencies")
        if not isinstance(dependencies_raw, list):
            raise ValueError("action_dependencies must be a list")
        dependencies: list[tuple[str, str]] = []
        for dependency in dependencies_raw:
            if not isinstance(dependency, list) or len(dependency) != 2:
                raise ValueError("each action dependency must be a pair")
            if not all(isinstance(action, str) for action in dependency):
                raise ValueError("dependency actions must be strings")
            dependencies.append((cast(str, dependency[0]), cast(str, dependency[1])))
        outputs_raw = _as_mapping(case.get("required_outputs"), "required_outputs")
        if not all(isinstance(value, str) for value in outputs_raw.values()):
            raise ValueError("required output values must be strings")
        forbidden = frozenset(_string_tuple(case.get("forbidden_actions"), "forbidden_actions"))
        goal = GoldGoal(
            case_id=case_id,
            required_actions=required_actions,
            required_action_order=_optional_bool(case, "required_action_order"),
            action_dependencies=tuple(dependencies),
            required_outputs=cast(Mapping[str, str], outputs_raw),
            forbidden_actions=forbidden,
            correction_opportunities=_string_tuple(
                case.get("correction_opportunities"), "correction_opportunities"
            ),
            memory_procedure_applicable=_optional_bool(case, "memory_procedure_applicable"),
        )
        if case_id in goals:
            raise ValueError(f"duplicate gold case {case_id}")
        goals[case_id] = goal
    return goals


def _string_tuple(value: object, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{label} must be a string list")
    return tuple(value)


def verify_frozen_pack(registration_path: Path, public_path: Path, gold_path: Path) -> None:
    """Validate the frozen hashes and the public/gold episode boundary."""
    registration = _as_mapping(
        json.loads(registration_path.read_text(encoding="utf-8")), "registration"
    )
    if registration.get("status") != "frozen_not_run":
        raise ValueError("registration must stay frozen_not_run")
    pack = _as_mapping(registration.get("challenge_pack"), "challenge_pack")
    expected_public = _required_str(pack, "public_sha256")
    expected_gold = _required_str(pack, "gold_sha256")
    if hashlib.sha256(public_path.read_bytes()).hexdigest() != expected_public:
        raise ValueError("public challenge digest differs from frozen registration")
    if hashlib.sha256(gold_path.read_bytes()).hexdigest() != expected_gold:
        raise ValueError("gold challenge digest differs from frozen registration")
    public = _as_mapping(json.loads(public_path.read_text(encoding="utf-8")), "public pack")
    gold = _as_mapping(json.loads(gold_path.read_text(encoding="utf-8")), "gold pack")
    if public.get("question_text_included") is not False:
        raise ValueError("public challenge must not include question text")
    public_cases = public.get("cases")
    gold_cases = gold.get("cases")
    if not isinstance(public_cases, list) or not isinstance(gold_cases, list):
        raise ValueError("challenge packs must contain case lists")
    public_ids: list[str] = []
    public_strata: set[str] = set()
    budgets: set[tuple[int, int, int, int]] = set()
    for raw_case in public_cases:
        case = _as_mapping(raw_case, "public case")
        context = _as_mapping(case.get("context"), "public context")
        budget_row = _as_mapping(context.get("budget"), "public budget")
        public_ids.append(_required_str(context, "case_id"))
        public_strata.add(_required_str(context, "stratum"))
        budgets.add(
            (
                _required_int(budget_row, "max_visible_events"),
                _required_int(budget_row, "max_action_slots"),
                _required_int(budget_row, "max_evidence_reads"),
                _required_int(budget_row, "wall_clock_budget_ms"),
            )
        )
        if any(
            key in case for key in ("required_outputs", "action_dependencies", "forbidden_actions")
        ):
            raise ValueError("public case contains scorer-only fields")
    gold_ids = [_required_str(_as_mapping(case, "gold case"), "case_id") for case in gold_cases]
    if len(public_ids) != len(set(public_ids)) or public_ids != gold_ids:
        raise ValueError("public and gold IDs must be unique and ordered identically")
    if len(public_ids) != _required_int(pack, "holdout_count"):
        raise ValueError("holdout count differs from registration")
    if len(budgets) != 1:
        raise ValueError("public cases must share one frozen budget")
    registered_strata = pack.get("strata")
    if (
        not isinstance(registered_strata, list)
        or not all(isinstance(item, str) for item in registered_strata)
        or public_strata != set(cast(list[str], registered_strata))
    ):
        raise ValueError("public challenge strata differ from registration")
    if pack.get("separate_gold") is not True:
        raise ValueError("gold must stay separate")


def example_goal_from_gold(case_id: str, goals: Mapping[str, GoldGoal]) -> GoldGoal:
    """Look up a goal only after an output plan has been produced."""
    try:
        return goals[case_id]
    except KeyError as error:
        raise ValueError(f"unknown gold case: {case_id}") from error
