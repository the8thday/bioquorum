"""Project-scoped reads of researcher uploads and material versions."""

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.enums import CLASSIFICATION_ORDER, Actor, Classification
from bioquorum.core.institution import SourceMetadata
from bioquorum.storage import db
from bioquorum.storage.db import Database


def registered_uploads(project_id: str):
    """Select only user uploads whose event and originating session agree on the project."""
    events = db.events
    return (
        select(events.c.id, events.c.payload)
        .join(db.sessions, db.sessions.c.id == events.c.session_id)
        .where(
            events.c.type == ev.FileRegistered.event_type,
            events.c.actor == Actor.USER.value,
            db.sessions.c.project_id == project_id,
            events.c.payload["project_id"].as_string() == project_id,
        )
    )


def find_upload(database: Database, project_id: str, file_id: str) -> tuple[str, ev.FileRegistered]:
    query = registered_uploads(project_id).where(
        db.events.c.payload["file_id"].as_string() == file_id
    )
    with database.connect() as conn:
        row = conn.execute(query).one_or_none()
    if row is None:
        raise LookupError("Upload not found in this project")
    return row.id, ev.FileRegistered.model_validate(row.payload)


def list_versions(database: Database, project_id: str, program_id: str) -> list[dict]:
    t = db.material_versions
    with database.connect() as conn:
        exists = conn.execute(
            select(db.programs.c.id).where(
                db.programs.c.project_id == project_id, db.programs.c.id == program_id
            )
        ).scalar_one_or_none()
        if exists is None:
            raise LookupError("Research line not found in this project")
        rows = conn.execute(
            select(t)
            .where(t.c.project_id == project_id, t.c.program_id == program_id)
            .order_by(t.c.material_id, t.c.version)
        ).mappings()
        return [_public_material(row) for row in rows]


def version(database: Database, project_id: str, program_id: str, version_id: str) -> dict:
    t = db.material_versions
    with database.connect() as conn:
        row = (
            conn.execute(
                select(t).where(
                    t.c.project_id == project_id, t.c.program_id == program_id, t.c.id == version_id
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise LookupError("Material version not found in this research line")
    return _public_material(row)


def source_rows(
    conn: Connection, project_id: str, program_id: str, meta: SourceMetadata
) -> list[dict]:
    clearance = conn.scalar(
        select(db.projects.c.classification).where(db.projects.c.id == project_id)
    )
    state = conn.scalar(
        select(db.programs.c.status).where(
            db.programs.c.project_id == project_id, db.programs.c.id == program_id
        )
    )
    if (
        state != "active"
        or clearance is None
        or CLASSIFICATION_ORDER[meta.classification]
        > CLASSIFICATION_ORDER[Classification(clearance)]
    ):
        raise ValueError(
            "Import requires an active research line with sufficient project clearance"
        )
    t = db.material_versions
    source = (
        t.c.project_id == project_id,
        t.c.program_id == program_id,
        t.c.institution["source_id"].as_string() == meta.source_id,
    )
    registered = conn.scalar(select(t.c.institution).where(*source).limit(1))
    if registered and (
        registered["source_instance"] != meta.source_instance
        or registered["source_kind"] != meta.source_kind
    ):
        raise ValueError("The source alias already identifies a different gateway or source type")
    query = (
        select(t)
        .where(
            *source,
            t.c.institution["source_project_id"].as_string() == meta.source_project_id,
            t.c.institution["record_id"].as_string() == meta.record_id,
        )
        .order_by(t.c.version)
    )
    return [dict(r) for r in conn.execute(query).mappings()]


def source_versions(
    database: Database, project_id: str, program_id: str, meta: SourceMetadata
) -> list[dict]:
    with database.connect() as conn:
        return source_rows(conn, project_id, program_id, meta)


def _public_material(row) -> dict:
    result = dict(row)
    result["content_available"] = result["hash"] is not None
    return result


def input_path(database: Database, project_id: str, version: dict) -> str:
    if version.get("institution"):
        if not version["input_path"]:
            raise ValueError("Only onsite source verification is available for this material")
        return version["input_path"]
    return find_upload(database, project_id, version["file_id"])[1].path
