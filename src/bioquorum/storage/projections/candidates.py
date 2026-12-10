"""Project candidate ledger projections. The original identities survive merges and splits."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.candidates import (
    LedgerRevisionConflictError,
    compare_variable_regions,
    construct_hash,
    normalized_measure,
)
from bioquorum.core.enums import Actor
from bioquorum.storage import db
from bioquorum.storage.candidates import (
    check_proposal_source,
    checked_material,
    checked_run_value,
    current_revision,
    project_level,
)


class _Records:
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

    def create(self, kind: str, id_: str, owner_id: str, fields: dict) -> None:
        if self.conn.scalar(
            select(self.table.c.id).where(
                self.scope, self.table.c.kind == kind, self.table.c.id == id_
            )
        ):
            raise ValueError(f"Duplicate {kind} record in this project")
        data = {
            **fields,
            "id": id_,
            "candidate_id": owner_id,
            "event_id": self.event.id,
            "actor": self.event.actor.value,
            "recorded_at": self.event.ts.isoformat(),
        }
        self.conn.execute(
            self.table.insert().values(
                project_id=self.project_id,
                kind=kind,
                id=id_,
                owner_id=owner_id,
                created_seq=self.event.seq,
                data=data,
            )
        )

    def revise(self, kind: str, row: dict, **fields: Any) -> None:
        data = {**row, **fields, "revision": self.event.id}
        self.conn.execute(
            self.table.update()
            .where(self.scope, self.table.c.kind == kind, self.table.c.id == row["id"])
            .values(owner_id=data["candidate_id"], data=data)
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


def _construct(records: _Records, p: ev.ConstructRegistered, fields: dict) -> None:
    candidate = records.current(p.candidate_id)
    records.parents(p.parent_ids, p.candidate_id)
    existing = records.constructs(p.candidate_id)
    explicit = p.variable_regions
    if (
        existing
        and not p.override_reason
        and not any(explicit and c["variable_regions"] == explicit for c in existing)
    ):
        raise ValueError(
            "Register a new candidate for changed variable regions or record an identity override reason"
        )
    parents = list(dict.fromkeys([*candidate["parent_ids"], *p.parent_ids]))
    differences = []
    for parent in parents:
        parent_constructs = records.constructs(records.resolve(parent))
        for ref in parent_constructs:
            changes = compare_variable_regions(ref["variable_regions"], explicit)
            differences.append({"parent_id": parent, "construct_id": ref["id"], "changes": changes})
    if (
        not existing
        and len(parents) == 1
        and not p.override_reason
        and (
            any(d["changes"] == [] for d in differences)
            or not any(d["changes"] for d in differences)
        )
    ):
        raise ValueError(
            "Use the parent candidate for this construct or record an identity override reason"
        )
    if p.material_version_id:
        fields.update(_material_evidence(records, p.material_version_id))
    records.create(
        "constructs",
        p.construct_id,
        p.candidate_id,
        {**fields, "sequence_hash": construct_hash(p.format, p.chains), "differences": differences},
    )


def _material_evidence(records: _Records, material_version_id: str) -> dict:
    src = checked_material(records.conn, records.project_id, material_version_id)
    return {
        "source_hash": src["hash"],
        "program_id": src["program_id"],
        "source_version": src["version"],
        "source_name": src["name"],
    }


def _measurement(records: _Records, p: ev.CandidateMeasurement, fields: dict) -> None:
    location = records.target(p.candidate_id, p.construct_id, p.batch_id)
    evidence = {}
    if p.material_version_id:
        evidence = _material_evidence(records, p.material_version_id)
    elif p.run_id:
        evidence = {"source_event_id": checked_run_value(records.conn, p)}
    standard_value, standard_unit, unit_normalized = normalized_measure(p.value, p.unit)
    fields.update(
        **location,
        **evidence,
        normalized_value=standard_value,
        normalized_unit=standard_unit,
        unit_normalized=unit_normalized,
    )
    if isinstance(p, ev.CandidateMeasurementProposed):
        check_proposal_source(records.conn, records.event, p.project_id, evidence)
        records.create(
            "proposals",
            p.proposal_id,
            location["candidate_id"],
            {**fields, "status": "pending", "measurement_id": None},
        )
    elif isinstance(p, ev.CandidateMeasurementRecorded):
        if p.proposal_id is not None:
            proposal = records.record("proposals", p.proposal_id)
            if proposal["status"] != "pending":
                raise ValueError("This measurement proposal was already confirmed")
            if records.resolve(proposal["candidate_id"]) != p.candidate_id:
                raise ValueError("A confirmation must keep the proposed candidate attribution")
            if any(
                proposal[k] != fields[k]
                for k in (
                    "value",
                    "unit",
                    "property_name",
                    "method",
                    "conditions",
                    "material_version_id",
                    "run_id",
                    "locator",
                    "kind",
                    "construct_id",
                    "batch_id",
                )
            ):
                raise ValueError(
                    "A confirmed measurement must retain the proposed evidence and value"
                )
            records.revise(
                "proposals", proposal, status="confirmed", measurement_id=p.measurement_id
            )
            fields["candidate_id"] = proposal["candidate_id"]
        records.create("measurements", p.measurement_id, fields["candidate_id"], fields)


def apply_candidate(conn: Connection, event: ev.Event, p: ev.CandidateLedgerEvent) -> None:
    expected = Actor.TOOL if isinstance(p, ev.CandidateMeasurementProposed) else Actor.USER
    if event.session_id is not None or event.actor != expected:
        raise ValueError("This ledger change requires its authorized project-level actor")
    project_level(conn, p.project_id)
    heads = db.candidate_ledgers
    current = current_revision(conn, p.project_id)
    if p.prior_revision != current:
        raise LedgerRevisionConflictError("Candidate ledger revision changed; reload before saving")
    if event.actor is Actor.USER and event.causation_id is not None:
        # A second event from one owner command is caused by its predecessor on this ledger.
        # A model tool request cannot act as author of an owner control.
        previous_actor = conn.scalar(select(db.events.c.actor).where(db.events.c.id == current))
        if event.causation_id != current or previous_actor != Actor.USER.value:
            raise ValueError("This control requires a direct researcher action")
    records = _Records(conn, event, p.project_id)
    fields = p.model_dump(mode="json", exclude={"project_id", "prior_revision"})
    cid = p.candidate_id
    if isinstance(p, ev.CandidateRegistered):
        records.parents(p.parent_ids, cid)
        records.create("candidates", cid, cid, {**fields, "merged_into": None, "status": "active"})
        records.create("aliases", cid, cid, {"name": p.name, "source": p.source})
    elif isinstance(p, ev.CandidateAliasAdded):
        records.current(cid)
        records.create("aliases", p.alias_id, cid, fields)
    elif isinstance(p, ev.CandidateStatusChanged):
        records.revise("candidates", records.current(cid), status=p.status, reason=p.reason)
    elif isinstance(p, ev.CandidatesMerged):
        old = records.current(cid)
        records.current(p.target_id)
        if cid == p.target_id:
            raise ValueError("Cannot merge a candidate with itself")
        records.revise("candidates", old, merged_into=p.target_id, merge_reason=p.reason)
    elif isinstance(p, ev.CandidateSplit):
        old = records.record("candidates", cid)
        if old["merged_into"] is None:
            raise ValueError("Select a previously merged identity to restore")
        records.revise("candidates", old, merged_into=None, split_reason=p.reason)
    elif isinstance(p, ev.ConstructRegistered):
        _construct(records, p, fields)
    elif isinstance(p, ev.BatchRegistered):
        evidence = _material_evidence(records, p.material_version_id)
        location = records.target(cid, p.construct_id, None)
        records.create("batches", p.batch_id, location["candidate_id"], {**fields, **evidence})
    elif isinstance(p, ev.CandidateMeasurement):
        _measurement(records, p, fields)
    elif isinstance(p, ev.CandidateMeasurementAttributed):
        row = records.record("measurements", p.measurement_id)
        location = records.target(cid, p.construct_id, p.batch_id)
        records.revise("measurements", row, **location, attribution_reason=p.reason)
    else:
        raise TypeError("Unsupported candidate ledger event")
    if current is None:
        conn.execute(heads.insert().values(id=p.project_id, revision=event.id))
    else:
        conn.execute(heads.update().where(heads.c.id == p.project_id).values(revision=event.id))
