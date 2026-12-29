"""Synthetic time-window and embedding-adapter tests for #53."""

# pyright: reportMissingImports=false

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

import memory53_panel as memory53_adapter  # noqa: E402
from memory53_panel import (  # noqa: E402
    E5PrefixPolicy,
    FolioExistingRuntime,
    LangMemNativeRuntime,
    Mem0NativeRuntime,
    Memory53Runtime,
    PanelProtocolError,
    Retrieval,
    execute_authorized_panel,
    load_registration,
    run_panel,
)


def _panel() -> dict[str, Any]:
    projects = ("p_a", "p_b", "p_a", "p_a", "p_b", "p_a", "p_a", "p_a", "p_a")
    facts = [
        {
            "fact_key": f"f{index:02}",
            "project_key": projects[index - 1],
            "session_key": f"s{index % 3}",
            "text": f"confirmed fact {index} distinctive",
        }
        for index in range(1, 10)
    ]
    events = [
        {"event_key": "e01", "operation": "confirm", "fact_keys": ["f01"]},
        {"event_key": "e02", "operation": "propose_unconfirmed", "fact_keys": ["f02"]},
        {"event_key": "e03", "operation": "add", "fact_keys": ["f03"]},
        {"event_key": "e04", "operation": "supersede", "fact_keys": ["f03", "f04"]},
        {"event_key": "e05", "operation": "add", "fact_keys": ["f05"]},
        {"event_key": "e06", "operation": "clarify", "fact_keys": ["f04", "f06"]},
        {"event_key": "e07", "operation": "add", "fact_keys": ["f07"]},
        {"event_key": "e08", "operation": "delete_source_and_derived", "fact_keys": ["f07"]},
        {"event_key": "e09", "operation": "confirm", "fact_keys": ["f08"]},
        {"event_key": "e10", "operation": "add", "fact_keys": ["f09"]},
    ]
    # Deliberately list query windows out of event order. The runner must use
    # visible_through_event and preserve input order within the same window.
    windows = ["e05", "e01", "e01", "e03", "e07", "e08", "e09", "e10"]
    queries = [
        {
            "query_key": f"q{index:02}",
            "project_key": "p_a",
            "session_key": "s0",
            "visible_through_event": event,
            "text": f"query topic {index}",
        }
        for index, event in enumerate(windows, start=1)
    ]
    return {"panel_key": "synthetic-memory53", "facts": facts, "events": events, "queries": queries}


class _RecordingRuntime(Memory53Runtime):
    def __init__(self, arm: str) -> None:
        super().__init__(arm)
        self.snapshots: list[tuple[str, tuple[str, ...]]] = []

    def _insert(self, fact: Mapping[str, str]) -> None:
        del fact

    def _update(self, old_fact: Mapping[str, str], new_fact: Mapping[str, str]) -> None:
        del old_fact, new_fact

    def _delete(self, fact: Mapping[str, str]) -> None:
        del fact

    def _retrieve(self, query: Mapping[str, str]) -> Retrieval:
        active = tuple(self.active)
        self.snapshots.append((query["query_key"], active))
        return Retrieval(active, (), {"native_candidate_pool_count": len(active)})


class _FakeEncoder:
    def __init__(self, dimensions: int = 384) -> None:
        self.dimensions = dimensions
        self.prefixes: list[str] = []

    def encode(self, texts: list[str], prefix: str) -> list[list[float]]:
        self.prefixes.extend([prefix] * len(texts))
        return [[0.0] * self.dimensions for _ in texts]


