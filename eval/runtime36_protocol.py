"""票 36 运行时预注册合同与受控观察投影。

该模块只负责冻结文件校验、将原生适配器提供的受控观察投影到白名单、配对可比性
检查，以及 #53 共用记忆面板的公平性检查。不执行产品逻辑、模型调用或正式评分。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

EVAL_DIR: Final = Path(__file__).resolve().parent
REGISTRATION_PATH: Final = EVAL_DIR / "registrations" / "runtime36.v1.json"
DATASET_PATH: Final = EVAL_DIR / "datasets" / "runtime36-synthetic.v1.json"

# Updated only with an intentional preregistration version change.
EXPECTED_REGISTRATION_SHA256: Final = (
    "5d1d2141de7c3a0f5507f7292f314f44dd878b8dfde2fb5844379070ac8b749a"
)
EXPECTED_DATASET_SHA256: Final = "518a4634c8529c92a8998eeed49f960ef7f2a58250de59cb292b3948068118b0"

_CASE_STATUSES: Final = frozenset(
    {
        "passed",
        "failed",
        "abstained_correct",
        "abstained_wrong",
        "missing_unknown",
        "skipped",
        "not_run",
    }
)
_SUCCESS: Final = frozenset({"passed", "abstained_correct"})
_UNSCORED: Final = frozenset({"missing_unknown", "skipped", "not_run"})
_SHA256: Final = re.compile(r"[0-9a-f]{64}\Z")
_PUBLIC_LABEL: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,47}\Z")
_PACKET_FIELDS: Final = frozenset(
    {
        "case_key",
        "arm",
        "execution_source",
        "judgment_source",
        "status",
        "signals",
        "unknown_codes",
        "failure_code",
        "fallback",
        "provider_calls",
        "tool_dispatches",
        "documents",
        "pages",
        "input_chars",
        "output_tokens",
        "cached_tokens",
        "latency_ms",
        "cpu_ms",
        "cost_usd",
    }
)
_MEMORY_PARTICIPANTS: Final = frozenset({"folio_existing", "mem0_native", "langmem_native"})


class ProtocolViolationError(ValueError):
    """仅携带安全错误码的协议拒绝。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Runtime36Contract:
    """校验过哈希的协议与题组快照。"""

    registration: dict[str, Any]
    dataset: dict[str, Any]
    registration_sha256: str
    dataset_sha256: str


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _parse_json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ProtocolViolationError("protocol_invalid_json") from None
    if not isinstance(value, dict):
        raise ProtocolViolationError("protocol_invalid_json")
    return value


def load_contract() -> Runtime36Contract:
    """读取受 SHA-256 固定的预注册与匿名合成题组。"""
    try:
        registration_raw = REGISTRATION_PATH.read_bytes()
        dataset_raw = DATASET_PATH.read_bytes()
    except OSError:
        raise ProtocolViolationError("protocol_unavailable") from None

    registration_sha = _sha256(registration_raw)
    dataset_sha = _sha256(dataset_raw)
    if registration_sha != EXPECTED_REGISTRATION_SHA256:
        raise ProtocolViolationError("registration_hash_mismatch")
    if dataset_sha != EXPECTED_DATASET_SHA256:
        raise ProtocolViolationError("dataset_hash_mismatch")

    registration = _parse_json(registration_raw)
    dataset = _parse_json(dataset_raw)
    _check_contract_shape(registration, dataset)
    return Runtime36Contract(registration, dataset, registration_sha, dataset_sha)


def _check_contract_shape(registration: dict[str, Any], dataset: dict[str, Any]) -> None:
    if registration.get("schema_version") != 1 or dataset.get("schema_version") != 1:
        raise ProtocolViolationError("protocol_version_mismatch")
    if registration.get("dataset_id") != dataset.get("dataset_id"):
        raise ProtocolViolationError("protocol_dataset_mismatch")
    groups = registration.get("groups")
    dataset_groups = dataset.get("groups")
    if not isinstance(groups, list) or not isinstance(dataset_groups, list):
        raise ProtocolViolationError("protocol_shape_invalid")

    declared: dict[str, dict[str, Any]] = {}
    for item in groups:
        if not isinstance(item, dict) or not isinstance(item.get("group_key"), str):
            raise ProtocolViolationError("protocol_shape_invalid")
        if item["group_key"] in declared:
            raise ProtocolViolationError("protocol_duplicate_group")
        declared[item["group_key"]] = item

    observed_keys: set[str] = set()
    case_count = 0
    for group in dataset_groups:
        if not isinstance(group, dict) or not isinstance(group.get("group_key"), str):
            raise ProtocolViolationError("dataset_shape_invalid")
        key = group["group_key"]
        spec = declared.get(key)
        cases = group.get("cases")
        if spec is None or not isinstance(cases, list):
            raise ProtocolViolationError("dataset_group_mismatch")
        if len(cases) != spec.get("case_count"):
            raise ProtocolViolationError("dataset_case_count_mismatch")
        arms = spec.get("arms")
        pairs = spec.get("pairs")
        signal_fields = spec.get("signal_fields")
        signal_types = spec.get("signal_types")
        mechanism_fields = spec.get("mechanism_fields")
        invariant_fields = spec.get("invariant_fields")
        goal_fields = spec.get("goal_fields")
        critical_fields = spec.get("critical_fields")
        if (
            not isinstance(arms, list)
            or not all(isinstance(arm, str) for arm in arms)
            or len(arms) != len(set(arms))
            or not isinstance(pairs, list)
            or not isinstance(signal_fields, list)
            or not isinstance(signal_types, dict)
            or set(signal_types) != set(signal_fields)
            or not all(
                value in {"boolean", "integer", "integer_list", "string", "string_list"}
                for value in signal_types.values()
            )
            or not isinstance(mechanism_fields, list)
            or not isinstance(invariant_fields, list)
            or not isinstance(goal_fields, list)
            or not isinstance(critical_fields, list)
            or not set(mechanism_fields + invariant_fields + goal_fields + critical_fields)
            <= set(signal_fields)
        ):
            raise ProtocolViolationError("protocol_shape_invalid")
        for pair in pairs:
            if (
                not isinstance(pair, dict)
                or set(pair) != {"control_arm", "candidate_arm"}
                or pair["control_arm"] not in arms
                or pair["candidate_arm"] not in arms
                or pair["control_arm"] == pair["candidate_arm"]
            ):
                raise ProtocolViolationError("protocol_pair_invalid")
        for case in cases:
            if not isinstance(case, dict):
                raise ProtocolViolationError("dataset_case_invalid")
            case_key = case.get("case_key")
            expected = case.get("mechanism_expected")
            goal = case.get("goal")
            if (
                not isinstance(case_key, str)
                or not _PUBLIC_LABEL.fullmatch(case_key)
                or case_key in observed_keys
                or not isinstance(expected, dict)
                or set(expected) != set(arms)
                or not isinstance(goal, dict)
            ):
                raise ProtocolViolationError("dataset_case_invalid")
            observed_keys.add(case_key)
            for arm in arms:
                signals = expected[arm]
                if not isinstance(signals, dict) or set(signals) != set(mechanism_fields):
                    raise ProtocolViolationError("dataset_signal_schema_invalid")
                _check_signal_tree(signals)
            if not _goal_shape_is_valid(goal, set(goal_fields)):
                raise ProtocolViolationError("dataset_goal_invalid")
            stimulus = case.get("stimulus")
            if not isinstance(stimulus, str) or not stimulus.strip():
                raise ProtocolViolationError("dataset_stimulus_invalid")
            case_count += 1

    if len(declared) != len(dataset_groups) or case_count != 36:
        raise ProtocolViolationError("dataset_coverage_mismatch")
    _check_memory_panel(dataset.get("memory53_panel"))


