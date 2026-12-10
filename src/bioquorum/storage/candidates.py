"""Project-scoped candidate ledger reads and exact evidence lookups."""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.enums import CLASSIFICATION_ORDER, Actor, Classification, RunStatus
from bioquorum.storage import db
from bioquorum.storage.measured import describe_evidence

CANDIDATE_EVENTS = (
    ev.CandidateRegistered,
    ev.CandidateAliasAdded,
    ev.CandidateStatusChanged,
    ev.CandidatesMerged,
    ev.CandidateSplit,
    ev.ConstructRegistered,
    ev.BatchRegistered,
    ev.CandidateMeasurementProposed,
    ev.CandidateMeasurementRecorded,
    ev.CandidateMeasurementAttributed,
)
MEASURED_EVENTS = (
    ev.MeasuredMappingConfirmed,
    ev.MeasuredReportImported,
    ev.MeasuredAttributionReviewed,
    ev.MeasuredRecalculationLinked,
    ev.MeasuredAgreementChecked,
)
CANDIDATE_EVENT_TYPES = tuple(cls.event_type for cls in CANDIDATE_EVENTS + MEASURED_EVENTS)
COLLECTIONS = (
    "candidates",
    "aliases",
    "constructs",
    "batches",
    "proposals",
    "measurements",
    "mappings",
    "imports",
)


def project_level(conn: Connection, project_id: str) -> Classification:
    level = conn.scalar(select(db.projects.c.classification).where(db.projects.c.id == project_id))
    if level is None:
        raise LookupError("Candidate project not found")
    return Classification(level)


def current_revision(conn: Connection, project_id: str) -> str | None:
    table = db.candidate_ledgers
    return conn.scalar(select(table.c.revision).where(table.c.id == project_id))


def revision(database: db.Database, project_id: str) -> str | None:
    """Read a proposal's starting revision without loading other candidates or evidence."""
    with database.connect() as conn:
        project_level(conn, project_id)
        return current_revision(conn, project_id)


def _material_query(project_id: str):
    t = db.material_versions
    return select(t).where(t.c.project_id == project_id)


def material_usable(row, level: Classification) -> bool:
    institution = row["institution"]
    return bool(
        row["hash"]
        and row["status"] != "withdrawn"
        and CLASSIFICATION_ORDER[Classification(row["classification"])]
        <= CLASSIFICATION_ORDER[level]
        and (
            not institution
            or (institution.get("retention") == "snapshot" and institution.get("export_allowed"))
        )
    )


def checked_material(conn: Connection, project_id: str, version_id: str) -> dict:
    one = (
        conn.execute(_material_query(project_id).where(db.material_versions.c.id == version_id))
        .mappings()
        .one_or_none()
    )
    if one is None or not material_usable(one, project_level(conn, project_id)):
        raise ValueError(
            "Select a retained material version in this project with sufficient clearance"
        )
    return dict(one)


def _run_query(project_id: str):
    t, runs, sessions = db.events, db.runs, db.sessions
    return (
        select(runs.c.id, runs.c.session_id, t.c.id.label("event_id"), t.c.payload)
        .select_from(
            runs.join(sessions, sessions.c.id == runs.c.session_id).join(
                t,
                (t.c.session_id == runs.c.session_id)
                & (t.c.payload["run_id"].as_string() == runs.c.id),
            )
        )
        .where(
            sessions.c.project_id == project_id,
            runs.c.status == RunStatus.SUCCEEDED.value,
            runs.c.ended_at == t.c.ts,
            t.c.type == ev.RunFinished.event_type,
            t.c.actor == Actor.TOOL.value,
        )
    )


def successful_run(conn: Connection, project_id: str, run_id: str | None):
    query = _run_query(project_id).where(db.runs.c.id == run_id)
    return conn.execute(query).one_or_none()


def checked_run_value(conn: Connection, p: ev.CandidateMeasurement) -> str:
    row = successful_run(conn, p.project_id, p.run_id)
    declared = (
        [] if row is None else [v for v in row.payload.get("values", []) if v["name"] == p.locator]
    )
    if (
        row is None
        or len(declared) != 1
        or type(declared[0]["value"]) not in (int, float)
        or declared[0]["value"] != p.value
        or (declared[0].get("unit") or "unknown") != p.unit
    ):
        raise ValueError(
            "The numeric value, unit and locator must match the successful run in this project"
        )
    return row.event_id


def check_proposal_source(
    conn: Connection, event: ev.Event, project_id: str, evidence: dict
) -> None:
    """Tie a tool proposal to the originating session and that session's source scope."""
    events, sessions = db.events, db.sessions
    request = (
        select(events.c.session_id)
        .join(sessions, sessions.c.id == events.c.session_id)
        .where(
            events.c.id == event.causation_id,
            events.c.type == ev.ToolCallRequested.event_type,
            events.c.payload["tool"].as_string() == "propose_candidate_measurement",
            sessions.c.project_id == project_id,
        )
    )
    session_id = conn.scalar(request)
    if session_id is None:
        raise ValueError("A proposal requires the originating tool request in this project")
    if "program_id" in evidence:
        allowed = conn.scalar(
            select(db.program_sessions.c.id).where(
                db.program_sessions.c.id == session_id,
                db.program_sessions.c.program_id == evidence["program_id"],
            )
        )
    else:
        allowed = conn.scalar(
            select(events.c.id).where(
                events.c.id == evidence["source_event_id"], events.c.session_id == session_id
            )
        )
    if allowed is None:
        raise ValueError("The proposed source is outside the originating session's scope")


