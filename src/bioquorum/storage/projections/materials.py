"""Derive material versions and reject stale changes in the event transaction."""

from sqlalchemy import select, update
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor
from bioquorum.storage import db
from bioquorum.storage.materials import registered_uploads, source_rows
from bioquorum.storage.measured import describe_evidence


def _invalidate_ledger_revision(
    conn: Connection, event: ev.Event, project_id: str, old_version: str
) -> None:
    # V1 did not advance the ledger before the first import. Later events depend on that head.
    t = db.candidate_records
    scope = t.c.project_id == project_id
    if (
        event.schema_version == 1
        and conn.scalar(select(t.c.id).where(scope, t.c.kind == "imports").limit(1)) is None
    ):
        return
    groups: dict[str, list[dict]] = {
        "measurements": [],
        "constructs": [],
        "batches": [],
        "candidates": [],
    }
    for kind, row in conn.execute(
        select(t.c.kind, t.c.data).where(scope, t.c.kind.in_(tuple(groups)))
    ):
        groups[kind].append(row)
    describe_evidence(conn, project_id, groups, as_of=event.id)
    if any(old_version in m["dependency_material_ids"] for m in groups["measurements"]):
        conn.execute(
            db.candidate_ledgers.update()
            .where(db.candidate_ledgers.c.id == project_id)
            .values(revision=event.id)
        )


def apply_material(conn: Connection, event: ev.Event, p: ev.MaterialChange) -> None:
    if event.actor is not Actor.USER or event.session_id is not None:
        raise ValueError("Only a researcher can change project materials")
    status = conn.execute(
        select(db.programs.c.status).where(
            db.programs.c.id == p.program_id, db.programs.c.project_id == p.project_id
        )
    ).scalar_one_or_none()
    if status != "active":
        raise ValueError("An active research line in this project is required")

    t = db.material_versions
    if isinstance(p, ev.MaterialRegistered):
        material_id, number, kind = event.id, 1, p.kind
        reason = None
    elif isinstance(p, ev.MaterialSuperseded | ev.MaterialWithdrawn):
        version_id = p.version_id if isinstance(p, ev.MaterialWithdrawn) else p.prior_version_id
        previous = (
            conn.execute(
                select(t).where(
                    t.c.id == version_id,
                    t.c.project_id == p.project_id,
                    t.c.program_id == p.program_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        if previous is None or previous["status"] != "active":
            raise ValueError("This material version is no longer active in this research line")
        if previous["institution"]:
            raise ValueError("Refresh this institutional material from its recorded source")
        _invalidate_ledger_revision(conn, event, p.project_id, version_id)
        if isinstance(p, ev.MaterialWithdrawn):
            conn.execute(
                update(t)
                .where(t.c.id == version_id)
                .values(status="withdrawn", withdrawal_reason=p.reason)
            )
            return
        conn.execute(update(t).where(t.c.id == version_id).values(status="superseded"))
        material_id, number, kind = (
            previous["material_id"],
            previous["version"] + 1,
            previous["kind"],
        )
        reason = p.reason
    else:
        raise TypeError("Unknown material change")

    upload_row = conn.execute(
        registered_uploads(p.project_id).where(db.events.c.id == p.upload_event_id)
    ).one_or_none()
    if upload_row is None:
        raise ValueError("Upload not found in this project")
    upload = ev.FileRegistered.model_validate(upload_row.payload)
    duplicate = conn.execute(
        select(t.c.id).where(t.c.program_id == p.program_id, t.c.file_id == upload.file_id)
    ).scalar_one_or_none()
    if duplicate is not None:
        raise ValueError("This upload is already registered in the research line")
    conn.execute(
        t.insert().values(
            id=event.id,
            material_id=material_id,
            project_id=p.project_id,
            program_id=p.program_id,
            version=number,
            file_id=upload.file_id,
            name=upload.filename,
            hash=upload.ref.content_hash,
            classification=upload.classification.value,
            kind=kind,
            source=p.source,
            reason=reason,
            status="active",
            registered_at=event.ts.isoformat(),
            registered_by=event.actor.value,
        )
    )


def apply_source_revision(
    conn: Connection, event: ev.Event, p: ev.InstitutionalRevisionImported
) -> None:
    """Bind the new source state and invalidate its predecessor in one transaction."""
    if event.actor is not Actor.USER or event.session_id is not None:
        raise ValueError("Only a researcher can import a source revision into a project")
    revisions = source_rows(conn, p.project_id, p.program_id, p.metadata)
    latest = revisions[-1] if revisions else None
    if (latest["id"] if latest else None) != p.prior_version_id:
        raise ValueError("The current source version changed; refresh before importing")
    if latest and (
        p.metadata.revision_seq <= latest["institution"]["revision_seq"]
        or any(r["institution"]["revision"] == p.metadata.revision for r in revisions)
    ):
        raise ValueError("The source returned a stale, conflicting, or incompatible revision")
    t = db.material_versions
    withdrawn = p.metadata.status == "withdrawn"
    reason = "Withdrawn at the source" if withdrawn else "Revised at the source"
    if latest and latest["status"] == "active":
        _invalidate_ledger_revision(conn, event, p.project_id, latest["id"])
        conn.execute(
            update(t)
            .where(t.c.id == latest["id"])
            .values(
                status="withdrawn" if withdrawn else "superseded",
                withdrawal_reason=reason if withdrawn else None,
            )
        )
    conn.execute(
        t.insert().values(
            id=event.id,
            material_id=latest["material_id"] if latest else event.id,
            project_id=p.project_id,
            program_id=p.program_id,
            version=len(revisions) + 1,
            file_id=event.id if p.ref else None,
            name=p.metadata.filename or p.metadata.record_id,
            hash=p.ref.content_hash if p.ref else None,
            classification=p.classification.value,
            institution=p.metadata.model_dump(mode="json"),
            input_path=p.input_path,
            kind="experimental_data" if p.metadata.source_kind == "lims" else "other",
            source=f"{p.metadata.source_id}/{p.metadata.source_project_id}/{p.metadata.record_id}@{p.metadata.revision}",
            reason=reason if latest or withdrawn else None,
            status="withdrawn" if withdrawn else "active",
            withdrawal_reason=reason if withdrawn else None,
            registered_at=event.ts.isoformat(),
            registered_by=event.actor.value,
        )
    )