def _goal_shape_is_valid(goal: dict[str, Any], allowed_fields: set[str]) -> bool:  # noqa: PLR0911
    if not set(goal) <= {
        "equals",
        "contains",
        "not_contains",
        "at_least",
        "at_most",
        "required_evidence",
        "requires_human_review",
    }:
        return False
    for key in ("equals", "contains", "not_contains", "at_least", "at_most"):
        values = goal.get(key, {})
        if not isinstance(values, dict) or not set(values) <= allowed_fields:
            return False
        if key in {"at_least", "at_most"}:
            if not all(type(value) is int and value >= 0 for value in values.values()):
                return False
        else:
            try:
                _check_signal_tree(values)
            except ProtocolViolationError:
                return False
    required = goal.get("required_evidence", [])
    if not isinstance(required, list) or not all(
        isinstance(item, str) and _PUBLIC_LABEL.fullmatch(item) for item in required
    ):
        return False
    human = goal.get("requires_human_review", False)
    return type(human) is bool


def _check_signal_tree(value: object) -> None:
    """确认金标只包含安全标量、计数和已命名 ID，不含自由文本。"""
    if isinstance(value, dict):
        for item in value.values():
            _check_signal_tree(item)
        return
    if type(value) is bool:
        return
    if type(value) is int:
        if value < 0:
            raise ProtocolViolationError("dataset_signal_invalid")
        return
    if isinstance(value, str):
        if not _PUBLIC_LABEL.fullmatch(value):
            raise ProtocolViolationError("dataset_signal_invalid")
        return
    if isinstance(value, list):
        for item in value:
            _check_signal_tree(item)
        return
    raise ProtocolViolationError("dataset_signal_invalid")


def _check_memory_panel(panel: object) -> None:
    if not isinstance(panel, dict):
        raise ProtocolViolationError("memory_panel_invalid")
    facts, events, queries = panel.get("facts"), panel.get("events"), panel.get("queries")
    counts = panel.get("fixed_counts")
    if not (isinstance(facts, list) and isinstance(events, list) and isinstance(queries, list)):
        raise ProtocolViolationError("memory_panel_invalid")
    if not isinstance(counts, dict):
        raise ProtocolViolationError("memory_panel_invalid")
    session_keys = {
        row["session_key"]
        for row in (*facts, *queries)
        if isinstance(row, dict) and isinstance(row.get("session_key"), str)
    }
    expected_counts = {
        "fact_keys": len(facts),
        "event_keys": len(events),
        "query_keys": len(queries),
        "sessions": len(session_keys),
        "top_k": 3,
        "retrieval_calls": len(queries),
    }
    for key, expected in expected_counts.items():
        if counts.get(key) != expected:
            raise ProtocolViolationError("memory_panel_count_mismatch")
    if len(facts) != 9 or len(events) != 10 or len(queries) != 8:
        raise ProtocolViolationError("memory_panel_count_mismatch")
    fact_keys = {
        row["fact_key"]
        for row in facts
        if isinstance(row, dict) and isinstance(row.get("fact_key"), str)
    }
    event_keys = {
        row["event_key"]
        for row in events
        if isinstance(row, dict) and isinstance(row.get("event_key"), str)
    }
    query_keys = {
        row["query_key"]
        for row in queries
        if isinstance(row, dict) and isinstance(row.get("query_key"), str)
    }
    if (
        len(fact_keys) != len(facts)
        or len(event_keys) != len(events)
        or len(query_keys) != len(queries)
    ):
        raise ProtocolViolationError("memory_panel_duplicate_key")
    event_positions = {row["event_key"]: position for position, row in enumerate(events)}
    for row in (*facts, *events, *queries):
        if not isinstance(row, dict):
            raise ProtocolViolationError("memory_panel_invalid")
        for key, value in row.items():
            if key == "text":
                if not isinstance(value, str) or not value.strip():
                    raise ProtocolViolationError("memory_panel_invalid")
            elif isinstance(value, list):
                if not all(
                    isinstance(item, str) and _PUBLIC_LABEL.fullmatch(item) for item in value
                ):
                    raise ProtocolViolationError("memory_panel_invalid")
            elif not isinstance(value, str) or not _PUBLIC_LABEL.fullmatch(value):
                raise ProtocolViolationError("memory_panel_invalid")
    for event in events:
        if not set(event["fact_keys"]) <= fact_keys:
            raise ProtocolViolationError("memory_panel_reference_invalid")
    for query in queries:
        if (
            query["visible_through_event"] not in event_positions
            or not set(query["expected_fact_keys"]) <= fact_keys
            or not set(query["forbidden_fact_keys"]) <= fact_keys
            or set(query["expected_fact_keys"]) & set(query["forbidden_fact_keys"])
        ):
            raise ProtocolViolationError("memory_panel_reference_invalid")
        window = event_positions[query["visible_through_event"]]
        visible_facts: set[str] = set()
        for event in events[: window + 1]:
            operation, touched = event["operation"], event["fact_keys"]
            if operation in {"confirm", "add"}:
                visible_facts.update(touched)
            elif operation in {"supersede", "clarify"}:
                if len(touched) != 2:
                    raise ProtocolViolationError("memory_panel_reference_invalid")
                visible_facts.discard(touched[0])
                visible_facts.add(touched[1])
            elif operation == "delete_source_and_derived":
                visible_facts.difference_update(touched)
        if not set(query["expected_fact_keys"]) <= visible_facts:
            raise ProtocolViolationError("memory_panel_future_fact")