def source_options(database: db.Database, project_id: str) -> dict:
    with database.connect() as conn:
        level = project_level(conn, project_id)
        out = []
        for row in conn.execute(
            _material_query(project_id).order_by(db.material_versions.c.id)
        ).mappings():
            if (
                CLASSIFICATION_ORDER[Classification(row["classification"])]
                > CLASSIFICATION_ORDER[level]
            ):
                continue
            out.append(
                {
                    **{
                        k: row[k] for k in ("id", "name", "version", "program_id", "status", "kind")
                    },
                    "content_available": material_usable(row, level),
                }
            )
        run_options = []
        for run in conn.execute(_run_query(project_id).order_by(db.runs.c.id)):
            values = [v for v in run.payload.get("values", []) if type(v["value"]) in (int, float)]
            if values:
                run_options.append({"id": run.id, "session_id": run.session_id, "values": values})
        return {"materials": out, "runs": run_options}


def _resolved(candidate_id: str, candidates: dict[str, dict]) -> str:
    while target := candidates[candidate_id].get("merged_into"):
        candidate_id = target
    return candidate_id


def _history(conn: Connection, project_id: str) -> list[dict]:
    t = db.events
    q = (
        select(t.c.id, t.c.ts, t.c.actor, t.c.type, t.c.payload)
        .where(
            t.c.session_id.is_(None),
            t.c.type.in_(CANDIDATE_EVENT_TYPES),
            t.c.payload["project_id"].as_string() == project_id,
        )
        .order_by(t.c.seq)
    )
    fields = (
        "candidate_id",
        "target_id",
        "construct_id",
        "batch_id",
        "measurement_id",
        "proposal_id",
        "alias_id",
        "reason",
        "source",
        "status",
        "parent_ids",
        "override_reason",
        "material_version_id",
        "run_id",
        "locator",
        "import_id",
        "mapping_id",
        "other_measurement_id",
        "raw_material_version_id",
        "decisions",
    )
    return [
        {
            "event_id": row.id,
            "recorded_at": row.ts,
            "actor": row.actor,
            "type": row.type,
            **{key: row.payload[key] for key in fields if key in row.payload},
            **(
                {
                    "assignments": [
                        {
                            k: r.get(k)
                            for k in (
                                "candidate_id",
                                "measurement_id",
                                "construct_id",
                                "batch_id",
                                "property_name",
                            )
                        }
                        for r in row.payload["rows"]
                    ]
                }
                if row.type == ev.MeasuredReportImported.event_type
                else {}
            ),
        }
        for row in conn.execute(q)
    ]


def ledger(database: db.Database, project_id: str) -> dict:
    with database.connect() as conn:
        # SQLite otherwise starts its implicit transaction on the first write, not SELECT.
        conn.exec_driver_sql("BEGIN")
        project_level(conn, project_id)
        head = current_revision(conn, project_id)
        records = db.candidate_records
        grouped: dict[str, list[dict]] = {name: [] for name in COLLECTIONS}
        query = (
            select(records.c.kind, records.c.data)
            .where(records.c.project_id == project_id)
            .order_by(records.c.created_seq, records.c.id)
        )
        for kind, data in conn.execute(query):
            grouped[kind].append(data)
        history = _history(conn, project_id)
        describe_evidence(conn, project_id, grouped)

    candidates = {item["id"]: item for item in grouped["candidates"]}
    roots = {cid: _resolved(cid, candidates) for cid in candidates}
    for collection in grouped.values():
        for item in collection:
            if "candidate_id" in item:
                item["resolved_id"] = roots[item["candidate_id"]]
    sequenced = {item["resolved_id"] for item in grouped["constructs"]}
    for candidate in candidates.values():
        known = candidate["resolved_id"] in sequenced
        candidate.update(
            sequence_status="sequenced" if known else "unsequenced",
            domain_checks="not_checked" if known else "not_checked_no_sequence",
        )
    alias_groups: dict[str, set[str]] = defaultdict(set)
    spelling: dict[str, str] = {}
    for row in grouped["aliases"]:
        key = row["name"].strip().casefold()
        spelling.setdefault(key, row["name"])
        alias_groups[key].add(row["resolved_id"])
    alias_conflicts = [
        {"name": spelling[key], "candidate_ids": sorted(owners)}
        for key, owners in alias_groups.items()
        if len(owners) > 1
    ]
    matches: dict[str, list[dict]] = defaultdict(list)
    for row in grouped["constructs"]:
        matches[row["sequence_hash"]].append(row)
    sequence_conflicts = []
    for digest, constructs in matches.items():
        owners = sorted({c["resolved_id"] for c in constructs})
        if len(owners) > 1:
            sequence_conflicts.append(
                {
                    "sequence_hash": digest,
                    "candidate_ids": owners,
                    "construct_ids": [c["id"] for c in constructs],
                }
            )
    return {
        **grouped,
        "revision": head,
        "history": history,
        "alias_conflicts": alias_conflicts,
        "sequence_conflicts": sequence_conflicts,
    }
