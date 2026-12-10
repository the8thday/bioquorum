"""Read model call attempts associated with a project owner's disclosure consent."""

from sqlalchemy import select

from bioquorum.core import events as ev
from bioquorum.storage.db import events
from bioquorum.storage.events import EventStore


def calls_for_consent(store: EventStore, project_id: str, consent_id: str) -> list[dict]:
    grant = store.get(consent_id)
    if (
        grant is None
        or grant.type != ev.ModelDisclosureConsented.event_type
        or grant.payload["project_id"] != project_id
    ):
        raise LookupError("Disclosure consent event not found in this project")
    payload = events.c.payload
    query = (
        select(
            events.c.session_id,
            events.c.ts.label("time"),
            *(payload[k].as_string().label(k) for k in ("call_id", "provider", "model", "role")),
        )
        .where(
            events.c.type == ev.ModelCallStarted.event_type,
            payload["disclosure_consent_id"].as_string() == consent_id,
        )
        .order_by(events.c.ts, events.c.id)
    )
    with store.db.connect() as conn:
        return [dict(row) for row in conn.execute(query).mappings()]