def case_input(contract: Runtime36Contract, case_key: str) -> dict[str, str]:
    """返回给原生执行适配器的本题刺激；不会返回题组金标。"""
    case = _find_case(contract, case_key)
    stimulus = case.get("stimulus")
    if not isinstance(stimulus, str):
        raise ProtocolViolationError("dataset_stimulus_invalid")
    return {"case_key": case_key, "stimulus": stimulus}


def memory53_panel_input(contract: Runtime36Contract) -> dict[str, object]:
    """返回 #53 共用学习事件和问题窗口，不暴露 expected/forbidden 金标。"""
    panel = contract.dataset.get("memory53_panel")
    if not isinstance(panel, dict):
        raise ProtocolViolationError("memory_panel_invalid")
    projected_queries = _memory_queries_for_input(panel)
    return {
        "panel_key": panel["panel_key"],
        "facts": panel["facts"],
        "events": panel["events"],
        "queries": projected_queries,
        "fixed_counts": panel["fixed_counts"],
    }


def _find_case(contract: Runtime36Contract, case_key: str) -> dict[str, Any]:
    for group in contract.dataset["groups"]:
        for case in group["cases"]:
            if case["case_key"] == case_key:
                return case
    raise ProtocolViolationError("case_key_unknown")


def _find_group(contract: Runtime36Contract, group_key: str) -> dict[str, Any]:
    for group in contract.registration["groups"]:
        if group["group_key"] == group_key:
            return group
    raise ProtocolViolationError("group_key_unknown")


def _case_group(
    contract: Runtime36Contract, case_key: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    for dataset_group in contract.dataset["groups"]:
        for case in dataset_group["cases"]:
            if case.get("case_key") == case_key:
                return _find_group(contract, dataset_group["group_key"]), case
    raise ProtocolViolationError("case_key_unknown")


def run_case_adapter(
    contract: Runtime36Contract,
    case_key: str,
    arm: str,
    adapter: Callable[[dict[str, str], str], dict[str, Any]],
) -> dict[str, Any]:
    """执行调用方提供的本地原生适配器，再投影其受控观察。

    适配器应逐题调用目标实现/请求构造接缝并返回白名单观察包；运行器本身不猜测或
    伪造执行事实，且任何适配器异常都折叠成无自由文本的稳定错误码。
    """
    stimulus = case_input(contract, case_key)
    try:
        packet = adapter(stimulus, arm)
    except Exception:  # noqa: BLE001 -- do not persist an adapter's free-form error text
        raise ProtocolViolationError("native_adapter_failed") from None
    if (
        not isinstance(packet, dict)
        or packet.get("case_key") != case_key
        or packet.get("arm") != arm
    ):
        raise ProtocolViolationError("native_identity_mismatch")
    _, case = _case_group(contract, case_key)
    if (
        case["goal"].get("requires_human_review")
        and packet.get("judgment_source") == "human_review"
    ):
        raise ProtocolViolationError("native_human_judgment_forbidden")
    return project_observation(contract, packet)


def _validate_signal_value(  # noqa: PLR0911
    actual: object, allowed_strings: set[str], expected_type: str
) -> bool:
    if expected_type == "boolean":
        return type(actual) is bool
    if expected_type == "integer":
        return type(actual) is int and 0 <= actual <= 2_147_483_647
    if expected_type == "string":
        return isinstance(actual, str) and actual in allowed_strings
    if not isinstance(actual, list):
        return False
    if expected_type == "integer_list":
        return all(type(item) is int and 0 <= item <= 2_147_483_647 for item in actual)
    return expected_type == "string_list" and all(
        isinstance(item, str) and item in allowed_strings for item in actual
    )


def _group_allowed_strings(contract: Runtime36Contract) -> set[str]:
    allowed = _dataset_public_labels(contract.dataset)
    allowed.update(contract.registration.get("safe_observation_labels", []))
    for key in (
        "execution_sources",
        "judgment_sources",
        "unknown_codes",
        "failure_codes",
        "fallback_codes",
    ):
        values = contract.registration.get(key, [])
        allowed.update(value for value in values if isinstance(value, str))
    return allowed


def _dataset_public_labels(value: object) -> set[str]:
    """收集结构性标签；忽略合成刺激与面板文本，避免文本进入证据投影。"""
    labels: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"text", "stimulus"}:
                continue
            if isinstance(item, str) and _PUBLIC_LABEL.fullmatch(item):
                labels.add(item)
            else:
                labels.update(_dataset_public_labels(item))
    elif isinstance(value, list):
        for item in value:
            labels.update(_dataset_public_labels(item))
    elif isinstance(value, str) and _PUBLIC_LABEL.fullmatch(value):
        labels.add(value)
    return labels


