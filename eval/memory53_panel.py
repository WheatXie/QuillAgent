"""Blind adapter runner for the locked #36 memory panel.

This module never loads panel gold labels. It replays only the common facts,
events, and query windows supplied by ``memory53_panel_input``.
"""

# The two external SDKs expose dynamic configuration/results, and their imports
# must stay lazy so protocol tests can run without loading installed SDKs.
# ruff: noqa: ANN401, PLC0415
# pyright: reportMissingImports=false

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
REGISTRATION_PATH = EVAL_DIR / "registrations" / "memory53.v1.json"
PARTICIPANTS = ("folio_existing", "mem0_native", "langmem_native")
TOP_K = 3
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,47}\Z")
_GOLD_KEYS = frozenset({"expected_fact_keys", "forbidden_fact_keys"})


class PanelProtocolError(ValueError):
    """Stable local error category for malformed blind panel input."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Retrieval:
    """Safe retrieval observation, with no query or memory text."""

    native_candidate_keys: tuple[str, ...]
    final_candidate_keys: tuple[str, ...]
    audit: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Mutation:
    operation: str
    add_keys: tuple[str, ...] = ()
    update_pair: tuple[str, str] | None = None
    delete_keys: tuple[str, ...] = ()


class E5PrefixPolicy:
    """Apply the locked E5 query/passage prefix and dimension contract."""

    def __init__(self, encoder: Any, mode: str = "mem0") -> None:
        self.encoder = encoder
        self.mode = mode
        self.calls: dict[str, int] = defaultdict(int)
        self.prefix_mismatches = 0

    def set_mode(self, mode: str) -> None:
        """Select which E5 prefix route the next SDK call should use."""
        self.mode = mode

    def _encode(self, texts: list[str], prefix: str) -> list[list[float]]:
        vectors = self.encoder.encode(texts, prefix)
        if len(vectors) != len(texts):
            raise PanelProtocolError("e5_batch_dimension_mismatch")
        rows = [[float(value) for value in row] for row in vectors]
        if any(len(row) != 384 for row in rows):
            raise PanelProtocolError("e5_dimension_mismatch")
        self.calls[prefix] += len(texts)
        return rows

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed stored records with the passage prefix."""
        if self.mode == "query":
            self.prefix_mismatches += 1
            raise PanelProtocolError("e5_prefix_mismatch")
        return self._encode(texts, "passage: ")

    def embed_query(self, text: str) -> list[float]:
        """Embed a search query with its configured prefix."""
        if self.mode == "langmem":
            prefix = "query: "
        elif self.mode in {"passage", "query"}:
            prefix = "passage: " if self.mode == "passage" else "query: "
        else:
            self.prefix_mismatches += 1
            raise PanelProtocolError("e5_prefix_mismatch")
        return self._encode([text], prefix)[0]


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def load_registration() -> tuple[dict[str, Any], str]:
    """Read the preregistration and return its digest."""
    try:
        raw = REGISTRATION_PATH.read_bytes()
        value = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        raise PanelProtocolError("registration_unavailable") from None
    if not isinstance(value, dict) or value.get("registration_id") != "folio-memory53-v1":
        raise PanelProtocolError("registration_invalid")
    expected_adapter = value.get("adapter_sha256")
    if expected_adapter is not None and expected_adapter != _sha256(Path(__file__).read_bytes()):
        raise PanelProtocolError("adapter_hash_mismatch")
    return value, _sha256(raw)


def _reject_gold(value: object) -> None:
    if isinstance(value, Mapping):
        if _GOLD_KEYS & set(value):
            raise PanelProtocolError("gold_field_present")
        for child in value.values():
            _reject_gold(child)
    elif isinstance(value, list):
        for child in value:
            _reject_gold(child)


