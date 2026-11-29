"""Reserve each method-comparison arm exactly once inside the event transaction."""

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor
from bioquorum.storage import db


def validate_comparison(
    conn: Connection,
    p: ev.ComparisonPlanned | ev.ComparisonArmStarted | ev.ComparisonArmFinished,
    sid: str | None,
    actor: Actor,
) -> None:
    sessions, events = db.sessions, db.events
    source = conn.execute(select(sessions).where(sessions.c.id == sid)).mappings().first()
    if source is None or (
        source["status"] == "archived" and not isinstance(p, ev.ComparisonArmFinished)
    ):
        raise ValueError("The comparison requires an active source session")
    scope = (
        events.c.session_id == sid,
        events.c.payload["comparison_id"].as_string() == p.comparison_id,
    )
    planned = conn.scalar(
        select(events.c.payload).where(*scope, events.c.type == "comparison_planned")
    )
    if isinstance(p, ev.ComparisonPlanned):
        if actor is not Actor.USER or planned is not None:
            raise ValueError("Comparison plans require a unique researcher action")
        return
    if not planned or p.arm > len(planned["spec"]["variants"]):
        raise ValueError("Arm is outside the frozen comparison")
    arm = (*scope, events.c.payload["arm"].as_integer() == p.arm)
    started = conn.scalar(
        select(events.c.payload).where(*arm, events.c.type == "comparison_arm_started")
    )
    if isinstance(p, ev.ComparisonArmStarted):
        if started is not None:
            raise ValueError("This comparison arm was already reserved")
        child = conn.scalar(select(sessions.c.project_id).where(sessions.c.id == p.session_id))
        used = conn.scalar(
            select(events.c.id)
            .where(
                events.c.type == "comparison_arm_started",
                events.c.payload["session_id"].as_string() == p.session_id,
            )
            .limit(1)
        )
        if (
            actor not in (Actor.USER, Actor.SYSTEM)
            or p.session_id == sid
            or child != source["project_id"]
            or used
        ):
            raise ValueError("A comparison arm requires a distinct session in this project")
    else:
        finished = conn.scalar(
            select(events.c.id).where(*arm, events.c.type == "comparison_arm_finished")
        )
        if (
            actor is not Actor.SYSTEM
            or not started
            or p.attempt_id != started["attempt_id"]
            or finished
        ):
            raise ValueError("There is no matching open comparison arm")
        if p.run_id is not None:
            owner = conn.scalar(select(db.runs.c.session_id).where(db.runs.c.id == p.run_id))
            if owner != started["session_id"]:
                raise ValueError("The result run does not belong to this comparison arm")
