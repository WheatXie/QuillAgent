"""Replay label-free operations using the product services, one project per case."""

from dataclasses import dataclass, field
from typing import Annotated, Literal

from eval.memory57_collect_audit import Verified, attest, digest, freeze, state
from eval.memory57_collect_product import CollectionError, Document, publish, read, require
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from quill_agent import config, main, schemas
from quill_agent.agent import agreements, service
from quill_agent.agent import procedure_review as review
from quill_agent.db.base import Base
from quill_agent.db.engine import SessionFactory, engine
from quill_agent.db.models import new_id
from quill_agent.errors import ApiError

type Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Feedback(_Strict):
    signal: review.Signal
    behavior: review.Behavior


class _Request(_Strict):
    paper_alias: Text
    read_tool: Literal["read_file"]
    question: Text


class _Turn(_Request):
    action: Literal["session"]
    session_alias: Text
    feedback: _Feedback | None = None


class _Add(_Strict):
    action: Literal["add_project_preference"]
    key: Text
    value: Text


class _Confirm(_Strict):
    action: Literal["confirm_project_preference"]
    key: Text


class _Decision(_Strict):
    action: Literal["approve_procedure", "reject_procedure", "revoke_procedure"]
    behavior: review.Behavior


class _Reparse(_Strict):
    action: Literal["reparse_document"]
    paper_alias: Text


type Operation = Annotated[
    _Turn | _Add | _Confirm | _Decision | _Reparse, Field(discriminator="action")
]


class _Case(_Strict):
    case_id: str = Field(pattern=r"^c57-[0-9a-f]{8}$")
    project_alias: Text
    paper_aliases: list[Text] = Field(min_length=1)
    operations: list[Operation]
    current_question: _Request


class Seeds(_Strict):
    """The only supported input, without review results, injected IDs or labels."""

    schema_id: Literal["quill.memory57.scenario-seeds.v1"] = Field(alias="schema")
    cases: list[_Case] = Field(min_length=8, max_length=8)


async def _session(pid: str) -> str:
    async with SessionFactory() as db:
        return (
            await service.create_session(db, pid, schemas.MemorySettings(enabled=True, brief=""))
        ).id


