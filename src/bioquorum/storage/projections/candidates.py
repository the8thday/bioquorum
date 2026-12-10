"""Project candidate ledger projections. The original identities survive merges and splits."""

from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.candidates import (
    compare_variable_regions,
    construct_hash,
    normalized_measure,
)
from bioquorum.core.enums import Actor
from bioquorum.storage.candidates import (
    check_proposal_source,
    checked_material,
    checked_run_value,
)
from bioquorum.storage.projections.ledger_records import (
    LedgerRecords,
    advance_revision,
    check_revision,
)


def _construct(records: LedgerRecords, p: ev.ConstructRegistered, fields: dict) -> None:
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


def _material_evidence(records: LedgerRecords, material_version_id: str) -> dict:
    src = checked_material(records.conn, records.project_id, material_version_id)
    return {
        "source_hash": src["hash"],
        "program_id": src["program_id"],
        "source_version": src["version"],
        "source_name": src["name"],
    }


def _measurement(records: LedgerRecords, p: ev.CandidateMeasurement, fields: dict) -> None:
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
    check_revision(conn, event, p)
    records = LedgerRecords(conn, event, p.project_id)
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
        if row.get("import_id"):
            raise ValueError("Use the import attribution review to edit an extracted measurement")
        records.revise("measurements", row, **location, attribution_reason=p.reason)
    else:
        raise TypeError("Unsupported candidate ledger event")
    advance_revision(conn, event, p)