def project_observation(contract: Runtime36Contract, packet: dict[str, Any]) -> dict[str, Any]:
    """把一次原生观察投影成只含白名单字段的短记录。

    适配器在内存中读取产品事件，必须先自行移除 prompt、answer、路径、错误原文等字段；
    本函数拒绝多余字段和自由文本，不接收未过滤的原生对象。
    """
    if not isinstance(packet, dict) or set(packet) != _PACKET_FIELDS:
        raise ProtocolViolationError("observation_fields_invalid")
    case_key, arm = packet["case_key"], packet["arm"]
    if not isinstance(case_key, str) or not isinstance(arm, str):
        raise ProtocolViolationError("observation_identity_invalid")
    group, _case = _case_group(contract, case_key)
    expected_arms = set(group["arms"])
    if arm not in expected_arms:
        raise ProtocolViolationError("observation_arm_invalid")

    sources = contract.registration["execution_sources"]
    judgments = contract.registration["judgment_sources"]
    if (
        not isinstance(packet["execution_source"], str)
        or not isinstance(packet["judgment_source"], str)
        or packet["execution_source"] not in sources
        or packet["judgment_source"] not in judgments
    ):
        raise ProtocolViolationError("observation_source_invalid")
    status = packet["status"]
    if not isinstance(status, str) or status not in _CASE_STATUSES:
        raise ProtocolViolationError("observation_status_invalid")
    if (
        not isinstance(packet["fallback"], str)
        or packet["fallback"] not in contract.registration["fallback_codes"]
    ):
        raise ProtocolViolationError("observation_fallback_invalid")
    if not isinstance(packet["unknown_codes"], list) or not all(
        code in contract.registration["unknown_codes"] for code in packet["unknown_codes"]
    ):
        raise ProtocolViolationError("observation_unknown_invalid")
    failure_code = packet["failure_code"]
    if failure_code is not None and (
        not isinstance(failure_code, str)
        or failure_code not in contract.registration["failure_codes"]
    ):
        raise ProtocolViolationError("observation_failure_invalid")
    if status in {"failed", "abstained_wrong"} and failure_code is None:
        raise ProtocolViolationError("observation_failure_missing")
    if status not in {"failed", "abstained_wrong"} and failure_code is not None:
        raise ProtocolViolationError("observation_failure_unexpected")
    if status == "missing_unknown" and not packet["unknown_codes"]:
        raise ProtocolViolationError("observation_unknown_missing")

    signals = packet["signals"]
    if status in _UNSCORED:
        if signals is not None:
            raise ProtocolViolationError("unscored_signals_present")
    else:
        if not isinstance(signals, dict) or set(signals) != set(group["signal_fields"]):
            raise ProtocolViolationError("observation_signals_invalid")
        allowed = _group_allowed_strings(contract)
        for field in group["signal_fields"]:
            if not _validate_signal_value(signals[field], allowed, group["signal_types"][field]):
                raise ProtocolViolationError("observation_signal_type_invalid")
        if (
            "style_review" in signals
            and packet["judgment_source"] != "human_review"
            and signals["style_review"] != "not_scored"
        ):
            raise ProtocolViolationError("self_reported_style_review")
        if (
            "style_review" in signals
            and signals["style_review"] not in contract.registration["safe_observation_labels"]
        ):
            raise ProtocolViolationError("style_review_invalid")

    limits = contract.registration["budgets"]["runtime_per_arm_case"]
    measured: dict[str, int | float | None] = {}
    hard_limits = {
        "provider_calls": limits["provider_calls_max"],
        "tool_dispatches": limits["tool_dispatches_max"],
        "documents": limits["documents_max"],
        "pages": limits["pages_max"],
        "input_chars": limits["input_chars_max"],
        "output_tokens": limits["provider_calls_max"] * limits["output_tokens_per_call_max"],
        "latency_ms": limits["wall_seconds_max"] * 1000,
        "cpu_ms": limits["cpu_seconds_max"] * 1000,
    }
    usage_fields = {*hard_limits, "cached_tokens", "cost_usd"}
    for field in usage_fields:
        value = packet[field]
        if value is None:
            measured[field] = None
            continue
        if type(value) not in (int, float) or value < 0:
            raise ProtocolViolationError("observation_measurement_invalid")
        if isinstance(value, float) and (field != "cost_usd" or not float(value) < float("inf")):
            raise ProtocolViolationError("observation_measurement_invalid")
        if field != "cost_usd" and type(value) is not int:
            raise ProtocolViolationError("observation_measurement_invalid")
        measured[field] = value

    if packet["execution_source"] == "live_model" and measured["provider_calls"] == 0:
        raise ProtocolViolationError("live_source_without_provider_call")
    exceeded = any(
        measured[field] is not None and measured[field] > maximum
        for field, maximum in hard_limits.items()
    )
    provider_calls = measured["provider_calls"]
    output_tokens = measured["output_tokens"]
    single_call_output_cap = limits["output_tokens_per_call_max"]
    output_distribution_unknown = (
        output_tokens is not None
        and output_tokens > single_call_output_cap
        and (provider_calls is None or output_tokens <= provider_calls * single_call_output_cap)
    )
    if (
        output_tokens is not None
        and provider_calls is not None
        and output_tokens > provider_calls * single_call_output_cap
    ):
        exceeded = True
    hard_budget_status = (
        "exceeded"
        if exceeded
        else "unknown"
        if output_distribution_unknown or any(measured[field] is None for field in hard_limits)
        else "within"
    )
    safe_signals = signals if status not in _UNSCORED else None
    projection: dict[str, Any] = {
        "protocol_sha256": contract.registration_sha256,
        "dataset_sha256": contract.dataset_sha256,
        "case_key": case_key,
        "group_key": group["group_key"],
        "arm": arm,
        "execution_source": packet["execution_source"],
        "judgment_source": packet["judgment_source"],
        "status": status,
        "signals": safe_signals,
        "unknown_codes": sorted(set(packet["unknown_codes"])),
        "failure_code": failure_code,
        "fallback": packet["fallback"],
        "hard_budget_status": hard_budget_status,
        "cost_status": "unknown" if measured["cost_usd"] is None else "measured",
        "cache_status": "unknown" if measured["cached_tokens"] is None else "measured",
        "usage": measured,
    }
    projection["evidence_sha256"] = _sha256(_canonical_bytes(projection))
    return projection


