"""Project-wide candidate ledger and researcher commands shared by CLI and workbench."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from bioquorum.application import record
from bioquorum.application.controls import ConflictError, ResearchControls
from bioquorum.core import events as ev
from bioquorum.core.candidates import (
    Description,
    Label,
    LedgerRevisionConflictError,
    MeasurementFields,
    compare_variable_regions,
    normalize_regions,
)
from bioquorum.core.enums import Actor
from bioquorum.core.ids import new_id
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage import candidates as records


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    prior_revision: Label | None


class RegisterCandidate(Command):
    op: Literal["register_candidate"]
    name: Label
    source: Description
    parent_ids: list[Label] = Field(default_factory=list, max_length=32)


class AddAlias(Command):
    op: Literal["add_alias"]
    candidate_id: Label
    name: Label
    source: Description


class ChangeStatus(Command):
    op: Literal["change_status"]
    candidate_id: Label
    status: Literal["active", "paused", "eliminated", "advanced"]
    reason: Description


class Split(Command):
    op: Literal["split"]
    candidate_id: Label
    reason: Description


class Merge(Command):
    op: Literal["merge"]
    candidate_id: Label
    target_id: Label
    reason: Description


class RegisterConstruct(Command):
    op: Literal["register_construct"]
    candidate_id: Label
    format: Label
    chains: dict[str, str] = Field(min_length=1, max_length=32)
    variable_regions: dict[str, str] = Field(default_factory=dict, max_length=32)
    parent_ids: list[Label] = Field(default_factory=list, max_length=32)
    override_reason: Description | None = None
    variant_name: Label | None = None
    material_version_id: Label | None = None


class RegisterBatch(Command):
    op: Literal["register_batch"]
    candidate_id: Label
    construct_id: Label | None = None
    name: Label
    host: Label | None = None
    prepared_on: date | None = None
    supplier: Label | None = None
    material_version_id: Label


class RecordMeasurement(Command, MeasurementFields):
    op: Literal["record_measurement"]


class AttributeMeasurement(Command):
    op: Literal["attribute_measurement"]
    measurement_id: Label
    candidate_id: Label
    construct_id: Label | None = None
    batch_id: Label | None = None
    reason: Description


class ConfirmProposal(Command):
    op: Literal["confirm_proposal"]
    proposal_id: Label


type OwnerCommand = Annotated[
    RegisterCandidate
    | AddAlias
    | ChangeStatus
    | Split
    | Merge
    | RegisterConstruct
    | RegisterBatch
    | RecordMeasurement
    | AttributeMeasurement
    | ConfirmProposal,
    Field(discriminator="op"),
]
_COMMANDS = TypeAdapter[OwnerCommand](OwnerCommand)


def command_schema() -> dict:
    """Describe the exact owner-edit payload, including the required ledger revision."""
    return _COMMANDS.json_schema()


def snapshot(controls: ResearchControls) -> dict:
    project = controls.ws.project_id
    ledger = records.ledger(controls.store.db, project)
    ledger["sources"] = records.source_options(controls.store.db, project)
    return ledger


def inspect_run(controls: ResearchControls, run_id: str) -> dict:
    """Inspect the recorded computation behind a measurement or a pending proposal."""
    view = snapshot(controls)
    if not any(
        row.get("run_id") == run_id
        or any(link["run_id"] == run_id for link in row.get("recalculations", ()))
        for row in (*view["measurements"], *view["proposals"])
    ):
        raise LookupError("Run is not referenced by this project's candidate ledger")
    source = _row(view["sources"]["runs"], run_id)
    controls.check_session(source["session_id"])
    data = record.run_details(controls.store.read(source["session_id"]), run_id)
    check_recordable_json(data)
    return data


def _row(rows: list[dict], key: str) -> dict:
    for item in rows:
        if item["id"] == key:
            return item
    raise LookupError("Record not found in the selected project ledger")


def detail(controls: ResearchControls, candidate_id: str) -> dict:
    ledger = snapshot(controls)
    canonical = _row(ledger["candidates"], candidate_id)["resolved_id"]
    candidate = _row(ledger["candidates"], canonical)
    ids = {c["id"] for c in ledger["candidates"] if c["resolved_id"] == canonical}
    related = {
        key: [r for r in ledger[key] if r["candidate_id"] in ids]
        for key in ("aliases", "constructs", "batches", "measurements", "proposals")
    }
    measurements = {row["id"] for row in related["measurements"]}
    for event in ledger["history"]:
        if event.get("candidate_id") in ids and "measurement_id" in event:
            measurements.add(event["measurement_id"])
        for assignment in (*event.get("assignments", ()), *event.get("decisions", ())):
            if assignment.get("candidate_id") in ids:
                measurements.add(assignment["measurement_id"])
    imports = [
        item for item in ledger["imports"] if measurements.intersection(item["measurement_ids"])
    ]
    import_ids = {item["id"] for item in imports}
    mapping_ids = {item["mapping_id"] for item in imports if item.get("mapping_id")}
    history = [
        event
        for event in ledger["history"]
        if event.get("candidate_id") in ids
        or event.get("target_id") in ids
        or event.get("measurement_id") in measurements
        or event.get("other_measurement_id") in measurements
        or (
            event["type"] == "measured_mapping_confirmed" and event.get("mapping_id") in mapping_ids
        )
        or event.get("import_id") in import_ids
        or ids.intersection(event.get("parent_ids", ()))
    ]
    material_refs = {r.get("material_version_id") for group in related.values() for r in group}
    runs = {r.get("run_id") for group in related.values() for r in group}
    for row in related["measurements"]:
        material_refs.update(row["dependency_material_ids"])
        runs.update(row["dependency_run_ids"])
    return {
        "revision": ledger["revision"],
        "candidate": candidate,
        **related,
        "history": history,
        "imports": imports,
        "mappings": [item for item in ledger["mappings"] if item["id"] in mapping_ids],
        "sources": {
            "materials": [m for m in ledger["sources"]["materials"] if m["id"] in material_refs],
            "runs": [r for r in ledger["sources"]["runs"] if r["id"] in runs],
        },
        **{
            key: [r for r in ledger[key] if ids.intersection(r["candidate_ids"])]
            for key in ("alias_conflicts", "sequence_conflicts")
        },
    }


def _construct(
    command: RegisterConstruct, view: dict, project: str
) -> list[ev.CandidateLedgerEvent]:
    candidate = _row(view["candidates"], command.candidate_id)
    values = command.model_dump(exclude={"op", "variant_name"})
    values.update(project_id=project, construct_id=new_id())
    own = [r for r in view["constructs"] if r["resolved_id"] == candidate["resolved_id"]]
    regions = normalize_regions(command.variable_regions)
    if command.override_reason or not own:
        return [ev.ConstructRegistered.model_validate(values)]
    comparisons = [compare_variable_regions(ref["variable_regions"], regions) for ref in own]
    if [] in comparisons:
        return [ev.ConstructRegistered.model_validate(values)]
    if not any(comparisons):
        raise ValueError(
            "Supply a reason for the identity decision when variable regions cannot be compared"
        )

    # A changed declared variable region creates both records or neither.
    child_id = new_id()
    parents = list(dict.fromkeys([command.candidate_id, *command.parent_ids]))
    label = command.variant_name or f"{candidate['name'][:145]} variant {child_id}"
    child = ev.CandidateRegistered(
        project_id=project,
        prior_revision=command.prior_revision,
        candidate_id=child_id,
        name=label,
        source=f"Variable-region change from candidate {command.candidate_id}",
        parent_ids=parents,
    )
    values.update(candidate_id=child_id, parent_ids=parents)
    return [child, ev.ConstructRegistered.model_validate(values)]


def _events(command: OwnerCommand, view: dict, project: str) -> list[ev.CandidateLedgerEvent]:
    if isinstance(command, RegisterConstruct):
        return _construct(command, view, project)
    values = command.model_dump(exclude={"op"})
    values["project_id"] = project
    if isinstance(command, ConfirmProposal):
        proposed = _row(view["proposals"], command.proposal_id)
        if proposed["status"] != "pending":
            raise ValueError("This proposal has already been confirmed")
        values.update({field: proposed[field] for field in MeasurementFields.model_fields})
        values["candidate_id"] = proposed["resolved_id"]
        values["measurement_id"] = new_id()
        return [ev.CandidateMeasurementRecorded.model_validate(values)]
    schemas: dict[str, tuple[type[ev.CandidateLedgerEvent], str | None]] = {
        "register_candidate": (ev.CandidateRegistered, "candidate_id"),
        "add_alias": (ev.CandidateAliasAdded, "alias_id"),
        "change_status": (ev.CandidateStatusChanged, None),
        "merge": (ev.CandidatesMerged, None),
        "split": (ev.CandidateSplit, None),
        "register_batch": (ev.BatchRegistered, "batch_id"),
        "record_measurement": (ev.CandidateMeasurementRecorded, "measurement_id"),
        "attribute_measurement": (ev.CandidateMeasurementAttributed, None),
    }
    payload, id_field = schemas[command.op]
    if id_field:
        values[id_field] = new_id()
    return [payload.model_validate(values)]


def validation_error(exc: ValidationError) -> ValueError:
    # Pydantic can include a whole molecule or an arbitrary client key in its error text.
    issue = exc.errors(include_input=False, include_context=False, include_url=False)[0]
    if issue["type"] in {"union_tag_invalid", "union_tag_not_found"}:
        return ValueError("Select an operation from the candidate command schema")
    if issue["type"] == "extra_forbidden":
        return ValueError("This operation received an unexpected field")
    if issue["type"] == "missing":
        return ValueError(f"Required field is missing: {issue['loc'][-1]}")
    if issue["type"] == "value_error":
        return ValueError(issue["msg"])
    return ValueError("Invalid field value for the selected candidate command")


def apply(controls: ResearchControls, command: dict) -> dict:
    """Apply an explicit owner edit against the version read by the researcher."""
    check_recordable_json(command)
    try:
        edit = _COMMANDS.validate_python(command)
    except ValidationError as exc:
        raise validation_error(exc) from None
    project = controls.ws.project_id
    view = records.ledger(controls.store.db, project)
    if edit.prior_revision != view["revision"]:
        raise ConflictError("Candidate ledger changed; reload before editing")
    try:
        events = _events(edit, view, project)
        controls.store.append_chain(events, session_id=None, actor=Actor.USER)
    except ValidationError as exc:
        raise validation_error(exc) from None
    except LedgerRevisionConflictError as exc:
        raise ConflictError(str(exc)) from exc
    return snapshot(controls)
