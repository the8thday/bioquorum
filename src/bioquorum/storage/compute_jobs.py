"""Atomic compare-and-append and project spend reservations for external jobs."""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.compute import OUTPUTS, TERMINAL
from bioquorum.core.enums import Actor
from bioquorum.core.refs import DataRef
from bioquorum.storage import db as schema
from bioquorum.storage.materials import registered_uploads

TYPES = ("compute_job_planned", "compute_job_updated")


def records(rows: Iterable[tuple[str, str, dict]]) -> dict[str, dict]:
    jobs = {}
    for revision, kind, fields in rows:
        job_id = fields["job_id"]
        if kind == "compute_job_planned":
            jobs[job_id] = dict(
                **fields,
                state="planned",
                outputs={},
                remote_outputs={},
                remote_id=None,
                cancellation_basis=None,
                hardware=None,
                software=None,
                billed_microusd=None,
            )
        else:
            jobs[job_id].update(fields)
        job = jobs[job_id]
        job["revision"] = revision
        worst = job["target"]["rate_microusd_s"] * job["spec"]["timeout_s"]
        job["quoted_max_microusd"] = worst
        job["reserved_microusd"] = (
            worst if job["state"] != "planned" and job["billed_microusd"] is None else 0
        )
    return jobs


def validate(
    conn: Connection,
    payload: ev.ComputeJobPlanned | ev.ComputeJobUpdatedV1,
    sid: str | None,
    actor: Actor,
) -> None:
    if sid is not None or actor is not Actor.USER:
        raise ValueError("Compute commands require a direct project action")
    table = schema.events.c
    rows = conn.execute(
        select(table.id, table.type, table.payload)
        .where(
            table.session_id.is_(None),
            table.type.in_(TYPES),
            table.payload["project_id"].as_string() == payload.project_id,
        )
        .order_by(table.seq)
    )
    jobs = records((row.id, row.type, row.payload) for row in rows)
    job = jobs.get(payload.job_id)
    if isinstance(payload, ev.ComputeJobPlanned):
        if job:
            raise ValueError("Job already exists")
        digests = set(payload.spec.inputs.values())
        matching = registered_uploads(payload.project_id).where(
            schema.events.c.payload["ref"]["content_hash"].as_string().in_(digests)
        )
        uploads = list(conn.execute(matching))
        if {r.payload["ref"]["content_hash"] for r in uploads} != digests or any(
            r.payload["classification"] != "public" for r in uploads
        ):
            raise ValueError("Register each input as a public upload in this project")
        return
    payload = ev.ComputeJobUpdated.model_validate(payload, from_attributes=True)
    if not job or job["revision"] != payload.prior_revision:
        raise ValueError("Job changed; reload before continuing")
    if job["cancellation_basis"] and payload.cancellation_basis != job["cancellation_basis"]:
        raise ValueError("Confirmed cancellation basis cannot change")
    if payload.cancellation_basis and (
        payload.state != "cancelled"
        or payload.remote_id is not None
        or job["remote_id"] is not None
        or job["target"]["backend"] == "cloud"
    ):
        raise ValueError("Undispatched cancellation requires an unassigned, unmetered job")
    if payload.state == "planned":
        raise ValueError("A submitted job cannot return to planning")
    if payload.state not in ("dispatching", "unknown") and not (
        payload.remote_id or payload.cancellation_basis
    ):
        raise ValueError("A confirmed scheduler state requires its remote job identity")
    if payload.billed_microusd is not None and payload.state not in TERMINAL:
        raise ValueError("A final bill requires a terminal state")
    if payload.state == "dispatching":
        if job["state"] != "planned":
            raise ValueError("This job has already been submitted")
        target = job["target"]
        active = 0
        spent = 0
        for other in jobs.values():
            if other["state"] == "planned":
                continue
            if other["target"]["backend"] == "cloud":
                worst = other["spec"]["timeout_s"] * other["target"]["rate_microusd_s"]
                spent += worst if other["billed_microusd"] is None else other["billed_microusd"]
            if (other["target"]["backend"], other["target"]["instance"]) == (
                target["backend"],
                target["instance"],
            ):
                active += other["state"] not in TERMINAL
        if active >= target["concurrency"]:
            raise ValueError("Target concurrency limit reached")
        if target["backend"] == "cloud" and (
            job["spec"]["timeout_s"] > target["enforced_timeout_s"]
            or spent + job["spec"]["timeout_s"] * target["rate_microusd_s"]
            > target["budget_microusd"]
        ):
            raise ValueError("Worst-case cost or deadline exceeds the authorized limit")
    elif (job["state"] == "planned" and not payload.cancellation_basis) or (
        job["state"] in TERMINAL and payload.state != job["state"]
    ):
        raise ValueError("Invalid job state transition")
    if job["remote_id"] and payload.remote_id != job["remote_id"]:
        raise ValueError("Remote job identity changed")
    manifest = set(payload.remote_outputs) | set(payload.outputs)
    if manifest and (
        manifest != OUTPUTS
        or set(payload.remote_outputs) & set(payload.outputs)
        or payload.state != "completed"
        or not (payload.remote_id and payload.hardware and payload.software)
    ):
        raise ValueError("Completed collection requires a complete, unambiguous manifest")
    if (job["outputs"] or job["remote_outputs"]) and (
        payload.hardware != job["hardware"] or payload.software != job["software"]
    ):
        raise ValueError("The environment bound to collected outputs cannot change")
    if (job["outputs"] or job["remote_outputs"]) and (
        {k: v.model_dump(mode="json") for k, v in payload.remote_outputs.items()}
        != job["remote_outputs"]
        or set(payload.outputs) != set(job["outputs"])
    ):
        raise ValueError("Recorded local and remote output identities cannot be replaced")
    if job["outputs"] and payload.outputs != {
        k: DataRef.model_validate(v) for k, v in job["outputs"].items()
    }:
        raise ValueError("Recorded outputs cannot be replaced")
    if job["billed_microusd"] is not None and payload.billed_microusd != job["billed_microusd"]:
        raise ValueError("Final bill changed")


