"""Project verified report coordinates and researcher checks from their original events."""

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.candidates import normalized_measure
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.hashing import code_hash
from bioquorum.core.measured import independent_locations, normalized_method, within_tolerance
from bioquorum.storage import db
from bioquorum.storage.candidates import checked_material, successful_run
from bioquorum.storage.measured import attribution_basis
from bioquorum.storage.measured_lineage import run_lineage
from bioquorum.storage.projections.ledger_records import (
    LedgerRecords,
    advance_revision,
    check_revision,
)


def _mapping(records: LedgerRecords, p: ev.MeasuredMappingConfirmed) -> None:
    versions = [row["version"] for row in records.rows("mappings") if row["template"] == p.template]
    if p.version != max(versions, default=0) + 1:
        raise ValueError("Confirm the next version of this template")
    records.create(
        "mappings", p.mapping_id, None, p.model_dump(exclude={"project_id", "prior_revision"})
    )


def _origin(records: LedgerRecords, p: ev.MeasuredReportImported, material: dict) -> None:
    events = db.events
    request = records.conn.execute(
        select(events.c.actor, events.c.session_id, events.c.payload).where(
            events.c.id == records.event.causation_id,
            events.c.type == ev.ToolCallRequested.event_type,
        )
    ).one_or_none()
    if request is None or request.payload.get("permission") != PermissionClass.WRITE_FS.value:
        raise ValueError("An import requires its originating tool request")
    expected = {
        "table": {"import_measured_table"},
        "pdf": {"verify_measured_pdf", "propose_measured_pdf"},
        "scan": {"record_measured_scan"},
    }[p.mode]
    tool = request.payload.get("tool")
    if (
        tool not in expected
        or request.payload.get("args", {}).get("material_version_id") != p.material_version_id
    ):
        raise ValueError("The import must use the material selected by its originating request")
    if tool == "propose_measured_pdf":
        q = (
            select(db.sessions.c.project_id)
            .join(db.program_sessions, db.sessions.c.id == db.program_sessions.c.id)
            .where(
                db.sessions.c.id == request.session_id,
                db.program_sessions.c.program_id == material["program_id"],
            )
        )
        if request.actor != Actor.AGENT.value or records.conn.scalar(q) != p.project_id:
            raise ValueError("A PDF proposal requires a regular session in the same research line")
    elif request.actor != Actor.USER.value or request.session_id is not None:
        raise ValueError("A researcher must initiate this import in the project")


def _location_key(row: dict) -> tuple:
    return (
        row["locator"],
        row.get("page"),
        row.get("quote"),
        row["property_name"],
        row["value"],
        row["unit"],
    )


def _import_report(records: LedgerRecords, p: ev.MeasuredReportImported) -> None:
    material = checked_material(records.conn, p.project_id, p.material_version_id)
    if material["status"] != "active" or material["hash"] != p.source_hash:
        raise ValueError("The import must identify the current, verified material version")
    _origin(records, p, material)
    same_source = [
        r
        for r in records.rows("imports")
        if r["material_version_id"] == p.material_version_id and r["mode"] == p.mode
    ]
    if any(
        (p.request_key is not None and r.get("request_key") == p.request_key)
        or (p.mode == "table" and r["mapping_id"] == p.mapping_id)
        for r in same_source
    ):
        raise ValueError("This report import was already recorded")
    if p.mapping_id:
        records.record("mappings", p.mapping_id)
    prior_ids = {i for batch in same_source for i in batch["measurement_ids"]}
    seen = set()
    if p.mode != "table" and prior_ids:
        seen = {
            _location_key(row) for row in records.rows("measurements") if row["id"] in prior_ids
        }
    ids = []
    for item in p.rows:
        row = item.model_dump()
        key = _location_key(row)
        if key in seen:
            raise ValueError("This source location and measurement was already imported")
        seen.add(key)
        current = records.resolve(item.candidate_id)
        location = records.target(current, item.construct_id, item.batch_id)
        if not (item.construct_id or item.batch_id):
            location["candidate_id"] = item.candidate_id
        elif item.candidate_id != current and location["candidate_id"] != item.candidate_id:
            raise ValueError("The preparation conflicts with the original candidate attribution")
        value, unit, known = normalized_measure(item.value, item.unit)
        row.update(location)
        row.update(
            kind="measured",
            material_version_id=p.material_version_id,
            run_id=None,
            import_id=p.import_id,
            mode=p.mode,
            mapping_id=p.mapping_id,
            source_name=material["name"],
            program_id=material["program_id"],
            source_version=material["version"],
            source_hash=p.source_hash,
            normalized_value=value,
            normalized_unit=unit,
            unit_normalized=known,
            attribution_status="pending" if p.mode == "pdf" else "confirmed",
        )
        records.create("measurements", item.measurement_id, location["candidate_id"], row)
        ids.append(item.measurement_id)
    data = p.model_dump(exclude={"rows", "project_id", "prior_revision"})
    records.create("imports", p.import_id, None, {**data, "measurement_ids": ids})


