"""Revision-checked project-ledger records shared by identity and evidence events."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.candidates import LedgerRevisionConflictError
from bioquorum.core.enums import Actor
from bioquorum.storage import db
from bioquorum.storage.candidates import current_revision, project_level


def check_revision(conn: Connection, event: ev.Event, p: ev.LedgerEdit) -> None:
    project_level(conn, p.project_id)
    current = current_revision(conn, p.project_id)
    if p.prior_revision != current:
        raise LedgerRevisionConflictError("Candidate ledger revision changed; reload before saving")
    if event.actor is Actor.USER and event.causation_id is not None:
        # A second event from one owner command is caused by its predecessor on this ledger.
        # A model tool request cannot act as author of an owner control.
        previous_actor = conn.scalar(select(db.events.c.actor).where(db.events.c.id == current))
        if event.causation_id != current or previous_actor != Actor.USER.value:
            raise ValueError("This control requires a direct researcher action")


def advance_revision(conn: Connection, event: ev.Event, p: ev.LedgerEdit) -> None:
    heads = db.candidate_ledgers
    if p.prior_revision is None:
        conn.execute(heads.insert().values(id=p.project_id, revision=event.id))
    else:
        conn.execute(heads.update().where(heads.c.id == p.project_id).values(revision=event.id))


class LedgerRecords:
    def __init__(self, conn: Connection, event: ev.Event, project_id: str) -> None:
        self.conn = conn
        self.event = event
        self.project_id = project_id
        self.table = db.candidate_records
        self.scope = self.table.c.project_id == project_id

    def record(self, kind: str, id_: str) -> dict:
        q = select(self.table.c.data).where(
            self.scope, self.table.c.kind == kind, self.table.c.id == id_
        )
        row = self.conn.scalar(q)
        if row is None:
            raise ValueError(f"Unknown {kind} record in this project")
        return row

    def rows(self, kind: str) -> list[dict]:
        return list(
            self.conn.scalars(
                select(self.table.c.data)
                .where(self.scope, self.table.c.kind == kind)
                .order_by(self.table.c.created_seq, self.table.c.id)
            )
        )

    def create(self, kind: str, id_: str, owner_id: str | None, fields: dict) -> None:
        if self.conn.scalar(
            select(self.table.c.id).where(
                self.scope, self.table.c.kind == kind, self.table.c.id == id_
            )
        ):
            raise ValueError(f"Duplicate {kind} record in this project")
        data = {
            **fields,
            "id": id_,
            **({"candidate_id": owner_id} if owner_id is not None else {}),
            "event_id": self.event.id,
            "actor": self.event.actor.value,
            "recorded_at": self.event.ts.isoformat(),
        }
        self.conn.execute(
            self.table.insert().values(
                project_id=self.project_id,
                kind=kind,
                id=id_,
                owner_id=owner_id or self.project_id,
                created_seq=self.event.seq,
                data=data,
            )
        )

    def revise(self, kind: str, row: dict, **fields: Any) -> None:
        data = {**row, **fields, "revision": self.event.id}
        self.conn.execute(
            self.table.update()
            .where(self.scope, self.table.c.kind == kind, self.table.c.id == row["id"])
            .values(owner_id=data.get("candidate_id", self.project_id), data=data)
        )

    def resolve(self, candidate_id: str) -> str:
        while target := self.record("candidates", candidate_id).get("merged_into"):
            candidate_id = target
        return candidate_id

    def current(self, candidate_id: str) -> dict:
        candidate = self.record("candidates", candidate_id)
        if candidate.get("merged_into"):
            raise ValueError("Use the current candidate ID or split the original identity")
        return candidate

    def parents(self, ids: list[str], candidate_id: str) -> None:
        if len(set(ids)) != len(ids) or candidate_id in ids:
            raise ValueError("Use distinct parent candidates other than the child")
        for cid in ids:
            self.current(cid)

    def constructs(self, candidate_id: str) -> list[dict]:
        t = self.table.c
        owners = (
            select(t.id)
            .where(self.scope, t.kind == "candidates", t.id == candidate_id)
            .cte(recursive=True)
        )
        owners = owners.union_all(
            select(t.id)
            .join(owners, t.data["merged_into"].as_string() == owners.c.id)
            .where(self.scope, t.kind == "candidates")
        )
        q = (
            select(t.data)
            .where(self.scope, t.kind == "constructs", t.owner_id.in_(select(owners.c.id)))
            .order_by(t.created_seq)
        )
        return list(self.conn.scalars(q))

    def target(self, candidate_id: str, construct_id: str | None, batch_id: str | None) -> dict:
        self.current(candidate_id)
        owner = candidate_id
        if batch_id:
            batch = self.record("batches", batch_id)
            if construct_id and batch["construct_id"] != construct_id:
                raise ValueError("The batch does not belong to the specified construct")
            construct_id = batch["construct_id"]
            owner = batch["candidate_id"]
        if construct_id:
            owner = self.record("constructs", construct_id)["candidate_id"]
        if self.resolve(owner) != candidate_id:
            raise ValueError("The construct or batch does not belong to the candidate")
        return {"candidate_id": owner, "construct_id": construct_id, "batch_id": batch_id}
