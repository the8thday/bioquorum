"""Suggest a sourced candidate property for explicit researcher confirmation."""

from typing import Self

from pydantic import model_validator

from bioquorum.core import events as ev
from bioquorum.core.candidates import MeasurementFields
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.ids import new_id
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage import candidates
from bioquorum.tools.context import ToolContext
from bioquorum.tools.spec import ToolResult, ToolSpec

TARGET = "candidate-measurement:proposal"


class ProposalInput(MeasurementFields):
    @model_validator(mode="after")
    def recordable(self) -> Self:
        check_recordable_json(self.model_dump(mode="json"))
        return self


async def _propose(data: ProposalInput, ctx: ToolContext) -> ToolResult:
    project = ctx.project_id
    if (
        ctx.verification_run
        or not project
        or not ctx.requested_event_id
        or ctx.store.session_project_id(ctx.session_id) != project
    ):
        raise ValueError("Candidate proposals require a regular session in this project")
    proposal_id = new_id()
    ctx.store.append(
        ev.CandidateMeasurementProposed(
            project_id=project,
            prior_revision=candidates.revision(ctx.store.db, project),
            proposal_id=proposal_id,
            **data.model_dump(),
        ),
        session_id=None,
        actor=Actor.TOOL,
        causation_id=ctx.requested_event_id,
    )
    return ToolResult.text(f"Proposal {proposal_id} awaits researcher confirmation.")


PROPOSE = ToolSpec(
    "propose_candidate_measurement",
    "Propose a property for an existing candidate using a material from this research line or "
    "a successful run from this session. A researcher reviews the proposal before recording it.",
    _propose,
    PermissionClass.WRITE_FS,
    args_model=ProposalInput,
    target=lambda *_: TARGET,
)
