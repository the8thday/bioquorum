"""Workbench endpoint for the optional hypothesis worker."""

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from bioquorum.application.controls import ResearchControls
from bioquorum.application.hypothesis_suggestion import SuggestRequest, suggest
from bioquorum.server.request_body import read_body


def hypothesis_assistance_routes(controls: ResearchControls) -> list[Route]:
    async def draft(request: Request):
        body = await read_body(request, SuggestRequest)
        result = await suggest(controls, request.path_params["pid"], body)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return [Route("/api/programs/{pid}/hypotheses/suggest", draft, methods=["POST"])]