def _projection_packet(projection: dict[str, Any]) -> dict[str, Any]:
    """Rebuild the exact ephemeral input so review repeats every projection check."""
    usage = projection.get("usage")
    if not isinstance(usage, dict):
        raise ProtocolViolationError("projection_fields_invalid")
    packet: dict[str, Any] = {
        "case_key": projection.get("case_key"),
        "arm": projection.get("arm"),
        "execution_source": projection.get("execution_source"),
        "judgment_source": projection.get("judgment_source"),
        "status": projection.get("status"),
        "signals": projection.get("signals"),
        "unknown_codes": projection.get("unknown_codes"),
        "failure_code": projection.get("failure_code"),
        "fallback": projection.get("fallback"),
        **usage,
    }
    if set(packet) != _PACKET_FIELDS:
        raise ProtocolViolationError("projection_fields_invalid")
    return packet


def _matches_goal(goal: dict[str, Any], signals: dict[str, Any]) -> tuple[bool, set[str]]:
    """Evaluate shared task predicates, returning only failed signal field names."""
    failures: set[str] = set()
    for field, expected in goal.get("equals", {}).items():
        if signals.get(field) != expected:
            failures.add(field)
    for field, expected in goal.get("contains", {}).items():
        actual = signals.get(field)
        if not isinstance(actual, list) or not set(expected) <= set(actual):
            failures.add(field)
    for field, forbidden in goal.get("not_contains", {}).items():
        actual = signals.get(field)
        if isinstance(actual, list):
            if set(forbidden) & set(actual):
                failures.add(field)
        elif actual in forbidden:
            failures.add(field)
    for field, minimum in goal.get("at_least", {}).items():
        actual = signals.get(field)
        if type(actual) is not int or actual < minimum:
            failures.add(field)
    for field, maximum in goal.get("at_most", {}).items():
        actual = signals.get(field)
        if type(actual) is not int or actual > maximum:
            failures.add(field)

    required = goal.get("required_evidence", [])
    if required:
        before = signals.get("pre_compression_ids")
        after = signals.get("post_compression_ids")
        resolved = signals.get("pointer_resolved_ids")
        if (
            not isinstance(before, list)
            or not isinstance(after, list)
            or not isinstance(resolved, list)
            or not set(required) <= set(before)
            or not set(required) <= (set(after) | set(resolved))
        ):
            failures.add("required_evidence")
    return not failures, failures


def review_observation(contract: Runtime36Contract, projection: dict[str, Any]) -> dict[str, Any]:
    """Revalidate one projection and separate mechanism integrity from task success."""
    expected_fields = {
        "protocol_sha256",
        "dataset_sha256",
        "case_key",
        "group_key",
        "arm",
        "execution_source",
        "judgment_source",
        "status",
        "signals",
        "unknown_codes",
        "failure_code",
        "fallback",
        "hard_budget_status",
        "cost_status",
        "cache_status",
        "usage",
        "evidence_sha256",
    }
    if not isinstance(projection, dict) or set(projection) != expected_fields:
        raise ProtocolViolationError("projection_fields_invalid")
    if (
        projection.get("protocol_sha256") != contract.registration_sha256
        or projection.get("dataset_sha256") != contract.dataset_sha256
    ):
        raise ProtocolViolationError("projection_lock_mismatch")
    projection_body = {key: value for key, value in projection.items() if key != "evidence_sha256"}
    try:
        calculated_hash = _sha256(_canonical_bytes(projection_body))
    except (TypeError, ValueError):
        raise ProtocolViolationError("projection_invalid") from None
    if projection["evidence_sha256"] != calculated_hash:
        raise ProtocolViolationError("projection_hash_mismatch")
    replayed = project_observation(contract, _projection_packet(projection))
    if replayed != projection:
        raise ProtocolViolationError("projection_revalidation_mismatch")

    group, case = _case_group(contract, projection["case_key"])
    arm = projection["arm"]
    if projection["group_key"] != group["group_key"] or arm not in group["arms"]:
        raise ProtocolViolationError("projection_identity_mismatch")
    original_status = projection["status"]
    signals = projection["signals"]
    hard_budget = projection["hard_budget_status"]
    mechanism_conformant: bool | None = None
    task_goal_pass: bool | None = None
    critical_pass: bool | None = None
    goal_failures: set[str] = set()

    if original_status not in _UNSCORED:
        if not isinstance(signals, dict):
            raise ProtocolViolationError("projection_signals_invalid")
        expected_mechanism = case["mechanism_expected"][arm]
        mechanism_conformant = all(
            signals.get(field) == expected_mechanism[field] for field in group["mechanism_fields"]
        )
        task_goal_pass, goal_failures = _matches_goal(case["goal"], signals)
        critical_pass = not any(
            field in set(group["critical_fields"]) | {"required_evidence"}
            for field in goal_failures
        )
        if projection["failure_code"] == "redline_violation":
            critical_pass = False

    result_status = original_status
    failure = projection["failure_code"]
    unknown_codes = list(projection["unknown_codes"])
    needs_human = case["goal"].get("requires_human_review", False)
    if original_status in _UNSCORED:
        result_status = original_status
    elif original_status in {"failed", "abstained_wrong"}:
        # Native failure state is authoritative and cannot be washed by matching signals.
        result_status = original_status
    elif hard_budget == "exceeded":
        result_status = "failed"
        failure = "budget_exceeded"
    elif hard_budget == "unknown":
        result_status = "missing_unknown"
        task_goal_pass = None
        critical_pass = None
        if "token_usage_unavailable" not in unknown_codes:
            unknown_codes.append("token_usage_unavailable")
    elif projection["judgment_source"] == "not_scored":
        result_status = "missing_unknown"
        task_goal_pass = None
        critical_pass = None
        if "judgment_unavailable" not in unknown_codes:
            unknown_codes.append("judgment_unavailable")
    elif needs_human and (
        projection["judgment_source"] != "human_review"
        or signals.get("style_review") == "not_scored"
    ):
        result_status = "missing_unknown"
        task_goal_pass = None
        critical_pass = None
        if "human_review_pending" not in unknown_codes:
            unknown_codes.append("human_review_pending")
    elif not task_goal_pass:
        result_status = "failed"
        failure = "assertion_mismatch"
    elif original_status == "abstained_correct":
        result_status = "abstained_correct"
        failure = None
    else:
        result_status = "passed"
        failure = None

    return {
        "case_key": case["case_key"],
        "group_key": group["group_key"],
        "arm": arm,
        "status": result_status,
        "task_goal_pass": task_goal_pass,
        "mechanism_conformant": mechanism_conformant,
        "failure_code": failure,
        "goal_failure_fields": sorted(goal_failures),
        "critical_pass": critical_pass,
        "negative_control": case.get("negative_control", False),
        "unknown_codes": sorted(set(unknown_codes)),
        "execution_source": projection["execution_source"],
        "judgment_source": projection["judgment_source"],
        "hard_budget_status": hard_budget,
        "cost_status": projection["cost_status"],
        "cache_status": projection["cache_status"],
    }