def _review(records: LedgerRecords, p: ev.MeasuredAttributionReviewed) -> None:
    batch = records.record("imports", p.import_id)
    ids = {d.measurement_id for d in p.decisions}
    if len(ids) != len(p.decisions) or not ids.issubset(batch["measurement_ids"]):
        raise ValueError("Select each reviewed measurement once from this import")
    for d in p.decisions:
        row = records.record("measurements", d.measurement_id)
        if row["attribution_status"] == "excluded":
            raise ValueError("This imported measurement was excluded")
        fields = {"attribution_status": "excluded" if d.action == "exclude" else "confirmed"}
        if d.action == "correct":
            reset_location = bool(d.candidate_id or d.construct_id or d.batch_id)
            # V1 always resolved the owner, even when correcting only the property.
            if reset_location or records.event.schema_version == 1:
                fields.update(
                    records.target(
                        d.candidate_id or records.resolve(row["candidate_id"]),
                        d.construct_id if reset_location else row["construct_id"],
                        d.batch_id if reset_location else row["batch_id"],
                    )
                )
            fields["property_name"] = d.property_name or row["property_name"]
            if attribution_basis({**row, **fields}) != attribution_basis(row):
                fields["assignment_revision"] = records.event.id
        if d.reason:
            fields["attribution_reason"] = d.reason
        records.revise("measurements", row, **fields)


def _sourced(records: LedgerRecords, id_: str) -> dict:
    row = records.record("measurements", id_)
    if row.get("mode") not in ("pdf", "table") or row.get("attribution_status") == "excluded":
        raise ValueError(
            "This check requires a retained measurement with a verified source location"
        )
    material = checked_material(records.conn, records.project_id, row["material_version_id"])
    if material["status"] != "active":
        raise ValueError("Choose a current report version")
    return row


def _recalculation(records: LedgerRecords, p: ev.MeasuredRecalculationLinked) -> None:
    row = _sourced(records, p.measurement_id)
    raw = checked_material(records.conn, p.project_id, p.raw_material_version_id)
    report = checked_material(records.conn, p.project_id, row["material_version_id"])
    if (
        raw["status"] != "active"
        or raw["kind"] != "experimental_data"
        or raw["material_id"] == report["material_id"]
        or raw["hash"] == report["hash"]
    ):
        raise ValueError("Select separately registered, current raw experimental data")
    run = successful_run(records.conn, p.project_id, p.run_id)
    if run is None:
        raise ValueError("Select a successful run in this project")
    t = db.events
    start = records.conn.scalar(
        select(t.c.payload).where(
            t.c.session_id == run.session_id,
            t.c.type == ev.RunStarted.event_type,
            t.c.actor == Actor.TOOL.value,
            t.c.payload["run_id"].as_string() == p.run_id,
        )
    )
    if (
        not start
        or start.get("synthetic")
        or not any(
            i.get("kind", "file") == "file"
            and not i.get("weak_hash")
            and i["content_hash"] == raw["hash"]
            for i in start.get("inputs", [])
        )
    ):
        raise ValueError("The run must have the raw material's recorded input hash")
    graph = run_lineage(records.conn, p.project_id, {p.run_id}, as_of=records.event.id)[p.run_id]
    if p.raw_material_version_id not in graph.direct_inputs.get(p.run_id, set()):
        raise ValueError("The run input must identify this raw version within its research line")
    results = [v for v in run.payload.get("values", []) if v["name"] == p.value_name]
    if len(results) != 1 or type(results[0]["value"]) not in (int, float):
        raise ValueError("Select one numeric result from the recorded run")
    value = results[0]
    unit = value.get("unit") or "unknown"
    matched = within_tolerance(row, value["value"], unit, p.tolerance, p.tolerance_unit)
    # Only an independently checked, tool-issued result can substantiate the link.
    reduction = run.payload.get("reduction")
    if reduction and not (
        reduction["input_hash"] == raw["hash"]
        and start.get("input_paths") == [reduction["input_path"]]
        and len(start["inputs"]) == 1
        and reduction["code_hash"] == start["code_hash"] == code_hash(start["code"])
        and reduction["output"] == value
    ):
        reduction = None
    link = dict(
        raw_material_version_id=p.raw_material_version_id,
        raw_hash=raw["hash"],
        run_id=p.run_id,
        run_event_id=run.event_id,
        value_name=p.value_name,
        value=value["value"],
        unit=unit,
        tolerance=p.tolerance,
        tolerance_unit=p.tolerance_unit,
        matched=matched,
        basis=attribution_basis(row),
        event_id=records.event.id,
    )
    if reduction:
        link["reduction"] = reduction
    prior = [
        v
        for v in row.get("recalculations", [])
        if (v["run_id"], v["value_name"]) != (p.run_id, p.value_name)
    ]
    records.revise("measurements", row, recalculations=[*prior, link])


