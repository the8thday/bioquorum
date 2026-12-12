"""Run a local, revision-bound check without adding a measurement or changing the ledger."""

import json

from pydantic import ValidationError

from bioquorum.application import candidates
from bioquorum.application.controls import ConflictError, ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage import candidates as records
from bioquorum.tools.construct_checks import CHECK_CONSTRUCT, ConstructCheck


async def execute(controls: ResearchControls, command: dict) -> dict:
    try:
        request = ConstructCheck.model_validate(command)
    except ValidationError as exc:
        raise candidates.validation_error(exc) from None
    fields = request.model_dump()
    check_recordable_json(fields)
    try:
        return json.loads(await invoke_project(controls, CHECK_CONSTRUCT, fields))
    except ValueError as exc:
        if records.revision(controls.store.db, controls.ws.project_id) != request.prior_revision:
            raise ConflictError("Candidate ledger changed. Reload before checking.") from exc
        raise