def _validate_panel(
    panel: Mapping[str, Any],
) -> tuple[dict[str, dict[str, str]], list[dict[str, Any]], list[tuple[int, dict[str, str]]]]:
    _reject_gold(panel)
    facts_raw, events_raw, queries_raw = (
        panel.get("facts"),
        panel.get("events"),
        panel.get("queries"),
    )
    if (
        not isinstance(facts_raw, list)
        or not isinstance(events_raw, list)
        or not isinstance(queries_raw, list)
    ):
        raise PanelProtocolError("panel_shape_invalid")

    facts: dict[str, dict[str, str]] = {}
    for fact in facts_raw:
        if not isinstance(fact, dict):
            raise PanelProtocolError("fact_shape_invalid")
        key = fact.get("fact_key")
        project = fact.get("project_key")
        session = fact.get("session_key")
        text = fact.get("text")
        if (
            not isinstance(key, str)
            or not _LABEL.fullmatch(key)
            or key in facts
            or not isinstance(project, str)
            or not _LABEL.fullmatch(project)
            or not isinstance(session, str)
            or not _LABEL.fullmatch(session)
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise PanelProtocolError("fact_shape_invalid")
        facts[key] = fact

    events: list[dict[str, Any]] = []
    event_positions: dict[str, int] = {}
    for index, event in enumerate(events_raw):
        if not isinstance(event, dict):
            raise PanelProtocolError("event_shape_invalid")
        event_key, operation, fact_keys = (
            event.get("event_key"),
            event.get("operation"),
            event.get("fact_keys"),
        )
        if (
            not isinstance(event_key, str)
            or not _LABEL.fullmatch(event_key)
            or event_key in event_positions
            or not isinstance(operation, str)
            or not isinstance(fact_keys, list)
            or not all(isinstance(item, str) and item in facts for item in fact_keys)
        ):
            raise PanelProtocolError("event_shape_invalid")
        event_positions[event_key] = index
        events.append(event)

    queries: list[tuple[int, dict[str, str]]] = []
    seen_queries: set[str] = set()
    for ordinal, query in enumerate(queries_raw):
        if not isinstance(query, dict):
            raise PanelProtocolError("query_shape_invalid")
        key, project, session, through, text = (
            query.get("query_key"),
            query.get("project_key"),
            query.get("session_key"),
            query.get("visible_through_event"),
            query.get("text"),
        )
        if (
            not isinstance(key, str)
            or not _LABEL.fullmatch(key)
            or key in seen_queries
            or not isinstance(project, str)
            or not _LABEL.fullmatch(project)
            or not isinstance(session, str)
            or not _LABEL.fullmatch(session)
            or not isinstance(through, str)
            or through not in event_positions
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise PanelProtocolError("query_shape_invalid")
        seen_queries.add(key)
        queries.append((ordinal, query))

    if len(facts) != 9 or len(events) != 10 or len(queries) != 8:
        raise PanelProtocolError("panel_count_mismatch")
    return facts, events, queries


def _event_mutation(event: Mapping[str, Any]) -> _Mutation:
    operation = event["operation"]
    keys = tuple(event["fact_keys"])
    if operation in {"confirm", "add"} and keys:
        return _Mutation(operation, add_keys=keys)
    if operation in {"supersede", "clarify"} and len(keys) == 2:
        return _Mutation(operation, update_pair=(keys[0], keys[1]))
    if operation == "delete_source_and_derived" and keys:
        return _Mutation(operation, delete_keys=keys)
    if operation == "propose_unconfirmed":
        return _Mutation(operation)
    raise PanelProtocolError("event_operation_invalid")


class Memory53Runtime(ABC):
    """A single component arm with host-owned confirmation state."""

    arm: str

    def __init__(self, arm: str) -> None:
        if arm not in PARTICIPANTS:
            raise PanelProtocolError("participant_invalid")
        self.arm = arm
        self.active: dict[str, dict[str, str]] = {}
        self.known_facts: dict[str, dict[str, str]] = {}
        self.order: dict[str, int] = {}
        self.next_order = 0
        self.counters: dict[str, int] = defaultdict(int)
        self.failed_code: str | None = None
        self.startup_ms: float | None = None
        self.model_load_ms: float | None = None
        self.warmup_ms: float | None = None

    def apply_event(self, event: Mapping[str, Any], facts: Mapping[str, dict[str, str]]) -> None:
        """Apply one host-confirmed event to this arm's active state."""
        mutation = _event_mutation(event)
        self.counters["event_calls"] += 1
        self.counters[f"event_{mutation.operation}"] += 1
        if mutation.operation == "propose_unconfirmed":
            self.counters["unconfirmed_not_inserted"] += 1
            return

        for fact_key in mutation.add_keys:
            if fact_key in self.active:
                raise PanelProtocolError("duplicate_active_fact")
            self._insert(facts[fact_key])
            self.active[fact_key] = facts[fact_key]
            self.order[fact_key] = self.next_order
            self.next_order += 1

        if mutation.update_pair is not None:
            old_key, new_key = mutation.update_pair
            if old_key not in self.active or new_key in self.active:
                raise PanelProtocolError("update_state_invalid")
            self._update(self.active[old_key], facts[new_key])
            del self.active[old_key]
            self.order.pop(old_key, None)
            self.active[new_key] = facts[new_key]
            self.order[new_key] = self.next_order
            self.next_order += 1

        for fact_key in mutation.delete_keys:
            old_fact = self.active.get(fact_key)
            if old_fact is None:
                raise PanelProtocolError("delete_state_invalid")
            self._delete(old_fact)
            del self.active[fact_key]
            self.order.pop(fact_key, None)

    def retrieve(self, query: Mapping[str, str]) -> Retrieval:
        """Retrieve and audit one visible query through the common host cap."""
        started_wall = time.perf_counter_ns()
        started_cpu = time.process_time_ns()
        retrieval = self._retrieve(query)
        wall_ms = round((time.perf_counter_ns() - started_wall) / 1_000_000, 3)
        cpu_ms = round((time.process_time_ns() - started_cpu) / 1_000_000, 3)
        native = tuple(dict.fromkeys(retrieval.native_candidate_keys))
        if any(key not in self.known_facts for key in native):
            raise PanelProtocolError("native_fact_identity_unknown")
        limited = native[:TOP_K]
        project = query["project_key"]
        native_wrong_project = sum(
            self.known_facts[key]["project_key"] != project for key in native
        )
        native_inactive = sum(key not in self.active for key in native)
        host_project_removed = sum(
            self.known_facts[key]["project_key"] != project for key in limited
        )
        host_inactive_removed = sum(key not in self.active for key in limited)
        scoped = tuple(
            key
            for key in limited
            if key in self.active and self.active[key]["project_key"] == project
        )
        audit = {
            **retrieval.audit,
            "query_wall_ms": wall_ms,
            "query_cpu_ms": cpu_ms,
            "native_candidate_count": len(native),
            "native_wrong_project_count": native_wrong_project,
            "native_inactive_count": native_inactive,
            "host_candidate_cap_removed": max(0, len(native) - len(limited)),
            "host_project_removed_count": host_project_removed,
            "host_inactive_removed_count": host_inactive_removed,
            "final_candidate_count": len(scoped),
        }
        self.counters["query_calls"] += 1
        self.counters["candidate_cap_removed"] += audit["host_candidate_cap_removed"]
        return Retrieval(native, scoped, audit)

    @abstractmethod
    def _insert(self, fact: Mapping[str, str]) -> None: ...

    @abstractmethod
    def _update(self, old_fact: Mapping[str, str], new_fact: Mapping[str, str]) -> None: ...

    @abstractmethod
    def _delete(self, fact: Mapping[str, str]) -> None: ...

    @abstractmethod
    def _retrieve(self, query: Mapping[str, str]) -> Retrieval: ...

    def set_known_facts(self, facts: Mapping[str, dict[str, str]]) -> None:
        """Provide the blind fact identity ledger used to validate native rows."""
        self.known_facts = dict(facts)

    def close(self) -> None:  # noqa: B027 -- no-op hook for arms without closable stores
        """Release transient local backend resources when the component supports it."""


class FolioExistingRuntime(Memory53Runtime):
    """Host bridge into Folio's existing deterministic ``plan_memory`` path."""

    def __init__(
        self,
        plan_memory: Callable[..., Any],
        past_turn_factory: Callable[..., Any],
    ) -> None:
        super().__init__("folio_existing")
        self._plan_memory = plan_memory
        self._past_turn_factory = past_turn_factory

    def _insert(self, fact: Mapping[str, str]) -> None:
        del fact

    def _update(self, old_fact: Mapping[str, str], new_fact: Mapping[str, str]) -> None:
        del old_fact, new_fact

    def _delete(self, fact: Mapping[str, str]) -> None:
        del fact

    def _retrieve(self, query: Mapping[str, str]) -> Retrieval:
        project = query["project_key"]
        same_project = [
            (key, fact) for key, fact in self.active.items() if fact["project_key"] == project
        ]
        self.counters["project_prefiltered_facts"] += len(self.active) - len(same_project)
        turns = [
            self._past_turn_factory(key, fact["text"], fact["text"])
            for key, fact in sorted(same_project, key=lambda row: self.order[row[0]], reverse=True)
        ]
        plan = self._plan_memory(query["text"], turns, {"enabled": True, "brief": ""})
        selected: list[str] = []
        for group in (plan.recalled, plan.recent):
            selected.extend(turn.message_id for turn in group)
        return Retrieval(
            tuple(dict.fromkeys(selected)),
            (),
            {
                "native_api_calls": 1,
                "native_search_calls_by_channel": {"plan_memory": 1},
                "requested_limit_by_channel": {"plan_memory": None},
                "actual_returned_count_by_channel": {"plan_memory": len(selected)},
                "native_candidate_pool_count": len(turns),
                "native_recent_count": len(plan.recent),
                "native_recalled_count": len(plan.recalled),
                "host_project_prefiltered_facts": len(self.active) - len(same_project),
            },
        )


class Mem0NativeRuntime(Memory53Runtime):
    """Mem0 OSS with its native local Qdrant store and search fusion."""

    def __init__(self, memory: Any, embedding_bridge: Any) -> None:
        super().__init__("mem0_native")
        self.memory = memory
        self.embedding_bridge = embedding_bridge
        self.native_ids: dict[str, str] = {}
        self.logical_by_native_id: dict[str, str] = {}
        self.search_channels: dict[str, list[dict[str, Any]]] = {
            "semantic": [],
            "keyword": [],
        }
        self._instrument_vector_store()

    def _instrument_vector_store(self) -> None:
        store = self.memory.vector_store
        for channel, method_name in (("semantic", "search"), ("keyword", "keyword_search")):
            original = getattr(store, method_name)

            def instrumented(
                *args: Any,
                _channel: str = channel,
                _method: Any = original,
                **kwargs: Any,
            ) -> Any:
                requested = kwargs.get("top_k")
                result = _method(*args, **kwargs)
                count = len(result) if result is not None else 0
                if result is None and _channel == "keyword":
                    has_bm25_slot = getattr(store, "_has_bm25_slot", None)
                    bm25_encoder = getattr(store, "_bm25_encoder", None)
                    if bm25_encoder is False:
                        route_status = "disabled_fastembed_missing"
                    elif has_bm25_slot is False:
                        route_status = "disabled_no_bm25_slot"
                    else:
                        route_status = "native_returned_none"
                elif result is None:
                    route_status = "native_returned_none"
                else:
                    route_status = "available"
                native_ids = []
                if result is not None:
                    for row in result:
                        native_id = getattr(row, "id", None)
                        if native_id is None and isinstance(row, dict):
                            native_id = row.get("id")
                        if native_id is not None:
                            native_ids.append(str(native_id))
                self.search_channels[_channel].append(
                    {
                        "requested_limit": requested if type(requested) is int else -1,
                        "actual_returned_count": count,
                        "route_status": route_status,
                        "native_ids": native_ids,
                    }
                )
                return result

            setattr(store, method_name, instrumented)

    def _insert(self, fact: Mapping[str, str]) -> None:
        self.embedding_bridge.set_mode("passage")
        result = self.memory.add(
            fact["text"],
            user_id=fact["project_key"],
            metadata={"fact_key": fact["fact_key"], "session_key": fact["session_key"]},
            infer=False,
        )
        rows = result.get("results") if isinstance(result, dict) else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0].get("id"), str):
            raise PanelProtocolError("mem0_add_result_invalid")
        native_id = rows[0]["id"]
        self.native_ids[fact["fact_key"]] = native_id
        self.logical_by_native_id[native_id] = fact["fact_key"]
        self.counters["native_add_calls"] += 1

    def _update(self, old_fact: Mapping[str, str], new_fact: Mapping[str, str]) -> None:
        native_id = self.native_ids.get(old_fact["fact_key"])
        if native_id is None:
            raise PanelProtocolError("mem0_update_id_missing")
        self.embedding_bridge.set_mode("passage")
        self.memory.update(
            native_id,
            text=new_fact["text"],
            metadata={"fact_key": new_fact["fact_key"], "session_key": new_fact["session_key"]},
        )
        del self.native_ids[old_fact["fact_key"]]
        self.native_ids[new_fact["fact_key"]] = native_id
        self.logical_by_native_id[native_id] = new_fact["fact_key"]
        self.counters["native_update_calls"] += 1

    def _delete(self, fact: Mapping[str, str]) -> None:
        native_id = self.native_ids.get(fact["fact_key"])
        if native_id is None:
            raise PanelProtocolError("mem0_delete_id_missing")
        self.memory.delete(native_id)
        del self.native_ids[fact["fact_key"]]
        self.counters["native_delete_calls"] += 1

    def _retrieve(self, query: Mapping[str, str]) -> Retrieval:
        self.embedding_bridge.set_mode("query")
        channel_start = {key: len(value) for key, value in self.search_channels.items()}
        result = self.memory.search(
            query["text"],
            filters={"user_id": query["project_key"]},
            top_k=TOP_K,
            threshold=0.0,
            rerank=False,
        )
        rows = result.get("results") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            raise PanelProtocolError("mem0_search_result_invalid")
        ids: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                raise PanelProtocolError("mem0_search_row_invalid")
            metadata = row.get("metadata")
            fact_key = metadata.get("fact_key") if isinstance(metadata, dict) else None
            native_id = row.get("id")
            if not isinstance(fact_key, str) and isinstance(native_id, str):
                fact_key = self.logical_by_native_id.get(native_id)
            actual_text = row.get("memory")
            fact_key = self._resolve_result_fact_key(fact_key, native_id, actual_text)
            if self.known_facts[fact_key]["project_key"] != query["project_key"]:
                self.counters["native_wrong_project_candidate"] += 1
            if fact_key not in self.active:
                self.counters["native_inactive_candidate"] += 1
            ids.append(fact_key)
        channel_records = {
            name: self.search_channels[name][start:] for name, start in channel_start.items()
        }
        unique_native_ids = {
            native_id
            for entries in channel_records.values()
            for entry in entries
            for native_id in entry["native_ids"]
        }
        return Retrieval(
            tuple(ids),
            (),
            {
                "native_api_calls": 1,
                "native_search_calls_by_channel": {
                    name: len(entries) for name, entries in channel_records.items()
                },
                "requested_limit_by_channel": {
                    name: [entry["requested_limit"] for entry in entries]
                    for name, entries in channel_records.items()
                },
                "actual_returned_count_by_channel": {
                    name: [entry["actual_returned_count"] for entry in entries]
                    for name, entries in channel_records.items()
                },
                "route_status_by_channel": {
                    name: [entry["route_status"] for entry in entries]
                    for name, entries in channel_records.items()
                },
                "unique_native_candidate_count": len(unique_native_ids),
                "native_candidate_pool_count": len(unique_native_ids),
                "internal_budget_status": (
                    "unresolved_keyword_disabled"
                    if any(
                        entry["route_status"].startswith("disabled_")
                        for entries in channel_records.values()
                        for entry in entries
                    )
                    else "unresolved"
                ),
            },
        )

    def _resolve_result_fact_key(self, declared_key: Any, native_id: Any, actual_text: Any) -> str:
        if not isinstance(actual_text, str):
            raise PanelProtocolError("mem0_result_text_missing")
        exact_keys = [key for key, fact in self.known_facts.items() if fact["text"] == actual_text]
        mapped = self.logical_by_native_id.get(native_id) if isinstance(native_id, str) else None
        if (
            isinstance(declared_key, str)
            and declared_key in self.known_facts
            and self.known_facts[declared_key]["text"] == actual_text
        ):
            return declared_key
        if (
            isinstance(mapped, str)
            and mapped in self.known_facts
            and self.known_facts[mapped]["text"] == actual_text
        ):
            return mapped
        if len(exact_keys) == 1:
            return exact_keys[0]
        if len(exact_keys) > 1:
            raise PanelProtocolError("mem0_result_fact_ambiguous")
        raise PanelProtocolError("mem0_result_content_mismatch")

    def close(self) -> None:
        """Close the local Mem0 vector store when the adapter exposes close."""
        close = getattr(self.memory.vector_store, "close", None)
        if callable(close):
            close()


