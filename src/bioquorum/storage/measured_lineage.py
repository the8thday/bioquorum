"""Read run evidence in its own research line with the same rules as the program view."""

from collections import defaultdict

from sqlalchemy import literal_column, or_, select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor
from bioquorum.core.program_lineage import Lineage, trace
from bioquorum.storage import db


def run_lineage(
    conn: Connection, project_id: str, wanted: set[str], *, as_of: str | None = None
) -> dict[str, Lineage]:
    if not wanted:
        return {}
    t = db.events
    sessions = db.sessions
    membership = db.program_sessions
    ownership = (
        select(sessions.c.id, membership.c.program_id)
        .outerjoin(membership, membership.c.id == sessions.c.id)
        .where(sessions.c.project_id == project_id)
    )
    programs = {sid: line for sid, line in conn.execute(ownership)}
    run_lookup = select(db.runs.c.id, db.runs.c.session_id).where(
        db.runs.c.id.in_(wanted), db.runs.c.session_id.in_(programs)
    )
    run_sessions = {rid: sid for rid, sid in conn.execute(run_lookup)}
    if not run_sessions:
        return {}
    versions = db.material_versions
    upload = select(t.c.session_id, t.c.payload).where(
        t.c.session_id.in_(programs),
        t.c.type == ev.FileRegistered.event_type,
        t.c.actor == Actor.USER.value,
        t.c.payload["project_id"].as_string() == project_id,
    )
    uploads = {
        r.payload["file_id"]: (r.session_id, r.payload["path"]) for r in conn.execute(upload)
    }
    materials = []
    for m in conn.execute(
        select(
            versions.c.id,
            versions.c.program_id,
            versions.c.input_path,
            versions.c.file_id,
            versions.c.hash,
        ).where(versions.c.project_id == project_id, versions.c.hash.is_not(None))
    ):
        sid, path = uploads.get(m.file_id, (None, m.input_path))
        materials.append(
            {
                "id": m.id,
                "program_id": m.program_id,
                "upload_session": sid,
                "upload_path": path,
                "hash": m.hash,
            }
        )
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for rid, sid in run_sessions.items():
        key = ("line", programs[sid]) if programs[sid] else ("session", sid)
        groups[key].append(rid)
    types = (
        ev.RecomputeStarted,
        ev.RunStarted,
        ev.RunFinished,
        ev.RunFailed,
        ev.RunTimedOut,
        ev.RunCancelled,
        ev.LineageObserved,
    )
    rowid = literal_column("rowid")
    result = {}
    for (kind, key), ids in groups.items():
        members = {s for s, line in programs.items() if line == key} if kind == "line" else {key}
        scope = t.c.session_id.in_(members)
        if kind == "line":
            scope = or_(
                scope,
                t.c.session_id.is_(None)
                & (t.c.payload["project_id"].as_string() == project_id)
                & (t.c.payload["program_id"].as_string() == key),
            )
        visible = (
            [m for m in materials if m["program_id"] == key]
            if kind == "line"
            else [m for m in materials if m["upload_session"] == key]
        )
        q = select(t).where(scope, t.c.type.in_([typ.event_type for typ in types]))
        if as_of:
            cutoff = conn.scalar(select(rowid).select_from(t).where(t.c.id == as_of))
            q = q.where(rowid <= cutoff)
        history = (ev.Event.model_validate(r) for r in conn.execute(q.order_by(rowid)).mappings())
        graph = trace(history, visible, {})
        result.update(dict.fromkeys(ids, graph))
    return result