@dataclass
class Episode:
    """Ephemeral alias map. Every persisted mutation goes through a product API."""

    pid: str
    sid: str
    documents: dict[str, Document] = field(default_factory=dict)
    sessions: dict[str, tuple[str, str, Document]] = field(default_factory=dict)
    proofs: dict[str, Verified] = field(default_factory=dict)
    changes: list[dict[str, object]] = field(default_factory=list)

    @classmethod
    async def start(cls, aliases: list[str]) -> "Episode":
        """Create an isolated project and explicitly opt in to procedure review."""
        require(len(set(aliases)) == len(aliases), "duplicate_paper")
        async with SessionFactory() as db:
            pid = (await main.create_project(schemas.CreateProject(name=new_id()), db))["id"]
        sid = await _session(pid)
        async with SessionFactory() as db:
            view = await review.review(db, sid)
            require(not view.enabled and not view.items, "nonempty_project")
            await review.review(db, sid, agreements.Switch(version=view.version, enabled=True))
        episode = cls(pid, sid)
        for index, alias in enumerate(aliases, 1):
            text = f"观测记录 {index}。本组记录了 {10 + index} 次独立观测，样本来自同一实验批次。"
            episode.documents[alias] = await publish(pid, index, text)
        return episode

    async def feedback(self, alias: str, feedback: _Feedback) -> None:
        """Correcting feedback uses the original message and its session."""
        sid, mid, doc = self.sessions[alias]
        async with SessionFactory() as db:
            view = await review.review(db, sid)
            form = review.Feedback(version=view.version, message_id=mid, **feedback.model_dump())
            await review.review(db, sid, form)
        self.proofs[mid] = await attest(self.pid, sid, form, doc)

    async def _turn(self, op: _Turn) -> None:
        require(op.session_alias not in self.sessions, "duplicate_session")
        sid = await _session(self.pid)
        doc = self.documents[op.paper_alias]
        mid = await read(sid, doc, op.question)
        self.sessions[op.session_alias] = sid, mid, doc
        if op.feedback:
            await self.feedback(op.session_alias, op.feedback)

    async def _preference(self, op: _Add | _Confirm) -> None:
        async with SessionFactory() as db:
            view = await agreements.view(db, self.pid)
            require(op.key in agreements.VALUES, "unsupported_preference")
            if isinstance(op, _Add):
                form = agreements.Add(version=view.version, key=op.key, value=op.value)
            else:
                matches = [i.id for i in view.items if i.key == op.key and not i.confirmed]
                require(len(matches) == 1, "ambiguous_preference")
                form = agreements.Review(version=view.version, item_id=matches[0], action="confirm")
            await agreements.change(db, self.pid, form)

    async def _decision(self, op: _Decision) -> None:
        async with SessionFactory() as db:
            view = await review.review(db, self.sid)
            form = review.Decision.model_validate(
                {
                    "version": view.version,
                    "behavior": op.behavior,
                    "action": op.action.removesuffix("_procedure"),
                }
            )
            await review.review(db, self.sid, form)
        async with SessionFactory() as db:
            live = await state(db, self.pid, self.sid)
            consent = live.ledger.decisions[op.behavior]
            item = next(i for i in live.view.items if i.behavior == op.behavior)
            require(
                item.status == consent.status and consent.stamp == review._stamp(item),
                "decision_stamp",
            )
            self.changes.append(
                {
                    "version": live.project.memory_version,
                    "behavior": op.behavior,
                    **consent.model_dump(),
                }
            )

    async def apply(self, op: Operation) -> None:
        """Reject unsupported operations instead of emulating their outcome."""
        if isinstance(op, _Turn):
            await self._turn(op)
        elif isinstance(op, (_Add, _Confirm)):
            await self._preference(op)
        elif isinstance(op, _Decision):
            await self._decision(op)
        else:
            alias = op.paper_alias
            self.documents[alias] = await publish(self.pid, 0, "", self.documents[alias])

    async def capture(self, case: _Case):
        """Freeze before asking the final question, without generating a task answer."""
        request = case.current_question
        async with SessionFactory() as db:
            live = await state(db, self.pid, self.sid)
            row, audit = await freeze(
                live,
                db,
                self.proofs,
                case_id=case.case_id,
                question=request.question,
                fid=self.documents[request.paper_alias].id,
            )
        audit.update(
            {
                "decisions": self.changes,
                "read_sessions": len(self.sessions),
                "seed_sha256": digest(case.model_dump()),
            }
        )
        return row, audit


async def _replay(case: _Case, index: int):
    step = 0
    try:
        episode = await Episode.start(case.paper_aliases)
        for op in case.operations:
            step += 1
            await episode.apply(op)
        step += 1
        return await episode.capture(case)
    except (ApiError, CollectionError, KeyError) as exc:
        reason = (
            exc.code.name
            if isinstance(exc, ApiError)
            else ("unknown_alias" if isinstance(exc, KeyError) else str(exc))
        )
        raise CollectionError(f"case_{index}_op_{step}_{reason}") from None


async def collect(pack: Seeds):
    """Validate and replay the complete batch serially in a fresh private SQLite database."""
    require(len({c.case_id for c in pack.cases}) == len(pack.cases), "duplicate_case")
    require(len({c.project_alias for c in pack.cases}) == len(pack.cases), "duplicate_project")
    papers = [p for c in pack.cases for p in c.paper_aliases]
    sessions = [
        op.session_alias for c in pack.cases for op in c.operations if isinstance(op, _Turn)
    ]
    require(
        len(set(papers)) == len(papers) and len(set(sessions)) == len(sessions), "duplicate_alias"
    )
    config.DERIVED_DIR.mkdir(parents=True)
    rows, audits = [], []
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        for index, case in enumerate(pack.cases, 1):
            row, audit = await _replay(case, index)
            rows.append(row)
            audits.append(audit)
    finally:
        await engine.dispose()
    return {
        "schema": "quill.memory57.fresh-input.v1",
        "collection_code": "f57-" + new_id()[:8],
        "cases": rows,
    }, audits