class LangMemNativeRuntime(Memory53Runtime):
    """LangMem management/search tools backed by a local indexed InMemoryStore."""

    def __init__(
        self,
        store: Any,
        manage_tool: Any,
        search_tool: Any,
        embedding_bridge: Any | None = None,
    ) -> None:
        super().__init__("langmem_native")
        self.store = store
        self.manage_tool = manage_tool
        self.search_tool = search_tool
        self.embedding_bridge = embedding_bridge
        self.native_ids: dict[str, str] = {}
        self.fact_by_native_id: dict[str, str] = {}

    @staticmethod
    def _tool_result_id(value: Any) -> str:
        if hasattr(value, "content"):
            value = value.content
        if not isinstance(value, str):
            raise PanelProtocolError("langmem_manage_result_invalid")
        key = value.rsplit(" ", 1)[-1]
        if not _LABEL.fullmatch(key):
            raise PanelProtocolError("langmem_manage_result_invalid")
        return key

    def _manage(self, action: str, fact: Mapping[str, str], *, native_id: str | None = None) -> str:
        content = {
            "content": fact["text"],
            "fact_key": fact["fact_key"],
            "session_key": fact["session_key"],
        }
        request: dict[str, Any] = {"action": action, "content": content}
        if native_id is not None:
            request["id"] = native_id
        return self._tool_result_id(self.manage_tool.invoke(request))

    def _insert(self, fact: Mapping[str, str]) -> None:
        native_id = self._manage("create", fact)
        self.native_ids[fact["fact_key"]] = native_id
        self.fact_by_native_id[native_id] = fact["fact_key"]
        self.counters["native_add_calls"] += 1

    def _update(self, old_fact: Mapping[str, str], new_fact: Mapping[str, str]) -> None:
        native_id = self.native_ids.get(old_fact["fact_key"])
        if native_id is None:
            raise PanelProtocolError("langmem_update_id_missing")
        result_id = self._manage("update", new_fact, native_id=native_id)
        if result_id != native_id:
            raise PanelProtocolError("langmem_update_identity_changed")
        del self.native_ids[old_fact["fact_key"]]
        self.native_ids[new_fact["fact_key"]] = native_id
        self.fact_by_native_id[native_id] = new_fact["fact_key"]
        self.counters["native_update_calls"] += 1

    def _delete(self, fact: Mapping[str, str]) -> None:
        native_id = self.native_ids.get(fact["fact_key"])
        if native_id is None:
            raise PanelProtocolError("langmem_delete_id_missing")
        self._manage("delete", fact, native_id=native_id)
        del self.native_ids[fact["fact_key"]]
        self.counters["native_delete_calls"] += 1

    @staticmethod
    def _tool_artifact(value: Any) -> Any:
        if hasattr(value, "artifact"):
            return value.artifact
        if isinstance(value, tuple) and len(value) == 2:
            return value[1]
        return None

    def _retrieve(self, query: Mapping[str, str]) -> Retrieval:
        value = self.search_tool.invoke({"query": query["text"], "limit": TOP_K})
        items = self._tool_artifact(value)
        if items is None:
            content = value.content if hasattr(value, "content") else value
            if not isinstance(content, str):
                raise PanelProtocolError("langmem_search_result_invalid")
            try:
                items = json.loads(content)
            except json.JSONDecodeError:
                raise PanelProtocolError("langmem_search_result_invalid") from None
        if not isinstance(items, list):
            raise PanelProtocolError("langmem_search_result_invalid")
        candidate_keys: list[str] = []
        for item in items:
            if isinstance(item, dict):
                key = item.get("key")
                value_dict = item.get("value")
                namespace = item.get("namespace")
            else:
                key = getattr(item, "key", None)
                value_dict = getattr(item, "value", None)
                namespace = getattr(item, "namespace", None)
            content_value = value_dict.get("content") if isinstance(value_dict, dict) else None
            if content_value is not None and hasattr(content_value, "model_dump"):
                content_value = content_value.model_dump()
            fact_key = content_value.get("fact_key") if isinstance(content_value, dict) else None
            if not isinstance(fact_key, str) and isinstance(key, str):
                fact_key = self.fact_by_native_id.get(key)
            actual_text = content_value.get("content") if isinstance(content_value, dict) else None
            fact_key = self._resolve_result_fact_key(fact_key, key, actual_text)
            if isinstance(namespace, (tuple, list)) and len(namespace) >= 2:
                if tuple(namespace) != ("memory53", query["project_key"]):
                    self.counters["native_namespace_mismatch"] += 1
                expected_project = namespace[1]
                if (
                    isinstance(expected_project, str)
                    and self.known_facts[fact_key]["project_key"] != expected_project
                ):
                    self.counters["native_wrong_project_candidate"] += 1
            if fact_key not in self.active:
                self.counters["native_inactive_candidate"] += 1
            candidate_keys.append(fact_key)
        namespace = ("memory53", query["project_key"])
        store_data = getattr(self.store, "_data", None)
        if not isinstance(store_data, Mapping):
            raise PanelProtocolError("langmem_namespace_audit_unavailable")
        namespace_size = len(store_data.get(namespace, {}))
        return Retrieval(
            tuple(candidate_keys),
            (),
            {
                "native_api_calls": 1,
                "native_search_calls_by_channel": {"in_memory_store": 1},
                "requested_limit_by_channel": {"in_memory_store": TOP_K},
                "actual_returned_count_by_channel": {"in_memory_store": len(items)},
                "native_candidate_pool_count": namespace_size,
                "native_namespace_key_count": namespace_size,
                "internal_budget_status": "scan_all_matching_namespace",
            },
        )

    def _resolve_result_fact_key(self, declared_key: Any, native_id: Any, actual_text: Any) -> str:
        if not isinstance(actual_text, str):
            raise PanelProtocolError("langmem_result_text_missing")
        exact_keys = [key for key, fact in self.known_facts.items() if fact["text"] == actual_text]
        mapped = self.fact_by_native_id.get(native_id) if isinstance(native_id, str) else None
        if (
            isinstance(declared_key, str)
            and declared_key in self.known_facts
            and self.known_facts[declared_key]["text"] == actual_text
        ):
            return declared_key
        if (
            isinstance(mapped, str)
            and mapped in self.known_facts
            and self.known_facts[mapped]["text"] == actual_text
        ):
            return mapped
        if len(exact_keys) == 1:
            return exact_keys[0]
        if len(exact_keys) > 1:
            raise PanelProtocolError("langmem_result_fact_ambiguous")
        raise PanelProtocolError("langmem_result_content_mismatch")