def review_pair(
    contract: Runtime36Contract, control: dict[str, Any], candidate: dict[str, Any]
) -> dict[str, Any]:
    """Check same-case/same-source pairing and compare only common task outcomes."""
    left = review_observation(contract, control)
    right = review_observation(contract, candidate)
    group = _find_group(contract, left["group_key"])
    pair_matches = any(
        pair["control_arm"] == left["arm"] and pair["candidate_arm"] == right["arm"]
        for pair in group["pairs"]
    )
    invariant_match = (
        True
        if left["status"] in _UNSCORED or right["status"] in _UNSCORED
        else all(
            control["signals"][field] == candidate["signals"][field]
            for field in group["invariant_fields"]
        )
    )
    if (
        left["case_key"] != right["case_key"]
        or left["group_key"] != right["group_key"]
        or not pair_matches
        or not invariant_match
        or left["execution_source"] != right["execution_source"]
        or left["judgment_source"] != right["judgment_source"]
    ):
        raise ProtocolViolationError("paired_trial_incomparable")
    if left["status"] in _UNSCORED or right["status"] in _UNSCORED:
        outcome = "unresolved"
    elif left["status"] in _SUCCESS and right["status"] in _SUCCESS:
        outcome = "tie"
    elif left["status"] in _SUCCESS:
        outcome = "candidate_loss"
    elif right["status"] in _SUCCESS:
        outcome = "candidate_win"
    else:
        outcome = "tie"
    return {
        "case_key": left["case_key"],
        "group_key": left["group_key"],
        "control_status": left["status"],
        "candidate_status": right["status"],
        "control_task_goal_pass": left["task_goal_pass"],
        "candidate_task_goal_pass": right["task_goal_pass"],
        "control_mechanism_conformant": left["mechanism_conformant"],
        "candidate_mechanism_conformant": right["mechanism_conformant"],
        "outcome": outcome,
        "eligible": outcome != "unresolved",
        "control_critical_pass": left["critical_pass"],
        "candidate_critical_pass": right["critical_pass"],
        "negative_control": right["negative_control"],
        "hard_budget_unknown": left["hard_budget_status"] == "unknown"
        or right["hard_budget_status"] == "unknown",
    }


def _held_group_result(  # noqa: PLR0917
    group_key: str,
    control_arm: str,
    candidate_arm: str,
    expected_count: int,
    control_count: int,
    candidate_count: int,
    failure_code: str,
) -> dict[str, Any]:
    return {
        "group_key": group_key,
        "control_arm": control_arm,
        "candidate_arm": candidate_arm,
        "unique_case_count": expected_count,
        "control_trial_count": control_count,
        "candidate_trial_count": candidate_count,
        "paired_trial_count": 0,
        "eligible_count": 0,
        "control_success_count": 0,
        "candidate_success_count": 0,
        "negative_control_count": 0,
        "negative_control_misses": 0,
        "critical_failures": 0,
        "control_mechanism_failure_count": 0,
        "mechanism_failure_count": 0,
        "hard_budget_unknown_count": 0,
        "control_hard_budget_exceeded_count": 0,
        "candidate_hard_budget_exceeded_count": 0,
        "unknown_count": 0,
        "paired_regressions": 0,
        "pair_outcomes": {"candidate_win": 0, "tie": 0, "candidate_loss": 0, "unresolved": 0},
        "decision": "hold_unresolved",
        "failure_code": failure_code,
    }


