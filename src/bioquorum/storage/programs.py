"""Read-only research program and session membership projections."""

from sqlalchemy import select

from bioquorum.storage import db


def list_programs(database: db.Database, project_id: str) -> list[dict]:
    query = (
        select(db.programs).where(db.programs.c.project_id == project_id).order_by(db.programs.c.id)
    )
    with database.connect() as conn:
        return [dict(row) for row in conn.execute(query).mappings()]


def show(database: db.Database, project_id: str, program_id: str) -> dict:
    program = select(db.programs).where(
        db.programs.c.id == program_id, db.programs.c.project_id == project_id
    )
    sessions = (
        select(db.sessions)
        .join(db.program_sessions, db.program_sessions.c.id == db.sessions.c.id)
        .where(
            db.program_sessions.c.program_id == program_id, db.sessions.c.project_id == project_id
        )
        .order_by(db.sessions.c.id)
    )
    with database.connect() as conn:
        conn.exec_driver_sql("BEGIN")
        entry = conn.execute(program).mappings().one_or_none()
        if entry is None:
            raise LookupError("Program not found")
        return {**entry, "sessions": [dict(row) for row in conn.execute(sessions).mappings()]}