def run_panel(panel: Mapping[str, Any], runtimes: Mapping[str, Memory53Runtime]) -> dict[str, Any]:
    """Replay a blind panel and return candidate keys and operational counters."""
    facts, events, queries = _validate_panel(panel)
    if set(runtimes) != set(PARTICIPANTS):
        raise PanelProtocolError("participant_set_invalid")
    for runtime in runtimes.values():
        runtime.set_known_facts(facts)
    query_by_event: dict[int, list[tuple[int, dict[str, str]]]] = defaultdict(list)
    event_positions = {event["event_key"]: index for index, event in enumerate(events)}
    for ordinal, query in queries:
        query_by_event[event_positions[query["visible_through_event"]]].append((ordinal, query))

    arm_queries: dict[str, list[dict[str, Any]]] = {name: [] for name in PARTICIPANTS}
    arm_status: dict[str, str] = dict.fromkeys(PARTICIPANTS, "executed")
    arm_errors: dict[str, str | None] = dict.fromkeys(PARTICIPANTS)
    arm_wall_ms: dict[str, float] = dict.fromkeys(PARTICIPANTS, 0.0)
    arm_cpu_ms: dict[str, float] = dict.fromkeys(PARTICIPANTS, 0.0)
    event_wall_ms: dict[str, float] = dict.fromkeys(PARTICIPANTS, 0.0)
    event_cpu_ms: dict[str, float] = dict.fromkeys(PARTICIPANTS, 0.0)
    query_wall_ms: dict[str, float] = dict.fromkeys(PARTICIPANTS, 0.0)
    query_cpu_ms: dict[str, float] = dict.fromkeys(PARTICIPANTS, 0.0)
    for event_index, event in enumerate(events):
        for arm_offset in range(len(PARTICIPANTS)):
            arm = PARTICIPANTS[(event_index + arm_offset) % len(PARTICIPANTS)]
            runtime = runtimes[arm]
            if arm_status[arm] != "executed":
                continue
            started_wall = time.perf_counter_ns()
            started_cpu = time.process_time_ns()
            try:
                runtime.apply_event(event, facts)
            except Exception as error:  # noqa: BLE001 -- only a stable code is retained
                arm_status[arm] = "failed"
                arm_errors[arm] = (
                    error.code if isinstance(error, PanelProtocolError) else "native_event_failed"
                )
                runtime.failed_code = arm_errors[arm]
            finally:
                measured_wall = (time.perf_counter_ns() - started_wall) / 1_000_000
                measured_cpu = (time.process_time_ns() - started_cpu) / 1_000_000
                event_wall_ms[arm] += measured_wall
                event_cpu_ms[arm] += measured_cpu
                arm_wall_ms[arm] += measured_wall
                arm_cpu_ms[arm] += measured_cpu

        for query_ordinal, query in query_by_event.get(event_index, []):
            for arm_offset in range(len(PARTICIPANTS)):
                arm = PARTICIPANTS[(query_ordinal + arm_offset) % len(PARTICIPANTS)]
                runtime = runtimes[arm]
                if arm_status[arm] != "executed":
                    continue
                started_wall = time.perf_counter_ns()
                started_cpu = time.process_time_ns()
                try:
                    result = runtime.retrieve(query)
                except Exception as error:  # noqa: BLE001 -- do not expose native exception text
                    arm_status[arm] = "failed"
                    arm_errors[arm] = (
                        error.code
                        if isinstance(error, PanelProtocolError)
                        else "native_search_failed"
                    )
                    runtime.failed_code = arm_errors[arm]
                    continue
                finally:
                    wall_ms = (time.perf_counter_ns() - started_wall) / 1_000_000
                    cpu_ms = (time.process_time_ns() - started_cpu) / 1_000_000
                    query_wall_ms[arm] += wall_ms
                    query_cpu_ms[arm] += cpu_ms
                    arm_wall_ms[arm] += wall_ms
                    arm_cpu_ms[arm] += cpu_ms
                if wall_ms > 60_000 or cpu_ms > 5_000:
                    arm_status[arm] = "failed"
                    arm_errors[arm] = "budget_exceeded"
                arm_queries[arm].append(
                    {
                        "query_key": query["query_key"],
                        "native_candidate_keys": list(result.native_candidate_keys),
                        "final_candidate_keys": list(result.final_candidate_keys),
                        "audit": {
                            **result.audit,
                            "arm_wall_ms": round(wall_ms, 3),
                            "arm_cpu_ms": round(cpu_ms, 3),
                        },
                    }
                )

    for arm in PARTICIPANTS:
        if arm_wall_ms[arm] > 480_000 or arm_cpu_ms[arm] > 40_000:
            arm_status[arm] = "failed"
            arm_errors[arm] = "arm_budget_exceeded"
            runtimes[arm].failed_code = "arm_budget_exceeded"

    sdk_runtime = runtimes.get("mem0_native")
    results: dict[str, Any] = {
        "panel_key": panel.get("panel_key"),
        "status": "executed"
        if all(status == "executed" for status in arm_status.values())
        else "unresolved",
        "gold_used": False,
        "shared_timing": {
            "e5_model_load_ms": sdk_runtime.model_load_ms if sdk_runtime else None,
            "e5_warmup_ms": sdk_runtime.warmup_ms if sdk_runtime else None,
        },
        "arms": [],
    }
    for arm in PARTICIPANTS:
        runtime = runtimes[arm]
        results["arms"].append(
            {
                "arm": arm,
                "status": arm_status[arm],
                "failure_code": arm_errors[arm],
                "queries": arm_queries[arm],
                "counters": dict(sorted(runtime.counters.items())),
                "timing": {
                    "startup_ms": runtime.startup_ms,
                    "event_replay_wall_ms": round(event_wall_ms[arm], 3),
                    "event_replay_cpu_ms": round(event_cpu_ms[arm], 3),
                    "retrieval_wall_ms_sum": round(query_wall_ms[arm], 3),
                    "retrieval_cpu_ms_sum": round(query_cpu_ms[arm], 3),
                    "arm_processing_wall_ms": round(arm_wall_ms[arm], 3),
                    "arm_processing_cpu_ms": round(arm_cpu_ms[arm], 3),
                },
                "embedding_prefix_mismatches": getattr(
                    getattr(runtime, "embedding_bridge", None), "prefix_mismatches", None
                ),
                "embedding_calls_by_prefix": getattr(
                    getattr(runtime, "embedding_bridge", None), "calls", None
                ),
                "usage": {
                    "retrieval_calls": len(arm_queries[arm]),
                    "provider_calls": 0,
                    "model_calls": 0,
                    "automatic_retries": 0,
                    "cost_usd": None,
                    "cached_tokens": None,
                },
            }
        )
    return results