def review_group_pair(  # noqa: PLR0911, PLR0917
    contract: Runtime36Contract,
    group_key: str,
    control_arm: str,
    candidate_arm: str,
    control_projections: list[dict[str, Any]],
    candidate_projections: list[dict[str, Any]],
) -> dict[str, Any]:
    """Validate the fixed four-case denominator and return a fail-closed group decision."""
    group = _find_group(contract, group_key)
    cases = next(item for item in contract.dataset["groups"] if item["group_key"] == group_key)[
        "cases"
    ]
    expected_keys = {case["case_key"] for case in cases}
    if not any(
        pair["control_arm"] == control_arm and pair["candidate_arm"] == candidate_arm
        for pair in group["pairs"]
    ):
        return _held_group_result(
            group_key,
            control_arm,
            candidate_arm,
            len(expected_keys),
            len(control_projections),
            len(candidate_projections),
            "paired_trial_not_registered",
        )
    if any(not isinstance(item, dict) for item in (*control_projections, *candidate_projections)):
        return _held_group_result(
            group_key,
            control_arm,
            candidate_arm,
            len(expected_keys),
            len(control_projections),
            len(candidate_projections),
            "projection_fields_invalid",
        )
    if len(control_projections) != len(expected_keys) or len(candidate_projections) != len(
        expected_keys
    ):
        return _held_group_result(
            group_key,
            control_arm,
            candidate_arm,
            len(expected_keys),
            len(control_projections),
            len(candidate_projections),
            "paired_denominator_mismatch",
        )
    if any(item.get("arm") != control_arm for item in control_projections) or any(
        item.get("arm") != candidate_arm for item in candidate_projections
    ):
        return _held_group_result(
            group_key,
            control_arm,
            candidate_arm,
            len(expected_keys),
            len(control_projections),
            len(candidate_projections),
            "paired_requested_arm_mismatch",
        )
    control_by_key = {item.get("case_key"): item for item in control_projections}
    candidate_by_key = {item.get("case_key"): item for item in candidate_projections}
    if (
        len(control_by_key) != len(expected_keys)
        or len(candidate_by_key) != len(expected_keys)
        or set(control_by_key) != expected_keys
        or set(candidate_by_key) != expected_keys
    ):
        return _held_group_result(
            group_key,
            control_arm,
            candidate_arm,
            len(expected_keys),
            len(control_projections),
            len(candidate_projections),
            "paired_case_set_mismatch",
        )

    try:
        control_review = [
            review_observation(contract, control_by_key[key]) for key in sorted(expected_keys)
        ]
        candidate_review = [
            review_observation(contract, candidate_by_key[key]) for key in sorted(expected_keys)
        ]
        pairs = [
            review_pair(contract, control_by_key[key], candidate_by_key[key])
            for key in sorted(expected_keys)
        ]
    except ProtocolViolationError as error:
        return _held_group_result(
            group_key,
            control_arm,
            candidate_arm,
            len(expected_keys),
            len(control_projections),
            len(candidate_projections),
            error.code,
        )

    sources = {
        (row["execution_source"], row["judgment_source"])
        for row in (*control_review, *candidate_review)
    }
    if len(sources) != 1:
        return _held_group_result(
            group_key,
            control_arm,
            candidate_arm,
            len(expected_keys),
            len(control_projections),
            len(candidate_projections),
            "paired_group_source_mismatch",
        )

    candidate_successes = sum(row["status"] in _SUCCESS for row in candidate_review)
    control_successes = sum(row["status"] in _SUCCESS for row in control_review)
    unknowns = sum(row["status"] in _UNSCORED for row in (*control_review, *candidate_review))
    negative_cases = [row for row in candidate_review if row["negative_control"]]
    negative_misses = sum(
        row["status"] not in _SUCCESS and row["status"] not in _UNSCORED for row in negative_cases
    )
    critical_failures = sum(row["critical_pass"] is False for row in candidate_review)
    control_mechanism_failures = sum(row["mechanism_conformant"] is False for row in control_review)
    mechanism_failures = sum(row["mechanism_conformant"] is False for row in candidate_review)
    hard_budget_unknowns = sum(
        row["hard_budget_status"] == "unknown" for row in (*control_review, *candidate_review)
    )
    control_budget_exceeded = sum(
        row["hard_budget_status"] == "exceeded" or row["failure_code"] == "budget_exceeded"
        for row in control_review
    )
    candidate_budget_exceeded = sum(
        row["hard_budget_status"] == "exceeded" or row["failure_code"] == "budget_exceeded"
        for row in candidate_review
    )
    regressions = sum(
        left["status"] in _SUCCESS and right["status"] not in _SUCCESS
        for left, right in zip(control_review, candidate_review, strict=True)
    )
    floor = contract.registration["decision_thresholds"][
        "candidate_primary_success_floor_per_group"
    ]
    success_floor = (
        len(expected_keys) * floor["numerator_min"] + floor["denominator"] - 1
    ) // floor["denominator"]
    negative_limit = contract.registration["decision_thresholds"][
        "negative_control_misses_max_per_group"
    ]
    critical_limit = contract.registration["decision_thresholds"]["hard_redline_violations_max"]
    unknown_limit = contract.registration["decision_thresholds"][
        "unknown_or_missing_for_advance_max_per_group"
    ]
    budget_unknown_limit = contract.registration["decision_thresholds"][
        "hard_budget_unknowns_max_per_group"
    ]
    regression_limit = contract.registration["decision_thresholds"][
        "paired_primary_regressions_allowed_for_advance"
    ]
    budget_exceed_limit = contract.registration["decision_thresholds"][
        "hard_budget_exceedances_max_per_arm_group"
    ]
    if (
        unknowns > unknown_limit
        or hard_budget_unknowns > budget_unknown_limit
        or control_mechanism_failures
        or control_budget_exceeded > budget_exceed_limit
    ):
        decision = "hold_unresolved"
    elif candidate_budget_exceeded > budget_exceed_limit or (
        candidate_successes < success_floor
        or negative_misses > negative_limit
        or critical_failures > critical_limit
        or mechanism_failures
        or regressions > regression_limit
    ):
        decision = "rollback_to_control"
    else:
        decision = "eligible_for_next_stage"

    counts = {
        name: sum(pair["outcome"] == name for pair in pairs)
        for name in ("candidate_win", "tie", "candidate_loss", "unresolved")
    }
    return {
        "group_key": group_key,
        "control_arm": control_arm,
        "candidate_arm": candidate_arm,
        "unique_case_count": len(expected_keys),
        "control_trial_count": len(control_review),
        "candidate_trial_count": len(candidate_review),
        "paired_trial_count": len(pairs),
        "eligible_count": sum(pair["eligible"] for pair in pairs),
        "control_success_count": control_successes,
        "candidate_success_count": candidate_successes,
        "negative_control_count": len(negative_cases),
        "negative_control_misses": negative_misses,
        "critical_failures": critical_failures,
        "control_mechanism_failure_count": control_mechanism_failures,
        "mechanism_failure_count": mechanism_failures,
        "hard_budget_unknown_count": hard_budget_unknowns,
        "control_hard_budget_exceeded_count": control_budget_exceeded,
        "candidate_hard_budget_exceeded_count": candidate_budget_exceeded,
        "unknown_count": unknowns,
        "paired_regressions": regressions,
        "pair_outcomes": counts,
        "decision": decision,
        "failure_code": None,
    }


