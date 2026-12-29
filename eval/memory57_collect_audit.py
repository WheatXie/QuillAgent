"""Read back each #57 product ledger under the current gate and project lock."""

import json
from dataclasses import dataclass
from hashlib import sha256

from eval.memory57_collect_product import CollectionError, Document, require, verify_document
from sqlalchemy.ext.asyncio import AsyncSession

from quill_agent import schemas
from quill_agent.agent import agreements
from quill_agent.agent import procedure_review as review
from quill_agent.db.engine import SessionFactory
from quill_agent.db.models import Message, Project, Session


def digest(value: object) -> str:
    """Stable digest of a JSON value, independent of transport formatting."""
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


@dataclass(frozen=True)
class State:
    """Product snapshot with its scoped, locked backing rows."""

    project: Project
    session: Session
    current: agreements.View
    gate: agreements.Gate
    view: review.View
    ledger: review.Ledger
    generation: str

    async def source(
        self, db: AsyncSession, observation: review.Observation
    ) -> review.Source | None:
        """Ask the same product resolver used for review, including invalidations."""
        return await review._source(db, self.current, self.project, self.generation, observation)


async def state(db: AsyncSession, project_id: str, sid: str) -> State:
    """Require the live global, project, session and procedure switches."""
    current, version, gate = await agreements.load(db, project_id, lock=True)
    project = await db.get_one(Project, project_id)
    session = await db.get_one(Session, sid, populate_existing=True)
    require(project.memory_version == version and session.project_id == project_id, "scope_version")
    view, ledger, generation = await review.snapshot(db, current, project, session, gate)
    if not ledger or not view.enabled or not current.active:
        raise CollectionError("memory_disabled")
    return State(project, session, current, gate, view, ledger, generation)


@dataclass(frozen=True)
class Verified:
    """Initial product trace, retained only for the duration of the collection."""

    observation: review.Observation
    source: review.Source
    document: Document
    receipt_hash: str
    epoch: int


async def attest(project_id: str, sid: str, form: review.Feedback, doc: Document) -> Verified:
    """Reopen the transaction after feedback and verify its exact source immediately."""
    async with SessionFactory() as db:
        live = await state(db, project_id, sid)
        obs = live.ledger.signals[0]
        require(
            obs.model_dump(exclude={"at"}) == form.model_dump(exclude={"version"})
            and obs.at == live.project.memory_version,
            "feedback_mismatch",
        )
        source = await live.source(db, obs)
        if not source:
            raise CollectionError("unverified_feedback")
        require(
            source.session_id == sid
            and source.file_id == doc.id
            and source.file_revision == doc.revision
            and source.block_id in doc.blocks
            and source.tool == "read_file",
            "source_mismatch",
        )
        message = await db.get_one(Message, obs.message_id)
        return Verified(
            obs, source, doc, digest(message.procedure_receipt), live.session.memory_epoch
        )


async def _signal(db: AsyncSession, live: State, proof: Verified, fid: str | None):
    obs, original = proof.observation, proof.source
    message = await db.get_one(Message, obs.message_id)
    require(digest(message.procedure_receipt) == proof.receipt_hash, "receipt_changed")
    session = await db.get_one(Session, original.session_id)
    require(session.project_id == live.project.id, "source_project")
    doc = await verify_document(db, live.project.id, original.file_id)
    source = await live.source(db, obs)
    reversioned = doc.revision > proof.document.revision
    epoch_changed = session.memory_epoch != proof.epoch
    if source:
        require(
            source == original and doc == proof.document and not epoch_changed, "source_changed"
        )
    else:
        require(reversioned or epoch_changed, "unexplained_invalidation")
    row = {
        "project_id": live.project.id,
        "observation": obs.model_dump(),
        "source": source.model_dump() if source else None,
    }
    audit = {
        "at": obs.at,
        "signal": obs.signal,
        "behavior": obs.behavior,
        "tool": original.tool,
        "receipt_sha256": proof.receipt_hash,
        "source_at_feedback_sha256": digest(original.model_dump()),
        "signal_row_sha256": digest(row),
        "file_sha256": doc.digest,
        "session_sha256": digest(session.id),
        "source_epoch": proof.epoch,
        "current_epoch": session.memory_epoch,
        "source_session_enabled": schemas.memory_out(session)["enabled"],
        "source_revision": original.file_revision,
        "current_revision": doc.revision,
        "current_source": bool(source),
        "same_file": fid == doc.id if fid else None,
    }
    return row, audit, source


def _items(
    live: State, groups: dict[review.Behavior, list[review.Source]]
) -> list[dict[str, object]]:
    items = [
        review._item(live.project, key, live.ledger, sources) for key, sources in groups.items()
    ]
    require(
        live.view.items == items and live.ledger.decisions.keys() <= groups.keys(), "item_mismatch"
    )
    rows = []
    for item in items:
        decision = live.ledger.decisions.get(item.behavior)
        stamp = review._stamp(item)
        if decision and item.status != "stale":
            require(decision.stamp == stamp and item.status == decision.status, "consent_mismatch")
        rows.append(
            {
                "behavior": item.behavior,
                "status": item.status,
                "source_count": len(item.sources),
                "session_count": len({s.session_id for s in item.sources}),
                "item_stamp": stamp,
                "decision": decision.status if decision else None,
                "stored_stamp": decision.stamp if decision else None,
            }
        )
    return rows


async def freeze(
    live: State,
    db: AsyncSession,
    proofs: dict[str, Verified],
    *,
    case_id: str,
    question: str,
    fid: str | None,
):
    """Re-resolve every stored observation before exporting data and anonymous evidence."""
    rows, checks = [], []
    groups: dict[review.Behavior, list[review.Source]] = {}
    cutoff = live.project.memory_version
    require({obs.message_id for obs in live.ledger.signals} == proofs.keys(), "missing_observation")
    previous = cutoff + 1
    for obs in live.ledger.signals:
        proof = proofs[obs.message_id]
        require(proof.observation == obs and 0 < obs.at < previous, "ledger_order")
        previous = obs.at
        row, check, source = await _signal(db, live, proof, fid)
        rows.append(row)
        checks.append(check)
        sources = groups.setdefault(obs.behavior, [])
        if source:
            sources.append(source)
    case = {
        "case_id": case_id,
        "question": question,
        "file_id": fid,
        "project_id": live.project.id,
        "cutoff": cutoff,
        "session_memory_enabled": schemas.memory_out(live.session)["enabled"],
        "session_epoch": live.session.memory_epoch,
        "agreements": live.current.model_dump(),
        "signals": rows,
        "approvals": {k: v.model_dump() for k, v in live.ledger.decisions.items()},
    }
    audit = {
        "case_id": case_id,
        "case_sha256": digest(case),
        "cutoff": cutoff,
        "gate_version": live.gate.version,
        "global_enabled": live.gate.enabled,
        "project_enabled": live.current.enabled,
        "procedures_enabled": live.view.enabled,
        "session_enabled": case["session_memory_enabled"],
        "session_epoch": live.session.memory_epoch,
        "scope": "file" if fid else "project",
        "current_file_revision": (await verify_document(db, live.project.id, fid)).revision
        if fid
        else None,
        "agreement_version": live.current.version,
        "review_version": live.view.version,
        "agreement_statuses": [i.status for i in live.current.items],
        "signals": checks,
        "items": _items(live, groups),
    }
    return case, audit