def build_folio_runtime() -> FolioExistingRuntime:
    """Import only the current Folio memory path, after isolated env setup."""
    started = time.perf_counter_ns()
    backend_src = REPO_ROOT / "backend" / "src"
    backend_packages = REPO_ROOT / "backend" / ".venv" / "lib" / "python3.13" / "site-packages"
    if backend_packages.is_dir() and str(backend_packages) not in sys.path:
        sys.path.append(str(backend_packages))
    if str(backend_src) not in sys.path:
        sys.path.insert(0, str(backend_src))
    from quill_agent.agent.memory import PastTurn, plan_memory

    runtime = FolioExistingRuntime(plan_memory, PastTurn)
    runtime.startup_ms = round((time.perf_counter_ns() - started) / 1_000_000, 3)
    return runtime


def build_local_e5(model_dir: Path) -> Any:
    """Load the already-installed, protocol-pinned local E5 CPU encoder."""
    model_path = model_dir / "model_quantized.onnx"
    tokenizer_path = model_dir / "tokenizer.json"
    identity = load_registration()[0]["shared_embedding"]
    for path, expected in (
        (model_path, identity["model_sha256"]),
        (tokenizer_path, identity["tokenizer_sha256"]),
    ):
        if not path.is_file() or _sha256(path.read_bytes()) != expected:
            raise PanelProtocolError("e5_asset_identity_mismatch")
    if str(EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(EVAL_DIR))
    from rag_encode import Encoder

    return Encoder(model_dir)