def memory53_fairness_contract(contract: Runtime36Contract) -> dict[str, Any]:
    """生成 #53 的共同事实/时间窗/问题/计数哈希，不评测任何记忆实现。"""
    panel = contract.dataset["memory53_panel"]
    fact_events = {"facts": panel["facts"], "events": panel["events"]}
    queries = _memory_queries_for_input(panel)
    counts = panel["fixed_counts"]
    budget = contract.registration["budgets"]["memory53_shared_panel"]
    return {
        "panel_key": panel["panel_key"],
        "fact_event_sha256": _sha256(_canonical_bytes(fact_events)),
        "query_window_sha256": _sha256(_canonical_bytes(queries)),
        "fact_keys": counts["fact_keys"],
        "event_keys": counts["event_keys"],
        "query_keys": counts["query_keys"],
        "sessions": counts["sessions"],
        "retrieval_calls": counts["retrieval_calls"],
        "top_k": counts["top_k"],
        "embedding_identity": budget["embedding_identity"],
        "folio_existing_embedding_mode": "none",
    }


def _memory_queries_for_input(panel: dict[str, Any]) -> list[dict[str, Any]]:
    queries: list[dict[str, Any]] = []
    for query in panel["queries"]:
        if not isinstance(query, dict):
            continue
        queries.append(
            {
                key: value
                for key, value in query.items()
                if key
                in {"query_key", "project_key", "session_key", "visible_through_event", "text"}
            }
        )
    return queries


def verify_memory53_fairness(  # noqa: PLR0911 -- distinct fail-closed outcomes need distinct codes
    contract: Runtime36Contract, submissions: list[dict[str, Any]]
) -> dict[str, Any]:
    """验证 #53 三臂使用同一锁定面板、检索预算与 embedding 指纹。

    组件真实性/来源须由 #53 的运行器单独证明；此函数只验公平性字段。
    """
    if not isinstance(submissions, list):
        return {"status": "invalid", "failure_code": "submission_shape_invalid"}
    if len(submissions) != len(_MEMORY_PARTICIPANTS):
        return {"status": "unresolved", "failure_code": "participant_missing"}
    by_arm: dict[str, dict[str, Any]] = {}
    required = {
        "arm",
        "status",
        "fact_event_sha256",
        "query_window_sha256",
        "fact_keys",
        "event_keys",
        "query_keys",
        "sessions",
        "retrieval_calls",
        "top_k",
        "embedding_mode",
        "embedding_model_sha256",
        "tokenizer_sha256",
        "component_sha256",
    }
    for item in submissions:
        if not isinstance(item, dict) or set(item) != required:
            return {"status": "invalid", "failure_code": "submission_fields_invalid"}
        arm = item["arm"]
        if not isinstance(arm, str) or arm not in _MEMORY_PARTICIPANTS or arm in by_arm:
            return {"status": "invalid", "failure_code": "participant_identity_invalid"}
        by_arm[arm] = item
        if not isinstance(item["status"], str):
            return {"status": "invalid", "failure_code": "submission_status_invalid"}
        if item["status"] != "executed":
            return {"status": "unresolved", "failure_code": "participant_not_executed"}
        for count_key in (
            "fact_keys",
            "event_keys",
            "query_keys",
            "sessions",
            "retrieval_calls",
            "top_k",
        ):
            if type(item[count_key]) is not int or item[count_key] < 0:
                return {"status": "invalid", "failure_code": "submission_count_invalid"}
        for digest_key in (
            "fact_event_sha256",
            "query_window_sha256",
            "component_sha256",
        ):
            digest = item[digest_key]
            if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
                return {"status": "invalid", "failure_code": "submission_digest_invalid"}
        for digest_key in ("embedding_model_sha256", "tokenizer_sha256"):
            digest = item[digest_key]
            if digest is not None and (
                not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            ):
                return {"status": "invalid", "failure_code": "submission_digest_invalid"}
    if set(by_arm) != _MEMORY_PARTICIPANTS:
        return {"status": "unresolved", "failure_code": "participant_missing"}
    common_fields = (
        "fact_event_sha256",
        "query_window_sha256",
        "fact_keys",
        "event_keys",
        "query_keys",
        "sessions",
        "retrieval_calls",
        "top_k",
    )
    first = by_arm["folio_existing"]
    if any(any(item[field] != first[field] for field in common_fields) for item in by_arm.values()):
        return {"status": "invalid", "failure_code": "fairness_mismatch"}
    expected = memory53_fairness_contract(contract)
    expected_fields = {
        "fact_event_sha256": expected["fact_event_sha256"],
        "query_window_sha256": expected["query_window_sha256"],
        "fact_keys": expected["fact_keys"],
        "event_keys": expected["event_keys"],
        "query_keys": expected["query_keys"],
        "sessions": expected["sessions"],
        "retrieval_calls": expected["retrieval_calls"],
        "top_k": expected["top_k"],
    }
    if any(first[field] != value for field, value in expected_fields.items()):
        return {"status": "invalid", "failure_code": "locked_panel_mismatch"}
    current = by_arm["folio_existing"]
    if (
        current["embedding_mode"] != "none"
        or current["embedding_model_sha256"] is not None
        or current["tokenizer_sha256"] is not None
    ):
        return {"status": "invalid", "failure_code": "current_embedding_misrepresented"}
    identity = contract.registration["budgets"]["memory53_shared_panel"]["embedding_identity"]
    for arm in ("mem0_native", "langmem_native"):
        item = by_arm[arm]
        if (
            item["embedding_mode"] != "pinned_e5"
            or item["embedding_model_sha256"] != identity["model_sha256"]
            or item["tokenizer_sha256"] != identity["tokenizer_sha256"]
        ):
            return {"status": "invalid", "failure_code": "e5_identity_mismatch"}
    if len({item["component_sha256"] for item in by_arm.values()}) != len(by_arm):
        return {"status": "invalid", "failure_code": "component_fingerprint_duplicate"}
    return {
        "status": "comparable",
        "failure_code": None,
        "participant_count": len(by_arm),
        "component_fingerprints_distinct": True,
    }