def validate_attachment(conn: Connection, p: ev.ComputeJobAttached, sid: str | None, actor: Actor):
    sessions = schema.sessions.c
    scope = conn.scalar(
        select(sessions.status).where(sessions.id == sid, sessions.project_id == p.project_id)
    )
    table = schema.events.c
    prior = conn.scalar(
        select(table.id).where(
            table.session_id == sid,
            table.type == p.event_type,
            table.payload["job_id"].as_string() == p.job_id,
        )
    )
    if prior or not sid or scope != "active" or actor != Actor.USER:
        raise ValueError("Attachment needs a writable project session and a new job reference")
    saved = conn.scalar(
        select(table.payload).where(
            table.id == p.source_revision, table.type == ev.ComputeJobUpdated.event_type
        )
    )
    planned = conn.scalar(
        select(table.payload).where(
            table.type == ev.ComputeJobPlanned.event_type,
            table.payload["job_id"].as_string() == p.job_id,
            table.payload["project_id"].as_string() == p.project_id,
        )
    )
    if (
        not planned
        or planned["spec"] != p.spec.model_dump(mode="json")
        or planned["target"]["alias"] != p.target_alias
    ):
        raise ValueError("Attachment does not match the original compute plan")
    if (
        not saved
        or any(saved[key] != getattr(p, key) for key in ("remote_id", "hardware", "software"))
        or saved["project_id"] != p.project_id
        or saved["job_id"] != p.job_id
        or not (
            saved["state"] == "completed"
            and not saved.get("remote_outputs")
            and set(p.outputs) == OUTPUTS
            and saved["outputs"] == p.model_dump(mode="json")["outputs"]
        )
    ):
        raise ValueError("Attach only verified collected outputs")