def build_sdk_runtimes(
    panel: Mapping[str, Any], work_dir: Path, model_dir: Path
) -> dict[str, Memory53Runtime]:
    """Build the two real SDK arms with the pinned local E5 bridge."""
    from langchain_core.embeddings import Embeddings
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import BaseMessage
    from pydantic import BaseModel

    load_started = time.perf_counter_ns()
    encoder = build_local_e5(model_dir)
    model_load_ms = round((time.perf_counter_ns() - load_started) / 1_000_000, 3)
    warmup_started = time.perf_counter_ns()
    encoder.encode(["memory53 local adapter warmup"], "query: ")
    warmup_ms = round((time.perf_counter_ns() - warmup_started) / 1_000_000, 3)

    class _E5Embeddings(Embeddings):
        def __init__(self, policy: E5PrefixPolicy) -> None:
            self.policy = policy

        @property
        def mode(self) -> str:
            return self.policy.mode

        @property
        def calls(self) -> dict[str, int]:
            return self.policy.calls

        @property
        def prefix_mismatches(self) -> int:
            return self.policy.prefix_mismatches

        def set_mode(self, mode: str) -> None:
            self.policy.set_mode(mode)

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return self.policy.embed_documents(texts)

        def embed_query(self, text: str) -> list[float]:
            return self.policy.embed_query(text)

    class _NoCallChatModel(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "memory53-no-call-guard"

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: Any,
        ) -> Any:
            del messages, stop, run_manager, kwargs
            raise PanelProtocolError("llm_call_forbidden")

    from langgraph.store.memory import InMemoryStore
    from langmem import create_manage_memory_tool, create_search_memory_tool
    from mem0 import Memory
    from mem0.configs.base import MemoryConfig
    from mem0.embeddings.configs import EmbedderConfig
    from mem0.llms.configs import LlmConfig
    from mem0.vector_stores.configs import VectorStoreConfig

    root = work_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    mem0_started = time.perf_counter_ns()
    mem0_path = root / "mem0-qdrant"
    mem0_path.mkdir(parents=True, exist_ok=True)
    mem0_policy = E5PrefixPolicy(encoder, mode="passage")
    mem0_embedder = _E5Embeddings(mem0_policy)
    mem0_config = MemoryConfig(
        vector_store=VectorStoreConfig(
            provider="qdrant",
            config={
                "collection_name": "memory53_local",
                "embedding_model_dims": 384,
                "path": str(mem0_path),
                "on_disk": False,
            },
        ),
        embedder=EmbedderConfig(provider="langchain", config={"model": mem0_embedder}),
        llm=LlmConfig(provider="langchain", config={"model": _NoCallChatModel()}),
        history_db_path=str(root / "mem0-history.db"),
    )
    mem0 = Memory(mem0_config)
    mem0_startup_ms = round((time.perf_counter_ns() - mem0_started) / 1_000_000, 3)

    langmem_policy = E5PrefixPolicy(encoder, mode="langmem")
    langmem_embedder = _E5Embeddings(langmem_policy)
    langmem_started = time.perf_counter_ns()
    store = InMemoryStore(
        index={"dims": 384, "embed": langmem_embedder, "fields": ["content.content"]}
    )

    class _MemoryEntry(BaseModel):
        content: str
        fact_key: str
        session_key: str

    manage_tools: dict[str, Any] = {}
    search_tools: dict[str, Any] = {}
    project_keys = {
        fact["project_key"] for fact in panel.get("facts", []) if isinstance(fact, dict)
    } | {query["project_key"] for query in panel.get("queries", []) if isinstance(query, dict)}
    if not project_keys or not all(isinstance(key, str) for key in project_keys):
        raise PanelProtocolError("project_namespace_invalid")
    for project_key in sorted(project_keys):
        namespace = ("memory53", project_key)
        manage_tools[project_key] = create_manage_memory_tool(
            namespace=namespace,
            schema=_MemoryEntry,
            instructions="Apply only the host-confirmed memory event.",
            store=store,
        )
        search_tools[project_key] = create_search_memory_tool(
            namespace=namespace,
            instructions="Return relevant confirmed memory records.",
            store=store,
            response_format="content_and_artifact",
        )

    class _ScopedLangMemRuntime(LangMemNativeRuntime):
        def __init__(self) -> None:
            super().__init__(store, manage_tools, search_tools, langmem_embedder)

        def _insert(self, fact: Mapping[str, str]) -> None:
            self.manage_tool = manage_tools[fact["project_key"]]
            super()._insert(fact)

        def _update(self, old_fact: Mapping[str, str], new_fact: Mapping[str, str]) -> None:
            self.manage_tool = manage_tools[old_fact["project_key"]]
            super()._update(old_fact, new_fact)

        def _delete(self, fact: Mapping[str, str]) -> None:
            self.manage_tool = manage_tools[fact["project_key"]]
            super()._delete(fact)

        def _retrieve(self, query: Mapping[str, str]) -> Retrieval:
            self.search_tool = search_tools[query["project_key"]]
            return super()._retrieve(query)

    mem0_runtime = Mem0NativeRuntime(mem0, mem0_embedder)
    langmem_runtime = _ScopedLangMemRuntime()
    mem0_runtime.startup_ms = mem0_startup_ms
    mem0_runtime.model_load_ms = model_load_ms
    mem0_runtime.warmup_ms = warmup_ms
    langmem_runtime.startup_ms = round((time.perf_counter_ns() - langmem_started) / 1_000_000, 3)
    langmem_runtime.model_load_ms = model_load_ms
    langmem_runtime.warmup_ms = warmup_ms
    return {"mem0_native": mem0_runtime, "langmem_native": langmem_runtime}


