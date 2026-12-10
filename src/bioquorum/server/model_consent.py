"""Project-scoped workbench controls for remote model disclosure."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from bioquorum.application.controls import ResearchControls
from bioquorum.application.model_consent import (
    disclosure_providers,
    disclosure_status,
    set_disclosure,
)
from bioquorum.core.enums import Classification
from bioquorum.server.request_body import read_body


class DisclosureDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["grant", "revoke"]
    expected_host: str = Field(min_length=1, max_length=253)
    expected_classification: Classification
    prior_revision: str | None = Field(max_length=64)


def disclosure_snapshot(controls: ResearchControls) -> dict:
    if controls.demo:
        return {}
    return {
        name: disclosure_status(controls.ws, controls.store, name)
        for name in disclosure_providers(controls.ws, controls.store)
    }


def disclosure_routes(controls: ResearchControls) -> list[Route]:
    if controls.demo:
        return []

    async def decide(request: Request) -> JSONResponse:
        decision = await read_body(request, DisclosureDecision)
        state = set_disclosure(
            controls.ws,
            controls.store,
            request.path_params["provider"],
            grant=decision.action == "grant",
            endpoint_host=decision.expected_host,
            classification=decision.expected_classification,
            prior_revision=decision.prior_revision,
        )
        return JSONResponse(state, headers={"Cache-Control": "no-store"})

    return [Route("/api/model-disclosures/{provider}", decide, methods=["POST"])]