def _different_batch(records: LedgerRecords, a: dict, b: dict) -> bool:
    if not a["batch_id"] or not b["batch_id"] or a["batch_id"] == b["batch_id"]:
        return False
    x, y = (records.record("batches", r["batch_id"]) for r in (a, b))
    sources = [
        checked_material(records.conn, records.project_id, r["material_version_id"]) for r in (x, y)
    ]
    # A single preparation register commonly documents several real lots.
    names = {" ".join(r["name"].split()).casefold() for r in (x, y)}
    return (
        all(source["status"] == "active" for source in sources)
        and len(names) == 2
        and not names.intersection({"unknown", "n/a", "unspecified", "not reported"})
    )


def _agreement(records: LedgerRecords, p: ev.MeasuredAgreementChecked) -> None:
    a, b = (_sourced(records, mid) for mid in (p.measurement_id, p.other_measurement_id))
    if (
        records.resolve(a["candidate_id"]) != records.resolve(b["candidate_id"])
        or a["construct_id"] != b["construct_id"]
        or a["property_name"].casefold() != b["property_name"].casefold()
        or not a["conditions"].strip()
        or a["conditions"].strip().casefold() != b["conditions"].strip().casefold()
    ):
        raise ValueError(
            "Independent measurements must share candidate, construct, property and documented conditions"
        )
    mats = [
        checked_material(records.conn, records.project_id, r["material_version_id"]) for r in (a, b)
    ]
    same_report = (
        mats[0]["material_id"] == mats[1]["material_id"] or a["source_hash"] == b["source_hash"]
    )
    if same_report and not independent_locations(a, b):
        raise ValueError("Require distinct source rows or nonoverlapping verified PDF locations")
    raw_a = {r["raw_hash"] for r in a.get("recalculations", [])}
    raw_b = {r["raw_hash"] for r in b.get("recalculations", [])}
    if raw_a & raw_b:
        raise ValueError("These measurements share a raw dataset")
    independent = _different_batch(records, a, b)
    if not independent and not (
        p.orthogonal_reason and normalized_method(a["method"]) != normalized_method(b["method"])
    ):
        raise ValueError(
            "Require distinct registered batches or an explicit basis for orthogonal methods"
        )
    matched = within_tolerance(a, b["value"], b["unit"], p.tolerance, p.tolerance_unit)
    for row, peer in ((a, b), (b, a)):
        link = dict(
            other_measurement_id=peer["id"],
            tolerance=p.tolerance,
            tolerance_unit=p.tolerance_unit,
            orthogonal_reason=p.orthogonal_reason,
            independence="batch" if independent else "orthogonal",
            matched=matched,
            basis=attribution_basis(row),
            other_basis=attribution_basis(peer),
            event_id=records.event.id,
        )
        links = [r for r in row.get("agreements", []) if r["other_measurement_id"] != peer["id"]]
        records.revise("measurements", row, agreements=[*links, link])


def apply_measured(conn: Connection, event: ev.Event, p: ev.LedgerEdit) -> None:
    actor = Actor.TOOL if isinstance(p, ev.MeasuredReportImported) else Actor.USER
    if event.session_id is not None or event.actor != actor:
        raise ValueError(
            "This measured evidence change requires its authorized project-level actor"
        )
    check_revision(conn, event, p)
    records = LedgerRecords(conn, event, p.project_id)
    if isinstance(p, ev.MeasuredMappingConfirmed):
        _mapping(records, p)
    elif isinstance(p, ev.MeasuredReportImported):
        _import_report(records, p)
    elif isinstance(p, ev.MeasuredAttributionReviewed):
        _review(records, p)
    elif isinstance(p, ev.MeasuredRecalculationLinked):
        _recalculation(records, p)
    elif isinstance(p, ev.MeasuredAgreementChecked):
        _agreement(records, p)
    else:
        raise TypeError("Unsupported measured evidence event")
    advance_revision(conn, event, p)