def run_toy_smoke(work_dir: Path, model_dir: Path) -> dict[str, Any]:
    """Exercise real local components on invented facts outside the panel."""
    facts = {
        "smoke_old": {
            "fact_key": "smoke_old",
            "project_key": "smoke_project_a",
            "session_key": "smoke_session_1",
            "text": "The invented blue rover budget is 17 tokens.",
        },
        "smoke_foreign": {
            "fact_key": "smoke_foreign",
            "project_key": "smoke_project_b",
            "session_key": "smoke_session_2",
            "text": "The invented amber orchard budget is 91 tokens.",
        },
        "smoke_new": {
            "fact_key": "smoke_new",
            "project_key": "smoke_project_a",
            "session_key": "smoke_session_3",
            "text": "The invented blue rover budget is 23 tokens.",
        },
    }
    query_stub = {
        "query_key": "smoke_query",
        "project_key": "smoke_project_a",
        "session_key": "smoke_session_3",
        "visible_through_event": "smoke_event_1",
        "text": facts["smoke_old"]["text"],
    }
    toy_panel = {
        "panel_key": "memory53-nonpanel-smoke",
        "facts": list(facts.values()),
        "events": [],
        "queries": [query_stub],
    }
    runtimes: dict[str, Memory53Runtime] = {}
    try:
        runtimes["folio_existing"] = build_folio_runtime()
        runtimes.update(build_sdk_runtimes(toy_panel, work_dir, model_dir))
        results: list[dict[str, Any]] = []
        for runtime in runtimes.values():
            embedding_bridge = getattr(runtime, "embedding_bridge", None)
            runtime.set_known_facts(facts)
            runtime.apply_event(
                {"event_key": "smoke_event_1", "operation": "confirm", "fact_keys": ["smoke_old"]},
                facts,
            )
            runtime.apply_event(
                {
                    "event_key": "smoke_event_2",
                    "operation": "confirm",
                    "fact_keys": ["smoke_foreign"],
                },
                facts,
            )
            foreign_query = {**query_stub, "text": facts["smoke_foreign"]["text"]}
            foreign_result = runtime.retrieve(foreign_query)
            old_result = runtime.retrieve(query_stub)
            runtime.apply_event(
                {
                    "event_key": "smoke_event_3",
                    "operation": "supersede",
                    "fact_keys": ["smoke_old", "smoke_new"],
                },
                facts,
            )
            new_query = {**query_stub, "text": facts["smoke_new"]["text"]}
            updated_result = runtime.retrieve(new_query)
            runtime.apply_event(
                {
                    "event_key": "smoke_event_4",
                    "operation": "delete_source_and_derived",
                    "fact_keys": ["smoke_new"],
                },
                facts,
            )
            deleted_result = runtime.retrieve(new_query)
            checks = {
                "wrong_project_excluded": "smoke_foreign"
                not in foreign_result.native_candidate_keys,
                "initial_confirmed_fact_retrieved": "smoke_old" in old_result.native_candidate_keys,
                "updated_fact_retrieved": "smoke_new" in updated_result.native_candidate_keys,
                "superseded_fact_absent": "smoke_old" not in updated_result.native_candidate_keys,
                "deleted_fact_absent": "smoke_new" not in deleted_result.native_candidate_keys,
                "prefix_mismatches": getattr(
                    getattr(runtime, "embedding_bridge", None), "prefix_mismatches", 0
                ),
                "embedding_calls_by_prefix": getattr(
                    getattr(runtime, "embedding_bridge", None), "calls", {}
                ),
                "both_e5_prefix_roles_used": (
                    None
                    if runtime.arm == "folio_existing"
                    else (
                        embedding_bridge is not None
                        and embedding_bridge.calls.get("passage: ", 0) > 0
                        and embedding_bridge.calls.get("query: ", 0) > 0
                    )
                ),
                "native_wrong_project_candidates": runtime.counters.get(
                    "native_wrong_project_candidate", 0
                ),
                "native_namespace_mismatches": runtime.counters.get("native_namespace_mismatch", 0),
                "native_channel_status_by_channel": (
                    old_result.audit.get("route_status_by_channel", {})
                    if runtime.arm == "mem0_native"
                    else {}
                ),
                "native_candidate_pool_count": old_result.audit.get(
                    "native_candidate_pool_count", 0
                ),
            }
            results.append({"arm": runtime.arm, "checks": checks})
        if any(
            not all(
                value is True for key, value in row["checks"].items() if isinstance(value, bool)
            )
            or row["checks"]["prefix_mismatches"] != 0
            or row["checks"]["native_wrong_project_candidates"] != 0
            or row["checks"]["native_namespace_mismatches"] != 0
            for row in results
        ):
            raise PanelProtocolError("toy_smoke_assertion_failed")
        return {"status": "passed", "panel_scored": False, "arms": results}
    finally:
        for runtime in runtimes.values():
            runtime.close()


