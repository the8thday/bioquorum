"""Researcher controls for versioned measured evidence and reproducible report imports."""

import json
from typing import Any

from pydantic import ValidationError

from bioquorum.application import candidates
from bioquorum.application.controls import ConflictError, ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.core import events as ev
from bioquorum.core.candidates import LedgerRevisionConflictError
from bioquorum.core.enums import Actor
from bioquorum.core.ids import new_id
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage import candidates as records
from bioquorum.tools.measured_import import IMPORT_TABLE, RECORD_SCAN, VERIFY_PDF

_OWNER = {
    "confirm_mapping": ev.MeasuredMappingConfirmed,
    "review_attribution": ev.MeasuredAttributionReviewed,
    "link_recalculation": ev.MeasuredRecalculationLinked,
    "check_agreement": ev.MeasuredAgreementChecked,
}
_IMPORT = {"import_table": IMPORT_TABLE, "verify_pdf": VERIFY_PDF, "record_scan": RECORD_SCAN}
_SERVER_FIELDS = {"project_id", "mapping_id"}


def command_schema() -> dict:
    """Describe the researcher inputs without exposing server-assigned identifiers."""
    operations = {**_OWNER, **{op: tool.args_model for op, tool in _IMPORT.items()}}
    schemas = {}
    for op, model in operations.items():
        assert model is not None
        schema = model.model_json_schema()
        properties = schema["properties"]
        for field in _SERVER_FIELDS:
            properties.pop(field, None)
        properties["op"] = {"const": op}
        schema["required"] = ["op", *[k for k in schema.get("required", []) if k in properties]]
        schemas[op] = schema
    return schemas


async def execute(controls: ResearchControls, command: dict[str, Any]) -> dict:
    """Apply one revisioned command and return its receipt plus the current ledger."""
    if controls.demo:
        raise ValueError("Open a research project to change measured evidence")
    check_recordable_json(command)
    fields = dict(command)
    op = fields.pop("op", None)
    if not isinstance(op, str) or (op not in _OWNER and op not in _IMPORT):
        raise ValueError("Choose a measured evidence operation from the command schema")
    if fields.keys() & _SERVER_FIELDS or "prior_revision" not in fields:
        raise ValueError("Supply the ledger revision and only researcher-editable fields")
    project = controls.ws.project_id
    prior = fields["prior_revision"]
    try:
        if op in _IMPORT:
            result = json.loads(await invoke_project(controls, _IMPORT[op], fields))
        else:
            if records.revision(controls.store.db, project) != prior:
                raise ConflictError("Candidate ledger changed; reload before editing")
            result = {"mapping_id": new_id()} if op == "confirm_mapping" else {}
            payload = _OWNER[op].model_validate({**fields, "project_id": project, **result})
            event = controls.store.append(payload, session_id=None, actor=Actor.USER)
            result["event_id"] = event.id
    except ValidationError as exc:
        raise candidates.validation_error(exc) from None
    except LedgerRevisionConflictError as exc:
        raise ConflictError("Candidate ledger changed; reload before editing") from exc
    except ValueError as exc:
        if op in _IMPORT and records.revision(controls.store.db, project) != prior:
            raise ConflictError("Candidate ledger changed; reload before editing") from exc
        raise
    return {"snapshot": candidates.snapshot(controls), "result": result}