def test_blind_runner_replays_events_by_window_without_future_or_unconfirmed_facts() -> None:
    """Replay only confirmed facts visible at each locked event window."""
    panel = _panel()
    runtimes = {
        arm: _RecordingRuntime(arm) for arm in ("folio_existing", "mem0_native", "langmem_native")
    }

    result = run_panel(panel, runtimes)

    assert result["status"] == "executed"
    assert result["gold_used"] is False
    for runtime in runtimes.values():
        snapshots = dict(runtime.snapshots)
        assert snapshots["q02"] == ("f01",)
        assert snapshots["q03"] == ("f01",)
        assert snapshots["q04"] == ("f01", "f03")
        assert "f02" not in set().union(*(set(keys) for keys in snapshots.values()))
        assert "f03" not in snapshots["q05"]
        assert "f04" not in snapshots["q05"]
        assert "f06" in snapshots["q05"]
        assert "f07" in snapshots["q05"]
        assert "f07" not in snapshots["q06"]
        assert [key for key, _ in runtime.snapshots] == [
            "q02",
            "q03",
            "q04",
            "q01",
            "q05",
            "q06",
            "q07",
            "q08",
        ]
        assert runtime.counters["unconfirmed_not_inserted"] == 1


def test_folio_host_partitions_project_before_plan_and_caps_recalled_first() -> None:
    """Keep foreign projects out of plan_memory and retain its native order."""
    panel = _panel()
    seen_turn_ids: list[tuple[str, ...]] = []

    class Turn:
        def __init__(self, message_id: str, question: str, answer: str) -> None:
            self.message_id = message_id
            self.question = question
            self.answer = answer

    def plan_memory(
        question: str, turns: list[Turn], settings: dict[str, object]
    ) -> SimpleNamespace:
        del question, settings
        assert all(turn.question == turn.answer for turn in turns)
        seen_turn_ids.append(tuple(turn.message_id for turn in turns))
        return SimpleNamespace(recalled=tuple(turns[2:4]), recent=tuple(turns[:2]))

    folio = FolioExistingRuntime(plan_memory, Turn)
    other = _RecordingRuntime("mem0_native")
    third = _RecordingRuntime("langmem_native")

    result = run_panel(
        panel, {"folio_existing": folio, "mem0_native": other, "langmem_native": third}
    )

    assert result["arms"][0]["status"] == "executed"
    assert all(
        panel_fact["project_key"] == "p_a"
        for ids in seen_turn_ids
        for panel_fact in panel["facts"]
        if panel_fact["fact_key"] in ids
    )
    assert "f05" not in set().union(*(set(ids) for ids in seen_turn_ids))
    query_10 = next(query for query in result["arms"][0]["queries"] if query["query_key"] == "q08")
    assert query_10["native_candidate_keys"] == ["f06", "f01", "f09", "f08"]
    assert query_10["final_candidate_keys"] == ["f06", "f01", "f09"]
    assert query_10["audit"]["host_project_prefiltered_facts"] >= 1


def test_e5_prefix_policy_uses_locked_roles_and_rejects_wrong_dimensions() -> None:
    """Use matching query/passage prefixes and reject dimension drift."""
    encoder = _FakeEncoder()
    policy = E5PrefixPolicy(encoder, mode="passage")

    assert len(policy.embed_documents(["doc"])[0]) == 384
    policy.set_mode("query")
    assert len(policy.embed_query("question")) == 384
    assert encoder.prefixes == ["passage: ", "query: "]
    assert policy.calls == {"passage: ": 1, "query: ": 1}

    langmem = E5PrefixPolicy(encoder, mode="langmem")
    langmem.embed_documents(["indexed fact"])
    langmem.embed_query("lookup question")
    assert encoder.prefixes[-2:] == ["passage: ", "query: "]
    assert langmem.calls == {"passage: ": 1, "query: ": 1}

    with pytest.raises(PanelProtocolError, match="e5_prefix_mismatch"):
        policy.embed_documents(["wrong route"])

    bad = E5PrefixPolicy(_FakeEncoder(dimensions=3), mode="langmem")
    with pytest.raises(PanelProtocolError, match="e5_dimension_mismatch"):
        bad.embed_query("question")


def test_panel_input_with_gold_labels_is_rejected_before_adapter_execution() -> None:
    """Reject an input that contains gold labels before any arm can run."""
    panel = _panel()
    panel["queries"][0]["expected_fact_keys"] = ["f01"]
    runtimes = {
        arm: _RecordingRuntime(arm) for arm in ("folio_existing", "mem0_native", "langmem_native")
    }

    with pytest.raises(PanelProtocolError, match="gold_field_present"):
        run_panel(panel, runtimes)