def component_fingerprints() -> dict[str, str]:
    """Hash the adapter and actual component source files without storing paths."""
    import importlib.metadata
    import importlib.util

    adapter_sha = _sha256(Path(__file__).read_bytes())
    specifications: dict[str, tuple[str, ...]] = {
        "folio_existing": ("backend/src/quill_agent/agent/memory.py",),
        "mem0_native": (
            "mem0.memory.main",
            "mem0.embeddings.langchain",
            "mem0.vector_stores.qdrant",
        ),
        "langmem_native": (
            "langmem.knowledge.tools",
            "langgraph.store.memory",
            "langgraph.store.base",
        ),
    }
    distributions = {
        "folio_existing": "folio-source",
        "mem0_native": "mem0ai",
        "langmem_native": "langmem",
    }
    output: dict[str, str] = {}
    for arm, names in specifications.items():
        rows: list[dict[str, str]] = [{"name": "memory53_panel.py", "sha256": adapter_sha}]
        if arm == "folio_existing":
            for name in names:
                path = REPO_ROOT / name
                if not path.is_file():
                    raise PanelProtocolError("component_source_missing")
                rows.append({"name": name.rsplit("/", 1)[-1], "sha256": _sha256(path.read_bytes())})
            version = "source"
        else:
            for name in names:
                spec = importlib.util.find_spec(name)
                origin = spec.origin if spec is not None else None
                if not isinstance(origin, str) or not Path(origin).is_file():
                    raise PanelProtocolError("component_source_missing")
                rows.append({"name": name, "sha256": _sha256(Path(origin).read_bytes())})
            version = importlib.metadata.version(distributions[arm])
        canonical = json.dumps(
            {"arm": arm, "version": version, "sources": rows},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        output[arm] = _sha256(canonical)
    if len(set(output.values())) != len(output):
        raise PanelProtocolError("component_fingerprint_duplicate")
    return output


def build_fairness_submissions(
    contract: Any, panel_result: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Prepare the restricted #36 fairness records, without scoring predictions."""
    if str(EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(EVAL_DIR))
    from runtime36_protocol import memory53_fairness_contract

    fair = memory53_fairness_contract(contract)
    hashes = verify_registered_components()
    statuses = {
        row["arm"]: row["status"]
        for row in panel_result.get("arms", [])
        if isinstance(row, dict) and isinstance(row.get("arm"), str)
    }
    identity = fair["embedding_identity"]
    submissions: list[dict[str, Any]] = []
    for arm in PARTICIPANTS:
        existing = arm == "folio_existing"
        submissions.append(
            {
                "arm": arm,
                "status": "executed" if statuses.get(arm) == "executed" else "not_executed",
                "fact_event_sha256": fair["fact_event_sha256"],
                "query_window_sha256": fair["query_window_sha256"],
                "fact_keys": fair["fact_keys"],
                "event_keys": fair["event_keys"],
                "query_keys": fair["query_keys"],
                "sessions": fair["sessions"],
                "retrieval_calls": fair["retrieval_calls"],
                "top_k": fair["top_k"],
                "embedding_mode": "none" if existing else "pinned_e5",
                "embedding_model_sha256": None if existing else identity["model_sha256"],
                "tokenizer_sha256": None if existing else identity["tokenizer_sha256"],
                "component_sha256": hashes[arm],
            }
        )
    return submissions


def verify_registered_components() -> dict[str, str]:
    """Reject any installed implementation that differs from the locked sources."""
    registration, _ = load_registration()
    observed = component_fingerprints()
    expected = {
        participant["arm"]: participant["component_fingerprint_sha256"]
        for participant in registration["participants"]
    }
    if observed != expected:
        raise PanelProtocolError("component_fingerprint_mismatch")
    return observed


def execute_authorized_panel(contract: Any, work_dir: Path, model_dir: Path) -> dict[str, Any]:
    """Run the formal panel only after the parent supplies its explicit gate."""
    if __import__("os").environ.get("FOLIO_MEMORY53_PANEL_AUTHORIZED") != "1":
        raise PanelProtocolError("formal_authorization_required")
    verify_registered_components()
    if str(EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(EVAL_DIR))
    from runtime36_protocol import memory53_panel_input, verify_memory53_fairness

    panel = memory53_panel_input(contract)
    runtimes: dict[str, Memory53Runtime] = {"folio_existing": build_folio_runtime()}
    runtimes.update(build_sdk_runtimes(panel, work_dir, model_dir))
    try:
        observed = run_panel(panel, runtimes)
        submissions = build_fairness_submissions(contract, observed)
        return {
            "registration_sha256": load_registration()[1],
            "observation": observed,
            "fairness_submissions": submissions,
            "fairness_verification": verify_memory53_fairness(contract, submissions),
        }
    finally:
        for runtime in runtimes.values():
            runtime.close()
