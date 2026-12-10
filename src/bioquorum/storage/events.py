"""Append-only event store. The only write path into the database (ADR-002)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from sqlalchemy import func, literal_column, select
from sqlalchemy.engine import Connection, Row

from bioquorum.core import events as ev
from bioquorum.core.enums import CLASSIFICATION_ORDER, Actor, Classification
from bioquorum.core.events import Event, EventPayload
from bioquorum.storage import db as schema
from bioquorum.storage.candidates import CANDIDATE_EVENT_TYPES
from bioquorum.storage.comparisons import validate_comparison
from bioquorum.storage.compute_jobs import validate as validate_compute_job
from bioquorum.storage.compute_jobs import validate_attachment
from bioquorum.storage.db import Database
from bioquorum.storage.hypotheses import validate_ranking
from bioquorum.storage.projections import apply_all
from bioquorum.storage.recompute import validate_change


class InstitutionalClearanceError(ValueError):
    """The durable source floor or destination clearance would be violated."""


@dataclass(frozen=True)
class ModelDisclosureState:
    project_classification: Classification
    revision: str | None
    endpoint_host: str | None
    granted_level: Classification | None

    def grant_for(self, endpoint_host: str, level: Classification) -> str | None:
        if (
            self.endpoint_host == endpoint_host
            and self.granted_level is not None
            and CLASSIFICATION_ORDER[level] <= CLASSIFICATION_ORDER[self.granted_level]
        ):
            return self.revision
        return None


class EventStore:
    def __init__(self, database: Database) -> None:
        self.db = database

    def session_project_id(self, session_id: str) -> str | None:
        sessions = schema.sessions
        with self.db.connect() as conn:
            return conn.scalar(select(sessions.c.project_id).where(sessions.c.id == session_id))

    def model_disclosure_state(self, project_id: str, provider: str) -> ModelDisclosureState | None:
        """Read the project's current level and latest disclosure in one snapshot."""
        projects, decisions = schema.projects, schema.model_disclosures
        query = (
            select(
                projects.c.classification,
                decisions.c.id,
                decisions.c.endpoint_host,
                decisions.c.granted,
                decisions.c.classification,
            )
            .select_from(
                projects.outerjoin(
                    decisions,
                    (decisions.c.project_id == projects.c.id) & (decisions.c.provider == provider),
                )
            )
            .where(projects.c.id == project_id)
        )
        with self.db.connect() as conn:
            row = conn.execute(query).one_or_none()
        if row is None:
            return None
        project_level, revision, host, granted, grant_level = row
        return ModelDisclosureState(
            Classification(project_level),
            revision,
            host,
            Classification(grant_level) if granted else None,
        )

    def model_disclosure_grant(
        self, project_id: str, provider: str, endpoint_host: str, classification: Classification
    ) -> str | None:
        state = self.model_disclosure_state(project_id, provider)
        return state.grant_for(endpoint_host, classification) if state else None

    def active_disclosure_providers(self, project_id: str) -> list[str]:
        decisions = schema.model_disclosures
        with self.db.connect() as conn:
            return list(
                conn.scalars(
                    select(decisions.c.provider)
                    .where(decisions.c.project_id == project_id, decisions.c.granted.is_(True))
                    .order_by(decisions.c.provider)
                )
            )

    def effective_classification(
        self, declared: Classification, session_id: str | None, project_id: str | None = None
    ) -> Classification:
        """Classify outbound data using both its caller and its current durable owner."""
        projects, sessions = schema.projects, schema.sessions
        owner = select(sessions.c.project_id).where(sessions.c.id == session_id)
        scope = projects.c.id.in_(owner)
        if project_id is not None:
            scope = scope | (projects.c.id == project_id)
        with self.db.connect() as conn:
            levels = conn.scalars(select(projects.c.classification).where(scope))
            return max(
                [declared, *(Classification(v) for v in levels)],
                key=CLASSIFICATION_ORDER.__getitem__,
            )

    def authorize_institutional_read(
        self, project_id: str, classification: Classification, clearance: Classification
    ) -> Classification:
        """Stamp the current clearance before the read tool records a source identifier."""
        with self.db.connect() as conn:
            current = conn.scalar(
                select(schema.projects.c.classification).where(schema.projects.c.id == project_id)
            )
        if current is None:
            raise LookupError("Research project not found")
        self.append(
            ev.InstitutionalReadAuthorized(
                project_id=project_id,
                classification=classification,
                project_classification=Classification(current),
                clearance=clearance,
            ),
            actor=Actor.USER,
            session_id=None,
        )
        return Classification(current)

    # ------------------------------------------------------------- write

    def append(
        self,
        payload: EventPayload,
        *,
        session_id: str | None,
        actor: Actor,
        causation_id: str | None = None,
    ) -> Event:
        """Append one event, assign its per-session ``seq`` and update projections atomically."""
        return self.append_chain(
            [payload], session_id=session_id, actor=actor, causation_id=causation_id
        )[0]

    def append_chain(
        self,
        payloads: Sequence[EventPayload],
        *,
        session_id: str | None,
        actor: Actor,
        causation_id: str | None = None,
    ) -> list[Event]:
        """Commit linked events and their projections together, each caused by the preceding event."""
        return self.append_streams(
            [(session_id, payload) for payload in payloads], actor=actor, causation_id=causation_id
        )

    def append_streams(
        self,
        entries: Sequence[tuple[str | None, EventPayload]],
        *,
        actor: Actor,
        causation_id: str | None = None,
    ) -> list[Event]:
        """Append a causally linked command spanning session and project streams atomically."""
        written = []
        positions: dict[str | None, int] = {}
        with self.db.begin() as conn:
            if conn.dialect.name == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            for session_id, payload in entries:
                if session_id not in positions:
                    positions[session_id] = self._next_seq(conn, session_id)
                seq = positions[session_id]
                positions[session_id] += 1
                if isinstance(payload, ev.ModelDisclosureDecision):
                    settings = self._revision(
                        conn, payload.project_id, ev.ProjectSettingsChanged.event_type
                    )
                    if payload.settings_revision != (settings.id if settings else None):
                        raise ValueError(
                            "Project settings changed; review the current classification and destination"
                        )
                if isinstance(payload, ev.InstitutionalReadAuthorized):
                    current = conn.scalar(
                        select(schema.projects.c.classification).where(
                            schema.projects.c.id == payload.project_id
                        )
                    )
                    if (
                        session_id is not None
                        or actor is not Actor.USER
                        or current != payload.project_classification
                        or not CLASSIFICATION_ORDER[payload.classification]
                        <= CLASSIFICATION_ORDER[payload.project_classification]
                        <= CLASSIFICATION_ORDER[payload.clearance]
                    ):
                        raise InstitutionalClearanceError(
                            "Source or destination classification does not permit this institutional read"
                        )
                if isinstance(payload, ev.ProjectSettingsChanged):
                    requested = payload.patch.get("project", {}).get("classification")
                    if requested is not None:
                        levels = conn.scalars(
                            select(schema.events.c.payload["classification"].as_string())
                            .distinct()
                            .where(
                                schema.events.c.session_id.is_(None),
                                schema.events.c.type.in_(
                                    (
                                        ev.InstitutionalReadAuthorized.event_type,
                                        ev.InstitutionalRevisionImported.event_type,
                                    )
                                ),
                                schema.events.c.payload["project_id"].as_string()
                                == payload.project_id,
                            )
                        )
                        if any(
                            CLASSIFICATION_ORDER[Classification(level)]
                            > CLASSIFICATION_ORDER[Classification(requested)]
                            for level in levels
                        ):
                            raise InstitutionalClearanceError(
                                "The requested classification is below the recorded institutional source data level"
                            )
                if isinstance(payload, (ev.ProjectNoteSaved, ev.ProjectSettingsChanged)):
                    current = self._revision(conn, payload.project_id, payload.event_type)
                    subject = (
                        "project note" if isinstance(payload, ev.ProjectNoteSaved) else "settings"
                    )
                    if actor is not Actor.USER or session_id is not None:
                        raise ValueError(f"Changes to {subject} require a direct researcher action")
                    if payload.prior_revision != (current.id if current else None):
                        raise ValueError(f"The {subject} changed. Reload it before saving.")
                if isinstance(
                    payload,
                    ev.RecomputeStarted
                    | ev.RecomputeFinished
                    | ev.MaterialSuperseded
                    | ev.InstitutionalRevisionImported
                    | ev.MaterialWithdrawn
                    | ev.ProgramUpdated,
                ):
                    validate_change(conn, payload, session_id, actor)
                if isinstance(
                    payload,
                    ev.ComparisonPlanned | ev.ComparisonArmStarted | ev.ComparisonArmFinished,
                ):
                    validate_comparison(conn, payload, session_id, actor)
                if isinstance(payload, ev.ComputeJobAttached):
                    validate_attachment(conn, payload, session_id, actor)
                if isinstance(payload, ev.ComputeJobPlanned | ev.ComputeJobUpdatedV1):
                    validate_compute_job(conn, payload, session_id, actor)
                if isinstance(payload, ev.HypothesisRankingRecorded):
                    validate_ranking(conn, payload, session_id, actor)
                if isinstance(payload, ev.ArtifactVersionCreated):
                    attachment = next(
                        (
                            e
                            for e in reversed(written)
                            if e.type == "compute_job_attached" and e.session_id == session_id
                        ),
                        None,
                    )
                    if attachment is not None:
                        payload = payload.model_copy(
                            update={"event_range": (attachment.seq, attachment.seq)}
                        )
                if isinstance(payload, ev.CandidateLedgerEvent) and written:
                    # Atomic derivation registers a new candidate and its first construct.
                    # Both commands carry the revision reviewed by the owner.
                    first = entries[0][1]
                    previous = written[-1]
                    if (
                        isinstance(first, ev.CandidateLedgerEvent)
                        and first.project_id == payload.project_id
                        and first.prior_revision == payload.prior_revision
                        and previous.type in CANDIDATE_EVENT_TYPES
                        and previous.payload["project_id"] == payload.project_id
                    ):
                        payload = payload.model_copy(update={"prior_revision": previous.id})
                event = Event.build(
                    payload, session_id=session_id, seq=seq, actor=actor, causation_id=causation_id
                )
                conn.execute(schema.events.insert().values(**_to_row(event)))
                apply_all(conn, event)
                written.append(event)
                causation_id = event.id
        return written

    @staticmethod
    def _revision(conn: Connection, project_id: str, event_type: str) -> Event | None:
        query = (
            select(schema.events)
            .where(
                schema.events.c.session_id.is_(None),
                schema.events.c.type == event_type,
                schema.events.c.payload["project_id"].as_string() == project_id,
            )
            .order_by(schema.events.c.seq.desc())
            .limit(1)
        )
        row = conn.execute(query).first()
        return _from_row(row) if row else None

    def project_note(self, project_id: str) -> Event | None:
        with self.db.connect() as conn:
            return self._revision(conn, project_id, ev.ProjectNoteSaved.event_type)

    @staticmethod
    def _next_seq(conn: Connection, session_id: str | None) -> int:
        q = select(func.max(schema.events.c.seq))
        q = (
            q.where(schema.events.c.session_id.is_(None))
            if session_id is None
            else q.where(schema.events.c.session_id == session_id)
        )
        current = conn.execute(q).scalar()
        return 0 if current is None else current + 1

    # ------------------------------------------------------------- read

    def read(
        self,
        session_id: str | None,
        from_seq: int = 0,
        to_seq: int | None = None,
        *,
        types: Sequence[str] | None = None,
        newest_first: bool = False,
        limit: int | None = None,
    ) -> list[Event]:
        q = select(schema.events).where(schema.events.c.seq >= from_seq)
        q = (
            q.where(schema.events.c.session_id.is_(None))
            if session_id is None
            else q.where(schema.events.c.session_id == session_id)
        )
        if to_seq is not None:
            q = q.where(schema.events.c.seq <= to_seq)
        if types is not None:
            q = q.where(schema.events.c.type.in_(types))
        seq = schema.events.c.seq
        q = q.order_by(seq.desc() if newest_first else seq)
        if limit is not None:
            if limit < 1:
                raise ValueError("Event page size must be positive")
            q = q.limit(limit)
        with self.db.connect() as conn:
            return [_from_row(r) for r in conn.execute(q)]

    def last_seq(self, session_id: str | None) -> int:
        with self.db.connect() as conn:
            return self._next_seq(conn, session_id) - 1

    def history(
        self, session_id: str, *, members: frozenset[str] | None = None, to_seq: int | None = None
    ) -> list[Event]:
        """Include a fork's immutable ancestry, with distinct local display positions."""
        if members is not None and session_id not in members:
            raise LookupError("Session is outside the selected research line")
        own = self.read(session_id, to_seq=to_seq)
        segment = own
        segments: list[list[Event]] = []
        seen = {session_id}
        while segment and isinstance(fork := segment[0].parsed(), ev.SessionForked):
            if members is not None and fork.parent_session_id not in members:
                break
            if fork.parent_session_id in seen:
                raise ValueError("Cyclic session ancestry")
            seen.add(fork.parent_session_id)
            segment = self.read(fork.parent_session_id, to_seq=fork.forked_at_seq)
            segments.append(segment)
        prefix = [
            event
            for segment in reversed(segments)
            for event in segment
            if event.type != ev.ContextCompacted.event_type
        ]
        inherited = [
            event.model_copy(update={"seq": index - len(prefix)})
            for index, event in enumerate(prefix)
        ]
        return [*inherited, *own]

    def model_usage_rows(self, sessions: Sequence[str]) -> list[dict]:
        calls, events = schema.model_calls, schema.events
        query = (
            select(calls, events.c.seq)
            .join(events, events.c.id == calls.c.event_id)
            .where(calls.c.session_id.in_(sessions))
        )
        with self.db.connect() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    def list_sessions(self, project_id: str) -> list[dict]:
        query = (
            select(schema.sessions)
            .where(schema.sessions.c.project_id == project_id)
            .order_by(schema.sessions.c.id.desc())
        )
        with self.db.connect() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    def iter_all(self) -> Iterator[Event]:
        with self.db.connect() as conn:
            yield from self.replay_rows(conn)

    @staticmethod
    def replay_rows(conn: Connection, *, types: Sequence[str] | None = None) -> Iterator[Event]:
        """SQLite insertion order also holds when multiple processes allocate ULIDs."""
        query = select(schema.events).order_by(literal_column("rowid"))
        if types is not None:
            query = query.where(schema.events.c.type.in_(types))
        for row in conn.execute(query):
            yield _from_row(row)

    def count(self) -> int:
        with self.db.connect() as conn:
            return conn.execute(select(func.count()).select_from(schema.events)).scalar_one()

    def get(self, event_id: str) -> Event | None:
        with self.db.connect() as conn:
            row = conn.execute(select(schema.events).where(schema.events.c.id == event_id)).first()
            return _from_row(row) if row else None


def _to_row(ev: Event) -> dict:
    return {
        "id": ev.id,
        "session_id": ev.session_id,
        "seq": ev.seq,
        "ts": ev.ts.isoformat(),
        "type": ev.type,
        "schema_version": ev.schema_version,
        "actor": ev.actor.value,
        "causation_id": ev.causation_id,
        "payload": ev.payload,
    }


def _from_row(row: Row) -> Event:
    return Event(
        id=row.id,
        session_id=row.session_id,
        seq=row.seq,
        ts=row.ts,
        type=row.type,
        schema_version=row.schema_version,
        actor=Actor(row.actor),
        causation_id=row.causation_id,
        payload=row.payload,
    )