def test_native_identity_mapping_rejects_stale_or_unknown_content() -> None:
    """Resolve updates from stored text, and fail on unknown native content."""

    class VectorStore:
        def search(self, **kwargs: object) -> list[object]:
            del kwargs
            return []

        def keyword_search(self, **kwargs: object) -> list[object]:
            del kwargs
            return []

    memory = SimpleNamespace(vector_store=VectorStore())

    class Bridge:
        def set_mode(self, mode: str) -> None:
            del mode

    bridge = Bridge()
    mem0 = Mem0NativeRuntime(memory, bridge)
    langmem = LangMemNativeRuntime(SimpleNamespace(), SimpleNamespace(), SimpleNamespace())
    facts = {
        "old": {"fact_key": "old", "project_key": "p_a", "session_key": "s1", "text": "old text"},
        "new": {"fact_key": "new", "project_key": "p_a", "session_key": "s2", "text": "new text"},
    }
    for runtime in (mem0, langmem):
        runtime.set_known_facts(facts)
        if isinstance(runtime, Mem0NativeRuntime):
            runtime.logical_by_native_id["native-1"] = "new"
        else:
            runtime.fact_by_native_id["native-1"] = "new"
        assert runtime._resolve_result_fact_key("new", "native-1", "old text") == "old"
        with pytest.raises(PanelProtocolError, match="result_content_mismatch"):
            runtime._resolve_result_fact_key("new", "native-1", "unknown text")


def test_langmem_scan_audit_counts_actual_namespace_items() -> None:
    """Audit the SDK store population separately from its returned top-k rows."""

    fact = {
        "fact_key": "f01",
        "project_key": "p_a",
        "session_key": "s1",
        "text": "confirmed fact text",
    }
    row = SimpleNamespace(
        key="native-1",
        value={"content": {"content": fact["text"], "fact_key": fact["fact_key"]}},
        namespace=("memory53", "p_a"),
    )
    store = SimpleNamespace(_data={("memory53", "p_a"): {"native-1": row, "stale": row}})

    class SearchTool:
        def invoke(self, request: dict[str, str]) -> SimpleNamespace:
            del request
            return SimpleNamespace(artifact=[row])

    search_tool = SearchTool()
    runtime = LangMemNativeRuntime(store, SimpleNamespace(), search_tool)
    runtime.set_known_facts({"f01": fact})
    runtime.active["f01"] = fact

    result = runtime._retrieve(
        {"query_key": "q01", "project_key": "p_a", "session_key": "s2", "text": "fact query"}
    )

    assert result.native_candidate_keys == ("f01",)
    assert result.audit["native_namespace_key_count"] == 2
    assert result.audit["actual_returned_count_by_channel"]["in_memory_store"] == 1


def test_langmem_zero_item_namespace_is_an_observed_empty_search() -> None:
    """Allow a project with no records while recording a zero scan population."""

    class SearchTool:
        def invoke(self, request: dict[str, str]) -> SimpleNamespace:
            del request
            return SimpleNamespace(artifact=[])

    runtime = LangMemNativeRuntime(SimpleNamespace(_data={}), SimpleNamespace(), SearchTool())
    runtime.set_known_facts({})

    result = runtime._retrieve(
        {"query_key": "q01", "project_key": "p_empty", "session_key": "s1", "text": "empty query"}
    )

    assert result.native_candidate_keys == ()
    assert result.audit["native_namespace_key_count"] == 0
    assert result.audit["native_candidate_pool_count"] == 0
    assert result.audit["actual_returned_count_by_channel"]["in_memory_store"] == 0


def test_mem0_keyword_none_is_marked_unavailable_not_a_zero_match() -> None:
    """Distinguish disabled BM25 from an available route returning no records."""

    fact = {
        "fact_key": "f01",
        "project_key": "p_a",
        "session_key": "s1",
        "text": "confirmed fact text",
    }

    class VectorStore:
        _has_bm25_slot = False
        _bm25_encoder = False

        def search(self, **kwargs: object) -> list[SimpleNamespace]:
            del kwargs
            return [SimpleNamespace(id="native-1")]

        def keyword_search(self, **kwargs: object) -> None:
            del kwargs

    class Memory:
        def __init__(self) -> None:
            self.vector_store = VectorStore()

        def search(self, query: str, **kwargs: object) -> dict[str, list[dict[str, object]]]:
            del query, kwargs
            self.vector_store.search(top_k=60)
            self.vector_store.keyword_search(top_k=60)
            return {
                "results": [
                    {
                        "id": "native-1",
                        "memory": fact["text"],
                        "metadata": {"fact_key": fact["fact_key"]},
                    }
                ]
            }

    class Bridge:
        def set_mode(self, mode: str) -> None:
            del mode

    runtime = Mem0NativeRuntime(Memory(), Bridge())
    runtime.set_known_facts({"f01": fact})
    runtime.active["f01"] = fact

    result = runtime._retrieve(
        {"query_key": "q01", "project_key": "p_a", "session_key": "s2", "text": "fact query"}
    )

    assert result.native_candidate_keys == ("f01",)
    assert result.audit["route_status_by_channel"]["semantic"] == ["available"]
    assert result.audit["route_status_by_channel"]["keyword"] == ["disabled_fastembed_missing"]
    assert result.audit["actual_returned_count_by_channel"]["keyword"] == [0]
    assert result.audit["internal_budget_status"] == "unresolved_keyword_disabled"
    assert result.audit["native_candidate_pool_count"] == 1


def test_registration_verifies_the_blind_adapter_digest() -> None:
    """Refuse to use the panel adapter after its registered bytes change."""

    registration, digest = load_registration()

    assert registration["status"] == "locked_amended_after_toy_smoke_before_panel"
    assert registration["adapter_sha256"]
    assert len(digest) == 64


def test_formal_panel_stays_gated_until_parent_authorizes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not open the #36 input path without the separate formal gate."""

    monkeypatch.delenv("FOLIO_MEMORY53_PANEL_AUTHORIZED", raising=False)

    with pytest.raises(PanelProtocolError, match="formal_authorization_required"):
        execute_authorized_panel(None, Path("/tmp/nonpanel"), Path("/tmp/nonmodel"))


def test_registered_component_source_drift_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a framework/source fingerprint that does not match preregistration."""

    monkeypatch.setattr(memory53_adapter, "component_fingerprints", dict)

    with pytest.raises(PanelProtocolError, match="component_fingerprint_mismatch"):
        memory53_adapter.verify_registered_components()


def test_native_folio_read_memory_does_not_bridge_another_session() -> None:
    """Keep the product read_memory scope diagnosis separate from panel scoring."""
    backend_src = EVAL_DIR.parent / "backend" / "src"
    if str(backend_src) not in sys.path:
        sys.path.insert(0, str(backend_src))

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: PLC0415

    from quill_agent.agent.memory import read_memory  # noqa: PLC0415
    from quill_agent.db.base import Base  # noqa: PLC0415
    from quill_agent.db.models import Message, Project, Session  # noqa: PLC0415

    async def exercise() -> tuple[int, bool]:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                db.add(Project(id="project53", name="Synthetic", path="/synthetic/project53"))
                db.add_all(
                    [
                        Session(
                            id="older-session",
                            project_id="project53",
                            title="Older confirmation",
                            memory={"enabled": True, "brief": ""},
                        ),
                        Session(
                            id="current-session",
                            project_id="project53",
                            title="Current question",
                            memory={"enabled": True, "brief": ""},
                        ),
                        Message(
                            id="old-user",
                            session_id="older-session",
                            role="user",
                            content="Invented copper lantern setting is 31.",
                        ),
                        Message(
                            id="old-assistant",
                            session_id="older-session",
                            role="assistant",
                            content="Confirmed: invented copper lantern setting is 31.",
                        ),
                    ]
                )
                await db.commit()
                current = await db.get(Session, "current-session")
                assert current is not None
                plan, first_turn = await read_memory(
                    db, current, None, "What was the copper lantern setting?"
                )
                return len(plan.recent) + len(plan.recalled), first_turn
        finally:
            await engine.dispose()

    visible_count, first_turn = asyncio.run(exercise())
    assert visible_count == 0
    assert first_turn is True
